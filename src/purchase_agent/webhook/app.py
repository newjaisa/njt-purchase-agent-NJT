"""The live inbound endpoint (spec §11): keep each webhook body as received, answer at once, and leave the work
to the jobs (`purchase_agent.jobs`), so a slow LLM call never makes the provider retry.

    uv run uvicorn purchase_agent.webhook.app:app --port 8000

Meta's Cloud API (DEC-124, DEC-126) calls one URL, /webhooks/meta, for everything. Meta checks it first with a GET
carrying our META_VERIFY_TOKEN, answered with Meta's challenge; each POST is signed (X-Hub-Signature-256, an
HMAC-SHA256 of the body with META_APP_SECRET) and kept only when the signature is right. Without the secret every
POST is refused. A body with a message is kept as kind inbound (it wakes the jobs), one with only status reports
as delivery, and one with a buyer's message from the Business app as echo (it wakes the jobs too, so the
agent steps back at once). Every signed body is kept, even one that isn't JSON: the job gives it a record (coverage). A
redelivered body is kept once. /health is for the server's monitoring (DEC-040). Each new trader or buyer message
wakes purchase_agent.serve's jobs at once (ARRIVALS, DEC-059); delivery and read reports wait for the jobs' timer
(DEC-070).

Each body is kept on a worker thread, not the server's own, so a slow write never holds up the next request, and
is answered only once it is kept: a body Meta was told we have is never lost. The log gets a line for each
message, and for any body kept slowly, one that came more than LATE_SECONDS after Meta had it (a retry after a
first try that failed: Meta tries again for up to 7 days), a refused call and one not kept; never the body
(DEC-070, Hard rule 5).
"""

from __future__ import annotations

import hashlib
import hmac
import json
import threading
import time
from datetime import datetime
from functools import lru_cache
from hmac import compare_digest

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import PlainTextResponse
from starlette.concurrency import run_in_threadpool

from purchase_agent.config import ROOT, get_secrets, get_settings
from purchase_agent.core.channel import meta_cloud
from purchase_agent.core.store import Store

WAKE = ("inbound", "echo")  # a trader's or a buyer's message: the jobs run at once (DEC-070)
LATE_SECONDS = 20  # a body this long after Meta had it is logged

app = FastAPI(title="purchase agent webhook", docs_url=None, redoc_url=None, openapi_url=None)


class Arrivals:
    """When new bodies were kept (monotonic seconds): purchase_agent.serve runs a pass at once, and another when the
    trader's quiet window ends, instead of waiting for its timer (DEC-059)."""

    def __init__(self) -> None:
        self.event = threading.Event()
        self._times: list[float] = []
        self._lock = threading.Lock()

    def note(self) -> None:
        with self._lock:
            self._times.append(time.monotonic())
        self.event.set()

    def take(self) -> list[float]:
        """The arrival times since the last take."""
        with self._lock:
            times, self._times = self._times, []
            self.event.clear()
        return times


ARRIVALS = Arrivals()


@lru_cache(maxsize=1)
def _store() -> Store:
    return Store(ROOT / get_settings().channel["webhook_db"])


_STORE = threading.Lock()  # the store's one connection, used by the server's worker threads one at a time


def _keep(provider: str, kind: str, body: str) -> bool:
    with _STORE:
        return _store().add_event(provider, kind, body)


def _pending() -> int:
    with _STORE:
        return _store().count_pending()


def _log(line: str) -> None:
    print(f"{datetime.now().astimezone().isoformat(timespec='seconds')} webhook {line}", flush=True)


def _late(body: str, when=meta_cloud.event_time) -> float | None:
    """Seconds between the provider having the event and this body reaching us."""
    try:
        at = when(json.loads(body))
    except ValueError:
        return None
    return (datetime.now().astimezone() - at).total_seconds() if at else None


async def _take(provider: str, kind: str, body: str, late: float | None) -> dict:
    """Keep the body (once), wake the jobs for a message, log it; answered only once kept."""
    started = time.monotonic()
    try:
        new = await run_in_threadpool(_keep, provider, kind, body)
    except Exception as e:  # answered 500: the provider sends it again later
        _log(f"{kind}: not kept ({type(e).__name__}); {provider} will send it again")
        raise
    took = time.monotonic() - started
    if new and kind in WAKE:
        ARRIVALS.note()
    if new and provider == "meta":
        from purchase_agent.njt.chatwoot_relay import relay_meta_event
        relay_meta_event(body)
    if kind in WAKE or took > 1 or (late or 0) > LATE_SECONDS:
        _log(f"{kind}{'' if new else ' again'}: kept in {took * 1000:.0f} ms"
             + (f", {late:.1f} s after {provider} had it" if late is not None else ""))
    return {"ok": True, "duplicate": not new}


@app.get("/webhooks/meta")
async def meta_verify(request: Request) -> PlainTextResponse:
    """Meta checks the callback URL (DEC-124): answered with its challenge only for our verify token."""
    q, token = request.query_params, get_secrets().meta_verify_token
    if not (token and q.get("hub.mode") == "subscribe" and
            compare_digest((q.get("hub.verify_token") or "").encode(), token.get_secret_value().encode())):
        _log("meta verification: refused, wrong or missing verify token")
        raise HTTPException(status_code=403)
    _log("meta verification: answered")
    return PlainTextResponse(q.get("hub.challenge") or "")


def _signed(raw: bytes, header: str | None) -> bool:
    """Meta signed this body: X-Hub-Signature-256 is "sha256=" + its HMAC-SHA256 with the app secret."""
    secret = get_secrets().meta_app_secret
    if not secret or not header or not header.startswith("sha256="):
        return False
    expected = hmac.new(secret.get_secret_value().encode(), raw, hashlib.sha256).hexdigest()
    return compare_digest(header[len("sha256="):].encode(), expected.encode())


@app.post("/webhooks/meta")
async def receive_meta(request: Request) -> dict:
    raw = await request.body()
    if not _signed(raw, request.headers.get("x-hub-signature-256")):
        _log("meta: refused, missing or wrong signature")
        raise HTTPException(status_code=401)
    body = raw.decode("utf-8", errors="replace")
    try:
        parsed = json.loads(body)
    except ValueError:
        parsed = None
    kind = meta_cloud.webhook_kind(parsed)
    return await _take("meta", kind, body, _late(body))


@app.get("/health")
async def health() -> dict:
    return {"ok": True, "pending_events": await run_in_threadpool(_pending)}


@app.post("/erp/send")
async def erp_send(request: Request) -> dict:
    """Send a WhatsApp text message on behalf of an ERP Purchase Command Center buyer."""
    secrets = get_secrets()
    expected = secrets.erp_mcp_api_key
    provided = (request.headers.get("x-purchase-agent-key") or "").strip()
    if not expected or not provided or not compare_digest(
        provided.encode(), expected.get_secret_value().encode()
    ):
        raise HTTPException(status_code=401, detail="Invalid or missing X-Purchase-Agent-Key")

    try:
        payload = await request.json()
    except ValueError:
        raise HTTPException(status_code=400, detail="Invalid JSON body")

    phone = "".join(ch for ch in str((payload or {}).get("phone") or "") if ch.isdigit())
    message = str((payload or {}).get("message") or "").strip()
    if not phone or not message:
        raise HTTPException(status_code=400, detail="phone and message are required")
    if len(phone) == 10:
        phone = f"91{phone}"

    token = secrets.meta_access_token
    if not token:
        raise HTTPException(status_code=503, detail="META_ACCESS_TOKEN is not configured")

    s = get_settings()
    meta_cfg = (s.channel or {}).get("meta", {}) if isinstance(s.channel, dict) else getattr(s.channel, "meta", {})
    if not isinstance(meta_cfg, dict):
        meta_cfg = vars(meta_cfg)
    channel = meta_cloud.MetaCloud(
        graph_url=meta_cfg.get("graph_url") or "https://graph.facebook.com",
        api_version=meta_cfg.get("api_version") or "v27.0",
        phone_number_id=meta_cfg.get("phone_number_id") or "",
        token=token.get_secret_value(),
    )
    if (payload or {}).get("excess"):  # EXI (19 Dec): NJT's excess spares list, an Excel and the trader's link
        document = (payload or {}).get("document") or {}
        if not document.get("base64"):
            raise HTTPException(status_code=400, detail="an excess list needs its document (base64)")
        from purchase_agent.njt import excess

        def _send_list() -> dict:
            return excess.send_list(s, _store(), channel, phone, message, document, payload["excess"],
                                    datetime.now().astimezone(), lock=_STORE)
        try:
            out = await run_in_threadpool(_send_list)
        except Exception as e:  # Meta refused (a template not approved, a bad file): ERP falls back to email
            _log(f"erp/send excess: failed ({type(e).__name__})")
            raise HTTPException(status_code=502, detail=f"excess list not sent: {type(e).__name__}: {e}"[:300])
        if not out.get("ok"):
            raise HTTPException(status_code=409, detail=out.get("error") or "excess list not sent")
        _log(f"erp/send excess: {out.get('sent_as')} to {phone[-4:]}")
        return out

    try:
        msg_id = await run_in_threadpool(channel.send_text, phone, message)
    except Exception as exc:
        detail = str(exc)
        resp = getattr(exc, "response", None)
        if resp is not None:
            try:
                err_json = resp.json()
                detail = (err_json.get("error") or {}).get("message") or err_json.get("detail") or resp.text[:300]
            except ValueError:
                detail = resp.text[:300] if getattr(resp, "text", None) else detail
        _log(f"erp/send failed for {phone[-4:] if len(phone) >= 4 else phone}: {detail}")
        raise HTTPException(status_code=502, detail=f"Meta send failed: {detail}")
    _log(f"erp/send: sent to {phone[-4:] if len(phone) >= 4 else phone}")
    return {"ok": True, "message_id": msg_id}
