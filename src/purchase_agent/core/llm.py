"""Thin LLM provider interface: structured output through OpenAI's Responses API
(client.responses.parse with a pydantic text_format), a disk cache, and a per-call usage log.

Prompt layout, static first so OpenAI's prompt cache can reuse it across calls:
  1. the output schema (text_format), which OpenAI renders into the prefix
  2. a developer message holding the static instructions, ending in a cache breakpoint
  3. a user message holding everything variable: any files (a PDF page set, an old Excel file), then the text
With llm.prompt_cache = explicit, only that breakpoint is written to OpenAI's cache. Top-level
`instructions` can't carry a breakpoint (OpenAI prompt caching guide), so it isn't used.

Model, reasoning effort and prices come from config; the API key from .env. The local disk cache
key is hash(model + effort + prompt_version + instructions + input + schema), so changing any of
them re-asks. The usage log holds counts and cost only, never message text. Responses are stored
on OpenAI's side only when llm.store is on (its dashboard's Logs; kept at least 30 days).
"""

from __future__ import annotations

import base64
import hashlib
import json
import re
import threading
import time
from collections import deque
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Generic, TypeVar

from pydantic import BaseModel

from purchase_agent.core import capture
from purchase_agent.config import ROOT, LLMConfig

T = TypeVar("T", bound=BaseModel)

CACHE_DIR = ROOT / "data" / "cache" / "llm"
USAGE_LOG = ROOT / "data" / "logs" / "llm_calls.jsonl"
_LOG_LOCK = threading.Lock()  # callers may run in threads (eval --workers): one line at a time
_CALLS: deque[tuple[datetime, bool, str]] = deque(maxlen=50)  # the latest API calls, for a watch on failing calls


def _note_call(answered: bool, failure: str = "") -> None:
    with _LOG_LOCK:
        _CALLS.append((datetime.now(timezone.utc), answered, failure))


def recent_calls() -> list[tuple[datetime, bool, str]]:
    """This process's latest API calls, oldest first: (when, whether the API answered, what failed: the error's kind
    and code, never its text)."""
    with _LOG_LOCK:
        return list(_CALLS)


class LLMError(RuntimeError):
    """The call produced no usable structured output (refusal, truncation, API error)."""


@dataclass
class Usage:
    input_tokens: int = 0
    cached_input_tokens: int = 0  # read from OpenAI's prompt cache
    cache_write_tokens: int = 0  # written to it (billed above the normal input rate)
    output_tokens: int = 0
    reasoning_tokens: int = 0
    cost_usd: float | None = None


@dataclass
class LLMResult(Generic[T]):
    parsed: T
    model: str
    prompt_version: str
    usage: Usage
    from_cache: bool
    seconds: float
    call_seconds: float | None = None  # the API call that produced this answer, kept with the cache entry


class LLM:
    def __init__(self, cfg: LLMConfig, api_key: str | None) -> None:
        if cfg.provider != "openai":
            raise ValueError(f"unsupported llm.provider {cfg.provider!r}")
        if not cfg.model:
            raise ValueError("llm.model is not set in config")
        self.cfg = cfg
        self._api_key = api_key
        self._client = None  # created on the first uncached call, so cached runs need no key

    def _cost(self, u: Usage, model: str) -> float | None:
        p = self.cfg.prices.get(model)
        if p is None:  # no prices for this model in config: cost unknown
            return None
        # cached and written tokens are both counted inside input_tokens
        uncached = max(0, u.input_tokens - u.cached_input_tokens - u.cache_write_tokens)
        return (
            uncached * p.input
            + u.cached_input_tokens * (p.input if p.cached_input is None else p.cached_input)
            + u.cache_write_tokens * (p.input if p.cache_write is None else p.cache_write)
            + u.output_tokens * p.output
        ) / 1_000_000

    def connect(self) -> None:
        """Load the SDK and make the client now rather than on the first call (a process that starts answering
        messages warms up first)."""
        if self._client is None and self._api_key:
            from openai import OpenAI

            self._client = OpenAI(api_key=self._api_key)

    def parse(self, *, instructions: str, input: str, schema: type[T], prompt_version: str,
              files: list[tuple[str, bytes, str]] | None = None, model: str | None = None,
              max_output_tokens: int | None = None, web_search: dict | None = None,
              cache_only: bool = False, purpose: str | None = None) -> LLMResult[T]:
        """files: (file name, content, MIME type), sent as file inputs; a PDF's page images at llm.pdf_detail; a
        picture (image/*) as an image input at llm.image_detail (DEC-121).
        model and max_output_tokens override the config's (document reading uses both). web_search: the call searches
        the web first (OpenAI's web_search tool, always used), with `allowed_domains` and `search_context_size` when
        given; a `sources` list in the answer keeps only links the search returned. cache_only: the answer only from
        the local cache, never a call (LLMError when it isn't there). purpose: what the call is for, in the data
        capture (default: the prompt's name, e.g. extract)."""
        c = self.cfg
        model = model or c.model
        request = None  # what the data capture records of the call; nothing is built while it is off
        if capture.active():
            seen = _seen_prompt(prompt_version, instructions, schema)
            request = {"purpose": purpose or re.sub(r"_v\d+.*$", "", prompt_version), "model": model,
                       "prompt_version": prompt_version, "instructions_sha256": seen, "input": input,
                       "schema": schema.__name__,
                       "files": [{"name": name, "mime": mime, "bytes": len(data), "sha256": hashlib.sha256(data).hexdigest()}
                                 for name, data, mime in files or []],
                       "web_search": web_search, "max_output_tokens": max_output_tokens or c.max_output_tokens,
                       "reasoning_effort": c.reasoning_effort, "temperature": c.temperature, "store": c.store}
        parts = [model, c.reasoning_effort, prompt_version, instructions, input, schema.model_json_schema()]
        if files:  # a text-only call keeps the key it always had (the cache)
            parts.append([[name, mime, hashlib.sha256(data).hexdigest(),
                           c.image_detail if mime.startswith("image/") else c.pdf_detail] for name, data, mime in files])
        if web_search is not None:
            parts.append(["web_search", web_search])
        key = hashlib.sha256(json.dumps(parts, sort_keys=True).encode()).hexdigest()
        path = CACHE_DIR / f"{key}.json"
        started = time.monotonic()
        if path.exists():
            data = json.loads(path.read_text(encoding="utf-8"))
            result = LLMResult(schema.model_validate(data["parsed"]), data["model"], prompt_version,
                               Usage(**data["usage"]), True, 0.0, data.get("seconds"))
            self._log(result, "cache_hit", Usage(cost_usd=0.0))  # nothing spent this time
            _capture_call(request, "cache_hit", response={"parsed": data["parsed"], "model": data["model"]},
                          usage=Usage(cost_usd=0.0), seconds=0.0)
            return result
        if cache_only:  # a look in the cache, not an AI call: its own record type
            _capture_call(request, "not_cached", kind="llm_cache_probe")
            raise LLMError("not in the local cache")

        if self._client is None:
            if not self._api_key:
                raise LLMError("OPENAI_API_KEY is empty: put your key in .env")
            from openai import OpenAI

            self._client = OpenAI(api_key=self._api_key)
        static = {"type": "input_text", "text": instructions}
        if c.prompt_cache == "explicit":
            static["prompt_cache_breakpoint"] = {"mode": "explicit"}  # end of the reusable prefix
        attached = [{"type": "input_image", "image_url": f"data:{mime};base64,{base64.b64encode(data).decode()}",
                     "detail": c.image_detail}  # DEC-121: a picture (OpenAI docs, images and vision, 14 Nov 2026)
                    if mime.startswith("image/") else
                    {"type": "input_file", "filename": name,
                     "file_data": f"data:{mime};base64,{base64.b64encode(data).decode()}",
                     **({"detail": c.pdf_detail} if mime == "application/pdf" else {})}
                    for name, data, mime in files or []]
        kwargs: dict = dict(
            model=model, text_format=schema, max_output_tokens=max_output_tokens or c.max_output_tokens, store=c.store,
            input=[
                {"role": "developer", "content": [static]},
                {"role": "user", "content": [*attached, {"type": "input_text", "text": input}]},
            ],
        )
        if c.prompt_cache in ("explicit", "off"):  # explicit mode with no breakpoint = no caching
            kwargs["prompt_cache_options"] = {"mode": "explicit"}
        if web_search is not None:
            tool: dict = {"type": "web_search"}
            if web_search.get("allowed_domains"):
                tool["filters"] = {"allowed_domains": list(web_search["allowed_domains"])}
            if web_search.get("search_context_size"):
                tool["search_context_size"] = web_search["search_context_size"]
            kwargs.update(tools=[tool], tool_choice="required", include=["web_search_call.action.sources"])
        if c.reasoning_effort:
            kwargs["reasoning"] = {"effort": c.reasoning_effort}
        if c.temperature is not None:
            kwargs["temperature"] = c.temperature
        from openai import BadRequestError
        from pydantic import ValidationError

        try:
            try:
                response = self._client.responses.parse(**kwargs)
            except BadRequestError as e:  # some models reject temperature: retry once without it
                if "temperature" not in kwargs or "temperature" not in str(e):
                    raise
                del kwargs["temperature"]
                response = self._client.responses.parse(**kwargs)
        except ValidationError as e:  # the SDK couldn't read the answer; its text may quote the input, so never pass it on
            cap = kwargs["max_output_tokens"]
            cut = "EOF while parsing" in str(e)  # stopped mid-answer: the output cap (DEC-052)
            usage = Usage(output_tokens=cap if cut else 0)  # the API's usage isn't returned: the cap is the estimate
            usage.cost_usd = self._cost(usage, model) if cut else None
            self._log(LLMResult(None, model, prompt_version, usage, False, round(time.monotonic() - started, 2)),
                      "output_cap" if cut else "invalid_output")
            _capture_call(request, "output_cap" if cut else "invalid_output", usage=usage,
                          seconds=round(time.monotonic() - started, 2), sent=kwargs)
            _note_call(True)  # the API answered: no outage
            raise LLMError(f"the answer was cut off at the output cap ({cap} tokens)" if cut
                           else "the answer didn't match the schema") from None
        except Exception as e:  # an API or network failure: captured, then raised as before
            _capture_call(request, "error", error=f"{type(e).__name__}: {e}", seconds=round(time.monotonic() - started, 2),
                          sent=kwargs)
            code = getattr(e, "code", None)
            _note_call(False, type(e).__name__ + (f" ({code})" if isinstance(code, str) else ""))
            raise
        _note_call(True)

        u = response.usage
        usage = Usage(
            input_tokens=u.input_tokens, output_tokens=u.output_tokens,
            cached_input_tokens=u.input_tokens_details.cached_tokens or 0,
            cache_write_tokens=getattr(u.input_tokens_details, "cache_write_tokens", 0) or 0,
            reasoning_tokens=u.output_tokens_details.reasoning_tokens,
        )
        usage.cost_usd = self._cost(usage, model)
        searches = [item for item in response.output if item.type == "web_search_call"]
        if searches and usage.cost_usd is not None:
            usage.cost_usd += len(searches) * c.web_search_usd
        refusal = next((part.refusal for item in response.output if item.type == "message"
                        for part in item.content if part.type == "refusal"), None)
        # response.model is the snapshot that actually ran, not the configured alias
        seconds = round(time.monotonic() - started, 2)
        result = LLMResult(response.output_parsed, response.model, prompt_version, usage, False, seconds, seconds)
        if result.parsed is not None and web_search is not None and hasattr(result.parsed, "sources"):
            result.parsed.sources = _found(result.parsed.sources, response)
        if result.parsed is None:
            why = getattr(response.incomplete_details, "reason", None) if response.status == "incomplete" else None
            self._log(result, "output_cap" if why == "max_output_tokens" else "no_output")
            _capture_call(request, "output_cap" if why == "max_output_tokens" else "no_output", response=_dumped(response),
                          usage=usage, seconds=seconds, sent=kwargs)
            if why == "max_output_tokens":
                raise LLMError(f"the answer was cut off at the output cap ({kwargs['max_output_tokens']} tokens)")
            raise LLMError(f"no structured output (status={response.status}, reason={why}, refusal={refusal!r})")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"parsed": result.parsed.model_dump(mode="json"), "model": result.model,
                                    "usage": usage.__dict__, "seconds": seconds}), encoding="utf-8")
        self._log(result, "ok")
        _capture_call(request, "ok", response=_dumped(response), usage=usage, seconds=seconds, sent=kwargs)
        return result

    def _log(self, r: LLMResult, status: str, usage: Usage | None = None) -> None:
        USAGE_LOG.parent.mkdir(parents=True, exist_ok=True)
        line = {"at": datetime.now(timezone.utc).isoformat(timespec="seconds"), "status": status,
                "model": r.model, "prompt_version": r.prompt_version, "seconds": r.seconds,
                **(usage or r.usage).__dict__}
        with _LOG_LOCK, USAGE_LOG.open("a", encoding="utf-8") as f:
            f.write(json.dumps(line) + "\n")


_PROMPTS_SEEN: set[str] = set()


def _seen_prompt(prompt_version: str, instructions: str, schema) -> str:
    """The instructions' fingerprint; their full text (and the answer's schema) recorded once per process and version."""
    sha = hashlib.sha256(instructions.encode()).hexdigest()
    if f"{prompt_version}:{sha}" not in _PROMPTS_SEEN:
        _PROMPTS_SEEN.add(f"{prompt_version}:{sha}")
        try:
            capture.record("prompt_text", payload={"prompt_version": prompt_version, "instructions_sha256": sha,
                                                   "instructions": instructions, "schema": schema.model_json_schema()})
        except Exception:
            pass
    return sha


def _dumped(response) -> dict | str:
    """OpenAI's response as returned (id, status, every output item, usage), for the capture."""
    try:
        return response.model_dump(mode="json")
    except Exception:
        return str(response)


def _capture_call(request: dict | None, status: str, *, response=None, usage: Usage | None = None,
                  seconds: float | None = None, error: str | None = None, sent: dict | None = None,
                  kind: str = "llm_call") -> None:
    """One AI call in the data capture: what was asked, what came back (or why nothing did), tokens, cost, time.
    `sent`: the settings exactly as sent (tools, reasoning, cache options), without the instructions, the input and
    the files, which the request holds already. Nothing while the capture is off (request None)."""
    if request is None:
        return
    extra = {k: v for k, v in (sent or {}).items() if k not in ("input", "text_format")}
    capture.record(kind, payload={"status": status, "request": {**request, **({"sent": extra} if extra else {})},
                                        "response": response, "error": error},
                   metrics={**(usage.__dict__ if usage else {}), "seconds": seconds, "cache_hit": status == "cache_hit"})


def _found(cited: list[str], response) -> list[str]:
    """The answer's sources that the search really returned (its sources and citations): a link the model wrote
    from memory is dropped; with none left, the search's own first sources."""
    seen = []
    for item in response.output:
        if item.type == "web_search_call":
            seen += [s.url for s in (getattr(getattr(item, "action", None), "sources", None) or []) if getattr(s, "url", None)]
        if item.type == "message":
            seen += [a.url for part in item.content for a in (getattr(part, "annotations", None) or [])
                     if getattr(a, "url", None)]
    kept = [u for u in cited if any(u.rstrip("/") == s.rstrip("/") or u.rstrip("/") in s for s in seen)]
    return list(dict.fromkeys(kept or seen[:3]))


def spend(path: Path = USAGE_LOG) -> str:
    """What the usage log says was spent, by day (UTC), model and prompt version. An estimate at config prices;
    the provider's bill is exact. Local cache hits cost nothing; calls that failed before an answer aren't logged."""
    rows = []
    for line in path.read_text(encoding="utf-8").splitlines() if path.exists() else []:
        try:
            rows.append(json.loads(line))
        except json.JSONDecodeError:  # garbled by concurrent writes before the lock existed
            continue
    paid = [r for r in rows if r["status"] != "cache_hit"]
    if not paid:
        return f"no paid calls in {path}"
    unknown = sum(r.get("cost_usd") is None for r in paid)
    out = [f"LLM spend in {path.name}, {paid[0]['at'][:10]} to {paid[-1]['at'][:10]}: "
           f"${sum(r.get('cost_usd') or 0 for r in paid):.2f} over {len(paid)} paid calls "
           f"({len(rows) - len(paid)} answered from the local cache, free)"
           + (f"; {unknown} calls had no prices in config, not counted" if unknown else "")]
    for title, key in (("day", lambda r: r["at"][:10]), ("model", lambda r: r["model"]),
                       ("prompt version", lambda r: r["prompt_version"])):
        totals: dict[str, list] = {}
        for r in paid:
            t = totals.setdefault(key(r), [0, 0.0])
            t[0] += 1
            t[1] += r.get("cost_usd") or 0
        out.append(f"By {title}:")
        out += [f"  {k:<32} ${c:8.2f}  {n:5} calls" for k, (n, c) in sorted(totals.items())]
    return "\n".join(out)


if __name__ == "__main__":  # uv run python -m purchase_agent.core.llm
    print(spend())
