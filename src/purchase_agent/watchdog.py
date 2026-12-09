"""A watch on the webhooks that bring every trader message (after 20-21 Nov, when the agent's app dropped off the
WhatsApp account and nothing arrived for a day, unnoticed).

Each run it warns, on the Control tab and in the data capture (when the warnings change), when:
- the day is quiet: no webhook event at all for watchdog.silent_hours, within watchdog.active_hours (India time;
  nights are quiet anyway);
- messages went and nothing came back: watchdog.unanswered_sends or more sent at least status_grace_minutes ago,
  within sends_window_minutes, with no delivery status since the first of them;
- the agent's app isn't on the WhatsApp account's subscribed apps (Meta's list, read every subscription_check_minutes);
- Meta told of an account change (account_update: a number added, the phone link changed...) within
  account_event_hours; a webhook setting changed (our own re-subscribing) is left out.
And when the AI calls that read trader messages keep failing (reading_warning, DEC-239).

Read-only: it sends and changes nothing.
"""
from __future__ import annotations

import json
import time
from datetime import datetime, timedelta, timezone

import httpx

from purchase_agent.config import Settings, get_secrets
from purchase_agent.core import capture, llm

IST = timezone(timedelta(hours=5, minutes=30))
QUIET_EVENTS = {"WEBHOOK_CONFIG_UPDATED"}  # our own subscribing changes it: nothing to warn about
_LISTED: dict = {"checked": None, "listed": None}  # Meta's subscribed apps, read at most every subscription_check_minutes


def _hm(text: str) -> tuple[int, int]:
    h, m = text.split(":")
    return int(h), int(m)


def _at(day: datetime, hm: str) -> datetime:
    h, m = _hm(hm)
    return day.replace(hour=h, minute=m, second=0, microsecond=0)


def subscribed(s: Settings) -> bool | None:
    """Is the agent's app on the WhatsApp account's subscribed apps? None when it can't be told (not on Meta, no token,
    Meta not answering): no warning then."""
    cfg, ch = getattr(s, "watchdog", None) or {}, s.channel
    m = ch.get("meta") or {}
    if ch.get("provider") != "meta" or not (m.get("waba_id") and m.get("app_id")):
        return None
    every = float(cfg.get("subscription_check_minutes", 60)) * 60
    if _LISTED["checked"] is not None and time.monotonic() - _LISTED["checked"] < every:
        return _LISTED["listed"]
    token = get_secrets().meta_access_token
    if not token:
        return None
    _LISTED["checked"], _LISTED["listed"] = time.monotonic(), None
    try:
        r = httpx.get(f"{m['graph_url'].rstrip('/')}/{m['api_version']}/{m['waba_id']}/subscribed_apps",
                      headers={"Authorization": f"Bearer {token.get_secret_value()}"}, timeout=15)
        data = r.json() if r.status_code == 200 else None
    except (httpx.HTTPError, ValueError):
        data = None
    if isinstance(data, dict):
        ids = {str((d.get("whatsapp_business_api_data") or {}).get("id") or d.get("id")) for d in data.get("data") or []}
        _LISTED["listed"] = str(m["app_id"]) in ids
    return _LISTED["listed"]


_LAST: dict[str, list[str]] = {"warnings": []}  # the warnings last recorded (this process)


def warnings(s: Settings, store, now: datetime, listed: bool | None = None) -> list[str]:
    """What looks wrong with the webhooks now, in words for the Control tab; [] when all looks well."""
    cfg = getattr(s, "watchdog", None) or {}
    if not cfg.get("enabled"):
        return []
    out = []
    ist = now.astimezone(IST)
    start, end = cfg.get("active_hours") or ["10:00", "20:00"]
    silent = timedelta(hours=float(cfg.get("silent_hours", 3)))
    last = store.last_event_at()
    if last and _at(ist, start) <= ist - silent and ist <= _at(ist, end) and now - last > silent:
        out.append(f"no message or status from Meta since {last.astimezone(IST):%d %b %H:%M}: check the webhook "
                   f"(webhook.subscriptions show) and the account's subscribed apps")
    grace = timedelta(minutes=float(cfg.get("status_grace_minutes", 20)))
    window = timedelta(minutes=float(cfg.get("sends_window_minutes", 120)))
    sends = [t for t in store.sent_since(now - window) if t <= now - grace]
    if len(sends) >= int(cfg.get("unanswered_sends", 3)):
        status = store.last_event_at(("delivery", "seen"))
        if not status or status < min(sends):
            out.append(f"{len(sends)} messages sent since {min(sends).astimezone(IST):%H:%M} and no delivery status back "
                       f"from Meta: the webhook may have stopped")
    if listed is False:
        out.append("the agent's app isn't on the WhatsApp account's subscribed apps, so Meta sends it nothing: "
                   "subscribe it again (POST /<waba_id>/subscribed_apps)")
    since = now - timedelta(hours=float(cfg.get("account_event_hours", 48)))
    events = [(at, e) for at, e in store.account_events(since) if e not in QUIET_EVENTS]
    if events:
        out.append("Meta account changes: " + ", ".join(f"{e} ({at.astimezone(IST):%d %b %H:%M})"
                                                        for at, e in sorted(events)[-3:]) + ": check the purchase number")
    if out != _LAST["warnings"]:  # DEC-224: in the capture, once each time they change (cleared: [])
        _LAST["warnings"] = out
        capture.record("watchdog", payload={"warnings": out}, metrics={"problems": len(out)})
    return out


_READING: dict = {"warning": None}


def reading_warning(s: Settings) -> str | None:
    """DEC-239 (28 Nov-7 Dec: OpenAI's credit ran out and no trader message was read for 9 days, unnoticed): the
    last watchdog.reading_failures AI calls all failed at the API. A warning on the Control tab and nothing else: the
    agent goes on as before (each message it can't read goes to Escalations). Clears at the next call that works.
    This process's calls only: a restart starts the count again."""
    cfg = getattr(s, "watchdog", None) or {}
    n = int(cfg.get("reading_failures") or 0)
    out = None
    calls = llm.recent_calls()
    if cfg.get("enabled") and n and len(calls) >= n and not any(ok for _, ok, _ in calls[-n:]):
        streak = []
        for call in reversed(calls):
            if call[1]:
                break
            streak.append(call)
        first, what = streak[-1][0], streak[0][2] or "an error"
        out = (f"the last {len(streak)}{'+' if len(streak) == len(calls) >= 50 else ''} "  # 50: all that are kept
               f"AI calls failed, since {first.astimezone(IST):%d %b %H:%M} ({what}): trader messages aren't being "
               f"read, each goes to Escalations; check the OpenAI account's credit and API key")
    if out != _READING["warning"]:  # in the capture, once each time it changes (cleared: None)
        _READING["warning"] = out
        capture.record("watchdog", payload={"reading_warning": out}, metrics={"problems": int(bool(out))})
    return out


def account_event_names(body: str) -> list[str]:
    """The account_update events in a webhook body ("PHONE_LINK_CHANGED")."""
    try:
        o = json.loads(body)
    except ValueError:
        return []
    names = []
    for e in (o.get("entry") or []) if isinstance(o, dict) else []:
        for c in e.get("changes") or []:
            if c.get("field") == "account_update":
                names.append(str((c.get("value") or {}).get("event") or "account_update"))
    return names
