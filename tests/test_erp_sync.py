from __future__ import annotations

import json
import sqlite3
from types import SimpleNamespace

import httpx
from fastapi.testclient import TestClient

from purchase_agent.config import Settings, get_secrets
from purchase_agent.core.store import Store
from purchase_agent.njt import erp_sync
from purchase_agent.webhook import app as webhook_app


def _set_test_secrets(monkeypatch):
    monkeypatch.setenv("ERP_MCP_API_KEY", "test-key-123")
    monkeypatch.setenv("META_ACCESS_TOKEN", "meta-token")
    get_secrets.cache_clear()


def _make_db():
    conn = sqlite3.connect(":memory:")
    conn.execute("CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT)")
    conn.execute(
        "CREATE TABLE messages (message_id TEXT PRIMARY KEY, chat_id TEXT NOT NULL, sent_at TEXT NOT NULL, direction TEXT, body TEXT NOT NULL)"
    )
    return SimpleNamespace(conn=conn)


def test_push_messages_to_erp_and_cursor(monkeypatch, tmp_path):
    _set_test_secrets(monkeypatch)
    s = Settings()
    store = Store(tmp_path / "live.db")
    store.db.execute(
        "INSERT INTO messages VALUES (?, ?, ?, ?, ?)",
        (
            "wamid.1",
            "919876543210@c.us",
            "2026-12-04T10:00:00+00:00",
            "in",
            json.dumps({"text": "Dell 5490 i5 8th 8/256 12k", "sender_name": "Ravi", "from_number": "919876543210"}),
        ),
    )
    store.db.execute(
        "INSERT INTO messages VALUES (?, ?, ?, ?, ?)",
        (
            "wamid.2",
            "919876543210@c.us",
            "2026-12-04T10:01:00+00:00",
            "out",
            json.dumps({"text": "Noted sir, checking.", "from_number": "919876543210"}),
        ),
    )

    captured = []

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.headers.get("X-Purchase-Agent-Key") == "test-key-123"
        captured.append(request)
        return httpx.Response(200, json={"message": {"ok": True, "inserted": 2, "skipped": 0}})

    res = erp_sync.push_messages_to_erp(s, store, transport=httpx.MockTransport(handler))
    assert res == {"pushed": 2, "skipped": 0}
    assert len(captured) == 1

    # Second run with no new messages should not call ERP again
    res2 = erp_sync.push_messages_to_erp(s, store, transport=httpx.MockTransport(handler))
    assert res2 == {"pushed": 0, "skipped": 0}
    assert len(captured) == 1


def test_sync_traders_to_erp(monkeypatch):
    _set_test_secrets(monkeypatch)
    s = Settings()

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.headers.get("X-Purchase-Agent-Key") == "test-key-123"
        return httpx.Response(200, json={"message": {"ok": True, "updated": 1, "created": 0}})

    res = erp_sync.sync_traders_to_erp(
        s,
        [{"phone": "9876543210", "agent_enabled": True, "opted_in": True, "auto_counter": True, "lot_seller": False, "language": "English"}],
        transport=httpx.MockTransport(handler),
    )
    assert res == {"ok": True, "updated": 1, "created": 0}


def test_erp_send_endpoint(monkeypatch):
    _set_test_secrets(monkeypatch)

    sent = []

    class FakeChannel:
        def __init__(self, graph_url, api_version, phone_number_id, token):
            self.graph_url = graph_url
            self.api_version = api_version
            self.phone_number_id = phone_number_id
            self.token = token

        def send_text(self, to, text, client_id=None, reply_to=None):
            sent.append((to, text))
            return "wamid.out.1"

    monkeypatch.setattr(webhook_app.meta_cloud, "MetaCloud", FakeChannel)
    client = TestClient(webhook_app.app)

    r_unauth = client.post("/erp/send", json={"phone": "9876543210", "message": "Hello"})
    assert r_unauth.status_code == 401

    r_ok = client.post(
        "/erp/send",
        json={"phone": "9876543210", "message": "Hello supplier"},
        headers={"X-Purchase-Agent-Key": "test-key-123"},
    )
    assert r_ok.status_code == 200
    assert r_ok.json() == {"ok": True, "message_id": "wamid.out.1"}
    assert sent == [("919876543210", "Hello supplier")]
