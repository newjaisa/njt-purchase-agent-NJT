"""PUR-CR-024: the agent working in the ERP. GST extra is 9% or 18%, asked and never assumed; what waits for a person, our
offers and what became of them reach the ERP once each; an approval there is what goes out.

The last test plays a whole deal against a real test ERP. It runs only when ERP_TEST_URL (a local address), ERP_TEST_KEY and
ERP_TEST_PASSWORD (Administrator there) are set."""
from __future__ import annotations

import json
import os
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from urllib.parse import parse_qsl

import httpx
import pytest

from purchase_agent import pipeline
from purchase_agent.config import get_secrets, get_settings
from purchase_agent.njt import erp_sync, gst, replies
from purchase_agent.njt.extract import ExtractedItem
from purchase_agent.njt.normalise import normalise
from purchase_agent.njt.pricing import PriceResult
from test_coverage import ITEM, _msg
from test_guardrails import ENABLED, Chat, item


@pytest.mark.parametrize("text, asked, rate", [
    ("900+ 18%", False, 18), ("16.5k + gst 9%", False, 9), ("gst 18 extra", False, 18), ("18% gst", False, 18),
    ("900+", False, None), ("16.5k +gst", False, None), ("9% or 18%?", False, None), ("incl gst 18k", False, None),
    ("i5 9th gen 18 pcs", False, None), ("18", False, None), ("18", True, 18), ("9% sir", True, 9), ("GST 18% extra hai", True, 18),
    ("18k final", True, None), ("18 pcs", True, None)])
def test_the_rate_is_read_only_when_said(text, asked, rate):
    assert gst.rate(text, asked=asked) == rate


def test_gst_extra_is_asked_and_not_compared_until_told():
    s = get_settings()
    for terms, asked in (("plus_gst", True), ("plus_gst_9", False), ("plus_gst_18", False), ("incl_gst", False), ("cash", False)):
        assert ("gst_rate" in normalise(ExtractedItem(**{**ITEM, "gst_terms": terms}), s.pricing).missing) is asked, terms
    d = s.pricing.gst_compare_divisors
    assert round(1000 / d["plus_gst_18"] * 1.09) == 1180 and 1000 / d["plus_gst_9"] * 1.09 == 1090  # against the quote, GST in
    assert "gst_rate" in s.decide["ask_first"] and "gst_rate" in s.decide["ask_order"]
    assert not {"gst_terms", "gst_rate"} & set(s.decide["assume_after_asks"])  # not answered: a person, never "cash"
    assert "9%" in replies.QUESTIONS["gst_rate"]["en"][0] and "18%" in replies.QUESTIONS["gst_rate"]["hi"][0]


def test_the_ai_never_decides_the_rate_alone():
    says = lambda terms, text, span="16.5k": gst.checked(ExtractedItem(**{**ITEM, "gst_terms": terms, "raw_span": span}), text).gst_terms  # noqa: E731
    assert says("plus_gst_18", "16.5k + gst") == "plus_gst"
    assert says("plus_gst", "16.5k + 18% gst") == "plus_gst_18"
    assert says("plus_gst", "5490 16.5k+gst 9%\n7490 20k + gst 18%", "7490 20k + gst 18%") == "plus_gst_18"
    assert says("cash", "16.5k cash 18%") == "cash"


def test_an_answer_of_18_percent_is_the_rate_not_a_price():
    pipe = pipeline.Pipeline(get_settings(), SimpleNamespace(sheet_hash="stub", price=lambda q: PriceResult(status="incomplete")), llm=None)
    now = datetime(2026, 12, 31, 12, 0, tzinfo=timezone.utc)
    before = {**ITEM, "gst_terms": "plus_gst", "price_text": "16.5k", "qty": 20}
    misread = {**ITEM, "references_previous": True, "gst_terms": "unknown", "price_text": "18", "qty": 18}
    rec = pipe.carried(_msg("m2", "inbound", "18%", now), {"record_id": "m2-1", "message_id": "m2", "extracted": misread,
                                                          "intent": "details_answer"}, before)
    assert (rec.gst_terms, rec.their_price_inr, rec.qty) == ("plus_gst_18", 16500, 20) and "gst_rate" not in rec.missing, rec
    revised = {**ITEM, "references_previous": True, "gst_terms": "plus_gst", "price_text": "16k"}
    rec = pipe.carried(_msg("m3", "inbound", "16k + gst last", now), {"record_id": "m3-1", "message_id": "m3", "extracted": revised,
                                                                     "intent": "price_revision"}, {**before, "gst_terms": "plus_gst_18"})
    assert (rec.gst_terms, rec.their_price_inr) == ("plus_gst_18", 16000), rec


def test_the_question_goes_out_and_the_answer_is_read_without_ai(tmp_path):
    c = Chat(tmp_path)
    c.says("one", 0, "dell 5490 i5 8th 16.5k + gst as is all working 20 pcs", [item(
        outcome="incomplete", missing="gst_rate", gst_terms="plus_gst", their_price_inr=16500.0)])
    asked = c.step(1)[-1]
    assert asked["action"] == "ask_missing" and "9% or 18%" in asked["text"] and asked["mode"] == "auto", asked
    assert asked["status"] != "blocked" or "price" not in (asked["detail"] or ""), asked  # "18%" isn't taken for a price
    c.sent(1)
    c.talk.carry = lambda m, r, before: {**before, **{k: r[k] for k in ("record_id", "message_id", "intent")}, "missing": "",
                                         "gst_terms": r["extracted"]["gst_terms"], "outcome": "above_band"}
    c.says("two", 2, "18 sir", [])
    c.step(4)
    assert c.offer()["record"]["gst_terms"] == "plus_gst_18", c.offer()


# --- the ERP -----------------------------------------------------------------------------------------------------------

class Wa:
    """WhatsApp, taking every message; nothing leaves the machine."""
    name = "fake"

    def __init__(self):
        self.out = []

    def send_text(self, phone, text, client_id=None, reply_to=None):
        self.out.append(text)
        return f"wamid.out-{len(self.out)}"


class Deal(Chat):
    def says(self, mid, minute, text, records=(), asks=()):
        super().says(mid, minute, text, [{**r, "chat_id": self.chat, "record_id": ""} for r in records], asks)
        self.store.save_records(self.taken)  # as the jobs do


def deal(tmp_path):
    c = Deal(tmp_path, start=datetime.now(timezone.utc) - timedelta(minutes=20))
    c.wa = c.talk.ch = Wa()
    c.talk.sending_enabled = c.talk.sheet_read = True
    return c


class Erp:
    """The ERP's bot API as the agent sees it: one Agent Review per agent_ref, one bid per source_message_id."""

    def __init__(self, mode="ERP Primary"):
        self.mode, self.calls, self.reviews, self.bids, self.down = mode, [], {}, {}, False

    def __call__(self, request: httpx.Request) -> httpx.Response:
        if self.down:
            raise httpx.ConnectError("no answer")
        name, d = request.url.path.rsplit(".", 1)[-1], dict(parse_qsl(request.content.decode()))
        self.calls.append((name, d))
        out: dict = {"success": True}
        if name == "get_controls":
            out = {"bot_data_source": self.mode, "agent_sending_enabled": True}
        elif name == "create_review":
            self.reviews[d["agent_ref"]] = {**self.reviews.get(d["agent_ref"], {}), **d}
        elif name == "upsert_lot_bid":
            self.bids.setdefault(d["source_message_id"], {}).update(line=json.loads(d["lines"])[0], **{k: d[k] for k in ("agent_lot_id",) if k in d})
            out["bid"] = d["source_message_id"]
        elif name == "add_offer_round":
            self.bids[d["bid_name"]]["rates"] = json.loads(d["rates"])
        elif name == "update_bid_outcome":
            self.bids[d["bid_name"]]["outcome"] = (d["outcome"], float(d["rate"]), d.get("notes"))
        elif name == "fetch_approved":
            out["approved"] = [{"name": "AR-1", "agent_ref": k, "phone_number": r["phone_number"], "draft_text": r["draft_text"],
                                "edited_text": r.get("edited"), "text_to_send": r.get("edited") or r["draft_text"]}
                               for k, r in self.reviews.items() if r.get("approved") and r["status"] == "Pending"]
        elif name == "get_lot_offers":
            out["lots"] = [{"lot_id": "lot-1", "our_offer": 985000, "terms": "gst"}, {"lot_id": "small", "our_offer": 85000, "terms": ""}]
        return httpx.Response(200, json={"message": out})

    def count(self, name):
        return sum(n == name for n, _ in self.calls)


@pytest.fixture
def key(monkeypatch):
    monkeypatch.setenv("ERP_MCP_API_KEY", "test-key")
    monkeypatch.setenv("AGENT_SENDING_ENABLED", "true")  # to the fake WhatsApp only
    get_secrets.cache_clear()
    monkeypatch.setattr(erp_sync, "_LAST_MODE", {})
    yield
    get_secrets.cache_clear()


def test_only_what_changed_goes_and_never_the_history(tmp_path, key):
    c, erp = deal(tmp_path), Erp()
    t = httpx.MockTransport(erp)
    c.says("old", -300, "dell", [item()])
    c.store.db.execute("UPDATE records SET updated_at = '2026-11-01T00:00:00+00:00'")
    c.says("one", 0, "hp 840 g5 19k cash 20 pcs", [item(item="HP 840 G5 i5-8 8/256")])
    erp_sync.run_shadow_mirror(c.s, c.store, transport=t)
    assert len(erp.bids) == 1 and "840" in next(iter(erp.bids.values()))["line"]["claimed_config"], erp.bids
    n = erp.count("upsert_lot_bid")
    erp_sync.run_shadow_mirror(c.s, c.store, transport=t)
    assert erp.count("upsert_lot_bid") == n, "sent again unchanged"


def test_an_erp_that_does_not_answer_loses_nothing(tmp_path, key):
    c, erp = deal(tmp_path), Erp()
    t = httpx.MockTransport(erp)
    assert erp_sync.get_bot_data_source(c.s, transport=t) == "ERP Primary"
    erp_sync.run_shadow_mirror(c.s, c.store, transport=t)
    c.says("one", 0, "dell 5490 19k", [item()])
    erp.down = True
    assert erp_sync.get_bot_data_source(c.s, transport=t) == "ERP Primary"  # never back to a Sheet nobody keeps
    erp_sync.run_shadow_mirror(c.s, c.store, transport=t)
    with pytest.raises(httpx.HTTPError):
        erp_sync.fetch_erp_tabs(c.s, transport=t)
    erp.down = False
    erp_sync.run_shadow_mirror(c.s, c.store, transport=t)
    assert len(erp.bids) == 1


def test_an_offer_the_erp_refuses_is_tried_again(tmp_path, key):
    c, erp = deal(tmp_path), Erp()
    refuse = [True]
    t = httpx.MockTransport(lambda q: httpx.Response(417) if refuse[0] and q.url.path.endswith("upsert_lot_bid") else erp(q))
    c.says("one", 0, "dell 5490 19k", [item()])
    assert erp_sync.run_shadow_mirror(c.s, c.store, transport=t)["records"] == {"synced": 0, "errors": 1}
    refuse[0] = False
    c.store.db.execute("UPDATE erp_sync_state SET value = '2099-01-01' WHERE key = 'last_erp_record_at'")
    assert erp_sync.run_shadow_mirror(c.s, c.store, transport=t)["records"]["synced"] == 1 and len(erp.bids) == 1
    assert "records" not in erp_sync.run_shadow_mirror(c.s, c.store, transport=t)


def test_gst_not_told_never_reaches_the_erp_as_cash(key):
    s = get_settings()
    line = lambda **d: json.loads(erp_sync._bid_payload(s, {**item(), "chat_id": "919811111111", "record_id": "r", **d}, None)["lines"])[0]  # noqa: E731
    assert (line(gst_terms="unknown")["gst_terms"], line(gst_terms="unknown")["billing_mode"]) == ("Not told", "GST")
    assert line(gst_terms="plus_gst")["gst_terms"] == "GST extra, 9% or 18% not told"
    assert line(gst_terms="plus_gst_18")["gst_terms"] == "GST extra 18%" and line(gst_terms="plus_gst_18")["target"] == 17440  # 16,000 × 1.09
    assert (line(gst_terms="cash")["billing_mode"], line(gst_terms="cash")["target"]) == ("Cash", 16000)
    assert erp_sync._bid_payload(s, {**item(), "chat_id": "120363@g.us", "record_id": "r"}, None) is None  # no number: no supplier
    assert erp_sync._bid_payload(s, {**item(), "item_index": None, "chat_id": "919811111111"}, None) is None


def test_our_offer_for_a_lot_comes_from_the_erp(tmp_path, key):
    from purchase_agent.njt import lots
    from purchase_agent.njt.decide import LOTS

    tabs = erp_sync.fetch_erp_tabs(get_settings(), transport=httpx.MockTransport(Erp()))
    offers = {r["lot_id"]: r["our_offer"] for r in tabs[LOTS]}
    assert lots.buyer_offer(offers["lot-1"]) == (985000, "gst") and lots.buyer_offer(offers["small"]) == (85000, None), offers


def test_a_buyer_takes_a_supplier_in_the_erp_and_hands_him_back(tmp_path, key):
    c, trader = deal(tmp_path), {"trader_phone": "", "agent_enabled": "true", "opted_in": "true", "buyer_has_it": "true", "buyer_notes": ""}
    def erp(q):
        name = q.url.path.rsplit(".", 1)[-1]
        out = {"traders": [trader]} if name == "get_traders" else {"agent_sending_enabled": True} if name == "get_controls" else {}
        return httpx.Response(200, json={"message": out})
    def row():
        return {**erp_sync.fetch_erp_tabs(get_settings(), transport=httpx.MockTransport(erp))["Traders"][0]}
    now = datetime.now(timezone.utc)
    c.talk.note_reader = lambda text: SimpleNamespace(offers_closed="yes" if "bought" in text else "unclear", why="the note")
    c.talk.traders = {c.chat: row()}
    c.talk.buyer_holds(now)
    assert c.store.takeover_until(c.chat) > (now + timedelta(days=365)).isoformat()  # his until it is unticked
    trader.update(buyer_has_it="false", buyer_notes="All 20 bought on call")
    c.talk.traders = {c.chat: row()}
    c.talk.buyer_holds(now + timedelta(minutes=5))
    assert c.store.buyer_holds()[c.chat]["state"] == "released", c.store.buyer_holds()


def test_chat_times_reach_the_erp_in_india_time():
    assert erp_sync._ist("2027-01-01T13:51:29+00:00") == "2027-01-01 19:21:29"
    assert erp_sync._ist("2027-01-01T19:21:29+05:30") == "2027-01-01 19:21:29" and erp_sync._ist(None) == ""


def play(c, sync, approve, tabs):
    """An offer, our price approved in the ERP with an edited text, sent, accepted. sync, approve and tabs reach the ERP."""
    from purchase_agent.njt.decide import PENDING_REPLIES

    def flushed():
        c.store.save_records(list(c.talk.changed.values()))  # as each pass does, before the ERP
        c.talk.changed.clear()
        mirror()

    mirror, sync = sync, flushed
    c.says("one", 0, "dell 5490 i5 8th 8/256 as is 20 pcs 19k + 18% gst", [item(gst_terms="plus_gst_18", ratio=1.28, checked=True)])
    c.step(3)
    draft = next(r for r in c.store.outgoing(("waiting", "blocked")) if r["action"] == "counter_at_target")
    assert draft["mode"] == "approve"
    said = len(c.wa.out)  # "Noted sir, will check": the holding reply went on its own
    sync()
    now = datetime.now(timezone.utc)
    c.talk.drafts(tabs()[PENDING_REPLIES.name], now)
    assert len(c.wa.out) == said, "sent without an approval"
    edited = draft["text"].replace("Our rate", "Our best rate")
    approve(draft["reply_id"], edited)
    c.talk.drafts(tabs()[PENDING_REPLIES.name], now)
    row = c.store.outgoing_by_id(draft["reply_id"])
    assert row["status"] == "sent" and c.wa.out[said:] == [edited], (row["detail"], c.wa.out)
    sync()
    c.talk.drafts(tabs()[PENDING_REPLIES.name], now)
    assert len(c.wa.out) == said + 1, "sent twice"
    price = c.offer()["state"]["last_counter"]
    c.talk._accept(c.offer())
    sync()
    sync()
    return draft["reply_id"], price


def test_a_deal_approved_in_the_erp(tmp_path, key):
    c, erp = deal(tmp_path), Erp()
    t = httpx.MockTransport(erp)
    def approve(ref, text):
        erp.reviews[ref].update(approved=True, edited=text)
    ref, price = play(c, lambda: erp_sync.run_shadow_mirror(c.s, c.store, transport=t), approve, lambda: erp_sync.fetch_erp_tabs(c.s, transport=t))
    bid = next(iter(erp.bids.values()))
    assert len(erp.bids) == 1 and bid["rates"] == [price] and bid["outcome"][:2] == ("Accepted", price), bid
    assert erp.reviews[ref]["status"] == "Sent" and erp.reviews[ref]["next_step"].startswith("Approve it here")
    assert sum(n == "create_review" and d["agent_ref"] == ref for n, d in erp.calls) == 2  # new, and sent: not each pass


def test_while_the_sheet_is_in_charge_the_erp_only_shows_it(tmp_path, key):
    c, erp = deal(tmp_path), Erp("Sheets + ERP Mirror")
    c.says("one", 0, "dell 5490 19k cash", [item(checked=True)])
    c.step(3)
    erp_sync.run_shadow_mirror(c.s, c.store, transport=httpx.MockTransport(erp))
    assert [r["next_step"] for r in erp.reviews.values() if r["review_type"] == "Approval"] == ["Approve it in the Google Sheet: the ERP only shows it"]


@pytest.mark.skipif(not os.environ.get("ERP_TEST_URL"), reason="needs a test ERP: ERP_TEST_URL")
def test_a_deal_in_a_real_test_erp(tmp_path, monkeypatch):
    base = os.environ["ERP_TEST_URL"].rstrip("/")
    assert httpx.URL(base).host in ("127.0.0.1", "localhost"), "a local test ERP only"
    monkeypatch.setenv("ERP_MCP_API_KEY", os.environ["ERP_TEST_KEY"])
    monkeypatch.setenv("AGENT_SENDING_ENABLED", "true")  # to the fake WhatsApp only
    get_secrets.cache_clear()
    c = deal(tmp_path)
    c.s = c.talk.s = c.s.model_copy(update={"erp_pricing": {**dict(c.s.erp_pricing), "base_url": base, "timeout_seconds": 30}})
    desk = httpx.Client(base_url=base, timeout=60)
    assert desk.post("/api/method/login", data={"usr": "Administrator", "pwd": os.environ["ERP_TEST_PASSWORD"]}).status_code == 200
    def find(doctype, field, value):
        q = {"filters": json.dumps([[field, "=", value]]), "fields": '["name"]'}
        return [r["name"] for r in desk.get(f"/api/resource/{doctype}", params=q).json()["data"]]
    def get(doctype, name):
        return desk.get(f"/api/resource/{doctype}/{name}").json()["data"]
    def approve(ref, text):
        name, = find("Agent Review", "agent_ref", ref)
        r = desk.put(f"/api/resource/Agent Review/{name}", json={"edited_text": text, "status": "Approved"})
        assert r.status_code == 200, r.text
    mode = erp_sync.get_bot_data_source(c.s)
    assert mode == "ERP Primary", mode
    results = []
    def sync():
        results.append(erp_sync.run_shadow_mirror(c.s, c.store))
        assert not [k for k in results[-1] if k.endswith("_error")], results[-1]
        assert not (results[-1].get("records") or {}).get("errors") and not (results[-1].get("reviews") or {}).get("errors"), results[-1]
    ref, price = play(c, sync, approve, lambda: erp_sync.fetch_erp_tabs(c.s))
    name, = find("Agent Review", "agent_ref", ref)
    assert get("Agent Review", name)["status"] == "Sent"
    bid_name, = find("Purchase Bid", "source_message_id", c.offer()["thread_id"])
    bid = get("Purchase Bid", bid_name)
    assert [(r["status"], r["total_offer"]) for r in bid["offer_rounds"]] == [("Accepted", price * 20)], bid["offer_rounds"]
    assert bid["waiting_on"] == "NewJaisa approval" and bid["docstatus"] == 0 and bid["status"] != "Approved", bid
    assert bid["lines"][0]["gst_terms"] == "GST extra 18%" and bid["lines"][0]["offer_rate"] == price
    print("ERP records:", name, bid_name)
