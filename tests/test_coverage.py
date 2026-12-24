"""Coverage (Hard rule 7): every inbound trader message, text or attachment, gets at least one record
with an outcome and a tab, whatever fails, from exports and from the live webhook path. No LLM, no pricing
sheet and no network: all stubs here."""

import json
from collections import Counter
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest

from purchase_agent import jobs, pipeline
from purchase_agent.core.channel import fake_meta, meta_cloud
from purchase_agent.core.channel.meta_cloud import MetaCloud
from purchase_agent.core.store import Store
from purchase_agent.core.whatsapp_export import chat_files, parse_file
from purchase_agent.njt.demand import Demand
from purchase_agent.njt.extract import DocumentExtraction, DocumentItem, ExtractedItem, MessageExtraction
from purchase_agent.njt.pricing import PriceResult

from purchase_agent.config import get_settings as _config_settings


def get_settings():
    """The config's settings with an invented test number in the allowlist, so the tests need no real number."""
    s = _config_settings()
    return s.model_copy(update={"channel": {**s.channel, "allowed_test_recipients": ["+919811111111"]}})


SYNTHETIC = Path(__file__).parents[1] / "eval" / "synthetic"  # invented chats and demand rows, committed
CHATS = SYNTHETIC / "chats"
ITEM = dict(  # an invented offer line
    item_index=1, raw_span="5490 i5 8th 8/256 17.5", references_previous=False, device_type="laptop",
    brand="Dell", model_raw="5490", cpu_vendor="intel", cpu_tier="i5", cpu_gen=8, ram_gb=8, ram_type=None,
    storage_gb=256, storage_type=None, storage2_gb=None, storage2_type=None, screen_in=14, touch=False, gpu=None, working="working",
    condition_raw=None, condition_norm="grade_a", battery_raw=None, display_raw=None, paint_raw=None,
    gpu_gb=None, paint_check=None, screen_check=None, battery_check=None, qty=10,
    price_text="17.5", price_kind="per_unit", gst_terms="cash", location=None, llm_confidence="high",
)


def meta(cls=MetaCloud):
    """The Meta channel as the jobs build it for the fake (DEC-126): its invented number, no token, no network."""
    return cls("http://127.0.0.1:8101", "v27.0", fake_meta.PHONE_NUMBER_ID, "token")


class BrokenSheet:
    sheet_hash = "stub"

    def price(self, query):
        raise RuntimeError("pricing failed")


class BrokenDemand(Demand):
    def match(self, *args):
        raise RuntimeError("demand matching failed")


def _messages():
    messages = [m for f in chat_files([CHATS]) for m in parse_file(f).messages]  # no staff list: all inbound
    m = messages[0]
    return messages + [
        m.model_copy(update={"message_id": "deleted", "deleted": True}),
        m.model_copy(update={"message_id": "photo", "text": "", "msg_type": "image", "attachment_kind": "photo"}),
        m.model_copy(update={"message_id": "pdf", "text": "stock list", "msg_type": "document",
                             "attachment_kind": "pdf"}),
    ]


@pytest.mark.parametrize("failure", ["extraction fails", "no items extracted", "demand matching fails",
                                     "pricing fails"])
def test_every_inbound_message_gets_a_record(monkeypatch, failure):
    def fake_extract(llm, message, context, per_call, asked=None, background=None):
        if failure == "extraction fails":
            raise RuntimeError("API down")
        items = [] if failure == "no items extracted" else [ExtractedItem(**ITEM)]
        return SimpleNamespace(parsed=MessageExtraction(intent="new_offer", items=items, asks=[]), from_cache=True,
                               model="stub", prompt_version="stub", usage=None)

    monkeypatch.setattr(pipeline, "extract", fake_extract)
    settings = get_settings()
    demand = (BrokenDemand if failure == "demand matching fails" else Demand).load(
        SYNTHETIC / "to_purchase.csv", settings.demand)
    pipe = pipeline.Pipeline(settings, BrokenSheet(), llm=None, demand=demand)
    inbound = [m for m in _messages() if m.sender_role in pipeline.INBOUND_ROLES]
    assert len(inbound) > 20
    for m in inbound:
        records = pipe.process(m, [])
        assert records, m.line_no
        assert all(r.message_id == m.message_id and r.outcome and r.tab for r in records), records


@pytest.mark.parametrize("text, items, kind", [
    ("mail kar diya sir, check kar lo", 0, "mail_sent"), ("abc.trader@example.com", 0, "trader_email"),
    ("5490 i5 8th 8/256 17k, full list sent on your mail", 1, "mail_sent"),
    ("aapka email id kya hai", 0, None), ("HP T630 thin client @1650 tax paid", 0, None),
])
def test_a_mail_mention_goes_to_escalations(monkeypatch, text, items, kind):
    """DEC-176 (28 Nov): a trader who writes an email address, or says they sent (or will send) something by
    email, gets a row on Escalations saying what to do (note the address; check the inbox), as well as the offer it
    came with; a message that is only that has it as its one record. Asking for our email isn't it (DEC-175 answers),
    nor a price written "@1650". Invented messages."""
    from purchase_agent.njt.decide import ESCALATIONS, route

    def fake_extract(llm, message, context, per_call, asked=None, background=None):
        return SimpleNamespace(parsed=MessageExtraction(intent="new_offer" if items else "other",
                                                        items=[ExtractedItem(**ITEM)] * items, asks=[]),
                               from_cache=True, model="stub", prompt_version="stub", usage=None)

    monkeypatch.setattr(pipeline, "extract", fake_extract)
    settings = get_settings()
    pipe = pipeline.Pipeline(settings, BrokenSheet(), llm=None, demand=Demand.load(SYNTHETIC / "to_purchase.csv", settings.demand))
    m = _messages()[0].model_copy(update={"message_id": "mail", "text": text})
    records = pipe.process(m, [])
    mailed = [r for r in records if {"trader_email", "mail_sent"} & set(r.flags.split(", "))]
    if kind is None:
        assert not mailed, records
        return
    [r] = mailed
    assert (r.flags, r.outcome, r.tab, len(records)) == (kind, "needs_human", ESCALATIONS, items + 1), records
    [row] = route([r.model_dump()])[ESCALATIONS]
    assert row["suggested_next_step"] and ("abc.trader@example.com" in row["reason"]) == (kind == "trader_email"), row


def test_live_webhooks_get_records(monkeypatch, tmp_path):
    """The live path on Meta's Cloud API (DEC-124, DEC-126): every trader message in Meta's webhook bodies gets a
    record, once: text (sent twice), a photo, a PDF whose download fails, a good message beside one without an id, a
    sender known only by Meta's business-scoped user id (no phone number), a body that isn't JSON, and a message kept
    by a run that died before recording it. A status report and a message to another number on the account get
    none. A buyer's reply from the WhatsApp Business app (coexistence, DEC-126) gets none either: it is kept in the
    trader's chat as the buyer's and takes that chat over, as its edit does; a deleted one and the app's one-off
    sync of past chats are skipped. Invented numbers and ids only."""
    monkeypatch.setattr(pipeline, "extract", lambda llm, message, context, per_call, asked=None, background=None: SimpleNamespace(
        parsed=MessageExtraction(intent="new_offer", items=[ExtractedItem(**ITEM)], asks=[]), from_cache=True,
        model="stub", prompt_version="stub", usage=None))
    monkeypatch.setattr(jobs, "ROOT", tmp_path)
    settings = get_settings()
    channel = MetaCloud("http://127.0.0.1:8101", "v27.0", fake_meta.PHONE_NUMBER_ID, "token")

    def fetch(url):  # no network: images download, PDFs fail
        if "/pdf-" in url:
            raise OSError("download failed")
        return b"invented", "image/png"

    monkeypatch.setattr(channel, "fetch_media", fetch)
    store = Store(tmp_path / "live.db")
    text = fake_meta.inbound_body("Dell 5490 i5 8th 8/256 10 pcs 17.5k cash")
    photo = fake_meta.inbound_body("", kind="image")
    pdf = fake_meta.inbound_body("stock list", kind="document")
    good_and_bad = fake_meta.inbound_body("HP 840 G5 i5 8th 8/256 16.8k")
    good_and_bad["entry"][0]["changes"][0]["value"]["messages"].append({"type": "text", "text": {"body": "no id"}})
    other_number = fake_meta.inbound_body("for another number")
    other_number["entry"][0]["changes"][0]["value"]["metadata"]["phone_number_id"] = "999999999999999"
    bsuid = fake_meta.inbound_body("Lenovo T480 i5 8th 8/256 18k", phone=False)
    crashed = channel.parse("inbound", fake_meta.inbound_body("Dell 7490 i5 8th 8/256 19k"))[0]
    store.add_message(crashed)  # kept by a run that died before recording it
    for body in (text, text, photo, pdf, good_and_bad, other_number, bsuid):
        store.add_event("meta", "inbound", json.dumps(body))
    store.add_event("meta", "delivery", json.dumps(fake_meta.status_body("wamid.sent-1", "read")))
    store.add_event("meta", "inbound", "not json")
    echo = fake_meta.echo_body("rate kal confirm karte hain")
    said = echo["entry"][0]["changes"][0]["value"]["message_echoes"][0]
    edited = fake_meta.echo_body("rate kal confirm karenge", kind="edit", original=said["id"])
    revoked = fake_meta.echo_body("", kind="revoke", original=said["id"])
    history = fake_meta.inbound_body("an old message from before the agent")
    history["entry"][0]["changes"][0]["field"] = "history"
    for body in (echo, edited, revoked, history):
        store.add_event("meta", meta_cloud.webhook_kind(body), json.dumps(body))
    records = jobs.Jobs(settings, store, channel, pipeline.Pipeline(settings, BrokenSheet(), llm=None)).run()

    by_message = {}
    for r in records:
        by_message.setdefault(r.message_id, []).append(r)
    first = lambda b: b["entry"][0]["changes"][0]["value"]["messages"][0]  # noqa: E731
    ids = {first(b)["id"] for b in (text, photo, pdf, good_and_bad, bsuid)} | {crashed.message_id}
    unreadable = {m for m in by_message if m.startswith("event-")}
    assert set(by_message) == ids | unreadable and len(unreadable) == 2, sorted(by_message)
    assert all(r.outcome and r.tab for r in records), records
    stored = [r for r in by_message[first(photo)["id"]] if r.status == "attachment_linked"]
    assert stored and stored[0].media_ref and not stored[0].media_ref.startswith("http"), stored
    assert all(r.media_ref is None and "media_download_failed" in r.flags for r in by_message[first(pdf)["id"]])
    assert store.get_message(first(bsuid)["id"]).chat_id == first(bsuid)["from_user_id"]  # known by Meta's id
    assert store.get_message(first(text)["id"]).chat_id == first(text)["from"]
    buyer = store.get_message(said["id"])
    assert (buyer.direction, buyer.sender_role, buyer.chat_id) == ("echo", "staff", said["to"]), buyer
    assert store.get_message(edited["entry"][0]["changes"][0]["value"]["message_echoes"][0]["id"]).text == "rate kal confirm karenge"
    assert store.takeover_until(said["to"]), "the buyer's reply didn't take the chat over"
    assert [meta_cloud.webhook_kind(b) for b in (text, echo, fake_meta.status_body("wamid.x"))] == ["inbound", "echo", "delivery"]
    assert not store.uncovered_inbound()
    store.close()


def test_two_numbers_on_one_agent_each_chat_on_its_own_number(monkeypatch, tmp_path):
    """DEC-129: the DM number and the groups number run on one agent, on one webhook. Every message gets a record,
    whichever number it came to: a trader's DM, a message in a group, and a one-to-one message to the groups number,
    which stays a chat of its own ("groups-dm:"), never mixed into that trader's DM chat. A message to a number the
    agent doesn't run gets none. Each chat is answered from its own number: a group from the groups number, a DM
    from the DM number; the group calls go to the groups number. Invented numbers and ids only."""
    import httpx

    monkeypatch.setattr(pipeline, "extract", lambda llm, message, context, per_call, asked=None, background=None: SimpleNamespace(
        parsed=MessageExtraction(intent="new_offer", items=[ExtractedItem(**ITEM)], asks=[]), from_cache=True,
        model="stub", prompt_version="stub", usage=None))
    monkeypatch.setattr(jobs, "ROOT", tmp_path)
    sent = []

    def graph(request: httpx.Request) -> httpx.Response:
        sent.append(request.url.path)
        return httpx.Response(200, json={"messages": [{"id": f"wamid.out-{len(sent)}"}], "request_id": "r1"})

    transport = httpx.MockTransport(graph)
    both = meta_cloud.MetaNumbers(
        MetaCloud("http://127.0.0.1:8101", "v27.0", fake_meta.PHONE_NUMBER_ID, "token", transport=transport),
        MetaCloud("http://127.0.0.1:8101", "v27.0", fake_meta.GROUPS_NUMBER_ID, "token", transport=transport))
    store = Store(tmp_path / "live.db")
    dm = fake_meta.inbound_body("Dell 5490 i5 8th 8/256 10 pcs 17.5k cash")
    group = fake_meta.group_message_body("HP 840 G5 i5 8th 8/256 16.8k", number=fake_meta.GROUPS_NUMBER_ID)
    direct = fake_meta.inbound_body("Lenovo T480 i5 8th 8/256 18k", number=fake_meta.GROUPS_NUMBER_ID)
    elsewhere = fake_meta.inbound_body("for a number the agent doesn't run", number="999999999999999")
    for body in (dm, group, direct, elsewhere):
        store.add_event("meta", "inbound", json.dumps(body))
    settings = get_settings()
    run = jobs.Jobs(settings, store, both, pipeline.Pipeline(settings, BrokenSheet(), llm=None))
    tabs = {"Traders": [], jobs.TRADER_GROUPS_TAB: [{"group_name": "Invented Laptops", "group_id": fake_meta.GROUP_ID,
                                                    "trader_numbers": f"+{fake_meta.TRADER}"}],
            jobs.CONTROL.name: [], jobs.PENDING_REPLIES.name: [], jobs.LOTS: []}
    records = run.run(approvals=lambda: jobs.apply_sheet(tabs, run.talk))  # a group's messages need its row (DEC-130)

    first = lambda b: b["entry"][0]["changes"][0]["value"]["messages"][0]  # noqa: E731
    assert {r.message_id for r in records} == {first(b)["id"] for b in (dm, group, direct)}, records
    assert store.get_message(first(dm)["id"]).chat_id == fake_meta.TRADER
    assert store.get_message(first(group)["id"]).chat_id == f"group:{fake_meta.GROUP_ID}"
    assert store.get_message(first(direct)["id"]).chat_id == f"groups-dm:{fake_meta.TRADER}"
    assert not store.uncovered_inbound()
    sent.clear()
    both.send_text(f"+{fake_meta.TRADER}", "Noted sir")
    both.send_text(f"group:{fake_meta.GROUP_ID}", "Noted sir")
    both.send_template(f"group:{fake_meta.GROUP_ID}", "njt_group_daily_requirements", "en", ["Sir", "Dell i5 8th 50"])
    both.create_group("Invented Traders")
    dm_path, groups_path = (f"/v27.0/{n}/" for n in (fake_meta.PHONE_NUMBER_ID, fake_meta.GROUPS_NUMBER_ID))
    assert [p.startswith(dm_path) for p in sent] == [True, False, False, False], sent
    assert all(p.startswith(groups_path) for p in sent[1:]), sent
    store.close()


def test_meta_group_messages_get_records(monkeypatch, tmp_path):
    """DEC-125 (groups, phase 2a): every message in a trader's group gets a record, in a chat of its own (the group),
    with who wrote it: a member Meta gives a number for, and one it knows only by the business-scoped user id. The
    group's events (created with its invite link, a join request, a member added) are kept for the group setup and
    get no record. DEC-129: the Trader Groups row arrives mid-pass, as in production (the sheet is read while the
    messages are), and still a buyer's message is the buyer's, never an offer; on the sheet a member's offer is the
    row's trader's, with the group's name. DEC-130: who is who in a group comes from its row's lists only. A pass that
    can't read the sheet leaves the group's messages waiting, none lost. A member on neither list is recorded and
    never answered: their offer goes to a person (Escalations: add their number to the row), their question to
    Trader Questions; no offer of theirs is filed. Invented names, numbers and ids only."""
    from purchase_agent.njt.conversation import (CLOSED, ESCALATED, HUMAN, LOST_STATUS, OPEN, SUPERSEDED,
                                                 WINNING_PENDING)
    from purchase_agent.njt.decide import ESCALATIONS, route

    def extract(llm, message, context, per_call, asked=None, background=None):  # a question ends with "?"; anything else is an offer
        question = (message.text or "").endswith("?")
        return SimpleNamespace(parsed=MessageExtraction(
            intent="question" if question else "new_offer", items=[] if question else [ExtractedItem(**ITEM)],
            asks=[{"kind": "requirements", "summary": "what NJT is buying"}] if question else []),
            from_cache=True, model="stub", prompt_version="stub", usage=None)

    monkeypatch.setattr(pipeline, "extract", extract)
    monkeypatch.setattr(jobs, "ROOT", tmp_path)
    settings = get_settings()
    channel = MetaCloud("http://127.0.0.1:8101", "v27.0", fake_meta.PHONE_NUMBER_ID, "token")
    store = Store(tmp_path / "live.db")
    group = fake_meta.GROUP_ID
    with_phone = fake_meta.group_message_body("Dell 5490 i5 8th 8/256 10 pcs 17.5k cash", group)
    bsuid_only = fake_meta.group_message_body("HP 840 G5 i5 8th 8/256 16.8k", group, phone=False)
    events = [fake_meta.group_event_body("group_lifecycle_update", fake_meta.group_created(group, "Invented Traders")),
              fake_meta.group_event_body("group_participants_update", fake_meta.join_request(group)),
              fake_meta.group_event_body("group_participants_update", fake_meta.participant_added(group))]
    for body in (with_phone, bsuid_only):
        store.add_event("meta", "inbound", json.dumps(body))
    for body in events:
        store.add_event("meta", "delivery", json.dumps(body))
    buyer = fake_meta.group_message_body("ok, rate kya diya?", group, frm="919800000001", name="NJT Buyer",
                                         user_id="IN.10000000000000000009")  # an NJT member of the group: a buyer
    store.add_event("meta", "inbound", json.dumps(buyer))
    stranger = dict(frm="919822222222", name="Invented Stranger", user_id="IN.10000000000000000033")  # on no list
    their_offer = fake_meta.group_message_body("Lenovo T480 i5 8th 8/256 5 pcs 15k", group, **stranger)
    their_question = fake_meta.group_message_body("aapko kya chahiye?", group, **stranger)
    for body in (their_offer, their_question):
        store.add_event("meta", "inbound", json.dumps(body))

    def jobs_run(approvals):  # a pass, as run_once makes one
        return jobs.Jobs(settings, store, channel, pipeline.Pipeline(settings, BrokenSheet(), llm=None)).run(
            approvals=approvals)

    assert not jobs_run(lambda: [])  # the sheet couldn't be read: who is who in the group isn't known
    assert store.count_pending() == 5 and not store.uncovered_inbound()  # the group's messages wait, none lost
    tabs = {"Traders": [], jobs.TRADER_GROUPS_TAB: [{
                "group_name": "Invented Laptops", "group_id": group, "trader": "Invented Traders",
                "trader_numbers": f"+{fake_meta.TRADER}, {fake_meta.TRADER_BSUID}", "njt_members": "+91 98000 00001"}],
            jobs.CONTROL.name: [], jobs.PENDING_REPLIES.name: [], jobs.LOTS: []}
    run = None

    def sheet():  # what run_once hands over: the sheet's rows, applied after the messages were read
        return jobs.apply_sheet(tabs, run.talk)

    run = jobs.Jobs(settings, store, channel, pipeline.Pipeline(settings, BrokenSheet(), llm=None))
    records = run.run(approvals=sheet)

    first = lambda b: b["entry"][0]["changes"][0]["value"]["messages"][0]  # noqa: E731
    ids = lambda *bodies: {first(b)["id"] for b in bodies}  # noqa: E731
    assert {r.message_id for r in records} == ids(with_phone, bsuid_only, their_offer, their_question), records
    assert all(r.outcome and r.tab for r in records)
    traders = {r.sender for r in records if r.message_id in ids(with_phone, bsuid_only)}
    assert traders == {"Invented Traders (group: Invented Laptops)"}, traders
    offer = next(r for r in records if r.message_id in ids(their_offer))
    assert (offer.outcome, offer.tab) == ("needs_human", ESCALATIONS) and "group_member_unlisted" in offer.flags
    assert "Invented Stranger (+919822222222" in offer.sender, offer.sender  # who to add, as the sheet shows them
    [row] = route([offer.model_dump()])[ESCALATIONS]
    assert row["suggested_next_step"].startswith("Add their number"), row
    question = next(r for r in records if r.message_id in ids(their_question))
    assert "group_member_unlisted" in question.flags
    [ask] = store.asks(f"group:{group}", ("needs_reply",))  # for a person, on Trader Questions
    assert ask["message_id"] == first(their_question)["id"]
    every = (OPEN, WINNING_PENDING, LOST_STATUS, ESCALATED, HUMAN, SUPERSEDED, CLOSED)
    filed = {o["record"]["message_id"] for o in store.offers(f"group:{group}", every)}
    assert filed and not filed & ids(their_offer, their_question), filed  # the trader's are filed, never theirs
    a, b = store.get_message(first(with_phone)["id"]), store.get_message(first(bsuid_only)["id"])
    assert a.chat_id == b.chat_id == f"group:{group}"
    assert (a.sender_phone, a.sender_id) == (f"+{fake_meta.TRADER}", fake_meta.TRADER_BSUID)
    assert (b.sender_phone, b.sender_id) == (None, fake_meta.TRADER_BSUID)
    kept = store.group_events()
    assert [e["type"] for e in kept] == ["group_create", "group_join_request_created", "group_participants_add"]
    assert kept[0]["group_id"] == group and kept[0]["details"]["invite_link"].startswith("https://chat.whatsapp.com/")
    said = store.get_message(first(buyer)["id"])  # a buyer's message: context for the chat, never an offer of theirs
    assert (said.direction, said.sender_role) == ("echo", "staff") and not store.has_records(said.message_id)
    assert not store.uncovered_inbound()
    store.close()


def test_parallel_reading_keeps_each_chat_apart(monkeypatch, tmp_path):
    """DEC-059: three traders' messages in one pass are read at once, each read seeing only its own chat's earlier
    messages; every message still gets its records, each carrying its own message's item, never another's."""
    import threading
    import time

    lock, running, peak, seen = threading.Lock(), [0], [0], {}

    def fake_extract(llm, message, context, per_call, asked=None, background=None):
        with lock:
            running[0] += 1
            peak[0] = max(peak[0], running[0])
        time.sleep(0.1)
        seen[message.message_id] = {m.chat_id for m in context}
        with lock:
            running[0] -= 1
        item = ExtractedItem(**{**ITEM, "model_raw": message.text.split()[1]})
        return SimpleNamespace(parsed=MessageExtraction(intent="new_offer", items=[item], asks=[]), from_cache=True,
                               model="stub", prompt_version="stub", usage=None)

    monkeypatch.setattr(pipeline, "extract", fake_extract)
    monkeypatch.setattr(jobs, "ROOT", tmp_path)
    settings = get_settings()
    channel = meta()
    store = Store(tmp_path / "live.db")
    sent = {}  # message id → (its chat, its model)
    for n, trader in enumerate(("919811111111", "919822222222", "919833333333")):
        for k in range(2):
            text = f"Dell {5400 + 10 * n + k} i5 8th 8/256 10 pcs 17.5k cash"
            body = fake_meta.inbound_body(text, frm=trader)
            sent[body["entry"][0]["changes"][0]["value"]["messages"][0]["id"]] = (trader, text.split()[1])
            store.add_event("meta", "inbound", json.dumps(body))
    records = jobs.Jobs(settings, store, channel, pipeline.Pipeline(settings, BrokenSheet(), llm=None)).run()

    assert peak[0] > 1, "read one at a time"
    assert {r.message_id for r in records} == set(sent) and not store.uncovered_inbound()
    models = {model for _, model in sent.values()}
    for r in records:
        chat, model = sent[r.message_id]
        assert model in r.item and not any(m in r.item for m in models - {model}), (r.message_id, r.item)
        assert seen[r.message_id] <= {chat}, (r.message_id, seen[r.message_id])  # its own chat only, if any
    store.close()


def test_an_answer_never_erases_the_offer(monkeypatch, tmp_path):
    """DEC-060 (25 Oct, the first live test): after several questions the offer had left the LLM's context, so the
    reading of "obviously per piece" came back nearly empty and replaced the whole offer, price included; the agent
    then asked for the price the trader had sent. An answer linked to an offer now only adds what it states: the
    offer keeps everything it had, whatever the reading misses."""
    from purchase_agent.njt.pricing import PriceResult

    blank = {k: None for k in ITEM} | dict(item_index=1, raw_span="obviously per piece", references_previous=True,
                                           device_type="unknown", working="unknown", condition_norm="unknown",
                                           price_kind="per_unit", gst_terms="unknown", llm_confidence="high")
    offer = {**ITEM, "model_raw": "Latitude 5480", "cpu_gen": 7, "price_text": "16k", "price_kind": "unknown",
             "gst_terms": "plus_gst", "qty": 20, "raw_span": "Dell Latitude 5480 i5 7th 8/256 14 inch 20 pcs 16k +gst"}
    readings = {"Dell Latitude 5480 i5 7th 8/256 14 inch 20 pcs 16k +gst": ("new_offer", offer),
                "obviously per piece": ("details_answer", blank)}  # the offer out of view: only what the answer says

    def fake_extract(llm, message, context, per_call, asked=None, background=None):
        intent, item = readings[message.text]
        return SimpleNamespace(parsed=MessageExtraction(intent=intent, items=[ExtractedItem(**item)], asks=[]),
                               from_cache=True, model="stub", prompt_version="stub", usage=None)

    class Unpriced:  # the pricing sheet's part isn't under test: every config "incomplete", nothing missing
        sheet_hash = "stub"

        def price(self, query):
            return PriceResult(status="incomplete")

    monkeypatch.setattr(pipeline, "extract", fake_extract)
    monkeypatch.setattr(jobs, "ROOT", tmp_path)
    settings = get_settings()
    channel = meta()
    store = Store(tmp_path / "live.db")
    pipe = pipeline.Pipeline(settings, Unpriced(), llm=None)
    for text in readings:
        store.add_event("meta", "inbound", json.dumps(fake_meta.inbound_body(text)))
        jobs.Jobs(settings, store, channel, pipe).run()

    latest = [o["record"] for o in store.offers(None, ("open",))]
    assert len(latest) == 1, latest
    r = latest[0]
    assert "5480" in r["item"] and r["qty"] == 20 and r["gst_terms"] == "plus_gst", r
    assert r["their_price_inr"] == 16000 and "price" not in r["missing"], r  # the 16k it said, per piece now
    assert "price_kind" not in r["missing"] and "details_carried_over" in r["flags"], r
    store.close()


def test_the_reply_goes_in_the_pass_that_read_the_message(monkeypatch, tmp_path):
    """DEC-068 (26 Oct): the quiet window was checked against the time the pass began, before reading took its
    seconds, so a complete message's reply waited for the next pass. It is checked after reading: a complete offer
    sent 25 s before the pass, read in six, gets its next message in that same pass (30 s of quiet since DEC-132)."""
    from datetime import datetime, timedelta

    from purchase_agent.njt.guardrails import _digits
    from purchase_agent.njt.pricing import PriceResult

    start = jobs.datetime.now(jobs.IST)

    class Clock(jobs.datetime):  # the pass begins at `start`; reading the message takes 6 s
        ticks = [start, start, start + timedelta(seconds=6)]

        @classmethod
        def now(cls, tz=None):
            return cls.ticks.pop(0) if len(cls.ticks) > 1 else cls.ticks[0]

    monkeypatch.setattr(pipeline, "extract", lambda llm, message, context, per_call, asked=None, background=None: SimpleNamespace(
        parsed=MessageExtraction(intent="new_offer", items=[ExtractedItem(**ITEM)], asks=[]), from_cache=True,
        model="stub", prompt_version="stub", usage=None))
    monkeypatch.setattr(jobs, "ROOT", tmp_path)
    monkeypatch.setattr(jobs, "datetime", Clock)
    settings = get_settings()
    chat = _digits(settings.channel["allowed_test_recipients"][0])  # drafts may be made for it
    channel = meta()
    store = Store(tmp_path / "live.db")
    body = fake_meta.inbound_body("Dell 5490 i5 8th 8/256 14 inch 10 pcs 17.5k cash", frm=chat,
                                     at=start - timedelta(seconds=25))
    store.add_event("meta", "inbound", json.dumps(body))
    run = jobs.Jobs(settings, store, channel,
                    pipeline.Pipeline(settings, SimpleNamespace(sheet_hash="stub", price=lambda q: PriceResult(status="incomplete")), llm=None))
    run.talk.traders = {chat: {"agent_enabled": "TRUE", "pilot": "TRUE"}}
    run.run()
    assert store.outgoing(("waiting", "blocked", "sent", "suggested"), chat), "the reply waited for another pass"
    store.close()


def test_the_sheet_is_read_alongside_the_message_and_still_before_any_send(monkeypatch, tmp_path):
    """DEC-070 (26 Oct): the sheet is read while the trader's message is read, not before it. The kill switch
    and the Traders tab still come before anything is sent; a sheet read that failed sends nothing, and the message
    is recorded all the same."""
    from datetime import timedelta

    from purchase_agent.njt import conversation
    from purchase_agent.njt.guardrails import _digits
    from purchase_agent.njt.pricing import PriceResult

    order = []

    def read(llm, message, context, per_call, asked=None, background=None):
        order.append("read")
        return SimpleNamespace(parsed=MessageExtraction(intent="new_offer", items=[ExtractedItem(**ITEM)], asks=[]),
                               from_cache=True, model="stub", prompt_version="stub", usage=None)

    class Channel(MetaCloud):
        def send_text(self, phone, text, client_id=None, reply_to=None):
            order.append("send")
            return f"wamid.{client_id}"

    monkeypatch.setattr(pipeline, "extract", read)
    monkeypatch.setattr(jobs, "ROOT", tmp_path)
    monkeypatch.setattr(conversation, "get_secrets", lambda: SimpleNamespace(agent_sending_enabled=True))
    settings = get_settings()
    chat = _digits(settings.channel["allowed_test_recipients"][0])
    for worked in (True, False):
        order.clear()
        store = Store(tmp_path / f"live-{worked}.db")
        body = fake_meta.inbound_body("Dell 5490 i5 8th 8/256 14 inch 10 pcs 17.5k cash", frm=chat,
                                         at=jobs.datetime.now(jobs.IST) - timedelta(seconds=40))
        store.add_event("meta", "inbound", json.dumps(body))
        run = jobs.Jobs(settings, store, meta(Channel),
                        pipeline.Pipeline(settings, SimpleNamespace(sheet_hash="stub", price=lambda q: PriceResult(status="incomplete")), llm=None))

        def sheet():  # what run_once hands over: waits for the read running alongside, then applies it
            order.append("sheet")
            if worked:
                run.talk.traders = {chat: {"agent_enabled": "TRUE", "pilot": "TRUE"}}
                run.talk.sending_enabled = run.talk.sheet_read = True
            return []

        records = run.run(approvals=sheet)
        assert records and not store.uncovered_inbound()
        assert order[:2] == ["read", "sheet"] and ("send" in order) == worked, (worked, order)  # a greeting, then the ask
        store.close()


def test_no_reply_while_the_traders_next_message_is_being_read(monkeypatch, tmp_path):
    """DEC-072 (26 Oct): "14k per piece", then "with gst" 4 s later, which came in while the first was read.
    The agent drafted a counter for the first and cancelled it once it read the second. A chat whose newer message
    came in during the pass gets nothing until it is read: the next pass reads it, then answers."""
    from datetime import timedelta

    from purchase_agent.njt import conversation
    from purchase_agent.njt.conversation import EVERY_SEND
    from purchase_agent.njt.guardrails import _digits
    from purchase_agent.njt.pricing import PriceResult

    settings = get_settings()
    chat = _digits(settings.channel["allowed_test_recipients"][0])
    store = Store(tmp_path / "live.db")
    at = jobs.datetime.now(jobs.IST) - timedelta(seconds=40)
    first = fake_meta.inbound_body("Dell 5490 i5 8th 8/256 14 inch 10 pcs 17.5k", frm=chat, at=at)
    store.add_event("meta", "inbound", json.dumps(first))
    later = [fake_meta.inbound_body("cash", frm=chat, at=at + timedelta(seconds=4))]

    def read(llm, message, context, per_call, asked=None, background=None):
        while later:  # the trader's next message reaches the webhook while this one is read
            store.add_event("meta", "inbound", json.dumps(later.pop()))
        return SimpleNamespace(parsed=MessageExtraction(intent="new_offer", items=[ExtractedItem(**ITEM)], asks=[]),
                               from_cache=True, model="stub", prompt_version="stub", usage=None)

    monkeypatch.setattr(pipeline, "extract", read)
    monkeypatch.setattr(jobs, "ROOT", tmp_path)
    monkeypatch.setattr(conversation, "get_secrets", lambda: SimpleNamespace(agent_sending_enabled=True))
    channel = meta()

    def one_pass():
        run = jobs.Jobs(settings, store, channel, pipeline.Pipeline(
            settings, SimpleNamespace(sheet_hash="stub", price=lambda q: PriceResult(status="incomplete")), llm=None))
        run.talk.traders = {chat: {"agent_enabled": "TRUE", "pilot": "TRUE"}}
        return run.run()

    assert one_pass() and not store.outgoing(EVERY_SEND, chat), "answered before reading the next message"
    one_pass()
    assert store.outgoing(EVERY_SEND, chat) and not store.uncovered_inbound(), "no reply once it was read"
    store.close()


def test_stock_lists_get_records(monkeypatch, tmp_path):
    """Stock lists sent as files (spec §13): each row an item with its page or row, plus the file's own record;
    an offer in the caption kept too. A list with no offers, one too long, one that can't be opened, one with a
    price for the whole list, a part whose reading fails and a list no part of which could be read each still
    leave records, routed to Escalations. A list next to an export is read only when asked (export_files)."""
    from openpyxl import Workbook
    from pypdf import PdfWriter

    def pdf(name, pages):
        w = PdfWriter()
        for _ in range(pages):
            w.add_blank_page(595, 842)
        with (tmp_path / name).open("wb") as f:
            w.write(f)

    pdf("list.pdf", 3)  # read 2 pages at a time: pages 1-2 read, page 3 fails
    pdf("empty.pdf", 1)
    pdf("allfail.pdf", 1)
    pdf("invoice.pdf", 1)
    pdf("lot.pdf", 1)
    pdf("long.pdf", 6)
    (tmp_path / "broken.pdf").write_bytes(b"%PDF-1.4 not really")
    wb = Workbook()
    for row in (["Model", "CPU", "Qty", "Rate"], ["5490", "i5 8th", 10, 17500], ["840 G5", "i5 8th", 5, 16800]):
        wb.active.append(row)
    wb.save(tmp_path / "list.xlsx")
    wb = Workbook()  # NJT's workbook: the trader's original is the sheet named SRC, one row per laptop
    wb.active.title = "Quote"
    wb.active.append(["NJT quote", "not to be read"])
    src = wb.create_sheet("Trader SRC")
    for row in (["Serial No", "Model", "CPU", "RAM"], ["5CG0000AA1", "840 G5", "i5 8th", 8], ["5CG0000AA2", "840 G5", "i5 8th", 8],
                ["5CG0000AA3", "840 G5", "i5 8th", 8], ["5CG0000AA4", "T480", "i5 8th", 8], ["5CG0000AA5", "T480", "i5 8th", 8]):
        src.append(row)
    wb.save(tmp_path / "units.xlsx")

    def fake_extract_document(llm, message, chunk, context, model=None, max_output_tokens=None):
        if chunk.label == "pages 3-3" or message.message_id == "allfail":
            raise RuntimeError("API down")
        if message.message_id == "invoice":
            return SimpleNamespace(parsed=DocumentExtraction(document_kind="invoice", items=[], list_price_text=None,
                                                             no_items_reason="a tax invoice"),
                                   from_cache=True, model="stub", usage=None)
        if message.message_id == "empty":
            return SimpleNamespace(parsed=DocumentExtraction(document_kind="other", items=[], list_price_text=None, no_items_reason="a profile"),
                                   from_cache=True, model="stub", usage=None)
        sheet = "sheet" in chunk.label
        rows = [(None, 2), (None, 3)] if sheet else [(1, None), (2, None), (5, None)]  # page 5 isn't in this part
        if message.message_id == "units":  # the merged lines: rows 2-4 and 5-6
            assert chunk.label.startswith("sheet Trader SRC") and "5CG" not in chunk.text, chunk.text
            rows = [(None, 2), (None, 5)]
        qty = None if message.message_id == "units" else ITEM["qty"]
        items = [DocumentItem(**{**ITEM, "item_index": i, "page": page, "row": row, "qty": qty})
                 for i, (page, row) in enumerate(rows)]
        return SimpleNamespace(parsed=DocumentExtraction(document_kind="stock_list", items=items, no_items_reason=None,
                                                         list_price_text="3.5 lakh full lot" if message.message_id == "lot" else None),
                               from_cache=True, model="stub", usage=None)

    monkeypatch.setattr(pipeline, "extract_document", fake_extract_document)
    monkeypatch.setattr(pipeline, "extract", lambda llm, message, context, per_call, asked=None, background=None: SimpleNamespace(
        parsed=MessageExtraction(intent="new_offer", items=[ExtractedItem(**ITEM)], asks=[]), from_cache=True,
        model="stub", prompt_version="stub", usage=None))  # the caption, read on its own
    base = get_settings()
    settings = base.model_copy(update={"documents": {**base.documents, "pdf_enabled": True, "xlsx_enabled": True,
                                                     "pages_per_call": 2, "rows_per_call": 50, "max_pages": 5},
                                       "lots": {"quotation_dir": str(tmp_path / "quotations")}})
    pipe = pipeline.Pipeline(settings, BrokenSheet(), llm=None, export_files=True)
    m = _messages()[0]
    files = {"list": ("list.pdf", "pdf"), "empty": ("empty.pdf", "pdf"), "long": ("long.pdf", "pdf"),
             "broken": ("broken.pdf", "pdf"), "sheet": ("list.xlsx", "spreadsheet"), "allfail": ("allfail.pdf", "pdf"),
             "lot": ("lot.pdf", "pdf"), "caption": ("list.xlsx", "spreadsheet"), "units": ("units.xlsx", "spreadsheet"), "invoice": ("invoice.pdf", "pdf")}
    out = {}
    for message_id, (name, kind) in files.items():
        msg = m.model_copy(update={"message_id": message_id, "text": "5490 i5 8th 10 pcs 17.5" if message_id == "caption" else "",
                                   "msg_type": "document", "attachment_kind": kind, "media_ref": str(tmp_path / name)})
        out[message_id] = pipe.process(msg, [])
        assert out[message_id] and all(r.message_id == message_id and r.outcome and r.tab for r in out[message_id])
    unread = pipeline.Pipeline(settings, BrokenSheet(), llm=None).process(msg, [])  # an export's list, not asked for

    def own(message_id):
        return next(r for r in out[message_id] if r.record_id.endswith("-att"))

    listed = [r for r in out["list"] if r.item_index is not None]
    assert (own("list").status, own("list").tab) == ("lot_quoted", "Lots")  # a stock list is one lot (DEC-091)
    assert listed and all(r.lot_id == own("list").record_id for r in listed)
    assert [r.page for r in listed] == [1, 2, None] and all(r.attachment_kind == "pdf" for r in listed), listed
    assert any(r.status == "needs_human" and "pages 3-3" in r.reason for r in out["list"])  # the failed part
    assert (own("empty").status, own("empty").tab) == ("pdf_no_items", "Escalations")
    assert (own("invoice").status, own("invoice").tab) == ("document_not_offer", "Offers Log")  # DEC-048
    assert (own("long").status, own("long").tab) == ("document_too_large", "Escalations")
    assert (own("broken").status, own("broken").tab) == ("document_unreadable", "Escalations")
    assert [(r.status, r.tab) for r in out["allfail"]] == [("attachment_linked", "Escalations")]
    assert (own("lot").status, own("lot").tab) == ("lot_quoted", "Lots") and own("lot").lot["list_price"] == "3.5 lakh full lot"
    assert [r.row for r in out["sheet"] if r.item_index is not None] == [2, 3]
    caption = [r for r in out["caption"] if r.item_index is not None and not r.attachment_kind]
    assert len(caption) == 1 and "caption_with_list" in caption[0].flags  # the caption's own offer, kept
    assert [r.status for r in unread if r.record_id.endswith("-att")] == ["attachment_linked"]
    units = [r for r in out["units"] if r.item_index is not None]  # one item per distinct laptop, its count the qty
    assert [(r.row, r.qty) for r in units] == [(2, 3), (5, 2)] and all("identical_rows_merged" in r.flags for r in units)
    assert own("units").lot["units"] == 5 and (tmp_path / "quotations" / own("units").lot["quotation"]).exists()


def test_a_stock_list_sent_as_an_image_is_read_as_a_lot(monkeypatch, tmp_path):
    """DEC-121: a stock list sent as a picture (a screenshot of a table) is read like a file: one lot, its rows in
    the quotation. A photo of the laptops themselves has no rows: stored and linked for a person, as every photo was
    before. Switched off, no image is read. Invented images only (a header and a few bytes)."""
    (tmp_path / "list.png").write_bytes(b"\x89PNG\r\n\x1a\n" + b"invented")
    (tmp_path / "laptops.jpg").write_bytes(b"\xff\xd8\xff\xe0" + b"invented")
    sent = []

    def read(llm, message, chunk, context, model=None, max_output_tokens=None):
        sent.append((message.message_id, chunk.file[2] if chunk.file else None))
        items = [] if message.message_id == "laptops" else [
            DocumentItem(**{**ITEM, "item_index": i, "page": None, "row": None, "brand": "HP", "model_raw": model, "qty": qty})
            for i, (model, qty) in enumerate([("840 G6", 30), ("840 G7", 12)])]
        return SimpleNamespace(parsed=DocumentExtraction(document_kind="stock_list" if items else "other", items=items,
                                                         list_price_text=None,
                                                         no_items_reason=None if items else "a photo of laptops"),
                               from_cache=True, model="stub", usage=None)

    monkeypatch.setattr(pipeline, "extract_document", read)
    base = get_settings()
    m = _messages()[0]

    def run(enabled):
        settings = base.model_copy(update={"documents": {**base.documents, "image_enabled": enabled},
                                           "lots": {"quotation_dir": str(tmp_path / "quotations")}})
        pipe = pipeline.Pipeline(settings, BrokenSheet(), llm=None, export_files=True)
        return {mid: pipe.process(m.model_copy(update={"message_id": mid, "text": "", "msg_type": "image",
                                                        "attachment_kind": "photo", "media_ref": str(tmp_path / name)}), [])
                for mid, name in (("list", "list.png"), ("laptops", "laptops.jpg"))}

    out = run(True)
    own = next(r for r in out["list"] if r.record_id.endswith("-att"))
    rows = [r for r in out["list"] if r.item_index is not None]
    assert (own.status, own.tab) == ("lot_quoted", "Lots") and own.lot["units"] == 42, own
    assert len(rows) == 2 and all(r.lot_id == own.record_id and r.attachment_kind == "photo" for r in rows)
    assert (tmp_path / "quotations" / own.lot["quotation"]).exists()
    assert [(r.status, r.tab) for r in out["laptops"]] == [("attachment_linked", "Escalations")]  # as before
    assert "a photo of laptops" in out["laptops"][0].reason  # what the reader saw, for the person (DEC-152)
    assert sent == [("list", "image/png"), ("laptops", "image/jpeg")]  # each image read once, as an image
    sent.clear()
    off = run(False)
    assert not sent and all([(r.status, r.tab) for r in rs] == [("attachment_linked", "Escalations")] for rs in off.values())
    assert off["laptops"][0].reason == "a photo, not read"  # in words, not just "photo" (DEC-152)


def test_every_unit_of_a_list_is_in_its_quotation(monkeypatch, tmp_path):
    """DEC-111: the reader returned only a list's laptops and desktops,
    and the monitors, switches and printers were left out of the quotation, the Lots row saying "check it". Every
    line sent to the reader is in the quotation, as NJT's lot-quotation skill keeps every unit: a line the reader
    didn't return has no price and says so, for a person to price by hand. Invented rows only."""
    from openpyxl import Workbook

    from purchase_agent.njt.extract import ColumnOf, FileLayout, SheetLayout

    wb = Workbook()
    wb.active.title = "Stock List"
    rows = [["Sl No", "Asset type", "Serial No", "Model Name", "Processor"]]
    rows += [[n, "Laptop", f"SNL{n:04d}", "Latitude 5490", "i5 8th"] for n in range(1, 6)]
    rows += [[n, "Monitors", f"SNM{n:04d}", "-", "-"] for n in range(6, 9)]
    rows += [[n, "Switch", f"SNS{n:04d}", "-", "-"] for n in range(9, 11)]
    for row in rows:
        wb.active.append(row)
    wb.save(tmp_path / "assets.xlsx")
    roles = ["detail", "device_type", "unit_id", "model", "processor"]
    layout = FileLayout(sheets=[SheetLayout(sheet="Stock List", kind="stock_list", header_row=1,
                                            columns=[ColumnOf(column=j, role=r) for j, r in enumerate(roles, start=1)])])
    monkeypatch.setattr(pipeline, "read_layout", lambda llm, m, preview: SimpleNamespace(
        parsed=layout, from_cache=True, usage=None))

    def read(llm, message, chunk, context, model=None, max_output_tokens=None):  # the laptops only, as the model did
        laptop = next(int(line.split(":")[0].split()[1]) for line in chunk.text.splitlines() if "Latitude" in line)
        item = DocumentItem(**{**ITEM, "item_index": 0, "page": None, "row": laptop, "qty": None, "model_raw": "Latitude 5490"})
        return SimpleNamespace(parsed=DocumentExtraction(document_kind="stock_list", items=[item], list_price_text=None,
                                                         no_items_reason=None), from_cache=True, model="stub", usage=None)

    monkeypatch.setattr(pipeline, "extract_document", read)
    base = get_settings()
    settings = base.model_copy(update={"documents": {**base.documents, "xlsx_enabled": True},
                                       "lots": {"quotation_dir": str(tmp_path / "quotations")}})
    pipe = pipeline.Pipeline(settings, BrokenSheet(), llm=object(), export_files=True)
    msg = _messages()[0].model_copy(update={"message_id": "assets", "text": "", "msg_type": "document",
                                            "attachment_kind": "spreadsheet", "media_ref": str(tmp_path / "assets.xlsx")})
    out = pipe.process(msg, [])
    lot = next(r for r in out if r.record_id.endswith("-att")).lot
    assert (lot["units"], lot["expected_units"], lot["units_match_file"]) == (10, 10, True), lot
    assert lot["units_not_read"] == 5
    unread = [r for r in out if r.lot_id and r.status == "not_read"]
    assert sorted(r.qty for r in unread) == [2, 3] and all("price by hand" in r.reason for r in unread)
    assert any("Monitors" in r.item for r in unread), [r.item for r in unread]
    from purchase_agent.njt.decide import route

    row = route([r.model_dump() for r in out])["Lots"][0]
    assert "5 units not read as laptops or desktops" in row["status"] and "check it" not in row["status"], row["status"]


def test_a_lists_inspection_sheet_is_joined_by_serial(monkeypatch, tmp_path):
    """DEC-114 (a list with a QC tab of the same units, all priced at the base config, working, whatever the QC
    found): as NJT's lot-quotation skill does ("Join on serial. Inspection wins where it exists"), each unit's
    inspection values go with its row: RAM, storage and working as found are read and split the units into their own
    lines; the inspection's notes are in the quotation's Details, and a unit not inspected says so. Invented rows."""
    from openpyxl import Workbook, load_workbook

    from purchase_agent.njt.extract import ColumnOf, FileLayout, SheetLayout

    wb = Workbook()
    wb.active.title = "Stock List"
    for row in [["Sl No", "Asset type", "Serial No", "Model Name", "Processor"],
                *[[n, "Laptop", f"SN0000{n}", "Latitude 5490", "i5 8th"] for n in range(1, 5)]]:
        wb.active.append(row)
    qc = wb.create_sheet("QC")
    for row in [["Model", "RAM", "SSD/HDD", "Condition", "Body A", "Serial No."],
                ["5490", "8GB", "256GB", "Working", "A", "SN00001"], ["5490", "8GB", "512GB", "Working", "B", "SN00002"],
                ["5490", "NO RAM", "256GB", "Not working", "C", "SN00003"]]:  # SN00004 not inspected
        qc.append(row)
    wb.save(tmp_path / "qc.xlsx")
    layout = FileLayout(sheets=[
        SheetLayout(sheet="Stock List", kind="stock_list", header_row=1, columns=[
            ColumnOf(column=j, role=r) for j, r in enumerate(["unit_id", "device_type", "unit_id", "model", "processor"], 1)]),  # "Sl No" read as an id too, as the real layout did
        SheetLayout(sheet="QC", kind="inspection_report", header_row=1, columns=[
            ColumnOf(column=j, role=r) for j, r in enumerate(["model", "ram", "storage", "working", "detail", "unit_id"], 1)])])
    monkeypatch.setattr(pipeline, "read_layout", lambda llm, m, preview: SimpleNamespace(parsed=layout, from_cache=True, usage=None))
    sent = []

    def read(llm, message, chunk, context, model=None, max_output_tokens=None):  # every line sent, as a reader would
        sent.append(chunk.text)
        rows = [int(line.split(":")[0].split()[1]) for line in chunk.text.split("ROWS:\n")[1].splitlines()[1:]]
        items = [DocumentItem(**{**ITEM, "item_index": i, "page": None, "row": r, "qty": None}) for i, r in enumerate(rows)]
        return SimpleNamespace(parsed=DocumentExtraction(document_kind="stock_list", items=items, list_price_text=None,
                                                         no_items_reason=None), from_cache=True, model="stub", usage=None)

    monkeypatch.setattr(pipeline, "extract_document", read)
    base = get_settings()
    settings = base.model_copy(update={"documents": {**base.documents, "xlsx_enabled": True},
                                       "lots": {"quotation_dir": str(tmp_path / "quotations")}})
    pipe = pipeline.Pipeline(settings, BrokenSheet(), llm=object(), export_files=True)
    msg = _messages()[0].model_copy(update={"message_id": "qc", "text": "", "msg_type": "document",
                                            "attachment_kind": "spreadsheet", "media_ref": str(tmp_path / "qc.xlsx")})
    out = pipe.process(msg, [])
    assert all(w in sent[0] for w in ("512GB", "NO RAM", "Not working")), sent[0]  # the inspection's values are read
    rows = [r for r in out if r.lot_id]
    assert sorted(len(r.units) for r in rows) == [1, 1, 1, 1], [(r.row, r.units) for r in rows]  # found apart: 4 lines
    lot = next(r for r in out if r.record_id.endswith("-att")).lot
    assert lot["units"] == 4 and lot["units_match_file"]
    details = load_workbook(tmp_path / "quotations" / lot["quotation"])["Details"]
    values = [[c for c in r if c is not None] for r in details.iter_rows(values_only=True)]
    assert any("Body A" in str(v) for v in values[0]) and {"A", "B", "C"} <= {c for r in values[1:] for c in r}, values
    assert any("not inspected" in r for r in values[1:]), values
    src = load_workbook(tmp_path / "quotations" / lot["quotation"])["SRC - Stock List"]
    assert not any("512GB" in str(c) for r in src.iter_rows(values_only=True) for c in r)  # the seller's sheet as it was


def _list_file(tmp_path, monkeypatch, sheet_rows, layout_roles, items_for_row, name="list.xlsx", qc=None):
    """A spreadsheet read through the pipeline's own file reader, with the layout and the reading stubbed: each sheet
    row's items as items_for_row gives them. Returns (records, the text sent to the reader)."""
    from openpyxl import Workbook

    from purchase_agent.njt.extract import ColumnOf, FileLayout, SheetLayout

    wb = Workbook()
    wb.active.title = "List"
    for row in sheet_rows:
        wb.active.append(row)
    sheets = [SheetLayout(sheet="List", kind="stock_list", header_row=1,
                          columns=[ColumnOf(column=j, role=r) for j, r in enumerate(layout_roles, 1)])]
    if qc:
        ws = wb.create_sheet("QC")
        for row in qc[0]:
            ws.append(row)
        sheets.append(SheetLayout(sheet="QC", kind="inspection_report", header_row=1,
                                  columns=[ColumnOf(column=j, role=r) for j, r in enumerate(qc[1], 1)]))
    wb.save(tmp_path / name)
    monkeypatch.setattr(pipeline, "read_layout", lambda llm, m, preview: SimpleNamespace(
        parsed=FileLayout(sheets=sheets), from_cache=True, usage=None))
    sent = []

    def read(llm, message, chunk, context, model=None, max_output_tokens=None):
        sent.append(chunk.text)
        rows = [int(line.split(":")[0].split()[1]) for line in chunk.text.split("ROWS:\n")[1].splitlines()[1:]]
        items = [DocumentItem(**{**ITEM, "item_index": i, "page": None, "row": r, **it})
                 for r in rows for i, it in enumerate(items_for_row(r))]
        return SimpleNamespace(parsed=DocumentExtraction(document_kind="stock_list", items=items, list_price_text=None,
                                                         no_items_reason=None), from_cache=True, model="stub", usage=None)

    monkeypatch.setattr(pipeline, "extract_document", read)
    base = get_settings()
    settings = base.model_copy(update={"documents": {**base.documents, "xlsx_enabled": True},
                                       "lots": {"quotation_dir": str(tmp_path / "quotations")}})
    pipe = pipeline.Pipeline(settings, BrokenSheet(), llm=object(), export_files=True)
    msg = _messages()[0].model_copy(update={"message_id": "list", "text": "", "msg_type": "document",
                                            "attachment_kind": "spreadsheet", "media_ref": str(tmp_path / name)})
    return pipe.process(msg, []), sent


def test_a_list_row_with_alternatives_is_one_line_its_quantity_once(monkeypatch, tmp_path):
    """DEC-220 (F2; a "Working Laptops" sheet, 29 Nov: "i3/i5, 10th/11th" read as every combination, each with the
    row's whole quantity, 1,419 units for 1,091): one line, its quantity once, the lower option, flagged; a row of one
    item is as read. Invented rows."""
    alts = {2: [("i7", 7), ("i7", 8)], 3: [("i3", 10), ("i3", 11), ("i5", 10), ("i5", 11)], 4: [("i5", 8)]}
    qty = {2: 38, 3: 18, 4: 5}
    out, _ = _list_file(tmp_path, monkeypatch,
                        [["Brand", "Model", "Processor", "Gen", "Qty"], ["Lenovo", "X1 Carbon", "i7", "7th/8th", 38],
                         ["HP", "250 G8", "i3/i5", "10th/11th", 18], ["Dell", "5490", "i5", "8th", 5]],
                        ["brand", "model", "processor", "generation", "quantity"],
                        lambda r: [{"cpu_tier": t, "cpu_gen": g, "qty": qty[r], "raw_span": f"row {r}", "model_raw": f"m{r}"}
                                   for t, g in alts.get(r, [])])
    rows = sorted((r for r in out if r.lot_id), key=lambda r: r.row)
    assert [(r.row, r.qty, r.extracted["cpu_tier"], r.extracted["cpu_gen"]) for r in rows] == [
        (2, 38, "i7", 7), (3, 18, "i3", 10), (4, 5, "i5", 8)], [(r.row, r.qty, r.extracted) for r in rows]
    assert ["row_alternatives_lower" in r.flags for r in rows] == [True, True, False], [r.flags for r in rows]
    lot = next(r for r in out if r.record_id.endswith("-att")).lot
    assert lot["units"] == 61, lot


def test_an_inspection_sheets_processor_wins_too(monkeypatch, tmp_path):
    """DEC-220 (F4; 15 inspected units kept the processor NJT's model table guessed): the inspection's processor goes
    with its unit, as its RAM and storage do (NJT's skill: "inspection wins where it exists"). Invented rows."""
    _, sent = _list_file(tmp_path, monkeypatch,
                         [["Serial No", "Model"], ["SN00001", "Latitude 3440"], ["SN00002", "Latitude 3440"]],
                         ["unit_id", "model"], lambda r: [{"raw_span": f"row {r}"}],
                         qc=([["Serial", "Processor", "RAM"], ["SN00001", "I5/4", "8GB"]], ["unit_id", "processor", "ram"]))
    assert "I5/4" in sent[0] and "8GB" in sent[0], sent[0]


def test_a_row_that_doesnt_say_takes_its_lists_device(monkeypatch, tmp_path):
    """DEC-220 (F3; a picture of barebone desktops with misspelt models, "VARITON M4660G", priced as laptops): a row
    whose words don't tell laptop or desktop takes what most of the list's rows that do tell are (two thirds), flagged
    assumed; a list with no such majority keeps the laptop. Invented rows."""
    models = {2: "OptiPlex 3020", 3: "ProDesk 600 G1", 4: "OptiPlex 7010", 5: "Variton M4660G"}
    out, _ = _list_file(tmp_path, monkeypatch, [["Model", "Processor"], *[[m, "i3"] for m in models.values()]],
                        ["model", "processor"],
                        lambda r: [{"model_raw": models[r], "brand": None, "device_type": "unknown", "raw_span": models[r]}])
    rows = {r.extracted["model_raw"]: r for r in out if r.lot_id}
    assert rows["Variton M4660G"].extracted["device_type"] == "desktop", rows["Variton M4660G"].extracted
    assert "device_type_assumed" in rows["Variton M4660G"].flags


def test_a_list_row_naming_a_server_is_priced_by_hand_and_the_written_maker_wins(monkeypatch, tmp_path):
    """DEC-221 (29 Nov eval: 6 "Server" rows read as laptops; a "DELL VASTRO 3669" row in an "HP" maker column kept HP):
    a row naming a server, a switch, a printer (and no computer), read with no device, is a line for a person to price,
    never an item; the maker written just before the model wins over the maker column. Invented rows."""
    rows = {2: ("Server", None, "Server | - | -"), 3: ("VOSTRO 3669", "HP", "HP | DELL VOSTRO 3669 | i3 7th"),
            4: ("Latitude 5490", "Dell", "Dell | Latitude 5490 | i5 8th")}
    out, _ = _list_file(tmp_path, monkeypatch,
                        [["Make", "Model", "Processor"], ["", "Server", ""], ["HP", "DELL VOSTRO 3669", "i3 7th"],
                         ["Dell", "Latitude 5490", "i5 8th"]],
                        ["brand", "model", "processor"],
                        lambda r: [{"model_raw": rows[r][0], "brand": rows[r][1], "raw_span": rows[r][2],
                                    "device_type": "unknown" if r == 2 else "laptop"}])
    lines = {r.extracted["model_raw"]: r for r in out if r.lot_id and r.item_index is not None and r.status != "not_read"}
    assert set(lines) == {"VOSTRO 3669", "Latitude 5490"}, set(lines)  # the server: no item
    assert any(r.status == "not_read" and r.row == 2 for r in out if r.lot_id), [(r.status, r.row) for r in out]
    assert lines["VOSTRO 3669"].extracted["brand"] == "Dell" and "brand_from_model_words" in lines["VOSTRO 3669"].flags
    assert lines["Latitude 5490"].extracted["brand"] == "Dell" and "brand_from_model_words" not in lines["Latitude 5490"].flags


def test_the_metrics_report_reads_the_daily_tables(tmp_path):
    """DEC-221 (the logging design's metrics: reply time, AI cost per message and per deal, time to settle, how often a
    person stepped in), from the daily tables for a date range; a thread counted once, as it last stood. Invented
    rows."""
    import gzip
    from datetime import date

    from purchase_agent.njt import metrics

    def table(name, day, rows):
        f = tmp_path / name / f"date={day}" / "part-0.jsonl.gz"
        f.parent.mkdir(parents=True, exist_ok=True)
        with gzip.open(f, "wt", encoding="utf-8") as fh:
            fh.write("\n".join(json.dumps(r) for r in rows))

    table("messages", "2026-11-25", [{"direction": "inbound", "sender_role": "trader", "agent_reply_seconds": s}
                                     for s in (30, 40, 50, 600)] + [{"direction": "outbound", "sender_role": "agent"}])
    table("llm_usage", "2026-11-25", [{"status": "ok", "cost_usd": 0.01, "input_tokens": 100, "output_tokens": 10,
                                       "purpose": "extract"} for _ in range(4)] + [{"cost_usd": 9, "cache_hit": True}])
    table("negotiations", "2026-11-25", [{"thread_id": "t1", "status": "open", "hours": 1, "started_at": "a"},
                                         {"thread_id": "t2", "status": "escalated", "hours": 2, "started_at": "a"}])
    table("negotiations", "2026-11-26", [{"thread_id": "t1", "status": "winning_pending_confirmation", "hours": 20,
                                          "started_at": "a", "ended_at": "b"}])
    table("conversations", "2026-11-25", [{"agent_only": True}, {"agent_only": True}, {"agent_only": False}])
    table("daily_metrics", "2026-11-25", [{"messages_in": 4, "traders_active": 2, "coverage": 1.0}])
    text = metrics.report(tmp_path, date(2026, 11, 25), date(2026, 11, 26))
    assert "median 45 s" in text and "Within a minute: 3 of 4 (75%)" in text, text
    assert "$0.04 in all" in text and "Per trader message: $0.010" in text and "Per offer thread: $0.020" in text, text
    assert "Winning: 20.0 h (1 threads)" in text and "to a person: 1 of 2 (50%)" in text, text
    assert "2 of 3 (67%)" in text, text


def test_a_large_register_loses_no_unit(tmp_path):
    """DEC-091: an inspection register of 2,000 units, every row different because of serials, tags and cosmetic
    notes, is grouped on the device's own columns into a few lines; every unit is in exactly one line, and the
    quotation's Details holds every unit once. Invented rows only."""
    from openpyxl import load_workbook

    from purchase_agent.core import documents
    from purchase_agent.core.documents import Line
    from purchase_agent.njt import lot_workbook, lots
    from purchase_agent.njt.extract import ColumnOf, FileLayout, SheetLayout

    header = ["Tag No", "Grade", "Serial No", "Make", "Model", "CPU", "Generation", "RAM Capacity", "SSD Capacity",
              "Screen Size", "Panel", "Hinge", "Status", "Remarks"]
    models = [("Dell", "Latitude 5490", "i5", "8"), ("HP", "EliteBook 840 G5", "i5", "8"), ("Lenovo", "T480", "i7", "8"),
              ("Dell", "Latitude 7400", "i5", "8"), ("HP", "ProBook 440 G7", "i3", "10"), ("Lenovo", "L490", "i5", "8")]
    raw = [Line(1, ["Lot 999 register (invented)"]), Line(2, header)]
    for n in range(2000):
        make, model, cpu, gen = models[n % 6]
        raw.append(Line(n + 3, [f"T{n:05d}", "ABC"[n % 3], f"SN{n:07d}X", make, model, cpu, gen, "8GB", "256GB", "14",
                                f"scratch {n % 7}", f"hinge {n % 11}", "Working" if n % 5 else "Dead", f"note {n}"]))
    raw.append(Line(2003, ["", "", "", "", "", "", "", "", "", "", "", "", "", "Total 2000"]))
    roles = ["unit_id", "grade", "unit_id", "brand", "model", "processor", "generation", "ram", "storage", "screen",
             "detail", "detail", "working", "detail"]
    layout = FileLayout(sheets=[SheetLayout(sheet="Register", kind="inspection_report", header_row=2,
                                            columns=[ColumnOf(column=j, role=r) for j, r in enumerate(roles, start=1)])])
    g = lots.grouping(layout, {"Register": raw})["Register"]
    lines = [line for line in documents.group(raw, g) if line.members]
    units = sorted(row for line in lines for row in line.members)
    assert units == list(range(3, 2003)) and sum(line.count for line in lines) == 2000  # each unit once, none lost
    assert len(lines) <= 6 * 3 * 2 and all("SN" not in c and "scratch" not in c for line in lines for c in line.cells)

    records = [dict(record_id=f"m-d{n}", item_index=n, qty=line.count, units=line.members, sheet="Register",
                    labels={"type": "Laptop", "processor": line.cells[4]}, quote_as_is_inr=10000.0,
                    quote_grade_a_inr=12000.0, status="priced", flags="", item=line.cells[3], demand_match="none",
                    extracted={"brand": line.cells[2], "model_raw": line.cells[3], "condition_raw": line.cells[1],
                               "raw_span": " ".join(line.cells)})
               for n, line in enumerate(lines, start=1)]
    q = lots.quote_lines(records)
    totals = lots.summary(q, 1.09, expected_units=2000)
    assert totals["units"] == 2000 and totals["units_match_file"]
    path = lot_workbook.write(tmp_path / "q.xlsx", title="invented", lines=q, totals=totals, cash_factor=1.09,
                              raw={"Register": raw}, layout=layout, basis=[("Pricing", "invented")])
    wb = load_workbook(path)
    details = [r for r in wb["Details"].iter_rows(min_row=2, values_only=True) if r[1]]
    assert sorted(r[1] for r in details) == list(range(3, 2003))  # Details: every unit once
    assert {r[4] for r in details} >= {"T00000", "T01999"}  # with its own tag, as the seller wrote it
    assert wb["SRC - Register"].max_row == 2003  # the seller's sheet kept whole

    # several device sheets hold different units in NJT's real files: all are read; only an inspection sheet whose
    # tags repeat a list's (the same units) is read once
    cols = [ColumnOf(column=1, role="unit_id"), ColumnOf(column=2, role="model"), ColumnOf(column=3, role="processor")]
    same = [Line(1, ["Tag No", "Model", "CPU"]), *[Line(n + 2, [f"TAG{n:04d}", "T480", "i5"]) for n in range(10)]]
    other = [Line(1, ["Tag No", "Model", "CPU"]), *[Line(n + 2, [f"OTH{n:04d}", "T480", "i5"]) for n in range(5)]]
    sheets = [SheetLayout(sheet=n, kind=k, header_row=1, columns=cols)
              for n, k in (("List", "stock_list"), ("QC same", "inspection_report"), ("QC other", "inspection_report"))]
    assert set(lots.grouping(FileLayout(sheets=sheets), {"List": same, "QC same": same, "QC other": other})) == {"List", "QC other"}


def test_no_question_goes_silent(tmp_path):
    """DEC-046: whatever a trader asks ends answered or with a person (Needs Reply), never silently. Here nothing
    can reach the trader (no Control tab read, not in the Traders tab), so every kind of question must end with a
    person, a question asked during a takeover included."""
    from datetime import datetime, timedelta

    from purchase_agent.core.message import Message
    from purchase_agent.jobs import IST
    from purchase_agent.njt.conversation import Conversation
    from purchase_agent.njt.extract import DraftReply

    store = Store(tmp_path / "talk.db")
    talk = Conversation(get_settings(), store, None)
    talk.drafter = lambda m, context: SimpleNamespace(parsed=DraftReply(can_answer=True, text="Yes, please share it here."))
    now = datetime.now(IST)
    kinds = ["requirements", "quantity_needed", "our_price", "best_price", "payment_pickup_po", "photos_inspection", "other"]

    def ask(message_id: str, chat: str, kind: str) -> None:
        m = Message(message_id=message_id, source="live", chat_id=chat, chat_name=f"+{chat}", sender="Trader",
                    sender_role="trader", direction="inbound", sent_at=now - timedelta(minutes=10), text="?", msg_type="text")
        store.add_message(m)
        talk.take(m, [{"record_id": message_id, "message_id": message_id, "item_index": None, "intent": "question",
                       "asks": [{"kind": kind, "summary": "asks something"}]}])

    for i, kind in enumerate(kinds):
        ask(f"m{i}", "919811111111", kind)
    store.set_takeover("919822222222", (now + timedelta(hours=1)).isoformat())
    ask("t1", "919822222222", "other")
    talk.step(now)
    statuses = {a["ask_id"]: a["status"] for a in store.asks(None, ("open", "replying", "answered", "needs_reply", "buyer_replied"))}
    assert len(statuses) == len(kinds) + 1 and set(statuses.values()) == {"needs_reply"}, statuses
    store.close()


def test_holding_replies_by_kind(tmp_path):
    """DEC-058, DEC-115: what goes to a person is acknowledged, quoting its message, but one burst hears one holding
    reply (it sent "Got the list", "Noted sir" and "Let me check with the team" in one go): a photo, a
    stock list and a question only a person can answer, sent together, get the list's ("got the list", which asks the
    lot's facts), covering the rest; another photo within conversation.hold_same_kind_minutes, nothing sent since,
    gets none, one after it its own. A buyer's reply clears any still due."""
    from datetime import datetime, timedelta

    from purchase_agent.core.message import Message
    from purchase_agent.jobs import IST
    from purchase_agent.njt.conversation import EVERY_SEND, Conversation
    from purchase_agent.njt.guardrails import _digits

    s = get_settings()
    store = Store(tmp_path / "talk.db")
    talk = Conversation(s, store, None)
    chat = _digits(s.channel["allowed_test_recipients"][0])  # drafts may be made for it while live sending is off
    talk.traders = {chat: {"agent_enabled": "TRUE", "pilot": "TRUE"}}
    start = datetime.now(IST) - timedelta(hours=1)
    gap = s.conversation["hold_same_kind_minutes"]

    def comes(mid: str, minute: float, attachment: str | None = None, asks: tuple = (), direction: str = "inbound"):
        m = Message(message_id=mid, source="live", chat_id=chat, chat_name=f"+{chat}", sender="Trader", sender_role="trader",
                    direction=direction, sent_at=start + timedelta(minutes=minute), text="" if attachment else "?",
                    msg_type={"photo": "image", "pdf": "document"}.get(attachment, "text"), attachment_kind=attachment)
        store.add_message(m)
        if direction == "echo":
            talk.on_echo(m, m.sent_at)
            return
        talk.take(m, [{"record_id": mid, "message_id": mid, "item_index": None, "intent": "other",
                       "tab": "Escalations" if attachment == "photo" else "Offers Log",
                       "asks": [{"kind": k, "summary": "asks something"} for k in asks]}])

    def holds() -> list[tuple[str, str]]:
        return [(r["action"], r["reply_to"]) for r in store.outgoing(EVERY_SEND, chat) if r["action"].endswith("_hold")]

    comes("photo-1", 0, "photo")
    comes("list-1", 1, "pdf")
    comes("question-1", 2, asks=("payment_pickup_po",))
    comes("photo-2", 3, "photo")
    talk.step(start + timedelta(minutes=5))
    assert holds() == [("list_hold", "list-1")], holds()  # one for the burst: the list's covers the photo and question
    comes("photo-3", 5 + gap / 2, "photo")
    talk.step(start + timedelta(minutes=6 + gap / 2))
    assert len(holds()) == 1, holds()  # the reply of a few minutes ago covers it
    comes("photo-4", 6 + gap, "photo")
    talk.step(start + timedelta(minutes=8 + gap))
    assert holds()[-1] == ("offer_hold", "photo-4") and len(holds()) == 2, holds()
    comes("photo-5", 9 + gap, "photo")
    comes("buyer", 9.5 + gap, direction="echo")
    assert not store.holds_due()
    store.close()


def test_no_offer_waits_silently(tmp_path):
    """An offer the agent can't take further goes to a person, with the reason: here the trader can't be messaged
    (not in the Traders tab), so offers missing different details and one above the band all escalate, none left
    open (24 Oct: one blocked question used to leave its offers open and mislabel the rest)."""
    from datetime import datetime, timedelta

    from purchase_agent.core.message import Message
    from purchase_agent.jobs import IST
    from purchase_agent.njt.conversation import Conversation

    store = Store(tmp_path / "talk.db")
    talk = Conversation(get_settings(), store, None)
    now, chat = datetime.now(IST), "919811111111"
    rows = [("o1", "incomplete", "price"), ("o2", "incomplete", "condition"), ("o3", "above_band", "")]
    for mid, outcome, missing in rows:
        m = Message(message_id=mid, source="live", chat_id=chat, chat_name=f"+{chat}", sender="Trader", sender_role="trader",
                    direction="inbound", sent_at=now - timedelta(minutes=10), text="Dell 5490 i5 8th 8/256", msg_type="text")
        store.add_message(m)
        talk.take(m, [{"record_id": mid, "message_id": mid, "item_index": 0, "intent": "new_offer", "item": f"Dell 549{mid[-1]}",
                       "outcome": outcome, "tab": "Offers Log", "missing": missing, "flags": "", "target_inr": 16000.0,
                       "gst_terms": "cash", "condition": "grade_a", "sent_at": m.sent_at.isoformat()}])
    talk.step(now)
    offers = store.offers(chat, ("open", "escalated"))
    assert [o["status"] for o in offers] == ["escalated"] * 3, [(o["offer_id"], o["status"]) for o in offers]
    assert all("can't message this trader" in o["record"]["reason"] for o in offers), [o["record"]["reason"] for o in offers]
    store.close()


def test_finished_replies_move_to_past_replies_a_day_on(monkeypatch, tmp_path):
    """DEC-242 (9 Dec: a new draft sat below weeks of finished rows): an Approve Replies row that is done (sent,
    cancelled, expired, not delivered) moves to Past Replies outputs.past_replies_after_hours after it was made;
    one still waiting, held, failed or unconfirmed stays, however old, and so does a done one younger than that.
    A moved row that changes again is written on Past Replies, never back on Approve Replies. Invented rows."""
    monkeypatch.setattr(jobs, "ROOT", tmp_path)
    monkeypatch.setattr(jobs, "PAST_EVERY", 0)  # hourly live; each pass here
    store = Store(tmp_path / "live.db")
    now = datetime.now(timezone.utc)
    for rid, status, hours in (("old-sent", "sent", 30), ("old-waiting", "waiting", 30), ("old-failed", "failed", 30),
                               ("old-unconfirmed", "unconfirmed", 30), ("new-sent", "sent", 2)):
        store.add_outgoing({"reply_id": rid, "chat_id": "919800000000", "phone": "919800000000", "offer_ids": [],
                            "action": "counter_at_target", "mode": "approve", "text": "Our rate for this is 16k/pc.",
                            "status": status, "detail": None, "created_at": (now - timedelta(hours=hours)).isoformat(),
                            "label_numbers": [], "reply_to": None})

    class Sheet:  # what each tab gets, and the rows moved
        def __init__(self):
            self.tabs, self.moved = {}, []

        def upsert(self, tab, rows, columns, buyer_columns=()):
            self.tabs.setdefault(tab, []).extend(r["reply_id"] for r in rows if "reply_id" in r)
            return SimpleNamespace(added=len(rows), updated=0, existing=True)

        def move_rows(self, source, dest, keys, columns, buyer_columns=()):
            self.moved.append((source, dest, list(keys)))
            return len(keys)

        def rows(self, tab):
            return []

        def __getattr__(self, name):
            return lambda *args, **kwargs: None

    settings, sheet = get_settings(), Sheet()
    jobs.sync_sheet(settings, store, sheet, "")
    assert sheet.moved == [(jobs.PENDING_REPLIES.name, jobs.PAST_REPLIES.name, ["old-sent"])], sheet.moved
    jobs.sync_sheet(settings, store, sheet, "")
    assert len(sheet.moved) == 1, sheet.moved  # moved once
    store.update_outgoing("old-sent", status="undelivered", detail="not delivered: number not on WhatsApp")
    store.update_outgoing("old-waiting", status="cancelled", detail="the buyer took over")
    before = list(sheet.tabs[jobs.PENDING_REPLIES.name])
    jobs.sync_sheet(settings, store, sheet, "")
    assert sheet.tabs[jobs.PENDING_REPLIES.name][len(before):] == ["old-waiting"], sheet.tabs
    assert sheet.tabs[jobs.PAST_REPLIES.name] == ["old-sent"], sheet.tabs  # its new status, on its own tab
    assert sheet.moved[-1] == (jobs.PENDING_REPLIES.name, jobs.PAST_REPLIES.name, ["old-waiting"]), sheet.moved
    store.close()


def test_every_shared_tab_says_whether_a_row_came_from_a_group_or_a_dm(monkeypatch, tmp_path):
    """DEC-147 (19 Nov): the shared tabs (Offers Log, Winning, Lost, Escalations, Lots, Approve Replies, Trader
    Questions, Pushes) hold rows from DMs and from traders' groups alike. A "channel" column says which: DM or Group.
    It is the last column of every tab, so a sheet made before it only grows a column. Invented messages, numbers."""
    monkeypatch.setattr(pipeline, "extract", lambda llm, message, context, per_call, asked=None, background=None: SimpleNamespace(
        parsed=MessageExtraction(intent="new_offer", items=[ExtractedItem(**ITEM)], asks=[]), from_cache=True,
        model="stub", prompt_version="stub", usage=None))
    monkeypatch.setattr(jobs, "ROOT", tmp_path)
    store = Store(tmp_path / "live.db")
    dm = fake_meta.inbound_body("Dell 5490 i5 8th 8/256 10 pcs 17.5k cash")
    group = fake_meta.group_message_body("HP 840 G5 i5 8th 8/256 16.8k", number=fake_meta.GROUPS_NUMBER_ID)
    for body in (dm, group):
        store.add_event("meta", "inbound", json.dumps(body))
    settings = get_settings()
    both = meta_cloud.MetaNumbers(meta(), MetaCloud("http://127.0.0.1:8101", "v27.0", fake_meta.GROUPS_NUMBER_ID, "token"))
    run = jobs.Jobs(settings, store, both, pipeline.Pipeline(settings, BrokenSheet(), llm=None))
    tabs = {"Traders": [], jobs.TRADER_GROUPS_TAB: [{"group_name": "Invented Laptops", "group_id": fake_meta.GROUP_ID,
                                                    "trader_numbers": f"+{fake_meta.TRADER}"}],
            jobs.CONTROL.name: [], jobs.PENDING_REPLIES.name: [], jobs.LOTS: []}
    run.run(approvals=lambda: jobs.apply_sheet(tabs, run.talk))
    first = lambda b: b["entry"][0]["changes"][0]["value"]["messages"][0]["id"]  # noqa: E731
    for body, chat in ((dm, fake_meta.TRADER), (group, f"group:{fake_meta.GROUP_ID}")):  # what the agent leaves
        at = "2026-11-19T10:00:00+05:30"
        store.add_outgoing({"reply_id": f"r-{chat}", "chat_id": chat, "phone": chat, "offer_ids": [], "action": "llm_reply",
                            "mode": "approve", "text": "We buy used laptops.", "status": "waiting", "detail": None,
                            "created_at": at, "label_numbers": [], "reply_to": None})
        store.add_ask(first(body), chat, "other", "asks about pickup", at, status="needs_reply", action="a person answers")
        store.add_push({"push_id": f"p-{chat}", "chat_id": chat, "trader": "Invented", "req_ids": [],
                        "summary": "Dell i5 8th 50 pcs", "more": 0, "template": "njt_requirement_list_1",
                        "category": None, "status": "sent", "created_at": at})

    class Sheet:  # records what each tab gets
        def __init__(self):
            self.tabs = {}

        def upsert(self, tab, rows, columns, buyer_columns=()):
            self.tabs.setdefault(tab, []).extend(rows)
            return SimpleNamespace(added=len(rows), updated=0, existing=True)

        def rows(self, tab):
            return []

        def __getattr__(self, name):
            return lambda *args, **kwargs: None

    sheet = Sheet()
    jobs.sync_sheet(settings, store, sheet, "")
    for tab in ("Offers Log", "Escalations", jobs.PENDING_REPLIES.name, jobs.NEEDS_REPLY.name, jobs.PUSHES.name):
        assert sorted(r.get("channel") for r in sheet.tabs[tab]) == ["DM", "Group"], (tab, sheet.tabs.get(tab))
    for t in (*jobs.TABS, jobs.PENDING_REPLIES, jobs.NEEDS_REPLY, jobs.PUSHES):
        cols = [*t.columns, *t.buyer_columns]
        # last, or followed only by columns added since, which the sheet's header can take only at its end too
        assert "channel" in cols and set(cols[cols.index("channel") + 1:]) <= {"price_source"}, t.name  # DEC-195
    store.close()


# --- the data capture (logging design, 23 Nov 2026) ---------------------------------------------------------------

@pytest.fixture
def captured(tmp_path):
    """The capture writing to a test folder, stopped after the test."""
    from purchase_agent.core import capture
    assert capture.start(get_settings(), root=tmp_path / "capture")
    yield capture, tmp_path / "capture"
    capture.stop()


def _records(root):
    return [json.loads(line) for f in sorted(root.rglob("*.jsonl")) for line in f.read_text(encoding="utf-8").splitlines()]


def test_capture_never_holds_a_secret(captured):
    """No key, token or password reaches a record, whether as a field or inside a URL or a header. Invented values."""
    capture, root = captured
    capture.record("api_call", payload={"api_key": "sk-x", "headers": {"Authorization": "Bearer y"},
                                        "url": "https://x?access_token=z&fields=id", "note": "kept"})
    text = "\n".join(f.read_text(encoding="utf-8") for f in root.rglob("*.jsonl"))
    assert "sk-x" not in text and "Bearer y" not in text and "=z" not in text, text
    [r] = _records(root)
    assert r["payload"]["note"] == "kept" and "fields=id" in r["payload"]["url"], r


def test_capture_files_are_per_process(captured, monkeypatch):
    """Two processes (the agent and a command run beside it, or a restart) never write to one file: each record goes to
    the file of the process that wrote it, and every line is whole JSON with the record's fields."""
    capture, root = captured
    capture.record("pass", payload={"n": 1})
    monkeypatch.setattr(capture.os, "getpid", lambda: 424242)
    capture.record("pass", payload={"n": 2})
    files = sorted(root.rglob("*.jsonl"))
    assert len(files) == 2 and any(f.name.endswith("-424242.jsonl") for f in files), files
    records = _records(root)
    assert sorted(r["payload"]["n"] for r in records) == [1, 2]
    for r in records:
        assert {"event_id", "type", "at", "schema", "agent", "host", "pid", "seq", "pipeline_version", "config_hash",
                "payload", "metrics"} <= set(r), r


def test_every_inbound_message_is_captured(captured, monkeypatch, tmp_path):
    """The capture holds every inbound message (logging design 5.2): the webhook body as received, the message, and its
    record, each tied to the message's id. Invented message; the reading and pricing are stubs."""
    from purchase_agent.njt.pricing import PriceResult

    capture, root = captured
    reading = {**ITEM, "model_raw": "Latitude 5490", "price_text": "17.5k", "qty": 10, "gst_terms": "cash"}

    def fake_extract(llm, message, context, per_call, asked=None, background=None):
        return SimpleNamespace(parsed=MessageExtraction(intent="new_offer", items=[ExtractedItem(**reading)], asks=[]),
                               from_cache=True, model="stub", prompt_version="stub", usage=None)

    class Unpriced:
        sheet_hash = "stub"

        def price(self, query):
            return PriceResult(status="incomplete")

    monkeypatch.setattr(pipeline, "extract", fake_extract)
    monkeypatch.setattr(jobs, "ROOT", tmp_path)
    settings = get_settings()
    store = Store(tmp_path / "live.db")
    store.add_event("meta", "inbound", json.dumps(fake_meta.inbound_body("Dell 5490 i5 8th 8/256 10 pcs 17.5k cash")))
    jobs.Jobs(settings, store, meta(), pipeline.Pipeline(settings, Unpriced(), llm=None)).run()

    [mid] = [r[0] for r in store.db.execute("SELECT message_id FROM messages WHERE direction = 'inbound'")]
    records = _records(root)
    types = {(r["type"], r.get("message_id")) for r in records}
    assert ("message_in", mid) in types, sorted(types)
    assert ("record_version", mid) in types, sorted(types)
    assert any(r["type"] == "webhook_received" and "17.5k" in json.dumps(r["payload"]) for r in records), sorted(types)
    store.close()


# --- shipping the capture to the buckets (logging design, 23 Nov 2026) ---------------------------------------------

SHIP_AT = datetime(2026, 11, 24, 6, 0, tzinfo=timezone.utc)


class _Bucket:
    """A stand-in for one S3 bucket: what was put, by key. fail: every upload raises; fail_files: only whole-file
    uploads (the database's backups) do."""

    def __init__(self, fail: bool = False, fail_files: bool = False):
        self.fail, self.fail_files, self.objects, self.puts, self.files = fail, fail_files, {}, [], []

    def upload_file(self, Filename, Bucket, Key, ExtraArgs=None):
        if self.fail or self.fail_files:
            raise ConnectionError("invented network failure")
        self.files.append(Key)
        self.objects[Key] = {"Body": Path(Filename).read_bytes(), **(ExtraArgs or {})}

    def put_object(self, **kw):
        if self.fail:
            raise ConnectionError("invented network failure")
        self.puts.append(kw["Key"])
        self.objects[kw["Key"]] = kw
        return {"ETag": '"invented-etag"'}

    def head_object(self, Bucket, Key):
        return {"ContentLength": len(self.objects[Key]["Body"]), "ETag": '"invented-etag"'}


def _shipper(tmp_path, bucket):
    from purchase_agent.core.capture_ship import Shipper
    s = get_settings()
    dest = {"name": "vero", "bucket": "invented-bucket", "region": "ap-south-1", "prefix": "", "enabled": True}
    s = s.model_copy(update={"capture": {**s.capture, "destinations": [dest]}})
    return Shipper(s, lambda d: bucket, root=tmp_path / "capture", media_dir=tmp_path / "media",
                   backups_dir=tmp_path / "backups")


def _closed_hour(tmp_path):
    f = tmp_path / "capture" / "2026" / "11" / "24" / "03-host-111.jsonl"
    f.parent.mkdir(parents=True)
    f.write_text('{"type": "message_in"}\n', encoding="utf-8")
    return f


def test_failed_upload_keeps_the_file_and_retries(tmp_path):
    f = _closed_hour(tmp_path)
    report = _shipper(tmp_path, _Bucket(fail=True)).ship_once(SHIP_AT)
    assert report.pending == 1 and report.failed and report.shipped == 0, report
    assert f.exists()
    report = _shipper(tmp_path, _Bucket()).ship_once(SHIP_AT + timedelta(minutes=5))
    assert report.shipped == 1 and report.pending == 0, report
    lines = (tmp_path / "capture" / "manifest.jsonl").read_text(encoding="utf-8").splitlines()
    assert len(lines) == 1, lines
    assert json.loads(lines[0])["key"].startswith("raw/v1/date=2026-11-24/hour=03/host-111-"), lines
    assert f.exists()  # nothing local is ever deleted


def test_shipping_twice_uploads_once(tmp_path):
    _closed_hour(tmp_path)
    (tmp_path / "media" / "2026-11").mkdir(parents=True)
    (tmp_path / "media" / "2026-11" / "list.pdf").write_bytes(b"%PDF invented")
    still_open = tmp_path / "capture" / "2026" / "11" / "24" / "06-host-111.jsonl"  # this hour: still being written
    still_open.write_text("{}\n", encoding="utf-8")
    bucket = _Bucket()
    ship = _shipper(tmp_path, bucket)
    ship.ship_once(SHIP_AT)
    ship.ship_once(SHIP_AT + timedelta(minutes=5))
    assert len(bucket.puts) == 2 == len(set(bucket.puts)), bucket.puts
    assert "media/2026-11/list.pdf" in bucket.puts, bucket.puts
    assert all(o["ObjectLockMode"] == "GOVERNANCE" and o["ChecksumAlgorithm"] == "SHA256" for o in bucket.objects.values())


def test_the_database_backup_goes_to_the_bucket_for_two_days(tmp_path):
    """26 Nov: the database's daily copy from the last capture.backup_days (2) days goes to backups/, gzipped, once,
    with no retention (the bucket's lifecycle rule deletes it); a copy still being written waits; a backup that fails
    never holds up the capture's own files."""
    import gzip
    import os
    _closed_hour(tmp_path)
    folder = tmp_path / "backups"
    folder.mkdir()
    for name, age in (("live-a.db", timedelta(hours=1)), ("live-b.db", timedelta(days=4)), ("live-c.db", timedelta(minutes=2))):
        (folder / name).write_bytes(b"SQLite format 3 invented " + name.encode())  # fresh, too old, still being written
        os.utime(folder / name, ((SHIP_AT - age).timestamp(),) * 2)
    broken = _Bucket(fail_files=True)
    report = _shipper(tmp_path, broken).ship_once(SHIP_AT)
    assert broken.puts and report.shipped == 1 and report.failed == ["vero: backups: ConnectionError"], report
    bucket = _Bucket()
    ship = _shipper(tmp_path, bucket)
    ship.ship_once(SHIP_AT + timedelta(minutes=5))
    assert bucket.files == ["backups/live-a.db.gz"], bucket.files  # not the old one, nor the one being written
    ship.ship_once(SHIP_AT + timedelta(minutes=10))
    assert bucket.files == ["backups/live-a.db.gz", "backups/live-c.db.gz"], bucket.files  # settled now; each once
    copy = bucket.objects["backups/live-a.db.gz"]
    assert "ObjectLockMode" not in copy and gzip.decompress(copy["Body"]) == (folder / "live-a.db").read_bytes()
    assert (folder / "live-a.db").exists() and not (folder / ".upload" / "live-a.db.gz").exists()  # nothing local lost


# --- the daily tables (logging design 5.5) ---------------------------------------------------------------------------

def _offer_record(brand, model, **fields):
    """A record of an invented i5-11/8/256 Grade A offer, the model written as given."""
    item = {**ITEM, "brand": brand, "model_raw": model, "cpu_tier": "i5", "cpu_gen": 11, "ram_gb": 8, "storage_gb": 256,
            "condition_norm": "grade_a"}
    return {"extracted": item, "condition": "grade_a", "flags": "", **fields}


def test_one_model_one_key():
    from purchase_agent.njt.shaping import comparable_price, config_key
    keys = {config_key(_offer_record("Dell", "5420")), config_key(_offer_record(None, "Latitude 5420")),
            config_key(_offer_record(None, "Dell 5420"))}
    assert len(keys) == 1 and None not in keys, keys
    plus_gst = _offer_record("Dell", "5420", their_price_inr=22000, gst_terms="plus_gst")
    assert comparable_price(plus_gst) == 22000 / get_settings().pricing.gst_compare_divisors["plus_gst"]


def _cap(kind, at, payload, **ids):
    """One record as the capture writes it."""
    import uuid
    return {"event_id": uuid.uuid4().hex, "type": kind, "at": at, "schema": "v1", "agent": "dm", "host": "h", "pid": 1,
            "seq": 0, "pipeline_version": "test", "config_hash": "test", **ids, "payload": payload, "metrics": {}}


def _cap_file(path, rows):
    path.write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")
    return path


def test_assumed_prices_stay_out_of_the_price_guide(tmp_path):
    from purchase_agent.njt.shaping import shape_day
    chat = "919800000001"

    def offer(n, state, **fields):
        rec = _offer_record("Dell", "5420", record_id=f"r{n}", message_id=f"m{n}", chat_id=chat, item_index=1, qty=10,
                            their_price_inr=18000, gst_terms="cash", sent_at="2026-11-20T11:00:00+05:30", **fields)
        return _cap("offer_version", "2026-11-20T06:00:00.000Z", {"status": "open", "record": rec, "state": state},
                    offer_id=f"r{n}", chat_id=chat, thread_id=f"r{n}")

    rows = [offer(1, {"price_first": True, "offered": [18000]}),  # NJT named the price; the trader took it
            offer(2, {}, flags="condition_assumed_as_is"),  # the grade was assumed after two asks
            offer(3, {})]  # stated
    tables = shape_day(date(2026, 11, 20), [_cap_file(tmp_path / "day.jsonl", rows)])
    assert [o["record_id"] for o in tables["price_observations"]] == ["r3"], tables["price_observations"]
    assert len(tables["offers"]) == 3
    deals = {n["thread_id"]: n for n in tables["negotiations"]}  # the same rule for every price statistic
    assert deals["r1"]["first_price_inr"] is None and deals["r1"]["agreed_price_inr"] == 18000, deals["r1"]
    assert deals["r2"]["first_price_inr"] is None and deals["r3"]["first_price_inr"] == 18000, deals


def test_a_late_status_lands_on_reshape(tmp_path):
    from purchase_agent.njt.shaping import shape_day
    chat = "919800000001"
    sent = {"message_id": "wamid.out1", "chat_id": chat, "direction": "outbound", "sent_at": "2026-11-20T11:30:00+05:30",
            "text": "Grade A or As Is?", "msg_type": "text", "sender_role": "agent", "new": True}
    day20 = _cap_file(tmp_path / "20.jsonl", [_cap("message_out", "2026-11-20T06:00:00.000Z", sent,
                                                   message_id="wamid.out1", chat_id=chat)])
    day22 = _cap_file(tmp_path / "22.jsonl", [_cap("status", "2026-11-22T06:00:00.000Z",
                                                   {"status": "read", "at": "2026-11-22T06:00:00+00:00", "error": None},
                                                   provider_message_id="wamid.out1")])
    rows = shape_day(date(2026, 11, 20), [day20, day22])["messages"]
    row = next(r for r in rows if r["message_id"] == "wamid.out1")
    assert (row["read_at"] or "").startswith("2026-11-22"), row


# --- the final review's findings (24 Nov) ----------------------------------------------------------------------------

def test_capture_keeps_its_own_fields(captured):
    capture, root = captured
    capture.record("webhook_processed", ids={"event_id": 7, "seq": 3, "chat_id": "919800000001"})
    r = _records(root)[-1]
    assert len(r["event_id"]) == 32 and r["event_id"] != 7 and r["seq"] != 3, r
    assert r["event_id_ref"] == 7 and r["seq_ref"] == 3 and r["chat_id"] == "919800000001", r


def test_capture_keeps_token_counts_and_drops_secrets():
    from purchase_agent.core.capture import scrub
    out = scrub({"max_output_tokens": 4000, "usage": {"input_tokens": 120, "output_tokens": 9},
                 "api_key": "k", "access_token": "t", "Authorization": "Bearer x", "app_secret": "s",
                 "aws_secret_access_key": "a", "password": "p", "meta_verify_token": "v"})
    assert out == {"max_output_tokens": 4000, "usage": {"input_tokens": 120, "output_tokens": 9}}, out


def test_a_failed_capture_write_is_counted_and_said(tmp_path, capsys):
    from purchase_agent.core import capture
    blocker = tmp_path / "not-a-folder"
    blocker.write_text("x", encoding="utf-8")
    assert capture.start(get_settings(), root=blocker)
    try:
        capture.record("message_in", payload={"text": "invented"})
        capture.record("message_in", payload={"text": "invented"})
        assert capture.failures() == 2
        said = capsys.readouterr().out
        assert said.count("capture: couldn't write") == 1, said  # once an hour, not per record
    finally:
        capture.stop()


def test_command_line_tools_start_the_capture():
    import inspect
    from purchase_agent.njt import groups, po_tracking, pushes, sources
    for module in (pushes, sources, groups, po_tracking):
        assert "capture.start(" in inspect.getsource(module.main), module.__name__


def test_a_broken_sheet_memory_recovers(captured):
    capture, root = captured
    (root / "sheet_seen.json").parent.mkdir(parents=True, exist_ok=True)
    (root / "sheet_seen.json").write_text('{"Traders": {', encoding="utf-8")  # a write cut short
    tabs = {"Control": [{"control": "agent", "sending_enabled": "TRUE"}]}
    jobs._capture_sheet_edits(tabs)
    jobs._capture_sheet_edits({"Control": [{"control": "agent", "sending_enabled": "FALSE"}]})
    types = [r["type"] for r in _records(root)]
    assert "sheet_snapshot" in types and "error" in types and "kill_switch" in types, types
    json.loads((root / "sheet_seen.json").read_text(encoding="utf-8"))  # whole again


def _msg(mid, direction, text, at, chat="919800000001"):
    from purchase_agent.core.whatsapp_export import Message
    return Message(message_id=mid, source="live", chat_id=chat, chat_name=chat, sender="invented",
                   sender_role="trader" if direction == "inbound" else "agent", direction=direction, sent_at=at, text=text,
                   msg_type="text")


def test_tables_from_real_records(tmp_path, captured):
    """Through the real store: a receipt filed under our reply id reaches the message Meta knows by its own id; rows
    from before the capture, backfilled, keep their text."""
    from purchase_agent import capture_backfill
    from purchase_agent.njt.shaping import IST, shape_day
    capture, root = captured
    at = datetime(2026, 11, 20, 11, 0, tzinfo=IST)
    capture.stop()  # before the capture began: only the database holds these
    before = Store(tmp_path / "before.db")
    before.add_message(_msg("wamid.in0", "inbound", "Dell 5420 i5 11th 8/256 22k +gst", at - timedelta(hours=1)))
    before.close()
    capture.start(get_settings(), root=root)
    store = Store(tmp_path / "live.db")
    store.add_message(_msg("wamid.in1", "inbound", "HP 840 G5 i5 8th 8/256 19k", at))
    store.add_outgoing({"reply_id": "r-1", "chat_id": "919800000001", "phone": "919800000001", "offer_ids": [],
                        "action": "ask_missing", "mode": "auto", "text": "Grade A or As Is?", "status": "waiting",
                        "detail": None, "created_at": at.isoformat()})
    store.update_outgoing("r-1", status="sent", provider_message_id="wamid.out1", sent_at=at.isoformat())
    store.add_message(_msg("wamid.out1", "outbound", "Grade A or As Is?", at + timedelta(seconds=40)))
    store.add_status("r-1", "read", (at + timedelta(minutes=5)).isoformat(), None)  # Meta files it under our reply id
    store.close()
    capture_backfill.backfill(tmp_path / "before.db", root, datetime.now(timezone.utc) + timedelta(days=1))
    files = sorted(root.rglob("*.jsonl"))
    rows = {r["message_id"]: r for r in shape_day(at.date(), files, root)["messages"]}
    assert rows["wamid.out1"]["read_at"], rows["wamid.out1"]
    assert rows["wamid.in0"]["length"] > 0 and rows["wamid.in0"]["sender_role"] == "trader", rows["wamid.in0"]
    assert rows["wamid.in1"]["agent_reply_seconds"] == 40, rows["wamid.in1"]


def test_each_send_logs_how_long_the_trader_waited_and_why(tmp_path, captured):
    """DEC-222 (4): every message the agent sends leaves a reply_timing record, shaped into the reply_timings table:
    from the trader's message it answers to its send, and why it waited (a buyer's pause, a buyer's tick, the night).
    Invented messages."""
    from purchase_agent.njt import conversation
    from purchase_agent.njt.shaping import IST, shape_day
    capture, root = captured
    store = Store(tmp_path / "live.db")
    talk = conversation.Conversation(get_settings(), store, None)
    at = datetime(2026, 11, 30, 11, 0, tzinfo=IST)
    today = datetime.now(IST).date()  # the table takes each record on the day it was written
    chats = {"pause": "919800000001", "tick": "919800000002", "night": "919800000003", "plain": "919800000004"}
    for chat in chats.values():
        store.add_message(_msg(f"wamid.{chat}", "inbound", "HP 840 G5 i5 8th 8/256 19k", at, chat))
    store.add_message(_msg("wamid.echo", "echo", "ok sir", at + timedelta(minutes=2), chats["pause"]))
    made = {"pause": 61, "tick": 1, "night": 1, "plain": 0.5}
    for why, chat in chats.items():
        row = {"reply_id": f"r-{why}", "chat_id": chat, "phone": chat, "offer_ids": [], "action": "ask_missing",
               "mode": "approve" if why == "tick" else "auto", "text": "Grade A or As Is?", "status": "waiting",
               "detail": None, "created_at": (at + timedelta(minutes=made[why])).isoformat(), "attempts": 1}
        if why == "night":
            conversation._hold(row, "night")
        talk._timing(row, at + timedelta(minutes=made[why] + (20 if why == "tick" else 0.25)))
    store.close()
    rows = {r["reply_id"]: r for r in shape_day(today, sorted(root.rglob("*.jsonl")), root)["reply_timings"]}
    assert {k: rows[f"r-{k}"]["waited_for"] for k in chats} == {
        "pause": "a buyer's pause", "tick": "a buyer's tick", "night": "night", "plain": None}, rows
    assert rows["r-plain"]["reply_seconds"] == 45 and rows["r-tick"]["sent_after_made_seconds"] == 1200, rows


def test_a_long_thread_is_one_negotiation_and_bought_reaches_it(tmp_path):
    from purchase_agent.njt.shaping import shape
    root, chat = tmp_path / "capture", "919800000001"

    def hour_file(day, rows):
        f = root / f"{day:%Y}" / f"{day:%m}" / f"{day:%d}" / "05-h-1.jsonl"
        f.parent.mkdir(parents=True, exist_ok=True)
        return _cap_file(f, rows)

    def version(day, n):
        rec = _offer_record("Dell", "5420", record_id=f"r{n}", message_id=f"m{n}", chat_id=chat, item_index=1, qty=10,
                            their_price_inr=18000, gst_terms="cash", thread_id="r1",
                            sent_at=f"{day.isoformat()}T10:00:00+05:30", tab="Winning")
        return _cap("offer_version", f"{day.isoformat()}T05:00:00.000Z", {"status": "winning_pending_confirmation",
                                                                           "record": rec, "state": {}},
                    offer_id=f"r{n}", chat_id=chat, thread_id="r1")

    first, later = date(2026, 11, 10), date(2026, 11, 18)
    hour_file(first, [version(first, 1)])
    hour_file(later, [version(later, 2), _cap("buyer_edit", f"{later.isoformat()}T05:30:00.000Z",
                                              {"tab": "Winning", "row": "r2", "column": "status", "old": "", "new": "bought"})])
    shape([first], root)  # the thread's first night
    shape([later], root)  # eight days on: only that week's files are read
    import gzip as gz

    def table(name, day):
        path = root / "shaped" / "v1" / name / f"date={day.isoformat()}" / "part-0.jsonl.gz"
        return [json.loads(line) for line in gz.decompress(path.read_bytes()).decode().splitlines()]

    assert len(table("negotiations", first)) == 1 and table("negotiations", later) == []
    assert len(table("price_observations", first)) == 1 and table("price_observations", later) == []
    shape([first], root)  # re-shaped: the buyer's "bought" reaches the thread's row
    assert table("negotiations", first)[0]["buyer_status"] == "bought", table("negotiations", first)
    assert table("daily_metrics", later)[0]["bought"] == 1


def test_nightly_shaping_runs_apart_once_a_day(tmp_path, monkeypatch):
    from types import SimpleNamespace as NS
    from purchase_agent.njt import shaping
    runs = []
    outcome = {"code": 0}
    monkeypatch.setattr(shaping.subprocess, "run", lambda cmd, **kw: runs.append(cmd) or NS(returncode=outcome["code"]))
    s = get_settings()
    night = datetime(2026, 11, 24, 2, 5, tzinfo=shaping.IST)
    shaping.nightly(s, night, tmp_path)
    shaping.nightly(s, night + timedelta(minutes=30), tmp_path)
    assert len(runs) == 1 and "purchase_agent.njt.shaping" in runs[0] and "--nightly" in runs[0], runs
    outcome["code"] = 1  # the next night it fails: tried again an hour later, at most three times
    for minutes in (0, 30, 65, 130, 200, 300):
        shaping.nightly(s, night + timedelta(days=1, minutes=minutes), tmp_path)
    assert len(runs) == 4, runs


def test_a_refused_check_still_counts_the_upload(tmp_path):
    class Forbidden(Exception):
        response = {"Error": {"Code": "403"}}

    class NoGet(_Bucket):
        def head_object(self, Bucket, Key):
            raise Forbidden("An error occurred (403) when calling the HeadObject operation: Forbidden")

    _closed_hour(tmp_path)
    bucket = NoGet()
    ship = _shipper(tmp_path, bucket)
    first = ship.ship_once(SHIP_AT)
    ship.ship_once(SHIP_AT + timedelta(hours=7))
    assert first.shipped == 1 and len(bucket.puts) == 1, (first, bucket.puts)  # never re-sent as a new locked version


# --- per-trader memory (design 24 Nov 2026) ---------------------------------------------------------------------------

IST_TZ = timezone(timedelta(hours=5, minutes=30))


def _change(**kw):
    from purchase_agent.njt.extract import MemoryChange
    base = dict(action="add", kind="terms", promise=None, subject="gst_terms", value="plus_gst", scope="all_stock", due=None,
                source_message_id="m1", quote="sab rate +gst")
    return MemoryChange(**{**base, **kw})


def test_memory_keeps_only_what_the_trader_said(tmp_path):
    from purchase_agent.njt import memory
    store, key = Store(tmp_path / "m.db"), "919800000001"
    at = datetime(2026, 11, 20, 11, 0, tzinfo=IST_TZ)
    said = _msg("m1", "inbound", "bhai sab rate +gst hota hai, Mac nahi rakhte", at)
    ours = _msg("m2", "outbound", "Noted sir, all prices +gst", at + timedelta(minutes=1))
    changes = [_change(),
               _change(kind="deals", subject="mac", value="not_in", scope=None, quote="Mac nahi rakhte"),
               _change(source_message_id="m2", quote="all prices +gst"),  # NJT's own message
               _change(source_message_id="m9"),  # a message it wasn't given
               _change(quote="all my stock is grade a"),  # words the trader didn't write
               _change(kind="promise", subject="pay 17.5k advance", value=None, scope=None, quote="Mac nahi"),  # money
               _change(value="sometimes")]  # a value the kind doesn't take
    counts = memory.apply_changes(store, key, key, changes, [said, ours], at + timedelta(minutes=20), {})
    kept = store.memory_facts(key, (at + timedelta(minutes=20)).isoformat())
    assert sorted((f["kind"], f["subject"], f["value"]) for f in kept) == [("deals", "mac", "not_in"),
                                                                           ("terms", "gst_terms", "plus_gst")], kept
    assert counts["memory: added"] == 2 and sum(v for k, v in counts.items() if "dropped" in k) == 5, counts
    store.close()


def test_memory_facts_expire_and_are_replaced(tmp_path):
    from purchase_agent.njt import memory
    store, key = Store(tmp_path / "m.db"), "919800000001"
    d0 = datetime(2026, 11, 10, 11, 0, tzinfo=IST_TZ)
    m1 = _msg("m1", "inbound", "7th gen ka stock nahi hai abhi, rate cash only", d0)
    m2 = _msg("m2", "inbound", "ab se gst bill ke saath dunga", d0 + timedelta(days=3))
    memory.apply_changes(store, key, key, [
        _change(kind="stock", subject="7th gen", value="none", scope=None, quote="7th gen ka stock nahi"),
        _change(value="cash", quote="cash only")], [m1], d0, {"stock_days": 7})
    memory.apply_changes(store, key, key, [_change(action="replace", source_message_id="m2", quote="gst bill ke saath")],
                         [m2], d0 + timedelta(days=3), {})
    week_on = {(f["kind"], f["subject"]): f["value"] for f in store.memory_facts(key, (d0 + timedelta(days=8)).isoformat())}
    assert week_on == {("terms", "gst_terms"): "plus_gst"}, week_on  # stock forgotten after 7 days; cash replaced
    day_six = {(f["kind"], f["subject"]) for f in store.memory_facts(key, (d0 + timedelta(days=6)).isoformat())}
    assert ("stock", "7th gen") in day_six, day_six
    store.close()


def test_memory_is_written_after_a_quiet_chat(tmp_path, monkeypatch):
    from types import SimpleNamespace as NS
    from purchase_agent.njt.extract import MemoryUpdate
    jobs.ROOT = tmp_path
    s = get_settings()
    s = s.model_copy(update={"memory": {**s.memory, "enabled": True, "quiet_minutes": 10}})
    store = Store(tmp_path / "live.db")
    store.add_event("meta", "inbound", json.dumps(fake_meta.inbound_body("bhai Mac nahi rakhte hum")))
    seen = []

    def fake_read(llm, text, model=None):
        seen.append(text)
        mid = text.split("NEW MESSAGES (oldest first):\n")[1].split("]")[0].lstrip("[")
        return NS(parsed=MemoryUpdate(changes=[_change(kind="deals", subject="mac", value="not_in", scope=None,
                                                       source_message_id=mid, quote="Mac nahi rakhte")]))

    monkeypatch.setattr(jobs, "read_memory", fake_read)
    monkeypatch.setattr(pipeline, "extract", lambda llm, message, context, per_call, asked=None, background=None: SimpleNamespace(
        parsed=MessageExtraction(intent="other", items=[], asks=[]), from_cache=True, model="stub",
        prompt_version="stub", usage=None))  # not an offer: what a trader says about their business
    pipe = pipeline.Pipeline(s, SimpleNamespace(sheet_hash="stub", price=lambda q: PriceResult(status="incomplete")),
                             llm=object())
    start = datetime.now(IST_TZ)
    jobs.Jobs(s, store, meta(), pipe).run(now=start)
    assert seen == []  # the trader may still be typing
    jobs.Jobs(s, store, meta(), pipe).run(now=start + timedelta(minutes=15))
    jobs.Jobs(s, store, meta(), pipe).run(now=start + timedelta(minutes=30))
    assert len(seen) == 1, seen  # once: its messages are read
    chat = next(iter(store.last_inbound_by_chat()))
    facts = store.memory_facts(chat, (start + timedelta(minutes=30)).isoformat())
    assert [(f["kind"], f["subject"], f["value"]) for f in facts] == [("deals", "mac", "not_in")], facts
    store.close()


def test_the_reader_sees_two_days_but_never_fewer_than_six_messages(tmp_path):
    store = Store(tmp_path / "m.db")
    now = datetime(2026, 11, 24, 12, 0, tzinfo=IST_TZ)
    for n in range(4):  # three days ago
        store.add_message(_msg(f"old{n}", "inbound", f"old line {n}", now - timedelta(days=3, minutes=n)))
    for n in range(8):  # this morning
        store.add_message(_msg(f"new{n}", "inbound", f"new line {n}", now - timedelta(hours=2, minutes=-n)))
    ids = [m.message_id for m in store.chat_context("919800000001", now, 48, 30, 6)]
    assert ids == [f"new{n}" for n in range(8)], ids  # the last two days only
    quiet = Store(tmp_path / "q.db")
    for n in range(4):
        quiet.add_message(_msg(f"old{n}", "inbound", f"old line {n}", now - timedelta(days=3, minutes=10 - n)))
    quiet.add_message(_msg("today", "inbound", "ok", now - timedelta(minutes=5)))
    ids = [m.message_id for m in quiet.chat_context("919800000001", now, 48, 30, 6)]
    assert ids == ["old0", "old1", "old2", "old3", "today"], ids  # a quiet chat: at least the last six
    store.close()
    quiet.close()


def test_with_memory_the_reader_gets_its_memory_and_open_offers_first():
    from types import SimpleNamespace as NS
    from purchase_agent.njt import extract as ex
    calls = []
    llm = NS(parse=lambda **kw: calls.append(kw) or NS(parsed=None))
    now = datetime(2026, 11, 24, 12, 0, tzinfo=IST_TZ)
    message = _msg("m2", "inbound", "ok sir 10 pcs", now)
    earlier = [_msg("m1", "inbound", "Dell 5490 i5 8th 8/256 17.5k", now - timedelta(hours=26))]
    background = "TRADER MEMORY:\n- GST terms: GST bill on top on all their stock (said 18 Nov)\n\nOPEN OFFERS:\n- Dell 5490 (open)"
    ex.extract(llm, message, earlier, 40, None, background=background)
    ex.extract(llm, message, earlier, 40, None)
    with_memory, without = calls
    assert with_memory["prompt_version"] == "extract_v17" and without["prompt_version"] == ex.PROMPT_VERSION
    assert with_memory["input"].startswith("TRADER MEMORY:") and "(26 h earlier)" in with_memory["input"]
    assert without["input"].startswith("CONTEXT:") and "earlier)" not in without["input"]  # memory off: as before


def test_an_item_from_the_chats_history_goes_to_a_person(monkeypatch):
    now = datetime(2026, 11, 24, 12, 0, tzinfo=IST_TZ)
    s = get_settings()

    def reading(refers):
        item = {**ITEM, "raw_span": "Dell 5490 i5 8th 8/256 17.5k", "references_previous": refers}
        return lambda llm, message, context, per_call, asked=None, background=None: SimpleNamespace(
            parsed=MessageExtraction(intent="details_answer" if refers else "new_offer", items=[ExtractedItem(**item)],
                                     asks=[]), from_cache=True, model="stub", prompt_version="extract_v17", usage=None)

    pipe = pipeline.Pipeline(s, SimpleNamespace(sheet_hash="stub", price=lambda q: PriceResult(status="incomplete")),
                             llm=None)
    message = _msg("m2", "inbound", "ok sir", now)
    monkeypatch.setattr(pipeline, "extract", reading(False))
    lifted = pipe.process(message, [], None, background="TRADER MEMORY:\n(nothing yet)\n\nOPEN OFFERS:\n(none)")
    assert lifted[0].outcome == "needs_human" and "item_not_in_message" in lifted[0].flags, lifted[0]
    assert lifted[0].reason.startswith("an item not in this message"), lifted[0].reason  # the guard, not a failure
    monkeypatch.setattr(pipeline, "extract", reading(True))
    answer = pipe.process(message, [], None, background="TRADER MEMORY:\n(nothing yet)\n\nOPEN OFFERS:\n- Dell 5490 (open)")
    assert "item_not_in_message" not in answer[0].flags, answer[0]  # pointing back to its offer is fine


def test_standing_terms_fill_an_offer_and_are_said_back(monkeypatch):
    from purchase_agent.njt import replies
    now = datetime(2026, 11, 24, 12, 0, tzinfo=IST_TZ)
    unstated = {**ITEM, "gst_terms": "unknown", "condition_norm": "unknown"}
    stated = {**ITEM, "item_index": 2, "gst_terms": "cash", "condition_norm": "unknown"}
    monkeypatch.setattr(pipeline, "extract", lambda llm, message, context, per_call, asked=None, background=None: SimpleNamespace(
        parsed=MessageExtraction(intent="new_offer", items=[ExtractedItem(**unstated), ExtractedItem(**stated)], asks=[]),
        from_cache=True, model="stub", prompt_version="extract_v17", usage=None))
    pipe = pipeline.Pipeline(get_settings(), SimpleNamespace(sheet_hash="stub", price=lambda q: PriceResult(status="incomplete")),
                             llm=None)
    first, second = pipe.process(_msg("m1", "inbound", "5490 i5 8th 8/256 17.5", now), [], None,
                                 background="TRADER MEMORY:\n(nothing yet)\n\nOPEN OFFERS:\n(none)",
                                 standing={"gst_terms": "plus_gst", "grade": "grade_a"})
    assert first.gst_terms == "plus_gst" and first.condition == "grade_a", first
    assert "gst_terms_from_memory" in first.flags and "condition_from_memory" in first.flags, first.flags
    assert second.gst_terms == "cash" and "gst_terms_from_memory" not in second.flags  # what the offer says wins
    line = replies.recap_line({**first.model_dump(), "their_price_inr": 17500})
    assert line.count("(as you mentioned)") == 2, line


def _note_fact(**kw):
    from purchase_agent.njt.extract import NoteFact
    base = dict(kind="terms", subject="gst_terms", value="cash", scope="all_stock", quote="cash party")
    return NoteFact(**{**base, **kw})


def test_a_buyers_note_becomes_facts_kept_until_a_new_note_says_otherwise(tmp_path):
    """DEC-217 (29 Nov): a buyer's note is read into the facts the agent acts on, each checked as memory's are (its
    own words, allowed kinds and values, no money, never another number); a cleared note keeps them; a new note
    changes only what it restates; the trader's own later word ends a note's fact. Invented note and number."""
    from purchase_agent.njt import memory
    store, key = Store(tmp_path / "m.db"), "919800000001"
    d0 = datetime(2026, 11, 29, 11, 0, tzinfo=IST_TZ)
    memory.sync_buyer_notes(store, [{"phone": "+91 98000 00001", "memory_notes": "Cash party, no Macs, rate 17.5k"}], d0)
    note = store.memory_facts_of_kind("buyer_note")[0]
    assert memory.note_input(note["value"]).endswith("rate [amount]")  # amounts hidden from the reader
    counts = memory.apply_note_facts(store, note, [
        _note_fact(), _note_fact(kind="deals", subject="mac", value="not_in", scope=None, quote="no Macs"),
        _note_fact(subject="grade", value="grade_a", quote="all grade A"),  # words the note doesn't hold
        _note_fact(kind="profile", subject="other_number", value="9800000002", scope=None, quote="Cash party"),
        _note_fact(kind="profile", subject="best_time", value="rate [amount]", scope=None, quote="rate [amount]")], d0)
    held = lambda at: {(f["kind"], f["subject"]): (f["value"], f["origin"]) for f in store.memory_facts(key, at.isoformat())
                       if f["kind"] != "buyer_note"}
    assert held(d0) == {("terms", "gst_terms"): ("cash", "buyer_note"), ("deals", "mac"): ("not_in", "buyer_note")}, counts
    assert memory.standing_terms(store, key, d0) == {"gst_terms": "cash", "from_note": ["gst_terms"]}
    d1 = d0 + timedelta(days=1)
    memory.sync_buyer_notes(store, [{"phone": "+91 98000 00001", "memory_notes": ""}], d1)  # cleared
    assert held(d1) == held(d0) and not store.memory_facts_of_kind("buyer_note")
    d2 = d1 + timedelta(days=1)
    memory.sync_buyer_notes(store, [{"phone": "+91 98000 00001", "memory_notes": "Now gives a GST bill"}], d2)
    new = store.memory_facts_of_kind("buyer_note")[0]
    memory.apply_note_facts(store, new, [_note_fact(value="plus_gst", quote="gives a GST bill")], d2)
    assert held(d2) == {("terms", "gst_terms"): ("plus_gst", "buyer_note"), ("deals", "mac"): ("not_in", "buyer_note")}
    d3 = d2 + timedelta(hours=2)
    said = _msg("m1", "inbound", "sir ab sab cash me hi dunga", d3)
    memory.apply_changes(store, key, key, [_change(value="cash", quote="sab cash me")], [said], d3, {})
    assert held(d3)[("terms", "gst_terms")] == ("cash", "trader")  # the trader's own later word wins
    store.close()


def test_a_buyers_note_is_read_once(tmp_path, monkeypatch):
    """DEC-217: each new or changed note gets one small AI call, after the replies; read, it isn't read again."""
    from types import SimpleNamespace as NS
    from purchase_agent.njt import memory
    from purchase_agent.njt.extract import NoteFacts
    jobs.ROOT = tmp_path
    s = get_settings()
    s = s.model_copy(update={"memory": {**s.memory, "enabled": True, "read_notes": True}})
    store = Store(tmp_path / "live.db")
    now = datetime(2026, 11, 29, 11, 0, tzinfo=IST_TZ)
    memory.sync_buyer_notes(store, [{"phone": "+91 98000 00001", "memory_notes": "Only deals in lots"}], now)
    seen = []

    def fake_read(llm, text, model=None):
        seen.append(text)
        return NS(parsed=NoteFacts(facts=[_note_fact(subject="sells_as", value="lots", quote="deals in lots")]))

    monkeypatch.setattr(jobs, "read_note_facts", fake_read)
    pipe = pipeline.Pipeline(s, SimpleNamespace(sheet_hash="stub", price=lambda q: PriceResult(status="incomplete")),
                             llm=object())
    j = jobs.Jobs(s, store, meta(), pipe)
    j._note_facts(now)
    j._note_facts(now + timedelta(minutes=5))
    assert len(seen) == 1 and seen[0].startswith("BUYER'S NOTE:"), seen
    facts = [(f["subject"], f["value"]) for f in store.memory_facts("919800000001", now.isoformat()) if f["kind"] == "terms"]
    assert facts == [("sells_as", "lots")], facts
    store.close()


def test_terms_from_a_buyers_note_are_said_back_as_discussed(monkeypatch):
    """DEC-217: a term a buyer's note gave fills an offer that leaves it out, flagged, and is said back "(as
    discussed)": the trader never said it to the agent. Invented offer."""
    from purchase_agent.njt import replies
    now = datetime(2026, 11, 29, 12, 0, tzinfo=IST_TZ)
    unstated = {**ITEM, "gst_terms": "unknown", "condition_norm": "unknown"}
    monkeypatch.setattr(pipeline, "extract", lambda llm, message, context, per_call, asked=None, background=None: SimpleNamespace(
        parsed=MessageExtraction(intent="new_offer", items=[ExtractedItem(**unstated)], asks=[]),
        from_cache=True, model="stub", prompt_version="extract_v17", usage=None))
    pipe = pipeline.Pipeline(get_settings(), SimpleNamespace(sheet_hash="stub", price=lambda q: PriceResult(status="incomplete")),
                             llm=None)
    first, = pipe.process(_msg("m1", "inbound", "5490 i5 8th 8/256 17.5", now), [], None,
                          background="TRADER MEMORY:\n(nothing yet)\n\nOPEN OFFERS:\n(none)",
                          standing={"gst_terms": "cash", "grade": "as_is", "from_note": ["gst_terms", "grade"]})
    assert "terms_from_buyer_note" in first.flags and "gst_terms_from_memory" in first.flags, first.flags
    line = replies.recap_line({**first.model_dump(), "their_price_inr": 17500})
    assert line.count("(as discussed)") == 2 and "(as you mentioned)" not in line, line


def test_a_number_not_on_the_traders_tab_that_sends_an_offer_is_added_unticked(tmp_path, monkeypatch):
    """DEC-222 (25-30 Nov: 26 of 41 offer threads came from 5 numbers on no row of the Traders tab, which the agent may
    never answer, and nobody was told): the number is added to the tab once, agent_enabled unticked, with a dated note;
    nothing is sent to it. A trader already on the tab is left alone. Invented messages."""
    jobs.ROOT = tmp_path
    s = get_settings()
    store = Store(tmp_path / "live.db")
    monkeypatch.setattr(pipeline, "extract", lambda llm, message, context, per_call, asked=None, background=None: SimpleNamespace(
        parsed=MessageExtraction(intent="new_offer", items=[ExtractedItem(**ITEM)], asks=[]), from_cache=True,
        model="stub", prompt_version="stub", usage=None))
    pipe = pipeline.Pipeline(s, SimpleNamespace(sheet_hash="stub", price=lambda q: PriceResult(status="incomplete")),
                             llm=object())
    j = jobs.Jobs(s, store, meta(), pipe)
    j.talk.sheet_read, j.talk.traders = True, {}
    start = datetime.now(IST_TZ)
    store.add_event("meta", "inbound", json.dumps(fake_meta.inbound_body("5490 i5 8th 8/256 17.5", at=start)))
    j.run(now=start + timedelta(minutes=1))
    store.add_event("meta", "inbound", json.dumps(fake_meta.inbound_body("5480 i5 7th 8/256 15k",
                                                                         at=start + timedelta(minutes=5))))
    j.run(now=start + timedelta(minutes=6))
    updates = store.unsynced_trader_updates()
    assert len(updates) == 1 and updates[0]["fields"] == {"agent_enabled": False}, updates
    assert updates[0]["note"].startswith(jobs.UNLISTED_NOTE) and "tick agent_enabled" in updates[0]["note"]
    assert not store.outgoing(("sent", "waiting"), updates[0]["phone"])  # nothing to it
    listed = Store(tmp_path / "listed.db")
    k = jobs.Jobs(s, listed, meta(), pipe)
    k.talk.sheet_read, k.talk.traders = True, {fake_meta.TRADER: {"phone": f"+{fake_meta.TRADER}", "agent_enabled": "TRUE"}}
    listed.add_event("meta", "inbound", json.dumps(fake_meta.inbound_body("5490 i5 8th 8/256 17.5", at=start)))
    k.run(now=start + timedelta(minutes=1))
    assert not listed.unsynced_trader_updates()
    store.close()
    listed.close()


def test_a_promise_is_reminded_twice_then_dropped(tmp_path):
    from purchase_agent.njt import memory
    store, key, quiet = Store(tmp_path / "m.db"), "919800000001", ["21:00", "08:00"]
    cfg = {"reminder_after_days": 2, "reminders_max": 2, "reminder_hold_hours": 3}
    said = datetime(2026, 11, 24, 11, 0, tzinfo=IST_TZ)  # a Tuesday; "kal": due Wed 25 Nov 18:00
    m1 = _msg("m1", "inbound", "kal list bhejta hu", said)
    store.add_message(m1)
    store.set_memory_run(key, said.isoformat(), said.isoformat())  # memory has read the chat
    memory.apply_changes(store, key, key, [_change(kind="promise", subject="stock list", value=None, scope=None,
                                                   due="2026-11-25", quote="kal list bhejta hu")], [m1], said, cfg)

    holidays = {"2026-11-27": "Kanakadasa Jayanti"}

    def due_at(day, hour, minute=0):
        return memory.reminders_due(store, datetime(2026, 11, day, hour, minute, tzinfo=IST_TZ), 24, quiet, cfg, holidays)

    assert due_at(26, 10) == []  # the first reminder comes 2 days after its time (Fri 27 Nov 18:00)
    assert due_at(27, 19) == []  # due, but a bank holiday in Karnataka
    assert due_at(27, 22) == []  # and night
    first = due_at(28, 10)
    assert [d["number"] for d in first] == [1] and first[0]["inside"] is False, first  # their last message 4 days ago
    store.add_message(_msg("m2", "inbound", "hello sir", datetime(2026, 11, 28, 6, 30, tzinfo=IST_TZ)))
    assert due_at(28, 10) == []  # memory hasn't read their new message yet: it may be the delivery
    store.set_memory_run(key, datetime(2026, 11, 28, 6, 30, tzinfo=IST_TZ).isoformat(), said.isoformat())
    assert due_at(28, 9) == []  # they wrote under 3 hours ago: not in the middle of a conversation
    assert due_at(28, 10)[0]["inside"] is True  # they wrote today: plain text
    store.add_ask("m2", key, "question", "Which models do you need?", "2026-11-28T06:30:00+05:30", status="needs_reply")
    assert due_at(28, 10) == []  # NJT owes them an answer first
    store.db.execute("UPDATE asks SET status = 'answered'")
    store.mark_reminded(first[0]["fact"]["fact_id"], datetime(2026, 11, 28, 10, 0, tzinfo=IST_TZ).isoformat(), "sent")
    assert due_at(28, 12) == []  # the second: 2 days after the first went (Mon 30 Nov 10:00) ...
    assert due_at(29, 19) == []  # ... a Sunday, so Monday ...
    assert due_at(30, 9) == []  # ... and never sooner than 2 days after the first went (Mon 10:00)
    second = due_at(30, 11)
    assert [(d["number"], d["late"]) for d in second] == [(2, False)], second
    store.mark_reminded(second[0]["fact"]["fact_id"], datetime(2026, 11, 30, 11, 0, tzinfo=IST_TZ).isoformat(), "sent")
    assert due_at(30, 16) == []  # no third
    gone = datetime(2026, 12, 1, 19, 0, tzinfo=IST_TZ)
    assert memory.reminders_due(store, gone, 24, quiet, cfg) == []
    assert not [f for f in store.memory_facts(key, gone.isoformat()) if f["kind"] == "promise"]  # dropped after the second
    assert [f for f in store.memory_facts(key, datetime(2026, 12, 1, 12, 0, tzinfo=IST_TZ).isoformat())
            if f["kind"] == "promise"]  # still remembered until then
    store.close()


def test_a_file_can_deliver_a_promise_and_it_is_postponed_twice_at_most(tmp_path):
    from purchase_agent.njt import memory
    store, key = Store(tmp_path / "m.db"), "919800000001"
    d0 = datetime(2026, 11, 24, 11, 0, tzinfo=IST_TZ)
    said = _msg("m1", "inbound", "kal list bhejta hu", d0)
    promise = _change(kind="promise", subject="stock list", value=None, scope=None, due="2026-11-25",
                      quote="kal list bhejta hu")
    memory.apply_changes(store, key, key, [promise], [said], d0, {})

    def open_id(at):  # the open promise as the writer sees it (OPEN PROMISES: [P-xxxxxx])
        return memory.promise_id(next(f for f in store.memory_facts(key, at.isoformat()) if f["kind"] == "promise"))

    sent = _msg("m2", "inbound", "", d0 + timedelta(days=1)).model_copy(update={"attachment_kind": "pdf", "msg_type": "document"})
    counts = memory.apply_changes(store, key, key, [
        _change(action="add", kind="stock", subject="5420", value="has", scope=None, source_message_id="m2", quote=""),
        _change(action="done", kind="promise", promise="P-000000", subject="stock list", value=None, scope=None,
                source_message_id="m2", quote=""),  # names no open promise: nothing ends
        _change(action="done", kind="promise", promise=open_id(d0), subject="list", value=None, scope=None,
                source_message_id="m2", quote="")], [sent], d0 + timedelta(days=1), {})  # its id, whatever the words
    assert counts["memory: ended"] == 1 and counts["memory change dropped: quote not in the message"] == 1, counts
    assert counts["memory change dropped: names no open promise"] == 1, counts
    assert not [f for f in store.memory_facts(key, (d0 + timedelta(days=1)).isoformat()) if f["kind"] == "promise"]

    def postpone(n, day):  # "Monday tak", "Wednesday tak", "Friday tak"
        m = _msg(f"p{n}", "inbound", f"list {day} tak", d0 + timedelta(days=2 * n))
        return memory.apply_changes(store, key, key, [_change(action="replace", kind="promise", promise=open_id(m.sent_at),
                                                              subject="the list", value=None, scope=None,
                                                              due=f"2026-12-0{n + 1}", source_message_id=f"p{n}",
                                                              quote=f"{day} tak")],
                                    [m], d0 + timedelta(days=2 * n), {"postponements_max": 2})

    memory.apply_changes(store, key, key, [promise.model_copy(update={"source_message_id": "q1"})],
                         [said.model_copy(update={"message_id": "q1"})], d0, {})
    store.mark_reminded(store.memory_facts(key, d0.isoformat())[0]["fact_id"], d0.isoformat(), "sent")
    postpone(1, "Monday")
    postpone(2, "Wednesday")
    open_now = [f for f in store.memory_facts(key, (d0 + timedelta(days=4)).isoformat()) if f["kind"] == "promise"]
    assert [(f["postponements"], f["reminders"]) for f in open_now] == [(2, 1)], open_now  # the reminder carried
    counts = postpone(3, "Friday")
    assert counts["memory: promise dropped, postponed too often"] == 1, counts
    assert not [f for f in store.memory_facts(key, (d0 + timedelta(days=6)).isoformat()) if f["kind"] == "promise"]
    store.close()


def test_an_offer_of_the_promised_model_closes_it_and_the_writer_sees_what_was_sent(tmp_path):
    from purchase_agent.njt import memory, replies
    store, key = Store(tmp_path / "m.db"), "919800000001"
    d0 = datetime(2026, 11, 24, 11, 0, tzinfo=IST_TZ)
    said = _msg("m1", "inbound", "5420 aa jayega 2 din me, tab bhejta hu", d0)
    memory.apply_changes(store, key, key, [_change(kind="promise", subject="5420 offer", value=None, scope=None,
                                                   due="2026-11-26", quote="tab bhejta hu")], [said], d0, {})
    other = _msg("m2", "inbound", "HP 840 G5 i5 8th 8/256 19k", d0 + timedelta(days=2))
    offer = _msg("m3", "inbound", "dell 5420 i5 11th 8/256 22k", d0 + timedelta(days=3))
    store.save_records([{"record_id": "m2-1", "message_id": "m2", "item_index": 1, "item": "HP 840 G5 i5-8 8/256"},
                        {"record_id": "m3-1", "message_id": "m3", "item_index": 1, "item": "Dell 5420 i5-11 8/256"}])
    text = memory.render_input([other, offer], store.memory_facts(key, d0.isoformat()), d0 + timedelta(days=3),
                               lambda m: memory.describe(store, m))
    pid = memory.promise_id(store.memory_facts(key, d0.isoformat())[0])
    assert f"OPEN PROMISES:\n- [{pid}] 5420 offer: due 26 Nov" in text and "[read as: Dell 5420 i5-11 8/256]" in text, text
    assert memory.close_by_offers(store, key, key, [other], d0 + timedelta(days=2)) == Counter()  # another model
    closed = memory.close_by_offers(store, key, key, [other, offer], d0 + timedelta(days=3))
    assert closed["memory: promise closed by an offer of its model"] == 1, closed
    assert not store.memory_facts(key, (d0 + timedelta(days=3)).isoformat())
    assert replies.promised(["stock list", "photos"]) == "stock list and photos"
    assert replies.promised(["stock list", "photos", "5420 offer"], "hi") == "stock list, photos aur 5420 offer"
    batches = memory.reminder_batches([{"chat_id": key, "inside": True, "number": 1, "fact": {"subject": "stock list"}},
                                       {"chat_id": key, "inside": True, "number": 2, "fact": {"subject": "photos"}}])
    assert len(batches) == 1 and len(batches[0]["facts"]) == 2 and batches[0]["number"] == 2, batches  # one message
    store.close()


def test_buyer_notes_feed_memory_and_the_summary_keeps_them_apart(tmp_path):
    from purchase_agent.njt import memory
    store, key = Store(tmp_path / "m.db"), "919800000001"
    now = datetime(2026, 11, 24, 12, 0, tzinfo=IST_TZ)
    m1 = _msg("m1", "inbound", "sab rate +gst hota hai", now - timedelta(days=1))
    memory.apply_changes(store, key, key, [_change()], [m1], now - timedelta(days=1), {})
    row = {"phone": "+91 98000 00001", "memory_notes": "Prefers a call after 12. Spoke on 22 Nov."}
    memory.sync_buyer_notes(store, [row], now)
    card = memory.card(store, key, key, now, {})
    assert "Buyer's note: Prefers a call after 12" in card and "GST terms" in card, card
    assert "Buyer's note" not in memory.summary(store, key, now) and "GST terms" in memory.summary(store, key, now)
    memory.sync_buyer_notes(store, [row], now + timedelta(minutes=1))  # unchanged: nothing new
    memory.sync_buyer_notes(store, [{**row, "memory_notes": "Moved to Pune."}], now + timedelta(minutes=2))
    notes = [f["value"] for f in store.memory_facts(key, (now + timedelta(minutes=3)).isoformat()) if f["kind"] == "buyer_note"]
    assert notes == ["Moved to Pune."], notes  # a changed note replaces the old one
    counts = memory.sync_buyer_notes(store, [{**row, "memory_notes": "FALSE"}], now + timedelta(minutes=4))
    assert counts == {"memory: buyer note ended": 1}, counts  # 26 Nov: a checkbox's value is no note (and ends one)
    assert not [f for f in store.memory_facts(key, (now + timedelta(minutes=5)).isoformat()) if f["kind"] == "buyer_note"]
    store.close()


def test_a_reminder_days_late_is_skipped_not_sent_stale(tmp_path):
    from purchase_agent.njt import memory
    store, key = Store(tmp_path / "m.db"), "919800000001"
    cfg = {"reminder_after_days": 2, "reminders_max": 2, "reminder_late_days": 3, "reminder_hold_hours": 3}
    said = datetime(2026, 11, 24, 11, 0, tzinfo=IST_TZ)
    m1 = _msg("m1", "inbound", "kal list bhejta hu", said)
    store.add_message(m1)
    store.set_memory_run(key, said.isoformat(), said.isoformat())
    memory.apply_changes(store, key, key, [_change(kind="promise", subject="stock list", value=None, scope=None,
                                                   due="2026-11-25", quote="kal list bhejta hu")], [m1], said, cfg)
    on_time = memory.reminders_due(store, datetime(2026, 11, 28, 10, 0, tzinfo=IST_TZ), 24, None, cfg)
    assert [d["late"] for d in on_time] == [False], on_time
    after_days_off = memory.reminders_due(store, datetime(2026, 12, 1, 10, 0, tzinfo=IST_TZ), 24, None, cfg)
    assert [d["late"] for d in after_days_off] == [True], after_days_off  # sending was off for days: skipped
    store.close()


def test_a_promise_time_before_the_message_is_a_misread(tmp_path):
    from purchase_agent.njt import memory
    store, key = Store(tmp_path / "m.db"), "919800000001"
    said = datetime(2026, 11, 24, 23, 50, tzinfo=IST_TZ)  # read by memory after midnight
    m1 = _msg("m1", "inbound", "kal list bhejta hu", said)
    counts = memory.apply_changes(store, key, key, [_change(kind="promise", subject="stock list", value=None, scope=None,
                                                            due="2026-11-20", quote="kal list bhejta hu")], [m1],
                                  said + timedelta(minutes=20), {})
    assert counts["memory change dropped: due before it was said"] == 1, counts
    assert "Tue 24 Nov 2026 23:50" in memory.render_input([m1], [], said + timedelta(minutes=20))  # the message's own day
    store.close()


def test_a_remembered_term_never_sends_a_counter_alone():
    from purchase_agent.njt import guardrails
    record = {"flags": "gst_terms_from_memory, condition_from_memory", "llm_confidence": "high", "ratio": 1.1,
              "their_price_inr": 18000, "qty": 10}
    reasons = guardrails.counter_gates(record, 0, {"auto_counter": "TRUE"}, get_settings())
    said = [r for r in reasons if "assumed or unusual" in r]
    assert said and "GST terms from what the trader said earlier" in said[0] and "grade from what" in said[0], reasons


def test_a_promise_reminder_goes_at_once_or_to_a_person(tmp_path, monkeypatch):
    """Review of 25 Nov: a reminder is sent at once or handed to a person, never left to go later without its holds;
    never in a group; never to a trader who opted out; held while the trader has just written."""
    from purchase_agent.njt import conversation, guardrails, memory
    from purchase_agent.njt.conversation import EVERY_SEND, Conversation
    monkeypatch.setattr(conversation, "get_secrets", lambda: SimpleNamespace(agent_sending_enabled=True))
    s = get_settings()
    s = s.model_copy(update={"memory": {**s.memory, "enabled": True, "reminders": True, "reminder_template": None},
                             "conversation": {**s.conversation, "greetings": False}})
    sent = []

    class Channel:
        def send_text(self, to, text, client_id=None, reply_to=None):
            sent.append(text)
            return f"wamid.{client_id}"

    store = Store(tmp_path / "r.db")
    talk = Conversation(s, store, Channel())
    dm = guardrails.chat_key(s.channel["allowed_test_recipients"][0])
    group, stopped, off = f"{guardrails.GROUP}120363000000000001", "919800000003", "919800000004"
    talk.traders = {dm: {"agent_enabled": "TRUE", "pilot": "TRUE"}}
    talk.sending_enabled = talk.sheet_read = True
    said, today = datetime(2026, 11, 24, 11, 0, tzinfo=IST_TZ), datetime(2026, 11, 28, 6, 30, tzinfo=IST_TZ)
    for n, chat in enumerate((dm, group, stopped, off)):  # "kal list bhejta hu" on Tue; a word from them on Sat morning
        m = _msg(f"p{n}", "inbound", "kal list bhejta hu", said, chat)
        store.add_message(m)
        store.add_message(_msg(f"h{n}", "inbound", "hello sir", today, chat))
        store.set_memory_run(chat, today.isoformat(), today.isoformat())
        memory.apply_changes(store, chat, chat, [_change(kind="promise", subject="stock list", value=None, scope=None,
                                                         due="2026-11-25", source_message_id=f"p{n}",
                                                         quote="kal list bhejta hu")], [m], said, {})
    store.add_opt_out(stopped, today.isoformat())

    def reminders(chat):
        return [f["reminders"] for f in store.memory_facts(chat, today.isoformat()) if f["kind"] == "promise"]

    now = datetime(2026, 11, 28, 10, 0, tzinfo=IST_TZ)  # Saturday: the first reminder is due (Friday was a holiday)
    talk.busy = {dm}  # the trader's newer message isn't read yet
    talk.remind_promises(now)
    assert sent == [] and reminders(dm) == [0], (sent, reminders(dm))  # held, and not used up
    asks = {a["chat_id"]: a for a in store.asks(None, ("needs_reply",))}
    assert set(asks) == {group, off}, asks  # a group, and a trader the agent can't write to: a person follows up
    assert asks[group]["action"] == "In a group" and asks[off]["action"] == "The reminder couldn't go", asks
    assert reminders(stopped) == [1] and stopped not in asks  # opted out: skipped, nobody chases them
    talk.busy = set()
    talk.remind_promises(now)
    assert sent == ["Hello sir, any update on the stock list you mentioned?"], sent
    assert reminders(dm) == [1] and [r["status"] for r in store.outgoing(EVERY_SEND, dm)] == ["sent"]
    talk.remind_promises(now + timedelta(minutes=5))
    assert len(sent) == 1  # once
    store.close()


def test_a_remembered_term_never_overrides_what_the_offer_said(monkeypatch):
    """Review of 25 Nov (C1): a term the trader said for all their stock fills only what an offer leaves out, also
    after an answer is laid over the offer; a value the offer took from memory keeps its flag through the answer, so
    an automatic counter still never goes on it."""
    s = get_settings()
    pipe = pipeline.Pipeline(s, SimpleNamespace(sheet_hash="stub", price=lambda q: PriceResult(status="incomplete")), llm=None)
    now = datetime(2026, 11, 24, 12, 0, tzinfo=IST_TZ)
    answer_reading = {**ITEM, "references_previous": True, "gst_terms": "unknown", "condition_norm": "unknown", "qty": 50}
    answer = {"record_id": "m2-1", "message_id": "m2", "extracted": answer_reading, "intent": "details_answer"}
    standing = {"gst_terms": "plus_gst", "grade": "grade_a"}
    m2 = _msg("m2", "inbound", "50 pcs", now)
    said_cash = pipe.carried(m2, answer, {**ITEM, "gst_terms": "cash", "condition_norm": "as_is"}, "", standing)
    assert (said_cash.gst_terms, said_cash.condition) == ("cash", "as_is"), said_cash  # what the offer said stands
    assert "from_memory" not in said_cash.flags, said_cash.flags
    remembered = pipe.carried(m2, answer, {**ITEM, "gst_terms": "plus_gst", "condition_norm": "grade_a"},
                              "gst_terms_from_memory, condition_from_memory", standing)
    assert "gst_terms_from_memory" in remembered.flags and "condition_from_memory" in remembered.flags, remembered.flags
    unsaid = pipe.carried(m2, answer, {**ITEM, "gst_terms": "unknown", "condition_norm": "unknown"}, "", standing)
    assert unsaid.gst_terms == "plus_gst" and "gst_terms_from_memory" in unsaid.flags, unsaid  # still missing: filled
    items, flags = pipeline._with_standing([ExtractedItem(**answer_reading)], standing)
    assert items[0].gst_terms == "unknown" and flags == [[]]  # an answer isn't filled before it meets its offer
    from purchase_agent.njt import replies
    line = replies.recap_line({**remembered.model_dump(), "their_price_inr": 17500})
    assert line.count("Grade A") == 1 and "Grade A (as you mentioned)" in line, line


def test_an_item_whose_model_or_price_isnt_in_the_message_goes_to_a_person(monkeypatch):
    """Review of 25 Nov (I8): the reader's own raw_span isn't trusted alone."""
    now = datetime(2026, 11, 24, 12, 0, tzinfo=IST_TZ)
    item = {**ITEM, "raw_span": "ok 10 pcs", "model_raw": "5490", "price_text": "17.5", "references_previous": False}
    monkeypatch.setattr(pipeline, "extract", lambda llm, message, context, per_call, asked=None, background=None: SimpleNamespace(
        parsed=MessageExtraction(intent="new_offer", items=[ExtractedItem(**item)], asks=[]), from_cache=True,
        model="stub", prompt_version="extract_v17", usage=None))
    pipe = pipeline.Pipeline(get_settings(), SimpleNamespace(sheet_hash="stub", price=lambda q: PriceResult(status="incomplete")),
                             llm=None)
    background = "TRADER MEMORY:\n(nothing yet)\n\nOPEN OFFERS:\n(none)"
    lifted = pipe.process(_msg("m2", "inbound", "ok 10 pcs", now), [], None, background=background)
    assert "item_not_in_message" in lifted[0].flags, lifted[0].flags
    stated = pipe.process(_msg("m3", "inbound", "ok 10 pcs 5490 at 17.5", now), [], None, background=background)
    assert "item_not_in_message" not in stated[0].flags, stated[0].flags


@pytest.mark.parametrize("text, model, mine", [
    ("Dell Latitude 7470 | 7480 i5 7th 8/256 Rate 15,900", "Latitude 7480", True),
    ("Lenovo T or X 14 8th i5 8/256 @14500", "T 14", True),
    ("OptiPlex 7070/7080 i5 9th @ 19500", "OptiPlex 7080", True),
    ("HP EliteBook 840 G6 & 830 G6 i5 8th @ 10200", "EliteBook 830 G6", True),
    ("Lenovo T480 i5 8th 8/256 @ 17800", "Latitude 7480", False),
])
def test_options_that_share_words_are_in_the_message(monkeypatch, text, model, mine):
    """DEC-230 (the eval check, 1 Dec: 7 of 200 live messages): "Dell Latitude 7470 | 7480" is read as two items, as the
    guide's rule 7 says, but "Latitude 7480" isn't written as one piece, so the second went to a person as taken from
    the chat's history. A model whose every word is in the message is in it; one that isn't still goes to a person.
    Invented offers."""
    now = datetime(2026, 11, 24, 12, 0, tzinfo=IST_TZ)
    price = text.rsplit(" ", 1)[1].lstrip("@")
    item = {**ITEM, "raw_span": text, "model_raw": model, "price_text": price, "references_previous": False}
    monkeypatch.setattr(pipeline, "extract", lambda llm, message, context, per_call, asked=None, background=None: SimpleNamespace(
        parsed=MessageExtraction(intent="new_offer", items=[ExtractedItem(**item)], asks=[]), from_cache=True,
        model="stub", prompt_version="extract_v17", usage=None))
    pipe = pipeline.Pipeline(get_settings(), SimpleNamespace(sheet_hash="stub", price=lambda q: PriceResult(status="incomplete")),
                             llm=None)
    background = "TRADER MEMORY:\n(nothing yet)\n\nOPEN OFFERS:\n(none)"
    r = pipe.process(_msg("m4", "inbound", text, now), [], None, background=background)
    assert ("item_not_in_message" not in r[0].flags) == mine, (model, r[0].flags)


def test_memory_reads_in_real_time_and_promises_say_no_numbers(tmp_path):
    """Review of 25 Nov: Meta's times are stored in UTC and ours in India time; memory reads them in the order they
    were sent (I5). A promise's words never carry a quantity or a rate (I3), and one that names nothing is asked
    after in general words (M2). A time earlier the same day is kept from the message (M4). After a postponement the
    next reminder comes 2 days after the new time (M3). Amounts in a buyer's note are masked for the reader (M10)."""
    from purchase_agent.njt import memory, replies
    store, key = Store(tmp_path / "m.db"), "919800000001"
    ours = _msg("o1", "outbound", "Sir Grade A or As Is?", datetime(2026, 11, 24, 9, 0, tzinfo=IST_TZ))
    theirs = _msg("t1", "inbound", "grade A", datetime(2026, 11, 24, 4, 30, tzinfo=timezone.utc))  # 10:00 India time
    store.add_message(theirs)
    store.add_message(ours)
    new, _ = memory.prepare(store, key, key, datetime(2026, 11, 24, 11, 0, tzinfo=IST_TZ), {})
    assert [m.message_id for m in new] == ["o1", "t1"], new
    assert memory._dt(memory.newest(new)) == datetime(2026, 11, 24, 10, 0, tzinfo=IST_TZ)
    m = _msg("m1", "inbound", "aaj raat bhejta hu list, 50 pcs ka rate bhi", datetime(2026, 11, 24, 20, 0, tzinfo=IST_TZ))
    store.add_message(m)
    counts = memory.apply_changes(store, key, key, [
        _change(kind="promise", subject="50 pcs rate", value=None, scope=None, due="2026-11-24", quote="50 pcs ka rate"),
        _change(kind="promise", subject="list", value=None, scope=None, due="2026-11-24", quote="aaj raat bhejta hu")],
        [m], m.sent_at, {"banned": ["payment"]})
    assert counts["memory change dropped: a quantity or rate in a promise"] == 1, counts
    kept = [f for f in store.memory_facts(key, m.sent_at.isoformat()) if f["kind"] == "promise"]
    assert [(f["subject"], memory._dt(f["due_at"])) for f in kept] == [("list", m.sent_at)], kept  # from when it was said
    assert replies.promise_reminder(["update"]) == "Hello sir, any update on what you mentioned?"
    assert replies.promise_reminder(["update", "photos"], "hi") == "Sir, photos ka kya update hai?"
    cfg = {"reminder_after_days": 2, "reminders_max": 2}
    first = {**kept[0], "reminders": 1, "reminded_at": "2026-11-26T20:00:00+05:30", "due_at": "2026-11-28T18:00:00+05:30"}
    assert memory._dt(memory.expiry_after_reminder(first, datetime(2026, 11, 30, 18, 0, tzinfo=IST_TZ), cfg)) \
        == datetime(2026, 12, 2, 18, 0, tzinfo=IST_TZ)  # the last reminder: kept 2 days more, then dropped
    store.db.execute("UPDATE memory_facts SET reminders = 1, reminded_at = ?, due_at = ?",
                     ("2026-11-26T20:00:00+05:30", "2026-11-28T18:00:00+05:30"))  # reminded, then "Saturday tak"
    store.set_memory_run(key, m.sent_at.isoformat(), m.sent_at.isoformat())
    later = datetime(2026, 11, 30, 18, 30, tzinfo=IST_TZ)
    due = memory.reminders_due(store, later, 24, None, cfg)
    assert [d["number"] for d in due] == [2], due  # 2 days after the new time, not 4
    store.close()
    note = {"kind": "buyer_note", "subject": "note", "value": "sells 5490 at 18k, last 17.5", "said_at": "2026-11-24T10:00:00+05:30",
            "origin": "buyer_note", "due_at": None, "scope": None}
    assert memory._fact_line(note, masked=True) == "Buyer's note: sells 5490 [amount], last [amount] (noted 24 Nov)"


def test_messages_sent_in_the_same_second_are_each_others_context(tmp_path):
    """DEC-253 (15 Dec: a trader sent three texts in one second, a size, a split and a quantity; each was read without
    the other two, so each took its item from a buyer's question of the day before: two offers, both the wrong item).
    WhatsApp times a message to the second: a message's context holds the ones sent in its second that came in before
    it, in the order they came, never itself or one after it; a message updated later keeps its place. Invented."""
    store, chat = Store(tmp_path / "t.db"), "919800000001"
    at = datetime(2026, 12, 15, 9, 16, 33, tzinfo=timezone.utc)
    store.add_message(_msg("ask", "echo", "i5 10th 8/256 required", at - timedelta(hours=20)))
    for n, text in enumerate(["23.5 and 24 both", "half half", "500 quantity"], start=1):
        store.add_message(_msg(f"s{n}", "inbound", text, at))
    store.update_message(store.get_message("s1"))  # its file fetched, say: still where it came in
    context = lambda mid: [m.message_id for m in store.chat_messages(chat, at, 8, mid)]  # noqa: E731
    assert context("s3") == ["ask", "s1", "s2"]
    assert context("s1") == ["ask"]
    assert [m.message_id for m in store.chat_messages(chat, at, 8)] == ["ask"]  # no message named: before its second only
    assert [m.message_id for m in store.chat_context(chat, at, 48, 30, 1, "s2")] == ["ask", "s1"]
    store.close()


def test_a_traders_answer_in_utc_comes_after_our_question_in_india_time(tmp_path):
    """25 Nov: Meta's times are kept in UTC and ours in India time. Compared as text, a trader's answer within 5.5
    hours of our question looked older than it: the reader's context left our question out, and the agent didn't see
    the answer (inbound_since) until hours later. Every comparison is by the moment each was sent."""
    store, chat = Store(tmp_path / "t.db"), "919800000001"
    asked_at = datetime(2026, 11, 24, 10, 1, tzinfo=IST_TZ)
    store.add_message(_msg("in1", "inbound", "5490 i5 8th 8/256 17.5", datetime(2026, 11, 24, 4, 30, tzinfo=timezone.utc)))
    store.add_message(_msg("out1", "outbound", "Sir Grade A or As Is?", asked_at))
    store.add_message(_msg("in2", "inbound", "grade A", datetime(2026, 11, 24, 4, 35, tzinfo=timezone.utc)))  # 10:05 India
    answer = store.get_message("in2")
    assert [m.message_id for m in store.chat_messages(chat, answer.sent_at, 8)] == ["in1", "out1"]
    assert [m.message_id for m in store.inbound_since(chat, asked_at.isoformat())] == ["in2"]
    assert store.last_inbound_at(chat) == answer.sent_at.isoformat()
    store.close()


def _rbi_page(year, months):
    """An invented copy of RBI's holiday list page: its heading, its legend, then months and days."""
    rows = "".join(f"<tr><td>{month}</td></tr>" + "".join(
        f"<tr><td>{day}</td><td>{name}</td><td>•</td><td>Holiday under Negotiable Instruments Act</td></tr>"
        for day, name in days) for month, days in months)
    return (f"<html><p>Bengaluru regional office holiday list for the year {year}</p><table>"
            "<tr><td>•</td><td>Holiday under Negotiable Instruments Act</td></tr>"
            f"<tr><td>■</td><td>Banks’ Closing of Accounts</td></tr>{rows}</table></html>")


def test_bank_holidays_come_from_rbi_at_most_every_two_weeks(tmp_path):
    from purchase_agent.njt import holidays
    months = [("January", [(15, "Makara Sankranti"), (26, "Republic Day")]),
              ("April", [(1, "To enable to Banks to close their yearly accounts"), (14, "Dr. Ambedkar Jayanti")]),
              ("May", [(1, "May Day")]), ("August", [(15, "Independence Day")]),
              ("October", [(2, "Gandhi Jayanti"), (20, "Maha Navami"), (21, "Vijaya Dasami")]),
              ("November", [(1, "Kannada Rajyotsava"), (16, "Kanakadasa Jayanthi")]), ("December", [(25, "Christmas")])]
    found = holidays.parse(_rbi_page(2027, months), 2027)
    assert len(found) == 11 and "2027-04-01" not in found, found  # the banks' own closing of accounts is no holiday
    assert found["2027-11-16"] == "Kanakadasa Jayanthi" and holidays.checks_out(found, 2027)
    assert holidays.parse(_rbi_page(2027, months), 2028) == {}  # another year's page
    calls = []

    def fetcher(year, office):
        calls.append(year)
        return found if year == 2027 else {}

    s = get_settings()
    december = datetime(2026, 12, 1, 10, 0, tzinfo=IST_TZ)
    note = holidays.refresh(s, december, tmp_path, fetcher)
    assert calls == [2026, 2027] and "2027: 11 bank holidays" in note, (calls, note)  # from 1 Dec: next year's too
    assert holidays.refresh(s, december + timedelta(days=10), tmp_path, fetcher) is None  # not again within 14 days
    calls.clear()
    holidays.refresh(s, december + timedelta(days=15), tmp_path, fetcher)
    assert calls == [2026], calls  # only what is still missing
    days = holidays.all_holidays(s, tmp_path)
    assert "2027-11-16" in days and "2026-11-27" in days  # fetched, and config's fallback
    assert holidays.warning(s, datetime(2028, 1, 5, tzinfo=IST_TZ), tmp_path).startswith("no bank holiday list for 2028")
    assert holidays.warning(s, datetime(2027, 3, 1, tzinfo=IST_TZ), tmp_path) == ""


def test_the_webhook_watch_warns_before_messages_go_missing(tmp_path):
    """DEC-211 (20-21 Nov: the app dropped off the WhatsApp account and nothing arrived for a day, unnoticed): the
    Control tab warns of a quiet day (nights don't count), of sends with no delivery status back, of the app off the
    account's subscribed apps and of Meta's account changes; a normal day gives no warning. DEC-250 (10-11 Dec: the
    purchase number's webhook settings changed and nothing came for 19 hours, while another number on a shared account
    kept sending events): only the purchase number's events count, the quiet hours add up across the night, and a
    change to its webhook settings is a warning. Invented events and ids."""
    import json as _json
    from datetime import datetime as _dt, timedelta as _td, timezone as _tz

    from purchase_agent import watchdog
    from purchase_agent.core.store import Store

    s = get_settings()
    ist = _tz(_td(hours=5, minutes=30))
    noon = _dt(2026, 11, 20, 13, 0, tzinfo=ist)

    def store_with(events=(), sends=()):
        st = Store(tmp_path / f"w{len(list(tmp_path.iterdir()))}.db")
        for n, (kind, at, body) in enumerate(events):
            st.db.execute("INSERT INTO events (key, provider, kind, received_at, body) VALUES (?, 'meta', ?, ?, ?)",
                          (f"k{n}", kind, at.astimezone(_tz.utc).isoformat(), body))
        for n, at in enumerate(sends):
            st.db.execute("INSERT INTO outbox (reply_id, chat_id, offer_ids, action, mode, text, status, created_at, sent_at) "
                          "VALUES (?, 'c', '[]', 'ask_missing', 'auto', 'x', 'sent', ?, ?)", (f"r{n}", at.isoformat(), at.isoformat()))
        return st

    busy = store_with([("delivery", noon - _td(minutes=5), "{}")], [noon - _td(minutes=40)])
    assert watchdog.warnings(s, busy, noon, True) == []
    quiet = store_with([("inbound", noon - _td(hours=4), "{}")])
    assert any("no message or status from Meta" in w for w in watchdog.warnings(s, quiet, noon, True))
    night = noon.replace(hour=7)  # the night before 10:00: no warning, however long
    assert watchdog.warnings(s, store_with([("inbound", night - _td(hours=9), "{}")]), night, True) == []
    silent = store_with([("inbound", noon - _td(minutes=10), "{}"), ("delivery", noon - _td(hours=2), "{}")],
                        [noon - _td(minutes=m) for m in (90, 60, 30)])
    assert any("no delivery status back" in w for w in watchdog.warnings(s, silent, noon, True))
    assert any("subscribed apps" in w for w in watchdog.warnings(s, busy, noon, False))
    waba = str(s.channel["meta"]["waba_id"])  # the purchase number's account, as Meta names it in the event
    change = {"entry": [{"id": waba, "changes": [{"field": "account_update", "value": {"event": "PHONE_LINK_CHANGED"}}]}]}
    ours = {"entry": [{"id": waba, "changes": [{"field": "account_update", "value": {"event": "WEBHOOK_CONFIG_UPDATED"}}]}]}
    moved = store_with([("delivery", noon - _td(minutes=5), "{}"), ("inbound", noon - _td(hours=1), _json.dumps(change)),
                        ("inbound", noon - _td(hours=2), _json.dumps(ours))])
    said = watchdog.warnings(s, moved, noon, True)
    assert len(said) == 1 and "PHONE_LINK_CHANGED" in said[0] and "WEBHOOK_CONFIG_UPDATED" in said[0], said

    def other(field, value):  # an event of another number, on another WhatsApp account
        return _json.dumps({"entry": [{"id": "9000000000001", "changes": [
            {"field": field, "value": {"metadata": {"phone_number_id": "9000000000002"}, **value}}]}]})
    theirs = store_with([("inbound", noon - _td(hours=4), "{}"), ("delivery", noon - _td(minutes=5), other("messages", {"statuses": [{}]}))])
    assert any("no message or status from Meta" in w for w in watchdog.warnings(s, theirs, noon, True))
    still = store_with([("inbound", noon - _td(minutes=10), "{}"), ("delivery", noon - _td(hours=2), "{}"),
                        ("delivery", noon - _td(minutes=5), other("messages", {"statuses": [{}]}))],
                       [noon - _td(minutes=m) for m in (90, 60, 30)])
    assert any("no delivery status back" in w for w in watchdog.warnings(s, still, noon, True))
    evening = store_with([("inbound", noon.replace(hour=18) - _td(days=1), "{}")])  # quiet from 18:00: 2 h that evening
    assert watchdog.warnings(s, evening, noon.replace(hour=10, minute=30), True) == []
    assert any("no message or status from Meta" in w for w in watchdog.warnings(s, evening, noon.replace(hour=11), True))
    elsewhere = store_with([("delivery", noon - _td(minutes=5), "{}"),
                            ("inbound", noon - _td(hours=1), other("account_update", {"event": "WEBHOOK_CONFIG_UPDATED"}))])
    assert watchdog.warnings(s, elsewhere, noon, True) == []


def test_the_control_tab_warns_while_the_ai_calls_fail(monkeypatch):
    """DEC-239 (28 Nov-7 Dec: OpenAI's credit ran out and no trader message was read for 9 days, unnoticed): the last
    watchdog.reading_failures calls all failed at the API: a warning saying since when and what failed; one call that
    works clears it. A warning only."""
    from collections import deque

    from purchase_agent import watchdog
    from purchase_agent.core import llm

    s = get_settings()
    monkeypatch.setattr(llm, "_CALLS", deque(maxlen=50))
    llm._note_call(True)
    assert watchdog.reading_warning(s) is None
    for _ in range(2):
        llm._note_call(False, "RateLimitError (insufficient_quota)")
    assert watchdog.reading_warning(s) is None  # two in a row: not yet
    llm._note_call(False, "RateLimitError (insufficient_quota)")
    said = watchdog.reading_warning(s)
    assert said and "last 3 AI calls failed" in said and "insufficient_quota" in said and "credit" in said, said
    llm._note_call(True)
    assert watchdog.reading_warning(s) is None



# --- EXI: NJT's excess spares list on the same number (19 Dec 2026) ------------------------------------------------

def _excess_settings(enabled=True):
    s = get_settings()
    return s.model_copy(update={"excess": {**(getattr(s, "excess", None) or {}), "enabled": enabled},
                                "erp_pricing": {**s.erp_pricing, "base_url": "http://erp.invalid"}})


EXCESS_LIST = {"rfq": "EXRFQ-0001", "supplier": "Invented Spares Co", "valid_till": "2099-12-31",
               "link": "http://erp.invalid/excess_offer?token=x",
               "lines": [{"no": 1, "item_code": "RAM-8GB-DDR4-INV", "title": "8 GB DDR4 laptop RAM", "qty": 40, "price": 1100},
                         {"no": 2, "item_code": "SSD-256-NVME-INV", "title": "256 GB NVMe SSD", "qty": 25, "price": 1500},
                         {"no": 3, "item_code": "ADP-65W-DELL-INV", "title": "65W Dell adaptor", "qty": 60, "price": 450}]}


def test_excess_numbered_replies_are_read_by_code():
    from purchase_agent.njt.excess import parse_numbered
    got = parse_numbered("3 20 900\n1 - 10 pcs @ 1,050/-\n2 1450", 3)
    assert [(l.no, l.qty, l.price) for l in got] == [(3, 20, 900), (1, 10, 1050), (2, None, 1450)]
    assert parse_numbered("Dell 5490 i5 8th 8/256 17500", 3) is None  # a purchase offer stays the purchase agent's
    assert parse_numbered("4 10 900", 3) is None  # no item 4 on the list
    assert parse_numbered("3 20 900\nsend photos", 3) is None  # a line that isn't a price: not all numbers
    assert parse_numbered("", 3) is None


def test_our_excel_sent_back_is_read_by_code():
    import io
    from openpyxl import Workbook
    from purchase_agent.njt.excess import MARKER, parse_excel
    wb = Workbook()
    ws = wb.active
    ws.append([f"{MARKER} EXRFQ-0001 Invented Spares Co"])
    ws.append(["No", "Item code", "Part", "Item group", "Qty available", "Our price (₹)", "Your qty", "Your price (₹)"])
    ws.append([1, "RAM-8GB-DDR4-INV", "8 GB DDR4 laptop RAM", "Laptop RAM", 40, 1100, 15, 1000])
    ws.append([2, "SSD-256-NVME-INV", "256 GB NVMe SSD", "LAPTOP STORAGE", 25, 1500, None, None])  # not priced: left out
    ws.append([3, "ADP-65W-DELL-INV", "65W Dell adaptor", "Laptop Adaptors", 60, 450, None, "420"])  # no qty: the full quantity
    buf = io.BytesIO()
    wb.save(buf)
    got = parse_excel(buf.getvalue(), EXCESS_LIST)
    assert [(l.no, l.qty, l.price) for l in got] == [(1, 15, 1000), (3, None, 420)]
    other = Workbook()
    other.active.append(["Model", "Qty", "Price"])  # a trader's own stock list: not ours
    buf = io.BytesIO()
    other.save(buf)
    assert parse_excel(buf.getvalue(), EXCESS_LIST) is None


def test_a_reply_to_the_excess_list_goes_to_erp_and_a_purchase_offer_does_not(monkeypatch, tmp_path):
    """Coverage and routing: with a list open in the chat, numbered prices go to ERP's excess API (never the purchase
    reader) and get a record flagged excess_quote; an ordinary purchase offer in the same chat is the purchase
    agent's as before. With excess off, nothing changes."""
    import httpx
    from purchase_agent.njt import excess
    read = []
    monkeypatch.setattr(pipeline, "extract", lambda llm, message, context, per_call, asked=None, background=None: (
        read.append(message.text) or SimpleNamespace(parsed=MessageExtraction(intent="new_offer", items=[ExtractedItem(**ITEM)], asks=[]),
                                                     from_cache=True, model="stub", prompt_version="stub", usage=None)))
    monkeypatch.setattr(jobs, "ROOT", tmp_path)
    erp = []

    def answer(request):
        erp.append(dict(httpx.QueryParams(request.content.decode())))
        return httpx.Response(200, json={"message": {"ok": True, "bid": "EXBID-0001", "status": "Countered",
                                                       "reply": "Hi, our best price: 1. 65W Dell adaptor - 20 pcs - Rs 430"}})
    monkeypatch.setattr(excess, "get_secrets", lambda: SimpleNamespace(erp_mcp_api_key=SimpleNamespace(get_secret_value=lambda: "k")))
    settings = _excess_settings()
    store = Store(tmp_path / "live.db")
    now = datetime.now(timezone.utc)
    excess.remember_list(store, fake_meta.TRADER, EXCESS_LIST, ["wamid.list-1"], now)
    quote = fake_meta.inbound_body("3 20 900")
    offer = fake_meta.inbound_body("Dell 5490 i5 8th 8/256 10 pcs 17.5k cash")
    for body in (quote, offer):
        store.add_event("meta", "inbound", json.dumps(body))
    j = jobs.Jobs(settings, store, meta(), pipeline.Pipeline(settings, BrokenSheet(), llm=None))
    j.excess.transport = httpx.MockTransport(answer)
    records = j.run()
    by = {}
    for r in records:
        by.setdefault(r.message_id, []).append(r)
    q = by[quote["entry"][0]["changes"][0]["value"]["messages"][0]["id"]]
    assert len(q) == 1 and "excess_quote" in q[0].flags and q[0].outcome == "not_an_offer" and "EXBID-0001" in q[0].reason, q
    assert json.loads(erp[0]["lines"]) == [{"no": 3, "item_code": "ADP-65W-DELL-INV", "qty": 20.0, "rate": 900.0}]
    assert erp[0]["rfq"] == "EXRFQ-0001" and erp[0]["phone"] == fake_meta.TRADER
    assert read == ["Dell 5490 i5 8th 8/256 10 pcs 17.5k cash"], read  # the quote never reached the purchase reader
    assert all(r.outcome and r.tab for r in records)
    assert not store.uncovered_inbound()
    store.close()


def test_the_excess_list_goes_as_a_file_inside_the_24_hours_and_as_the_template_outside(monkeypatch, tmp_path):
    import base64
    from purchase_agent.njt import excess
    monkeypatch.setattr(excess, "get_secrets", lambda: SimpleNamespace(agent_sending_enabled=True, allowed_test_recipients=""))
    sent = []

    class Ch:
        def upload_media(self, data, mime, name):
            sent.append(("upload", name))
            return "media-1"

        def send_document(self, to, media_id, name, caption=None, client_id=None):
            sent.append(("document", to))
            return "wamid.doc"

        def send_text(self, to, text, client_id=None, reply_to=None):
            sent.append(("text", to))
            return "wamid.text"

        def send_template_document(self, to, name, language, media_id, file_name, params, client_id=None):
            sent.append(("template", name, tuple(params)))
            return "wamid.tpl"

    s = _excess_settings()
    store = Store(tmp_path / "live.db")
    now = datetime.now(timezone.utc)
    doc = {"filename": "NewJaisa-Excess-EXRFQ-0001.xlsx", "base64": base64.b64encode(b"xlsx").decode()}
    ex = {**EXCESS_LIST, "template_params": ["Invented Spares Co", "3", "31 Dec", "http://erp.invalid/x"]}
    out = excess.send_list(s, store, Ch(), fake_meta.TRADER, "list text", doc, ex, now)
    assert out["ok"] and out["sent_as"] == "template" and ("template", "njt_excess_list", tuple(ex["template_params"])) in sent
    store.add_message(meta().parse("inbound", fake_meta.inbound_body("hello"))[0])  # the trader wrote: window open
    sent.clear()
    out = excess.send_list(s, store, Ch(), fake_meta.TRADER, "list text", doc, ex, datetime.now(timezone.utc))
    assert out["sent_as"] == "document and text" and [k[0] for k in sent] == ["upload", "document", "text"]
    assert excess.open_list(store, fake_meta.TRADER, datetime.now(timezone.utc))["message_ids"] == ["wamid.doc", "wamid.text"]
    off = excess.send_list(_excess_settings(False), store, Ch(), fake_meta.TRADER, "x", doc, ex, now)
    assert not off["ok"]  # excess.enabled off: nothing goes
    store.close()
