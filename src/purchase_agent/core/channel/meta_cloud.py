"""Meta's WhatsApp Cloud API, directly (DEC-124, DEC-126): the purchase number's only channel since 16 Nov 2026, when
NJT left Infobip. From Meta's developer documentation, checked 14 Nov 2026:

- webhooks: one callback URL for every field; Meta verifies it with GET hub.mode=subscribe, hub.verify_token and
  hub.challenge (answer 200 with the challenge), and signs each POST with X-Hub-Signature-256: "sha256=" + the
  HMAC-SHA256 of the body with the app secret (webhooks/create-webhook-endpoint). Undelivered POSTs are retried for
  up to 7 days, so the same body can come twice (the store keeps it once).
- a `messages` change: {object, entry: [{id, changes: [{field: "messages", value: {metadata: {phone_number_id},
  contacts: [{profile: {name}, wa_id, user_id}], messages: [...], statuses: [...]}}]}]} (webhooks/reference/messages).
  A message's sender is `from` (the phone number) when Meta may share it, else only `from_user_id`, the
  business-scoped user id (BSUID, "IN.1349…"), which every message carries (business-scoped-user-ids).
- a document: {id, filename, mime_type, sha256, caption}; media are downloaded by id: GET /{media-id} gives a URL
  valid for 5 minutes, fetched with the same token (business-phone-numbers/media).
- send: POST /{version}/{phone-number-id}/messages, Bearer token, {messaging_product: "whatsapp", recipient_type:
  "individual", to (a number) or recipient (a BSUID), type: "text", text: {body}, context: {message_id}} (a reply
  quoting the trader's message: messages/contextual-replies); the answer's messages[0].id is the message's id. The
  examples use version v27.0 (messages/send-messages).

Groups (DEC-125; groups/groups-messaging, groups/reference, groups/webhooks, checked 16 Nov 2026):
- a group's message carries `group_id`; its sender is `from_user_id` (the BSUID, always there) and `from` (the
  number, when Meta may share it). The chat is "group:<group id>".
- sending to a group: recipient_type "group", `to` the group id; status reports come once per status.
- group events, in `value.groups[]` of the fields group_lifecycle_update (group_create with its invite_link,
  group_delete), group_participants_update (group_participants_add / _remove, group_join_request_created /
  _revoked with join_request_id, wa_id, user_id), group_settings_update and group_status_update (group_suspend).
- calls: POST /{phone-number-id}/groups {subject (128), description, join_approval_mode}; GET and POST
  /{group}/invite_link; GET, POST (approve) and DELETE (reject) /{group}/join_requests {join_requests: [ids]};
  GET /{group}?fields=...; GET /{phone-number-id}/groups. A group is invite-only: people join by its link.

Coexistence (DEC-126; embedded-signup/onboarding-business-app-users and webhooks/reference/smb_message_echoes,
checked 16 Nov 2026): buyers keep the number in the WhatsApp Business app. What they send from it arrives in the
field smb_message_echoes, its items in `message_echoes`: from the business, `to` the trader (and `to_user_id`), of
type text, image, video, document, edit (`edit.message`, the new text) or revoke (a deleted message). The app's
one-off sync of past chats (`history`) and contacts (`smb_app_state_sync`) are never offers: skipped.

Our own id goes with every send as biz_opaque_callback_data, which Meta returns on that message's status reports
(webhooks/reference/messages/status): a report is known by it, as Infobip's were by the client id, so a send whose
answer never came is still settled by its report, and a follow-up's ("-f") report is told from its push's.
"""

from __future__ import annotations

import re
import time
from datetime import datetime, timezone, tzinfo
from urllib.parse import urlparse

import httpx

from purchase_agent.core.channel.base import GroupEvent, Skipped, Status, Unreadable
from purchase_agent.core.message import Message
from purchase_agent.core import capture

# Meta message type → (msg_type, attachment_kind)
TYPES = {
    "text": ("text", None), "button": ("text", None), "interactive": ("text", None),
    "image": ("image", "photo"), "document": ("document", "other"), "audio": ("audio", "voice"),
    "video": ("video", "video"), "sticker": ("sticker", "other"),
}
MEDIA = ("image", "document", "audio", "video", "sticker")
DOCUMENT_KINDS = {".pdf": "pdf", ".xlsx": "spreadsheet", ".xls": "spreadsheet", ".csv": "spreadsheet"}
STATUSES = {"sent": "pending", "delivered": "delivered", "read": "seen", "failed": "undeliverable"}  # the store's words (kept
# from the first channel, so earlier delivery reports read the same)
BSUID = re.compile(r"^[A-Z]{2}\.[A-Za-z0-9]{1,128}$")  # a business-scoped user id: country code, a period, the id
GROUP_FIELDS = {"group_lifecycle_update", "group_participants_update", "group_settings_update", "group_status_update"}
GROUP = "group:"  # a group's chat id: GROUP + Meta's group id
GROUPS_DM = "groups-dm:"  # DEC-129: a one-to-one chat on the groups number, kept apart from the DM number's
MEDIA_HOSTS = ("fbsbx.com", "facebook.com", "whatsapp.net")  # where Meta's media URLs point; the token goes nowhere else


def _digits(number: str | None) -> str:
    return "".join(c for c in number or "" if c.isdigit())


def event_time(body: dict) -> datetime | None:
    """When Meta says the first message or status in a webhook body happened, or None (the webhook logs lateness)."""
    try:
        value = body["entry"][0]["changes"][0]["value"]
        item = (value.get("messages") or value.get("message_echoes") or value.get("statuses") or [{}])[0]
        return datetime.fromtimestamp(int(item["timestamp"]), tz=timezone.utc) if item.get("timestamp") else None
    except (KeyError, IndexError, TypeError, ValueError, AttributeError):
        return None


def _has(body: dict, key: str) -> bool:
    try:
        return any(change.get("value", {}).get(key) for entry in body.get("entry") or []
                   for change in entry.get("changes") or [])
    except AttributeError:
        return False


def has_messages(body: dict) -> bool:
    """A body holding a message (a trader's), not only status reports."""
    return _has(body, "messages")


def webhook_kind(body) -> str:
    """How the webhook keeps a body: "inbound" (a message: wakes the jobs), "echo" (a buyer's message from the
    Business app: wakes them too, so the agent steps back at once) or "delivery" (status reports, group events)."""
    if not isinstance(body, dict):
        return "delivery"
    return "inbound" if _has(body, "messages") else "echo" if _has(body, "message_echoes") else "delivery"


class MetaCloud:
    name = "meta"

    def __init__(self, graph_url: str, api_version: str, phone_number_id: str, token: str,
                 tz: tzinfo = timezone.utc, timeout: float = 20, transport: httpx.BaseTransport | None = None) -> None:
        self.graph = graph_url.rstrip("/")
        self.base = f"{self.graph}/{api_version}"
        self.phone_number_id = str(phone_number_id)
        self.tz = tz
        self.http = httpx.Client(timeout=timeout, headers={"Authorization": f"Bearer {token}"}, transport=transport)

    # --- webhooks -------------------------------------------------------------------------------

    def parse(self, kind: str, payload: dict) -> list[Message | Status | Skipped | Unreadable]:
        """Every change of a webhook body, item by item, so one bad item doesn't cost the others. `kind` is ours
        (inbound or delivery, from has_messages); Meta's body says what each item is."""
        if not isinstance(payload, dict) or not isinstance(payload.get("entry"), list):
            raise ValueError("not a WhatsApp webhook body")
        items: list[Message | Status | Skipped | Unreadable] = []
        n = 0
        for entry in payload["entry"]:
            for change in (entry or {}).get("changes") or []:
                field, value = change.get("field"), change.get("value") or {}
                if field in GROUP_FIELDS:  # DEC-125: something that happened to a group
                    for g in value.get("groups") or []:
                        try:
                            if not (isinstance(g, dict) and g.get("group_id") and g.get("type")):
                                raise ValueError("group event without a group id or type")
                            stamp = g.get("timestamp")
                            at = datetime.fromtimestamp(int(stamp), tz=timezone.utc).isoformat() if stamp else None
                            items.append(GroupEvent(str(g["group_id"]), g["type"], g, at))
                        except Exception as e:
                            items.append(Unreadable(n, f"{type(e).__name__}: {e}"[:300]))
                        n += 1
                    continue
                if field == "smb_message_echoes":  # DEC-126: a buyer wrote from the WhatsApp Business app
                    for row in value.get("message_echoes") or []:
                        try:
                            if not isinstance(row, dict):
                                raise ValueError("not an object")
                            items.append(self._echo(row, value))
                        except Exception as e:
                            items.append(Unreadable(n, f"{type(e).__name__}: {e}"[:300]))
                        n += 1
                    continue
                if field in ("history", "smb_app_state_sync"):
                    items.append(Skipped(f"{field}: the Business app's past chats or contacts, synced once: never offers"))
                    continue
                if field != "messages":  # account updates, template statuses
                    items.append(Skipped(f"webhook field {field!r} isn't read"))
                    continue
                for read, rows in ((self._message, value.get("messages") or []), (self._status, value.get("statuses") or [])):
                    for row in rows:
                        try:
                            if not isinstance(row, dict):
                                raise ValueError("not an object")
                            items.append(read(row, value))
                        except Exception as e:
                            items.append(Unreadable(n, f"{type(e).__name__}: {e}"[:300]))
                        n += 1
        return items

    def _time(self, row: dict) -> datetime:
        stamp = row.get("timestamp")
        at = datetime.fromtimestamp(int(stamp), tz=timezone.utc) if stamp else datetime.now(timezone.utc)
        return at.astimezone(self.tz)

    def _message(self, m: dict, value: dict) -> Message | Skipped:
        to = str((value.get("metadata") or {}).get("phone_number_id") or "")
        if to and to != self.phone_number_id:
            return Skipped("sent to another number on the account")
        kind = m.get("type") or "text"
        if kind == "system":  # a user changed number or business-scoped id: not a trader's message
            return Skipped("a WhatsApp system message")
        phone, bsuid = _digits(m.get("from")), m.get("from_user_id") or ""
        if not m.get("id") or not (phone or bsuid):
            raise ValueError("message without an id or a sender")
        contact = next((c for c in value.get("contacts") or []
                        if (phone and _digits(c.get("wa_id")) == phone) or (bsuid and c.get("user_id") == bsuid)), {})
        name = (contact.get("profile") or {}).get("name")
        msg_type, attachment = TYPES.get(kind, ("other", None))
        body = m.get(kind) if isinstance(m.get(kind), dict) else {}
        text, media_ref, file_name = "", None, None
        if kind == "text":
            text = body.get("body") or ""
        elif kind == "button":  # a template's quick-reply button
            text = body.get("text") or body.get("payload") or ""
        elif kind == "interactive":
            reply = body.get("button_reply") or body.get("list_reply") or {}
            text = reply.get("title") or ""
        elif kind in MEDIA:
            text = body.get("caption") or ""
            media_ref = f"{self.base}/{body['id']}" if body.get("id") else None
            if kind == "document":
                file_name = body.get("filename")
                name_ = (file_name or "").lower()
                attachment = next((k for ext, k in DOCUMENT_KINDS.items() if name_.endswith(ext)), "other")
        elif kind == "reaction":
            text = body.get("emoji") or ""
        context = m.get("context") or {}
        group = m.get("group_id")  # DEC-125: a message in a group: the group is the chat
        chat = f"{GROUP}{group}" if group else phone or bsuid
        who = name or (f"+{phone}" if phone else bsuid)
        return Message(
            message_id=m["id"], source="live", chat_id=chat, chat_name=f"group {str(group)[-6:]}" if group else who,
            sender=name, sender_phone=f"+{phone}" if phone else None, sender_id=bsuid or None, sender_role="trader",
            direction="inbound",
            sent_at=self._time(m), text=text, msg_type=msg_type, attachment_kind=attachment, media_ref=media_ref,
            file_name=file_name, reply_to=context.get("id") or (body.get("message_id") if kind == "reaction" else None),
            forwarded=True if context.get("forwarded") or context.get("frequently_forwarded") else None,
        )

    def _echo(self, e: dict, value: dict) -> Message | Skipped:
        """A buyer's message from the WhatsApp Business app, in the trader's chat (DEC-126): the conversation steps
        back there (spec §10, takeover), as with Infobip's echoes. An edit carries the new text; a deleted message is
        skipped. No `to` and no `to_user_id`: the chat can't be told, and conversation.unknown_echo decides."""
        number = str((value.get("metadata") or {}).get("phone_number_id") or "")
        if number and number != self.phone_number_id:
            return Skipped("sent from another number on the account")
        kind = e.get("type") or "text"
        if kind == "revoke":
            return Skipped("a buyer deleted a message in the Business app")
        if not e.get("id"):
            raise ValueError("echo without an id")
        phone, bsuid = _digits(e.get("to")), e.get("to_user_id") or ""
        body = e.get(kind) if isinstance(e.get(kind), dict) else {}
        if kind == "edit":
            body = body.get("message") if isinstance(body.get("message"), dict) else {}
            kind = body.get("type") or "text"
            body = body.get(kind) if isinstance(body.get(kind), dict) else {}
        msg_type, attachment = TYPES.get(kind, ("other", None))
        text = body.get("body") if kind == "text" else body.get("caption")
        chat = phone or bsuid
        return Message(
            message_id=e["id"], source="live", chat_id=chat, chat_name=f"+{phone}" if phone else (bsuid or "unknown"),
            sender="business app", sender_phone=f"+{_digits(e.get('from'))}" if e.get("from") else None,
            sender_role="staff", direction="echo", sent_at=self._time(e), text=text or "", msg_type=msg_type,
            attachment_kind=attachment, reply_to=(e.get("context") or {}).get("id"))

    def _status(self, s: dict, value: dict) -> Status:
        errors = s.get("errors") or []
        error = None
        if errors:
            e = errors[0] if isinstance(errors[0], dict) else {}
            error = f"{e.get('code', '')} {e.get('title') or e.get('message') or ''}".strip() or "failed"
        status = s.get("status") or "unknown"
        at = self._time(s).isoformat() if s.get("timestamp") else None
        return Status(s.get("biz_opaque_callback_data") or s["id"], STATUSES.get(status, status), at, error)

    # --- sending (only njt/conversation.py's send() and njt/pushes.py's _send() call these, after the guardrails) --

    @staticmethod
    def _to(to: str) -> dict:
        """A group by its id (recipient_type group); a person by number in `to`, or by Meta's business-scoped user id,
        when that is all Meta gave, in `recipient`."""
        to = (to or "").strip()
        if to.startswith(GROUP):
            return {"recipient_type": "group", "to": to[len(GROUP):]}
        return {"recipient_type": "individual", **({"recipient": to} if BSUID.match(to) else {"to": _digits(to)})}

    def _post(self, body: dict) -> str:
        started = time.monotonic()
        try:
            response = self.http.post(f"{self.base}/{self.phone_number_id}/messages", json=body)
        except Exception as e:
            capture.api_call("meta", "POST", "messages", started, request=body, error=f"{type(e).__name__}: {e}")
            raise
        capture.api_call("meta", "POST", "messages", started, status=response.status_code, request=body,
                         response=_answer(response))
        response.raise_for_status()
        return response.json()["messages"][0]["id"]

    def send_text(self, to: str, text: str, client_id: str | None = None, reply_to: str | None = None) -> str:
        msg_id = self._post({"messaging_product": "whatsapp", **self._to(to),
                             "type": "text", "text": {"body": text, "preview_url": False},
                             **({"context": {"message_id": reply_to}} if reply_to else {}),  # shown quoting their message
                             **({"biz_opaque_callback_data": client_id} if client_id else {})})  # back on its reports
        from purchase_agent.njt.chatwoot_relay import relay_bot_message
        relay_bot_message(to, text, msg_id)
        return msg_id

    def send_template(self, to: str, name: str, language: str, placeholders: list[str],
                      client_id: str | None = None, sender: str | None = None) -> str:
        if sender and _digits(sender) and _digits(sender) != self.phone_number_id:
            raise ValueError("another sender isn't set up on Meta's channel")
        template: dict = {"name": name, "language": {"code": language}}
        if placeholders:
            template["components"] = [{"type": "body", "parameters": [{"type": "text", "text": p} for p in placeholders]}]
        msg_id = self._post({"messaging_product": "whatsapp", **self._to(to), "type": "template", "template": template,
                             **({"biz_opaque_callback_data": client_id} if client_id else {})})
        from purchase_agent.njt.chatwoot_relay import relay_bot_message
        summary = f"[Template: {name}]" + (f" {' | '.join(placeholders)}" if placeholders else "")
        relay_bot_message(to, summary, msg_id)
        return msg_id

    # --- documents (EXI, 19 Dec 2026): only the /erp/send of an excess list (njt/excess.py) calls these ---------

    def upload_media(self, data: bytes, mime: str, file_name: str) -> str:
        """A file put on Meta for sending (its media id, valid 30 days)."""
        started = time.monotonic()
        response = self.http.post(f"{self.base}/{self.phone_number_id}/media",
                                  data={"messaging_product": "whatsapp", "type": mime},
                                  files={"file": (file_name, data, mime)})
        capture.api_call("meta", "POST", "media_upload", started, status=response.status_code,
                         request={"file_name": file_name, "mime": mime, "bytes": len(data)}, response=_answer(response))
        response.raise_for_status()
        return response.json()["id"]

    def send_document(self, to: str, media_id: str, file_name: str, caption: str | None = None,
                      client_id: str | None = None) -> str:
        """A file inside the 24-hour window."""
        document = {"id": media_id, "filename": file_name, **({"caption": caption} if caption else {})}
        return self._post({"messaging_product": "whatsapp", **self._to(to), "type": "document", "document": document,
                           **({"biz_opaque_callback_data": client_id} if client_id else {})})

    def send_template_document(self, to: str, name: str, language: str, media_id: str, file_name: str,
                               placeholders: list[str], client_id: str | None = None) -> str:
        """An approved template whose header is a document (outside the 24-hour window)."""
        components: list[dict] = [{"type": "header", "parameters": [
            {"type": "document", "document": {"id": media_id, "filename": file_name}}]}]
        if placeholders:
            components.append({"type": "body", "parameters": [{"type": "text", "text": p} for p in placeholders]})
        return self._post({"messaging_product": "whatsapp", **self._to(to), "type": "template",
                           "template": {"name": name, "language": {"code": language}, "components": components},
                           **({"biz_opaque_callback_data": client_id} if client_id else {})})

    # --- groups (DEC-125): only njt/groups.py calls these ------------------------------------------

    def _call(self, method: str, path: str, **kwargs) -> dict:
        started = time.monotonic()
        try:
            response = self.http.request(method, f"{self.base}/{path}", **kwargs)
        except Exception as e:
            capture.api_call("meta", method, path, started, request=kwargs, error=f"{type(e).__name__}: {e}")
            raise
        capture.api_call("meta", method, path, started, status=response.status_code, request=kwargs,
                         response=_answer(response))
        response.raise_for_status()
        return response.json() if response.content else {}

    def create_group(self, subject: str, description: str | None = None, approval: bool = True) -> dict:
        """A new group; its id and invite link come in a group_create event. approval: each join request waits for
        us, so only the people a group is meant for get in."""
        body = {"messaging_product": "whatsapp", "subject": subject[:128],
                "join_approval_mode": "approval_required" if approval else "auto_approve",
                **({"description": description[:2048]} if description else {})}
        return self._call("POST", f"{self.phone_number_id}/groups", json=body)

    def invite_link(self, group_id: str, reset: bool = False) -> str:
        """The group's invite link; reset makes a new one, and every earlier link stops working."""
        answer = (self._call("POST", f"{group_id}/invite_link", json={"messaging_product": "whatsapp"}) if reset
                  else self._call("GET", f"{group_id}/invite_link"))
        return answer["invite_link"]

    def join_requests(self, group_id: str) -> list[dict]:
        """Open join requests: join_request_id, wa_id (when Meta may share it), user_id."""
        return self._call("GET", f"{group_id}/join_requests").get("data") or []

    def answer_join_requests(self, group_id: str, ids: list[str], approve: bool) -> dict:
        return self._call("POST" if approve else "DELETE", f"{group_id}/join_requests",
                          json={"messaging_product": "whatsapp", "join_requests": list(ids)})
    def group_info(self, group_id: str, fields: str = "subject,description,participants,join_approval_mode") -> dict:
        return self._call("GET", group_id, params={"fields": fields})

    def groups(self, limit: int = 1024) -> list[dict]:
        """The number's active groups: id, subject, created_at."""
        return (self._call("GET", f"{self.phone_number_id}/groups", params={"limit": limit}).get("data") or {}).get("groups") or []

    # --- media ---------------------------------------------------------------------------------------

    def fetch_media(self, url: str) -> tuple[bytes, str | None]:
        """url: the media's address on the Graph API (media_ref); its answer names the file's own URL, valid for
        5 minutes, fetched with the same token. The token goes only to the Graph API's host and Meta's media hosts."""
        graph = urlparse(self.graph)
        u = urlparse(url)
        if (u.scheme, u.netloc) != (graph.scheme, graph.netloc):
            raise ValueError(f"media reference isn't on the Graph API: {u.scheme}://{u.netloc}")
        started = time.monotonic()
        meta = self.http.get(url, params={"phone_number_id": self.phone_number_id})
        meta.raise_for_status()
        info = meta.json()
        capture.api_call("meta", "GET", "media", started, status=meta.status_code,  # never its temporary URL
                         response={k: info.get(k) for k in ("id", "mime_type", "file_size", "sha256")})
        d = urlparse(info["url"])
        if not ((d.scheme, d.netloc) == (graph.scheme, graph.netloc)
                or (d.scheme == "https" and any(d.hostname == h or (d.hostname or "").endswith("." + h) for h in MEDIA_HOSTS))):
            raise ValueError(f"media URL isn't on a Meta host: {d.scheme}://{d.netloc}")
        started = time.monotonic()
        response = self.http.get(info["url"])
        capture.api_call("meta", "GET", "media_download", started, status=response.status_code,
                         response={"bytes": len(response.content or b"")})
        response.raise_for_status()
        return response.content, info.get("mime_type") or response.headers.get("content-type")


def _answer(response) -> dict | str:
    """Meta's answer for the capture: its JSON, else the start of its text."""
    try:
        return response.json()
    except Exception:
        return (getattr(response, "text", "") or "")[:2000]


def _number(payload: dict) -> str | None:
    try:
        return str(payload["entry"][0]["changes"][0]["value"]["metadata"]["phone_number_id"])
    except (KeyError, IndexError, TypeError):
        return None


class MetaNumbers:
    """DEC-129: two numbers on one agent and one webhook: the DM number and the groups number (Meta gives the
    Groups API only to a number not shared with the WhatsApp Business app). A body goes to the number it names; a
    group chat, and a one-to-one chat on the groups number (GROUPS_DM, never mixed into the trader's DM chat), are
    answered from the groups number, every other chat from the DM number. The group calls use the groups number."""

    name = "meta"

    def __init__(self, dm: MetaCloud, groups: MetaCloud) -> None:
        self.dm, self.groups = dm, groups
        self.phone_number_id = dm.phone_number_id

    def parse(self, kind: str, payload: dict) -> list[Message | Status | Skipped | Unreadable]:
        if not isinstance(payload, dict) or _number(payload) != self.groups.phone_number_id:
            return self.dm.parse(kind, payload)  # the DM number's, or another number's (skipped there)
        return [i.model_copy(update={"chat_id": GROUPS_DM + i.chat_id})
                if isinstance(i, Message) and i.chat_id and not i.chat_id.startswith(GROUP) else i
                for i in self.groups.parse(kind, payload)]

    def _for(self, to: str) -> MetaCloud:
        return self.groups if (to or "").startswith((GROUP, GROUPS_DM)) else self.dm

    def send_text(self, to: str, text: str, client_id: str | None = None, reply_to: str | None = None) -> str:
        return self._for(to).send_text(to.removeprefix(GROUPS_DM), text, client_id=client_id, reply_to=reply_to)

    def send_template(self, to: str, name: str, language: str, placeholders: list[str],
                      client_id: str | None = None, sender: str | None = None) -> str:
        return self._for(to).send_template(to.removeprefix(GROUPS_DM), name, language, placeholders,
                                           client_id=client_id, sender=sender)

    def fetch_media(self, url: str) -> tuple[bytes, str]:
        return self.dm.fetch_media(url)  # one app, one token: either number's channel can fetch it

    def upload_media(self, data: bytes, mime: str, file_name: str) -> str:
        return self.dm.upload_media(data, mime, file_name)  # the excess list goes from the DM number only

    def send_document(self, to: str, media_id: str, file_name: str, caption: str | None = None,
                      client_id: str | None = None) -> str:
        return self.dm.send_document(to, media_id, file_name, caption, client_id=client_id)

    def send_template_document(self, to: str, name: str, language: str, media_id: str, file_name: str,
                               placeholders: list[str], client_id: str | None = None) -> str:
        return self.dm.send_template_document(to, name, language, media_id, file_name, placeholders, client_id=client_id)

    def create_group(self, subject: str, description: str | None = None, approval: bool = True) -> dict:
        return self.groups.create_group(subject, description, approval)

    def invite_link(self, group_id: str, reset: bool = False) -> str:
        return self.groups.invite_link(group_id, reset)

    def join_requests(self, group_id: str) -> list[dict]:
        return self.groups.join_requests(group_id)

    def answer_join_requests(self, group_id: str, ids: list[str], approve: bool) -> dict:
        return self.groups.answer_join_requests(group_id, ids, approve)

    def group_info(self, group_id: str, fields: str = "subject,description,participants,join_approval_mode") -> dict:
        return self.groups.group_info(group_id, fields)

    def groups_list(self) -> list:
        return self.groups.groups()
