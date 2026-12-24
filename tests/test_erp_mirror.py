from __future__ import annotations

import json

import httpx

from purchase_agent.config import Settings, get_secrets
from purchase_agent.core.store import Store
from purchase_agent.njt import erp_sync


def _set_test_secrets(monkeypatch):
    monkeypatch.setenv("ERP_MCP_API_KEY", "test-key-mirror")
    get_secrets.cache_clear()


def test_get_bot_data_source_modes_and_fallback(monkeypatch):
    _set_test_secrets(monkeypatch)
    s = Settings()

    def ok_handler(request: httpx.Request) -> httpx.Response:
        assert request.headers.get("X-Purchase-Agent-Key") == "test-key-mirror"
        return httpx.Response(200, json={"message": {"bot_data_source": "Sheets + ERP Mirror"}})

    assert erp_sync.get_bot_data_source(s, transport=httpx.MockTransport(ok_handler)) == "Sheets + ERP Mirror"

    def err_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(500, json={"exc": "Server Error"})

    assert erp_sync.get_bot_data_source(s, transport=httpx.MockTransport(err_handler)) == "Sheets Only"


def test_run_shadow_mirror_skips_when_sheets_only(monkeypatch, tmp_path):
    _set_test_secrets(monkeypatch)
    s = Settings()
    store = Store(tmp_path / "live.db")
    calls = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request.url.path)
        if request.url.path.endswith("get_controls"):
            return httpx.Response(200, json={"message": {"bot_data_source": "Sheets Only"}})
        return httpx.Response(200, json={"message": {"ok": True}})

    res = erp_sync.run_shadow_mirror(
        s,
        store,
        records=[{"trader_phone": "9880011223", "item": "Dell 5420", "qty": 5, "their_price": 24000}],
        trader_groups=[{"group_id": "123@g.us", "group_name": "Demo Group"}],
        transport=httpx.MockTransport(handler),
    )
    assert res == {"mode": "Sheets Only", "skipped": True}
    assert len(calls) == 1


def test_run_shadow_mirror_dual_writes_all_entities(monkeypatch, tmp_path):
    _set_test_secrets(monkeypatch)
    s = Settings()
    store = Store(tmp_path / "live.db")
    store.db.execute(
        "INSERT INTO messages VALUES (?, ?, ?, ?, ?)",
        (
            "wamid.100",
            "919880011223@c.us",
            "2026-12-09T09:00:00+00:00",
            "in",
            json.dumps({"text": "Dell 5420 i5 16/512 24k", "sender_name": "Apex", "from_number": "919880011223"}),
        ),
    )

    called_paths = []

    def handler(request: httpx.Request) -> httpx.Response:
        called_paths.append(request.url.path)
        if request.url.path.endswith("get_controls"):
            return httpx.Response(200, json={"message": {"bot_data_source": "Sheets + ERP Mirror"}})
        return httpx.Response(200, json={"message": {"success": True, "ok": True}})

    res = erp_sync.run_shadow_mirror(
        s,
        store,
        records=[{"trader_phone": "919880011223", "item": "Dell 5420", "qty": 5, "their_price": 24000, "message_id": "wamid.100"}],
        traders=[{"name": "Apex", "phone": "919880011223", "agent_enabled": "TRUE"}],
        trader_groups=[{"group_id": "120363@g.us", "group_name": "Apex Group", "agent_enabled": "TRUE", "opted_in": "TRUE", "laptop": "TRUE"}],
        reviews=[{"review_type": "Approval", "phone_number": "919880011223", "reason": "Counter", "draft_text": "Can you do 23k?"}],
        transport=httpx.MockTransport(handler),
    )

    assert res["mode"] == "Sheets + ERP Mirror"
    assert res["skipped"] is False
    assert res["messages"]["pushed"] == 1
    assert res["trader_groups"]["synced"] == 1
    assert res["records"]["synced"] == 1
    assert res["reviews"]["synced"] == 1
    assert any(p.endswith("get_controls") for p in called_paths)
    assert any(p.endswith("ingest_whatsapp_messages") for p in called_paths)
    assert any(p.endswith("sync_traders") for p in called_paths)
    assert any(p.endswith("upsert_trader_group") for p in called_paths)
    assert any(p.endswith("upsert_lot_bid") for p in called_paths)
    assert any(p.endswith("create_review") for p in called_paths)

