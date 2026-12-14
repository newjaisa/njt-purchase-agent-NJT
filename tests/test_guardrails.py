"""Guardrails (Hard rules 1 and 3): never commit NJT, the send allowlist, the kill switch, the takeover pause
and the walk-away cap. One table of invented messages and situations; each must be allowed or blocked."""

import re
import string
from datetime import datetime, timedelta, timezone

import pytest

from purchase_agent.njt import replies, specs
from purchase_agent.njt.conversation import BURST_HOLDS, EVERY_SEND
from purchase_agent.njt.guardrails import Context, Outgoing, label_numbers, prices, problems

from purchase_agent.config import get_settings as _config_settings


def get_settings():
    """The config's settings with an invented test number in the allowlist, so the tests need no real number."""
    s = _config_settings()
    return s.model_copy(update={"channel": {**s.channel, "allowed_test_recipients": ["+919811111111"]}})


NOW = datetime(2026, 10, 20, 12, 0, tzinfo=timezone.utc)
TRADER = "+919811111111"  # invented
ENABLED = {"agent_enabled": "TRUE", "pilot": "TRUE", "opted_in": "TRUE"}
RECORD = {"item": "Dell 5490 i5-8 8/256 14\"", "condition": "grade_a", "target_inr": 16000.0, "gst_terms": "cash"}
OTHER = {"item": "HP 840 G5 i5-8 8/256 14\"", "condition": "grade_a", "target_inr": 14000.0, "gst_terms": "cash"}
LABEL, LABEL2 = replies.label(RECORD), replies.label(OTHER)
CONFIRM = get_settings().guardrails["subject_to_confirmation_text"]
COUNTER = replies.counter([(RECORD, 16000)], CONFIRM)  # "Our rate for this is 16k/pc cash, subject to confirmation."
COUNTER_HI = replies.counter([(RECORD, 16000)], CONFIRM, "hi")  # "Is pe humara rate 16k/pc cash hai, subject to confirmation."
LOT_QUOTE = replies.lot_quote(120, 1_243_567, "gst", CONFIRM)  # DEC-116: "... 12.43 lakh ..., subject to confirmation."


def ctx(**over) -> Context:
    base = dict(now=NOW, kill_env=True, kill_sheet=True, live_sending=False, allowed={"919811111111"}, staff=set(),
                trader=ENABLED, pilot_only=True, takeover_until=None, last_inbound_at=NOW - timedelta(hours=1),
                window_hours=24, confirmation=CONFIRM, banned=get_settings().guardrails["banned_phrases"],
                label_numbers=label_numbers([LABEL, LABEL2]), llm_banned=get_settings().guardrails["llm_reply_banned"])
    return Context(**{**base, **over})


def msg(text=COUNTER, action="counter_at_target", walk: float | None = 16800.0, **over) -> Outgoing:
    return Outgoing(**{"phone": TRADER, "text": text, "action": action,
                       "walk_aways": {LABEL: walk} if walk else {}, **over})


TWO = {LABEL: 16800.0, LABEL2: 14700.0}
CASES = [
    # (name, message, context, allowed?)
    ("a counter at target", msg(), ctx(), True),
    ("a question", msg(replies.ask("condition", [RECORD]), "ask_missing", walk=None), ctx(), True),
    ("a Grade A check", msg(replies.ask("battery", [RECORD]), "grade_a_check", walk=None), ctx(), True),
    ("price above the walk-away", msg(COUNTER.replace("16k", "17k")), ctx(), False),
    ("price as a bare number above the walk-away", msg(f"For the {LABEL}: 17200, {CONFIRM}."), ctx(), False),
    ("price as 17500/-", msg(f"For the {LABEL}: 17500/-, {CONFIRM}."), ctx(), False),
    ("price as 17500/pc", msg(f"For the {LABEL}: 17500/pc, {CONFIRM}."), ctx(), False),
    ("price as shorthand 17.5", msg(f"For the {LABEL}: 17.5 per piece, {CONFIRM}."), ctx(), False),
    ("price as shorthand 17", msg(f"For the {LABEL}: 17 cash, {CONFIRM}."), ctx(), False),
    ("price in rupees above the walk-away", msg(f"Rs 17,500 for the {LABEL}, {CONFIRM}"), ctx(), False),
    ("the model number is not a price", msg(f"{LABEL}: Grade A or As Is?", "ask_missing", walk=None), ctx(), True),
    ("RAM, storage and a quantity are not prices", msg(f"{LABEL}: still 20 pcs?", "ask_missing", walk=None), ctx(), True),
    ("two items on one line: the lower walk-away", msg(f"{LABEL} and {LABEL2}: 16k each, {CONFIRM}", walk_aways=TWO), ctx(), False),
    ("two items, each on its own line", msg(replies.counter([(RECORD, 16000), (OTHER, 14000)], CONFIRM), walk_aways=TWO), ctx(), True),
    ("price without 'subject to confirmation'", msg(f"For the {LABEL}, our price is 16k per piece."), ctx(), False),
    ("price in a question", msg(f"{LABEL}: can you do 16k?", "ask_missing"), ctx(), False),
    ("price for a lot (DEC-026)", msg(lot=True), ctx(), False),
    ("a lot quote a buyer approved, at the lot's amount (DEC-116)",
     msg(LOT_QUOTE, "lot_quote", walk=None, walk_aways={"lot": 1_243_567}, lot=True), ctx(), True),
    ("a lot quote above the lot's amount", msg(LOT_QUOTE.replace("12.43", "12.9"), "lot_quote", walk=None,
                                                walk_aways={"lot": 1_243_567}, lot=True), ctx(), False),
    ("a lot quote with no amount to check it against", msg(LOT_QUOTE, "lot_quote", walk=None, lot=True), ctx(), False),
    ("commits NJT: confirmed", msg(f"Confirmed, send the {LABEL}"), ctx(), False),
    ("commits NJT: PO", msg("We will send the PO today", "acknowledge", walk=None), ctx(), False),
    ("commits NJT: po, in lower case", msg("send po kal", "acknowledge", walk=None), ctx(), False),
    ("commits NJT: payment", msg("Payment tomorrow", "acknowledge", walk=None), ctx(), False),
    ("commits NJT: delivery", msg("Delivery on Monday", "acknowledge", walk=None), ctx(), False),
    ("commits NJT, Hinglish: le lenge", msg("Theek hai le lenge", "acknowledge", walk=None), ctx(), False),
    ("commits NJT, Hinglish: le lete hain", msg("Theek hai, le lete hain", "accepted_reply", walk=None), ctx(), False),
    ("commits NJT, Hinglish: ho jayega", msg("Ho jayega ji", "accepted_reply", walk=None), ctx(), False),
    ("a Hinglish counter at target", msg(COUNTER_HI), ctx(), True),
    ("a Hinglish counter above the walk-away", msg(COUNTER_HI.replace("16k", "17k")), ctx(), False),
    ("a Hinglish counter without 'subject to confirmation'", msg("Is pe humara rate 16k/pc cash hai."), ctx(), False),
    ("a Hinglish question", msg(replies.ask("gst_terms", [RECORD], "hi"), "ask_missing", walk=None), ctx(), True),
    ("an LLM reply with a Hindi number word", msg("Haan ji, pachaas pieces bhej dijiye", "llm_reply", walk=None), ctx(), False),
    ("kill switch: .env off", msg(), ctx(kill_env=False), False),
    ("kill switch: Control tab off", msg(), ctx(kill_sheet=False), False),
    ("not in the test allowlist", msg(phone="+919822222222"), ctx(), False),
    ("test mode: trader not enabled", msg(), ctx(trader={"agent_enabled": "FALSE", "pilot": "TRUE"}), False),
    ("test mode: not in the Traders tab", msg(), ctx(trader=None), False),
    ("live: trader not enabled", msg(), ctx(live_sending=True, trader={"agent_enabled": "FALSE", "pilot": "TRUE"}), False),
    ("live: enabled pilot trader, not in the allowlist", msg(phone="+919822222222"), ctx(live_sending=True), True),
    ("live: enabled, not in the pilot", msg(), ctx(live_sending=True, trader={"agent_enabled": "TRUE", "pilot": ""}), False),
    ("an NJT staff number", msg(), ctx(staff={"919811111111"}), False),
    # DEC-125: a group is allowed by its own id ("group:<id>"), never by the digits inside it; its Trader Groups row
    ("test mode: a group on the test list", msg(phone="group:InventedG1"), ctx(allowed={"group:InventedG1"}), True),
    ("test mode: a group not on the test list", msg(phone="group:InventedG2"), ctx(allowed={"group:InventedG1"}), False),
    ("test mode: a group whose id holds a test number's digits", msg(phone="group:x919811111111x"), ctx(), False),
    ("a group switched off in Trader Groups", msg(phone="group:InventedG1"),
     ctx(allowed={"group:InventedG1"}, trader={"agent_enabled": "FALSE", "pilot": "TRUE"}), False),
    ("takeover: a buyer is handling the chat", msg(), ctx(takeover_until=NOW + timedelta(hours=3)), False),
    ("takeover over", msg(), ctx(takeover_until=NOW - timedelta(minutes=1)), True),
    ("free text outside the 24-hour window", msg(), ctx(last_inbound_at=NOW - timedelta(hours=25)), False),
    ("a template outside the window", msg(template=True), ctx(last_inbound_at=NOW - timedelta(hours=25)), True),
    ("a push to a trader who didn't opt in", msg("Hi, NewJaisa is buying: Dell i5 8th 60 pcs", "requirement_push",
                                                 walk=None, template=True), ctx(trader={**ENABLED, "opted_in": "FALSE"}), False),
    ("a push to an opted-in trader", msg("Hi, NewJaisa is buying: Dell i5 8th 60 pcs", "requirement_push", walk=None,
                                         template=True), ctx(last_inbound_at=None), True),
]


@pytest.mark.parametrize("name, message, context, allowed", CASES, ids=[c[0] for c in CASES])
def test_guardrails(name, message, context, allowed):
    found = problems(message, context)
    assert (not found) == allowed, found


def test_every_fixed_reply_passes_the_guardrails():
    """DEC-056: no wording, in English or Hinglish, trips a banned phrase or reads as a price, so a reply is never
    blocked for its own words (the trader would be left without an answer). Counters carry the confirmation."""
    # every wording in replies.py, found by its shape ({"en": ..., "hi": ...}), so a new one can't be left out
    # (DEC-104: the spec recheck's "Can you confirm?" was blocked as a commitment and never sent)
    worded = [v for v in vars(replies).values() if isinstance(v, dict) and v and set(v) <= {"en", "hi"}]
    texts = [*replies.QUESTIONS.values(), *replies.CHECKS.values(), *worded,
             {lang: [replies.day_greeting(lang, part) for part in replies.DAY_GREETING] for lang in ("en", "hi")}]
    for options in texts:
        for lang, variants in options.items():
            for text in [variants] if isinstance(variants, str) else variants:
                if not isinstance(text, str):
                    continue
                fields = {f for _, f, _, _ in string.Formatter().parse(text) if f}
                text = text.format(**{f: "- Dell/HP i5 8th 60 pcs" if f == "lines" else "the item" for f in fields})
                assert not problems(msg(text, "ask_missing", walk=None), ctx()), (lang, text)
    many = ["price", "condition+working", "paint", "display", "battery", "screen_in+touch", "gpu_gb", "gst_terms", "qty"]
    for lang in ("en", "hi"):  # DEC-084: a numbered list of questions carries no price, whatever its numbers
        for again in (False, True):
            one = replies.ask_many([(k, [RECORD]) for k in many], lang, 0, again)
            two = replies.ask_many([(k, [RECORD, OTHER] if n % 2 else [OTHER]) for n, k in enumerate(many)], lang, 0, again)
            assert not problems(msg(one, "ask_missing", walk=None), ctx()), (lang, one)
            assert not problems(msg(two, "ask_missing", walk=None), ctx(label_numbers=label_numbers([LABEL, LABEL2]))), two
    assert prices("3. Rate 17.5k\n4. 18500", set()) == [17500.0, 18500.0]  # a list number hides no price after it
    for lang in ("en", "hi"):
        for seed in (0, 1):
            for move in ("first", "up", "best", "hold", "revised"):
                one = replies.counter([(RECORD, 16000)], CONFIRM, lang, seed, move)
                two = replies.counter([(RECORD, 16000), (OTHER, 14000)], CONFIRM, lang, seed, move)
                assert not problems(msg(one), ctx()) and not problems(msg(two, walk_aways=TWO), ctx()), (lang, one, two)


def test_spec_recheck_question_is_never_blocked():
    """DEC-095/DEC-104: the question asking the trader to recheck the specs quotes what the web check found
    (processors, screen sizes, RAM): none of it reads as a price or a commitment, alone or with other questions."""
    spec = specs.ModelSpec(found=True, model="Latitude 5490", device_type="laptop", touch="optional", graphics="none",
                           processors=[specs.ProcessorOption(cpu_tier="i5", cpu_gen=8), specs.ProcessorOption(cpu_tier="i7", cpu_gen=8)],
                           screen_sizes_in=[13.3, 15.6], ram_types=["ddr4"], max_ram_gb=32, sources=[])
    check = specs.check(spec, {"device_type": "laptop", "cpu_tier": "i5", "cpu_gen": 10, "screen_in": 14.0, "touch": None,
                               "gpu_gb": 2, "ram_gb": 64, "ram_type": "ddr3"})  # every field off: every mismatch's words
    assert check["status"] == "mismatch" and len(check["mismatches"]) == 5, check
    rec = {**RECORD, "spec_check": check}
    for lang in ("en", "hi"):
        for asks in ([("spec", [rec])], [("spec", [rec]), ("price", [rec]), ("screen_in+touch", [rec])]):
            text = replies.ask_many(asks, lang)
            assert not problems(msg(text, "ask_missing", walk=None), ctx()), (lang, text)


def test_counter_never_above_walk_away():
    """The counter is rounded down, so it never exceeds the walk-away, whatever the target, GST terms and step of the
    ladder (DEC-083)."""
    s = get_settings()
    for target in (9_999.0, 16_049.0, 23_456.0, 31_000.0):
        for gst in ("cash", "plus_gst", "incl_gst", "unknown"):
            for factor in s.negotiation["ladder"]:
                counter, walk = replies.counter_prices({"target_inr": target, "gst_terms": gst},
                                                       s.pricing.gst_compare_divisors, factor,
                                                       s.pricing.tolerance_pct, s.negotiation["walk_away_factor"])
                assert counter <= walk and counter % 100 == 0, (target, gst, factor)


def _counter(c, minute):
    """The agent's counter at this pass, approved by a buyer and sent."""
    row = [r for r in c.step(minute) if r["action"] == "counter_at_target"][-1]
    c.talk._sent(row, row["text"], f"wamid.{minute}", c.start + timedelta(minutes=minute))
    return row["text"]


def _revised(price, text):
    return item("price_revision", their_price_inr=price, ratio=price / 16000,
                extracted={**item()["extracted"], "price_text": text})


def test_counters_climb_below_target_to_target_to_above_as_the_trader_comes_down(tmp_path):
    """DEC-083 (28 Oct): the first
    counter is below target, the second at target, the third above it at the walk-away, each one only after the
    trader came down; still above the walk-away after the third, a person. Target 16k: 15.2k, 16k, 16.8k."""
    c = Chat(tmp_path)
    c.says("offer", 0, "Dell 5490 i5 8th 8/256 20 pcs 19k cash", [item()])
    first = _counter(c, 1)
    c.says("r1", 2, "18k", [_revised(18000.0, "18k")])
    second = _counter(c, 3)
    c.says("r2", 4, "17.5k", [_revised(17500.0, "17.5k")])
    third = _counter(c, 5)
    assert ("15.2k" in first, "16k" in second, "16.8k" in third) == (True, True, True), (first, second, third)
    assert "up to" in second and "best" in third.lower(), (second, third)
    c.says("r3", 6, "17k", [_revised(17000.0, "17k")])
    c.step(7)
    assert c.offer()["status"] == "escalated" and c.offer()["record"]["outcome"] == "needs_negotiation"


def test_a_trader_who_doesnt_come_down_hears_our_rate_again(tmp_path):
    """DEC-083: a counter steps up only after the trader came down since our last one; the same price again hears
    our rate again ("our rate stays"), so waiting never earns the next step."""
    c = Chat(tmp_path)
    c.says("offer", 0, "Dell 5490 i5 8th 8/256 20 pcs 19k cash", [item()])
    first = _counter(c, 1)
    c.says("same", 2, "19k only", [_revised(19000.0, "19k")])
    again = _counter(c, 3)
    assert "15.2k" in first and "15.2k" in again and "stays" in again, (first, again)


def test_a_hold_uses_no_step_so_the_ladder_still_reaches_its_top(tmp_path):
    """DEC-086 (2 Nov): "Our rate stays at…" used one of the three counters, so the step above target never went.
    A hold (the trader restates their price) uses no step: the three counters are the three prices. After our best,
    a trader still pushing goes to a person, whose note gives the real target and every price we offered (it showed
    our first counter as "our target")."""
    c = Chat(tmp_path)
    c.says("offer", 0, "Dell 5490 i5 8th 8/256 20 pcs 19k cash", [item()])
    first = _counter(c, 1)
    c.says("same", 2, "19k only", [_revised(19000.0, "19k")])
    hold = _counter(c, 3)
    c.says("r1", 4, "18k", [_revised(18000.0, "18k")])
    up = _counter(c, 5)
    c.says("r2", 6, "17.5k", [_revised(17500.0, "17.5k")])
    best = _counter(c, 7)
    assert ("15.2k" in first, "stays" in hold and "15.2k" in hold, "16k" in up, "16.8k" in best) == (True,) * 4, \
        (first, hold, up, best)
    c.says("r3", 8, "17k", [_revised(17000.0, "17k")])
    c.step(9)
    assert c.offer()["status"] == "escalated"
    reason = c.offer()["record"]["reason"]
    assert "Our target is 16k" in reason and "15.2k" in reason and "16.8k" in reason, reason


def test_a_push_without_a_number_climbs_the_ladder_after_two_pushes(tmp_path):
    """DEC-127 (17 Nov, the first live test on Meta): "that is too low", "you tell me", "increase your price" and
    "give me your best price" each heard "What's your best price?" or "Our rate stays", so the agent never moved and
    the trader walked away. A push on price without a number now climbs the ladder, after two pushes each time (    17 Nov): the first push after a counter hears "What's your best price?", the second gets the next step (target,
    then our best); still pushing after our best, a person. A trader restating their price still hears our rate again
    (DEC-083). Target 16k: 15.2k, 16k, 16.8k."""
    from purchase_agent.njt.conversation import EVERY_SEND

    c = Chat(tmp_path)
    c.says("offer", 0, "Dell 5490 i5 8th 8/256 20 pcs 19k cash", [item()])
    first = _counter(c, 1)

    def asks_best(mid, minute, text, kind="best_price"):
        c.says(mid, minute, text, [], asks=(kind,))
        asked = [r for r in c.step(minute + 1) if r["action"] == "ask_best_price" and r["status"] in ("waiting", "blocked")]
        c.sent(minute + 1)
        return asked

    assert asks_best("low", 2, "that is too low")  # push 1: no step yet
    c.says("tell", 4, "you tell me", [], asks=("our_price",))
    up = _counter(c, 5)  # push 2: the next step
    assert asks_best("more", 6, "increase your price")  # push 1 after that counter: no step yet
    c.says("badhao", 8, "kuch toh badhao", [], asks=("best_price",))
    best = _counter(c, 9)  # push 2: our best
    assert "15.2k" in first and "16k" in up and "up to" in up, (first, up)
    assert "16.8k" in best and "best" in best.lower(), best
    c.says("again", 10, "give me your best price", [], asks=("best_price",))
    c.step(11)
    assert c.offer()["status"] == "escalated" and c.offer()["record"]["outcome"] == "needs_negotiation"
    assert [r["action"] for r in c.store.outgoing(EVERY_SEND, c.chat)].count("ask_best_price") == 2


def test_two_holds_in_a_row_go_to_a_person(tmp_path):
    """DEC-086: holds don't use steps, so a trader who never comes down would hear our rate forever: two holds in a
    row, and the next push goes to a person."""
    c = Chat(tmp_path)
    c.says("offer", 0, "Dell 5490 i5 8th 8/256 20 pcs 19k cash", [item()])
    _counter(c, 1)
    for n in (2, 4):
        c.says(f"same{n}", n, "19k only", [_revised(19000.0, "19k")])
        assert "stays" in _counter(c, n + 1)
    c.says("again", 6, "19k final", [_revised(19000.0, "19k")])
    c.step(7)
    assert c.offer()["status"] == "escalated" and c.offer()["record"]["outcome"] == "needs_negotiation"


def test_a_counter_quotes_the_price_it_answers_or_the_question_about_ours(tmp_path):
    """DEC-086 (2 Nov): the counter quoted the trader's answers ("Grade A / 14inch / no / per piece / cash /
    10"), not the offer with their price: it quoted where the price or the GST terms last changed. It quotes where
    the price was stated (the offer, or a new price); a counter answering their question about ours quotes that
    question (since DEC-127 the second such push, after we asked their best price once, steps up)."""
    c = Chat(tmp_path)
    unknown = {**item()["extracted"], "gst_terms": "unknown"}
    c.says("offer", 0, "Dell 5490 i5 8th 8/256 20 pcs 19k", [item(outcome="incomplete", missing="gst_terms",
                                                                  gst_terms="unknown", extracted=unknown)])
    c.step(1)
    c.sent(1)
    c.says("gst", 2, "cash", [item("details_answer")])  # complete now, above the band: the GST terms came here
    row = [r for r in c.step(3) if r["action"] == "counter_at_target"][-1]
    assert row["reply_to"] == "offer", row["reply_to"]
    c.talk._sent(row, row["text"], "wamid.first", c.start + timedelta(minutes=4))
    c.says("ask", 5, "what can you offer me", [], asks=("our_price",))
    assert [r for r in c.step(6) if r["action"] == "ask_best_price"]
    c.sent(6)
    c.says("tell", 7, "you tell me", [], asks=("our_price",))
    row = [r for r in c.step(8) if r["action"] == "counter_at_target"][-1]
    assert "up to" in row["text"] and row["reply_to"] == "tell", (row["text"], row["reply_to"])


def test_a_stock_list_item_never_takes_a_revision(tmp_path):
    """DEC-026: a trader's text after a stock list starts its own offer, so the list's item keeps its lot status and
    no price can go out for it (a revision linked to it would have lost that)."""
    from purchase_agent.core.message import Message
    from purchase_agent.core.store import Store
    from purchase_agent.njt.conversation import Conversation

    store = Store(tmp_path / "talk.db")
    talk = Conversation(get_settings(), store, None)
    chat = TRADER.removeprefix("+")

    def message(message_id, text, kind=None):
        return Message(message_id=message_id, source="live", chat_id=chat, chat_name=TRADER, sender="Trader",
                       sender_role="trader", direction="inbound", sent_at=NOW, text=text,
                       msg_type="document" if kind else "text", attachment_kind=kind)

    row = {**RECORD, "item_index": 0, "intent": "new_offer", "outcome": "above_band", "tab": "Offers Log",
           "flags": "", "missing": "", "sent_at": NOW.isoformat()}
    talk.take(message("list", "", "pdf"), [{**row, "record_id": "list-d1", "message_id": "list", "attachment_kind": "pdf"}])
    revised = talk.take(message("text", "16 final"), [{**row, "record_id": "text-1", "message_id": "text",
                                                       "intent": "price_revision"}])
    assert revised[0]["thread_id"] == "text-1"  # its own offer, not the list item's
    assert [o["record"]["attachment_kind"] for o in store.offers(chat, ("open",)) if o["thread_id"] == "list-d1"] == ["pdf"]
    store.close()


# DEC-046: a counter goes without a buyer's approval only when every gate holds. A record that passes them all,
# then each gate broken on its own.
PASSES = {"llm_confidence": "high", "flags": "ram_type_from_gen_rule", "ratio": 1.12, "their_price_inr": 18000, "qty": 10}
TICKED = {**ENABLED, "auto_counter": "TRUE"}
GATES = [
    ("every gate holds", {}, 0, TICKED, True, True),
    ("pricing rules not confirmed", {}, 0, TICKED, False, False),
    ("read with medium confidence", {"llm_confidence": "medium"}, 0, TICKED, True, False),
    ("GST terms assumed", {"flags": "gst_terms_assumed_cash"}, 0, TICKED, True, False),
    ("a price read as thousands", {"flags": "price_scaled_k"}, 0, TICKED, True, False),
    ("brand from the model", {"flags": "brand_from_model"}, 0, TICKED, True, False),
    ("far above target", {"ratio": 1.55}, 0, TICKED, True, False),  # DEC-246: over 1.5x
    ("worth too much", {"qty": 50}, 0, TICKED, True, False),
    ("quantity not stated", {"qty": None}, 0, TICKED, True, False),
    ("the third counter", {}, 2, TICKED, True, False),
    ("a flag not on the allowed list", {"flags": "ram_type_from_gen_rule, some_new_flag"}, 0, TICKED, True, False),
    ("a stock list's item (DEC-026)", {"attachment_kind": "pdf"}, 0, TICKED, True, False),
    ("a lot seller: a buyer approves (DEC-061)", {}, 0, {**TICKED, "lot_seller": "TRUE"}, True, False),
]


@pytest.mark.parametrize("name, trader, change, counter, escalated, hold", [
    # DEC-177 (28 Nov): a counter waiting for a buyer's tick: the trader hears "noted, will check" meanwhile
    ("a lot seller's offer priced per piece: a counter, for a buyer", {**ENABLED, "lot_seller": "TRUE"}, {}, True, False,
     "offer_hold"),
    ("one price for the whole batch: a lot", ENABLED, {"extracted": {"price_kind": "lot"}}, False, True, "offer_hold"),
], ids=["lot seller, per piece", "lot price"])  # a list pasted as text is a lot whose rows are never offers (DEC-094)
def test_a_lot_is_decided_by_the_offer(tmp_path, name, trader, change, counter, escalated, hold):
    """DEC-061: whether an offer is a lot, and so gets no price from the agent, is decided by the offer (a file, a
    text list of more than decide.text_list_over_items items, one price for the whole batch), not by the trader's
    lot_seller tick, which only means a buyer approves each counter. A lot the agent won't counter goes to a person
    with a holding reply, never left waiting silently (25 Oct); a list's items stay with the buyer, acknowledged once."""
    from purchase_agent.core.message import Message
    from purchase_agent.core.store import Store
    from purchase_agent.njt.conversation import EVERY_SEND, Conversation
    from purchase_agent.njt.guardrails import _digits

    s = get_settings()
    s = s.model_copy(update={"autonomy": {**s.autonomy, "price_high": "off"}})  # the counter itself (DEC-156 off)
    store = Store(tmp_path / "talk.db")
    talk = Conversation(s, store, None)
    chat = _digits(s.channel["allowed_test_recipients"][0])  # drafts may be made for it while live sending is off
    talk.traders = {chat: trader}
    sent_at = datetime.now(timezone.utc) - timedelta(minutes=10)
    m = Message(message_id="m1", source="live", chat_id=chat, chat_name=f"+{chat}", sender="Trader", sender_role="trader",
                direction="inbound", sent_at=sent_at, text="Dell 5490 i5 8th 8/256 14 inch 20 pcs 19k cash", msg_type="text")
    store.add_message(m)
    talk.take(m, [{**RECORD, "record_id": "m1-1", "message_id": "m1", "item_index": 1, "intent": "new_offer",
                   "outcome": "above_band", "tab": "Offers Log", "flags": "", "missing": "", "condition": "as_is", "qty": 20,
                   "their_price_inr": 19000.0, "ratio": 1.19, "llm_confidence": "high", "sent_at": sent_at.isoformat(),
                   "extracted": {"price_kind": "per_unit"}, **change}])
    talk.step(datetime.now(timezone.utc))
    sent = {r["action"]: r for r in store.outgoing(EVERY_SEND, chat)}
    assert ("counter_at_target" in sent) == counter, sent
    if counter:
        assert sent["counter_at_target"]["mode"] == "approve" and "lot seller" in sent["counter_at_target"]["detail"], sent
    offer = store.offers(chat, ("open", "escalated"))[0]
    assert (offer["status"] == "escalated") == escalated, offer["status"]
    assert [a for a in sent if a.endswith("_hold")] == ([hold] if hold else []), sent
    store.close()


@pytest.mark.parametrize("items, price, kind, listed, lot", [
    (15, "17.5", "per_unit", False, False),  # 15 items: offers
    (16, "17.5", "per_unit", True, True),  # more: a lot pasted as text
    (1, "8.5 lakh", "unknown", False, True),  # one price, no per-piece or lot word, above 50,000: the lot's (NJT)
    (1, "17500", "unknown", False, False)])  # below 20,000: per piece, an offer
def test_a_long_text_list_is_a_lot(monkeypatch, tmp_path, items, price, kind, listed, lot):
    """DEC-061, DEC-094: a text message offering more than decide.text_list_over_items items, or a price for the
    whole batch (written, or read from its size), is a lot: its own lot record on the Lots tab, its items tied to it
    (a list's marked text_stock_list); 15 or fewer items priced each are offers."""
    from types import SimpleNamespace

    from purchase_agent import pipeline
    from purchase_agent.core.message import Message
    from purchase_agent.njt.extract import ExtractedItem, MessageExtraction
    from purchase_agent.njt.pricing import PriceResult

    item = dict(raw_span="", references_previous=False, device_type="laptop", brand="Dell", model_raw="5490",
                cpu_vendor="intel", cpu_tier="i5", cpu_gen=8, ram_gb=8, ram_type=None, storage_gb=256, storage_type=None,
                storage2_gb=None, storage2_type=None, screen_in=14, touch=False, gpu=None, working="working",
                condition_raw=None, condition_norm="as_is", battery_raw=None, display_raw=None, paint_raw=None,
                gpu_gb=None, paint_check=None, screen_check=None, battery_check=None, qty=50 if items == 1 else 10,
                price_text=price, price_kind=kind, gst_terms="cash", location=None, llm_confidence="high")
    monkeypatch.setattr(pipeline, "extract", lambda llm, message, context, per_call, asked=None, background=None: SimpleNamespace(
        parsed=MessageExtraction(intent="new_offer", items=[ExtractedItem(item_index=i, **item) for i in range(items)], asks=[]),
        from_cache=True, model="stub", prompt_version="stub", usage=None))
    stub = SimpleNamespace(sheet_hash="stub", price=lambda query: PriceResult(status="incomplete"))
    m = Message(message_id="m1", source="live", chat_id="1", chat_name="t", sender="t", sender_role="trader",
                direction="inbound", sent_at=NOW, text="a long list", msg_type="text")
    s = get_settings()
    s = s.model_copy(update={"lots": {**s.lots, "quotation_dir": str(tmp_path)}})
    records = pipeline.Pipeline(s, stub, llm=None).process(m, [])
    rows = [r for r in records if r.item_index is not None]
    assert len(rows) == items and all(("text_stock_list" in r.flags) == listed for r in rows), [r.flags for r in rows]
    own = [r for r in records if r.lot]
    assert [(r.status, r.tab) for r in own] == ([("lot_quoted", "Lots")] if lot else [])
    assert all(r.lot_id == (own[0].record_id if lot else "") for r in rows)
    if lot and items == 1:
        assert own[0].lot["list_price"] == "8.5 lakh" and "lot_price_from_price_size" in rows[0].flags


def test_auto_counters_for_every_trader_or_only_those_ticked():
    """DEC-247 (10 Dec: "Take everyone for auto counter"): with autonomy.auto_counter.trader_column null, every
    trader's counters may go on their own, ticked or not; with a column named, only traders ticked in it."""
    from purchase_agent.njt.guardrails import counter_gates

    s = get_settings()
    s = s.model_copy(update={"pricing": s.pricing.model_copy(update={"rules_confirmed": True})})
    assert not counter_gates(PASSES, 0, ENABLED, s)
    only = s.model_copy(update={"autonomy": {**s.autonomy, "auto_counter": {**s.autonomy["auto_counter"],
                                                                            "trader_column": "auto_counter"}}})
    assert counter_gates(PASSES, 0, ENABLED, only) and not counter_gates(PASSES, 0, TICKED, only)


@pytest.mark.parametrize("name, change, sent, trader, confirmed, auto", GATES, ids=[g[0] for g in GATES])
def test_counter_gates(name, change, sent, trader, confirmed, auto):
    from purchase_agent.njt.guardrails import counter_gates

    s = get_settings()
    s = s.model_copy(update={"pricing": s.pricing.model_copy(update={"rules_confirmed": confirmed})})
    reasons = counter_gates({**PASSES, **change}, sent, trader, s)
    assert (not reasons) == auto, reasons
    # 26 Oct: buyers read these in Pending Replies: plain words, no setting names, flags or decision numbers
    assert not re.search(r"DEC-|_|\(\w+\.\w+\)", " ".join(reasons)), reasons


class Chat:
    """One invented trader chat through the conversation layer, as the jobs drive it, with nothing sent: the
    drafts and holding replies the agent makes stay in the outbox (live sending is off)."""

    def __init__(self, tmp_path, trader=ENABLED, greetings=False, start=None, price_high=False, fewer=False):
        from purchase_agent.core.store import Store
        from purchase_agent.njt.conversation import Conversation
        from purchase_agent.njt.guardrails import _digits

        s = get_settings()  # greetings off unless asked: the other tests read the wording itself (DEC-067)
        # and DEC-156's "your price is high" off unless asked: the ladder's tests read the counters themselves
        # and DEC-190's question cap and ask-once off unless asked: the asking's own tests read each round
        # and counters go on their own only to a trader ticked auto_counter (config: everyone, DEC-247), so the tests
        # of a counter waiting for a buyer keep one
        auto = {**s.autonomy["auto_counter"], "trader_column": "auto_counter"}
        self.s = s.model_copy(update={"conversation": {**s.conversation, "greetings": greetings},
                                      "autonomy": {**s.autonomy, "auto_counter": auto,
                                                   **({} if price_high else {"price_high": "off"})},
                                      "decide": {**s.decide, **({} if fewer else {"max_questions": None, "ask_once": []})}})
        self.store = Store(tmp_path / "talk.db")
        self.talk = Conversation(self.s, self.store, None)
        self.chat = _digits(self.s.channel["allowed_test_recipients"][0])  # drafts may be made for it
        self.talk.traders = {self.chat: trader}
        self.start = start or datetime.now(timezone.utc) - timedelta(hours=1)

    def says(self, mid: str, minute: float, text: str, records: list[dict] = (), asks: tuple = ()) -> None:
        from purchase_agent.core.message import Message

        m = Message(message_id=mid, source="live", chat_id=self.chat, chat_name=f"+{self.chat}", sender="Trader",
                    sender_role="trader", direction="inbound", sent_at=self.start + timedelta(minutes=minute),
                    text=text, msg_type="text")
        self.store.add_message(m)
        rows = [{**r, "message_id": mid, "record_id": f"{mid}-{n}", "sent_at": m.sent_at.isoformat()}
                for n, r in enumerate(records, start=1)]
        if asks:
            rows.append({"record_id": mid, "message_id": mid, "item_index": None, "intent": "question",
                         "asks": [{"kind": k, "summary": "asks about the price"} for k in asks]})
        self.taken = self.talk.take(m, rows)  # the records as saved

    def step(self, minute: float) -> list[dict]:
        from purchase_agent.njt.conversation import EVERY_SEND

        self.talk.step(self.start + timedelta(minutes=minute))
        return self.store.outgoing(EVERY_SEND, self.chat)

    def offer(self) -> dict:
        return self.store.offers(self.chat, ("open", "winning_pending_confirmation", "escalated", "lost"))[-1]

    def sent(self, minute: float) -> None:
        """The agent's automatic messages waiting in the outbox, as if WhatsApp took them (what a send records)."""
        for row in self.store.outgoing(("waiting", "blocked"), self.chat):
            if row["mode"] == "auto":
                self.talk._sent(row, row["text"], f"wamid.{row['reply_id']}", self.start + timedelta(minutes=minute))


def item(intent="new_offer", **fields) -> dict:
    """An invented Dell 5490 offer item as the pipeline leaves it: above the band unless changed."""
    return {**RECORD, "item_index": 1, "intent": intent, "outcome": "above_band", "tab": "Offers Log", "missing": "",
            "flags": "", "condition": "as_is", "qty": 20, "their_price_inr": 19000.0, "ratio": 1.19,
            "llm_confidence": "high", "extracted": {"brand": "Dell", "model_raw": "5490", "price_text": "19k",
                                                    "gst_terms": "cash", "price_kind": "per_unit"},
            **fields}


def test_a_lot_asks_its_facts_once_and_what_follows_goes_on_its_row(tmp_path):
    """DEC-091: a stock list is one lot. Its rows make no offers; the list's holding reply asks, in the same message,
    the lot's facts its caption didn't give (here not "full lot", which it did), and passes the guardrails. What the
    trader says next about the lot (a price in lakhs, cash, where it is) goes on the lot's row, with no "which
    offer?", and is acknowledged: "Noted sir, thanks." (DEC-151: "Got the list" no longer swallows it); a device
    named later is an offer as ever."""
    from purchase_agent.core.message import Message
    from purchase_agent.njt.guardrails import Context, Outgoing, problems

    c = Chat(tmp_path)
    m = Message(message_id="lot", source="live", chat_id=c.chat, chat_name=f"+{c.chat}", sender="Trader",
                sender_role="trader", direction="inbound", sent_at=c.start, text="Lot 238 full lot",
                msg_type="document", attachment_kind="spreadsheet")
    c.store.add_message(m)
    lot = {**RECORD, "record_id": "lot-att", "message_id": "lot", "item_index": None, "attachment_kind": "spreadsheet",
           "status": "lot_quoted", "outcome": "lot_quoted", "tab": "Lots", "sent_at": m.sent_at.isoformat(),
           "lot": {"units": 500, "lines": 20, "lot_ref": "Lot 238 full lot", "list_price": ""}}
    rows = [item(record_id="lot-d1", message_id="lot", lot_id="lot-att")]
    c.store.save_records(c.talk.take(m, [lot, *rows]))
    assert not c.store.offers(c.chat, ("open", "winning_pending_confirmation", "escalated"))  # no offers from its rows
    hold = [r for r in c.step(2) if r["action"] == "list_hold"]
    assert len(hold) == 1 and "Cash or with GST bill?" in hold[0]["text"] and "Where is the material?" in hold[0]["text"]
    assert "Full lot only" not in hold[0]["text"] and "banned" not in (hold[0]["detail"] or ""), hold[0]["detail"]
    assert c.store.records_for("lot")[0]["lot"]["asked"] == ["rate", "gst", "location", "list_photos"]  # DEC-191: no prices in it, and photos

    c.sent(3)
    c.says("ask", 10, "49 laks cash. material in Bangalore", [item(intent="price_revision", their_price_inr=4900000.0,
                                                                      extracted={"model_raw": None, "price_text": "49 laks"})])
    saved = next(r for r in c.store.records_for("lot") if r.get("lot"))["lot"]
    assert (saved["their_ask_text"], saved["gst_terms"]) == ("49 lakh, cash", "cash") and "Bangalore" in saved["latest"]
    assert not c.store.offers(c.chat, ("open", "winning_pending_confirmation", "escalated"))  # no "which offer?"
    after = c.step(12)
    assert [r["text"] for r in after if r["action"] == "lot_ack"] == ["Noted sir, thanks."], after
    assert not any(r["action"] in ("which_offer", "offer_hold") for r in after), after

    c.says("dell", 20, "Dell 5490 i5 8th 8/256 20 pcs 19k cash", [item()])  # a device named: an offer
    assert len(c.store.offers(c.chat, ("open",))) == 1


def test_a_price_for_the_lot_just_sent_goes_on_its_row(tmp_path):
    """DEC-108: a list, then "full lot 12.5Lkhs incl": the pipeline reads a price for a whole batch as a lot written
    as text (DEC-094), and it became a lot of its own, one unit, nothing priced, while the list's row had no ask. A text lot that names no device, while the chat has a lot open, is about that lot:
    its price goes on that lot's row, and it makes no lot of its own."""
    from purchase_agent.core.message import Message

    c = Chat(tmp_path)
    m = Message(message_id="lot", source="live", chat_id=c.chat, chat_name=f"+{c.chat}", sender="Trader",
                sender_role="trader", direction="inbound", sent_at=c.start, text="", msg_type="document",
                attachment_kind="spreadsheet")
    c.store.add_message(m)
    lot = {**RECORD, "record_id": "lot-att", "message_id": "lot", "item_index": None, "attachment_kind": "spreadsheet",
           "status": "lot_quoted", "outcome": "lot_quoted", "tab": "Lots", "sent_at": m.sent_at.isoformat(),
           "lot": {"units": 120, "lines": 9, "lot_ref": "Stock 07", "list_price": ""}}
    c.store.save_records(c.talk.take(m, [lot, item(record_id="lot-d1", message_id="lot", lot_id="lot-att")]))
    text = "full lot 12.5Lkhs incl"
    own = {"record_id": "ask-lot", "item_index": None, "status": "lot_quoted", "outcome": "lot_quoted", "tab": "Lots",
           "lot": {"units": 1, "lines": 1, "lot_ref": text, "list_price": "12.5 Lkhs"}}
    row = item(record_id="ask-1", lot_id="ask-lot", their_price_inr=None, qty=None, extracted={
        "brand": None, "model_raw": None, "cpu_tier": None, "price_text": "12.5Lkhs", "price_kind": "lot"})
    ask = Message(message_id="ask", source="live", chat_id=c.chat, chat_name=f"+{c.chat}", sender="Trader",
                  sender_role="trader", direction="inbound", sent_at=c.start + timedelta(minutes=1), text=text,
                  msg_type="text")
    c.store.add_message(ask)
    c.store.save_records(c.talk.take(ask, [{**r, "message_id": "ask", "sent_at": ask.sent_at.isoformat()} for r in (own, row)]))
    assert next(r for r in c.store.records_for("lot") if r.get("lot"))["lot"].get("their_lot_price") == 1_250_000
    assert not [r for r in c.store.records_for("ask") if r.get("lot")], "a lot of its own"
    assert {r.get("lot_id") for r in c.store.records_for("ask")} == {"lot-att"}


@pytest.mark.parametrize("kind, msg_type, suffix", [("spreadsheet", "document", ".xlsx"), ("photo", "image", ".jpg")])
@pytest.mark.parametrize("again, same", [(b"the same list", True), (b"an updated list", False)])
def test_the_same_list_sent_again_is_the_same_lot(tmp_path, again, same, kind, msg_type, suffix):
    """DEC-112: a stock list sent, then the same file again twenty minutes later: the second made a second lot.
    The same file (the same bytes), sent again while its lot is open, is that lot: noted on its row, no lot of its
    own. A changed file is a new list, a new lot. DEC-121: a list sent as a picture (read into a lot by the
    pipeline) is a list in the chat too: "Got the list", not "Noted", and the same picture again is that lot."""
    from purchase_agent.core.message import Message

    c = Chat(tmp_path)
    for mid, minute, content in (("first", 0, b"the same list"), ("again", 24, again)):
        (tmp_path / f"{mid}{suffix}").write_bytes(content)
        m = Message(message_id=mid, source="live", chat_id=c.chat, chat_name=f"+{c.chat}", sender="Trader",
                    sender_role="trader", direction="inbound", sent_at=c.start + timedelta(minutes=minute), text="",
                    msg_type=msg_type, attachment_kind=kind, media_ref=str(tmp_path / f"{mid}{suffix}"))
        c.store.add_message(m)
        lot = {**RECORD, "record_id": f"{mid}-att", "message_id": mid, "item_index": None, "attachment_kind": kind,
               "status": "lot_quoted", "outcome": "lot_quoted", "tab": "Lots", "sent_at": m.sent_at.isoformat(),
               "lot": {"units": 90, "lines": 6, "lot_ref": "stock_list.xlsx", "list_price": ""}}
        c.store.save_records(c.talk.take(m, [lot, item(record_id=f"{mid}-d1", message_id=mid, lot_id=f"{mid}-att",
                                                         attachment_kind=kind)]))
        if mid == "first":
            holds = [r["action"] for r in c.step(1)]
            assert "list_hold" in holds and "offer_hold" not in holds, holds
    lots_now = [r for mid in ("first", "again") for r in c.store.records_for(mid) if r.get("lot")]
    assert len(lots_now) == (1 if same else 2), lots_now
    if same:
        assert {r.get("lot_id") for r in c.store.records_for("again")} == {"first-att"}
        assert "sent again" in next(r for r in c.store.records_for("first") if r.get("lot"))["lot"]["latest"]


@pytest.mark.parametrize("second, joined", [
    ({"seconds": 2}, True),  # sent together: one list
    ({"seconds": 2, "caption": "second lot"}, False),  # a caption of its own: a list of its own
    ({"seconds": 2, "between": "ok sir"}, False),  # the trader wrote in between
    ({"seconds": 150}, False),  # minutes later
    ({"seconds": 2, "off": True}, False),  # switched off: each picture its own lot, as before
])
def test_pictures_of_one_list_sent_together_are_one_lot(tmp_path, second, joined):
    """DEC-225: a trader sent a stock list as 15 screenshots in 4 seconds (27 Nov), each read as a lot of its own: 15
    Lots rows and quotations for one list. Pictures of a list sent together (the same sender, each within a minute of
    the one before, no caption after the first, nothing typed in between) are one lot: its quotation holds every
    picture's lines and says which picture each came from, the totals add up, each picture keeps its record
    (coverage), one Lots row, one "Got the list". A captioned picture, a message in between, a picture minutes
    later or the switch off: a lot of its own, as before. Invented pictures and offers."""
    from purchase_agent.core.message import Message
    from purchase_agent.njt.decide import _lot_row

    c = Chat(tmp_path)
    if second.get("off"):
        c.talk.s = c.s.model_copy(update={"documents": {**c.s.documents, "join_picture_bursts": False}})

    def picture(mid: str, at, caption: str = "") -> None:
        (tmp_path / f"{mid}.jpg").write_bytes(f"a picture of a list: {mid}".encode())
        m = Message(message_id=mid, source="live", chat_id=c.chat, chat_name=f"+{c.chat}", sender="Trader",
                    sender_role="trader", direction="inbound", sent_at=at, text=caption, msg_type="image",
                    attachment_kind="photo", media_ref=str(tmp_path / f"{mid}.jpg"))
        c.store.add_message(m)
        lot = {**RECORD, "record_id": f"{mid}-att", "message_id": mid, "item_index": None, "attachment_kind": "photo",
               "status": "lot_quoted", "outcome": "lot_quoted", "tab": "Lots", "sent_at": at.isoformat(),
               "lot": {"units": 5, "lines": 1, "lot_ref": caption, "list_price": ""}}
        row = item(record_id=f"{mid}-d1", message_id=mid, lot_id=f"{mid}-att", attachment_kind="photo", qty=5, row=1, status="priced",
                   sent_at=at.isoformat())
        c.store.save_records(c.talk.take(m, [lot, row]))

    picture("p1", c.start)
    if second.get("between"):
        c.says("t1", 1 / 60, second["between"])
    picture("p2", c.start + timedelta(seconds=second["seconds"]), second.get("caption", ""))
    holds = [r["action"] for r in c.step(4)]
    assert holds.count("list_hold") == 1, holds
    lots_now = [r for mid in ("p1", "p2") for r in c.store.records_for(mid) if r.get("lot")]
    assert len(lots_now) == (1 if joined else 2), lots_now
    assert c.store.records_for("p2"), "every picture keeps its record (coverage)"
    if joined:
        (lot,) = lots_now
        assert {r.get("lot_id") for r in c.store.records_for("p2")} == {"p1-att"}
        assert next(r for r in c.store.records_for("p2") if r["item_index"] is None)["outcome"] == "lot_joined"
        assert [r["sheet"] for r in c.store.lot_rows("p1-att")] == ["picture 1", "picture 2"]
        assert lot["lot"]["units"] == 10 and [p["message_id"] for p in lot["lot"]["pictures"]] == ["p1", "p2"]
        assert "one list in 2 pictures" in _lot_row(lot)["status"]


@pytest.mark.parametrize("text, replied", [
    ("Stock nahi hai", True), ("Sir abhi material nahi hai", True), ("No sir not available", True), ("No stock", True),
    ("Sold out sir", True), ("Stock hai", False), ("Stock nahi hai, 5490 available at 17k", False), ("Nahi", False),
])
def test_no_stock_hears_let_us_know_or_share_the_list(tmp_path, text, replied):
    """DEC-232 (NJT's feedback, 1 Dec): "Stock nahi hai" after our requirement list got no reply. Said on its own,
    it now hears "let us know when you have stock, or share the list", in their language, once per requirement round
    (pushes.every_days): not again two days later, again after the round. A message that says more isn't one."""
    c = Chat(tmp_path)
    c.says("n1", 0, text)
    sent = [r for r in c.step(1) if r["action"] == "no_stock_reply"]
    assert bool(sent) == replied, (text, sent)
    if not replied:
        return
    hinglish = "nahi" in text.lower()
    assert sent[0]["text"] == replies.NO_STOCK_REPLY["hi" if hinglish else "en"][0], sent[0]["text"]
    c.sent(1)
    c.says("n2", 2 * 24 * 60, text)
    assert len([r for r in c.step(2 * 24 * 60 + 1) if r["action"] == "no_stock_reply"]) == 1  # not twice in a round
    c.says("n3", 4 * 24 * 60, text)
    assert len([r for r in c.step(4 * 24 * 60 + 1) if r["action"] == "no_stock_reply"]) == 2  # the next round's


def test_no_stock_reply_switched_off(tmp_path):
    """DEC-232: conversation.no_stock_reply false: nothing, as before."""
    c = Chat(tmp_path)
    c.talk.s = c.s.model_copy(update={"conversation": {**c.s.conversation, "no_stock_reply": False}})
    c.says("n1", 0, "Stock nahi hai")
    assert not [r for r in c.step(1) if r["action"] == "no_stock_reply"]


@pytest.mark.parametrize("reason, intent", [
    ("extraction failed: RateLimitError: Error code: 429", None),  # the reading failed (7 Dec: no OpenAI credit)
    ("details_answer but no items extracted", "details_answer"),  # read as an answer to our list, with no item
])
def test_no_stock_is_no_offer_and_hears_one_reply(tmp_path, reason, intent):
    """DEC-236 (7 Dec): "Stock nahi hai" tapped on our list heard both "Koi baat nahi ji…" and "Note kar liya ji…":
    its reading had failed, so its record went to Escalations and set a "noted" too. Said on its own with no offer
    of theirs under way, it is not an offer whatever the reading gave, never a person's, and it hears one reply."""
    c = Chat(tmp_path)
    c.says("n1", 0, "Stock nahi hai", [{"item_index": None, "intent": intent, "status": "needs_human",
                                        "outcome": "needs_human", "tab": "Escalations", "reason": reason}])
    (r,) = c.taken
    assert (r["status"], r["outcome"], r["tab"]) == ("not_an_offer", "not_an_offer", "Offers Log"), r
    assert r["reason"].startswith("no stock, said on its own") and ("had failed" in r["reason"]) == (intent is None)
    assert [x["action"] for x in c.step(1)] == ["no_stock_reply"]


def test_no_stock_reply_covers_noted_for_the_same_message(tmp_path):
    """DEC-236: whatever else set a "noted" for the same message, "let us know, or share the list" answered it."""
    c = Chat(tmp_path)
    c.says("n1", 0, "Stock nahi hai")
    c.store.set_hold(c.chat, "offer", "n1")
    assert [x["action"] for x in c.step(1)] == ["no_stock_reply"]


def test_a_lot_is_quoted_to_the_trader_once_a_buyer_approves(tmp_path, monkeypatch):
    """DEC-116: a lot's price went to no trader (DEC-026, DEC-091), so a list seller heard only "will get back to
    you". NJT's price for a lot is drafted for a buyer in Approve Replies, never sent on its own: the buyer's offer
    on the Lots row (our_offer, in lakhs, in the trader's terms) when there is one, else NJT's As Is quote in the
    trader's terms when every unit is priced. It goes when a buyer ticks approve, quoting the list, and nothing above
    that amount may go, edited or not. A list with units not priced waits for the buyer's offer; a new offer replaces
    a draft not yet sent."""
    from types import SimpleNamespace

    from purchase_agent.core.message import Message
    from purchase_agent.njt import conversation
    from purchase_agent.njt.decide import _lot_row

    class Channel:
        def send_text(self, phone, text, client_id=None, reply_to=None):
            return f"wamid.{client_id}"

    monkeypatch.setattr(conversation, "get_secrets", lambda: SimpleNamespace(agent_sending_enabled=True))

    def with_lot(c: Chat, **facts) -> None:
        m = Message(message_id="lot", source="live", chat_id=c.chat, chat_name=f"+{c.chat}", sender="Trader",
                    sender_role="trader", direction="inbound", sent_at=c.start, text="", msg_type="document",
                    attachment_kind="spreadsheet")
        c.store.add_message(m)
        lot = {**RECORD, "record_id": "lot-att", "message_id": "lot", "item_index": None, "attachment_kind": "spreadsheet",
               "status": "lot_quoted", "outcome": "lot_quoted", "tab": "Lots", "sent_at": m.sent_at.isoformat(),
               "lot": {"units": 120, "lines": 9, "lines_not_priced": 0, "units_not_priced": 0, "lot_ref": "stock_list.xlsx",
                       "list_price": "", "quote_as_is": 1_243_567, "cash_as_is": 1_140_887, "quote_grade_a": 1_500_000,
                       **facts}}
        c.store.save_records(c.talk.take(m, [lot, item(record_id="lot-d1", message_id="lot", lot_id="lot-att")]))

    def quotes(c: Chat, minute: float) -> list[dict]:
        return [r for r in c.step(minute) if r["action"] == "lot_quote"]

    def lot(c: Chat) -> dict:
        return next(r for r in c.store.records_for("lot") if r.get("lot"))

    c = Chat(tmp_path)
    c.talk.ch, c.talk.sending_enabled = Channel(), True
    with_lot(c, gst_terms="cash")
    q = quotes(c, 2)
    assert len(q) == 1 and q[0]["mode"] == "approve" and q[0]["reply_to"] == "lot", q
    assert "11.4 lakh" in q[0]["text"] and "cash" in q[0]["text"] and CONFIRM in q[0]["text"], q[0]["text"]
    assert "Approve Replies" in _lot_row(lot(c))["status"]
    c.says("more", 2.5, "ok sir")  # the trader writing again doesn't drop the buyer's draft (it isn't about their message)
    assert quotes(c, 2.6)[0]["status"] == "waiting"
    now = c.start + timedelta(minutes=3)
    c.talk.drafts([], now)
    assert quotes(c, 3)[0]["status"] == "waiting"  # never on its own
    c.talk.drafts([{"reply_id": q[0]["reply_id"], "approve": "TRUE",
                    "edited_text": q[0]["text"].replace("11.4 lakh", "12 lakh")}], now)
    assert quotes(c, 3)[0]["status"] == "blocked"  # a buyer's edit above the amount doesn't go
    c.talk.drafts([{"reply_id": q[0]["reply_id"], "approve": "TRUE"}], now)
    assert quotes(c, 4)[0]["status"] == "sent" and len(quotes(c, 5)) == 1  # once
    assert "sent to the trader" in _lot_row(lot(c))["status"]

    cheaper = Chat(tmp_path / "cheaper")
    with_lot(cheaper, gst_terms="cash", their_lot_price=1_000_000)  # 10 lakh cash: within NJT's quote, a buyer decides
    assert not quotes(cheaper, 2)

    part = Chat(tmp_path / "part")
    with_lot(part, units_not_priced=14, lines_not_priced=2)
    assert not quotes(part, 2)  # NJT's quote leaves 14 units out: no price for the full lot
    part.talk.lot_offers = {"lot-att": "10.5"}
    first = quotes(part, 3)
    assert len(first) == 1 and "10.5 lakh" in first[0]["text"] and "GST included" in first[0]["text"], first
    part.talk.lot_offers = {"lot-att": "10.8 lakh"}
    part.step(4)
    now_ = {r["reply_id"]: (r["status"], r["text"]) for r in part.store.outgoing(("waiting", "cancelled"), part.chat)
            if r["action"] == "lot_quote"}
    assert len(now_) == 2 and now_.pop(first[0]["reply_id"])[0] == "cancelled", now_
    assert "10.8 lakh" in [*now_.values()][0][1], now_


def test_specs_that_dont_match_the_model_are_rechecked_once(tmp_path):
    """DEC-095: an offer whose specs don't match its model (the web check) is not countered: the trader is asked
    first, once, quoting what the check found, and the message passes the guardrails (a model number and a
    generation are not prices). A corrected answer lets the counter go; specs that still don't match go to a person."""
    mismatch = {"status": "mismatch", "fields": ["cpu_gen"], "model": "Latitude 5490", "source": "https://www.dell.com/x",
                "mismatches": ["the Latitude 5490 came with i3, i5 or i7 7th or 8th gen"]}
    fine = {**mismatch, "status": "ok", "fields": [], "mismatches": []}
    for answer, fixed in (("sorry, i5 8th", True), ("yes i5 10th", False)):
        c = Chat(tmp_path / answer.split()[0].strip(","))
        c.says("offer", 0, "Dell 5490 i5 10th 8/256 20 pcs 19k cash", [item(spec_check=mismatch, flags="spec_mismatch")])
        out = c.step(1)
        assert not any(r["action"] == "counter_at_target" for r in out)
        ask = [r for r in out if r["action"] == "ask_missing"][-1]
        assert "Please recheck the specs" in ask["text"] and "7th or 8th gen" in ask["text"], ask["text"]
        assert "price" not in (ask["detail"] or "").lower(), ask["detail"]  # only blocked by the switched-off sending
        c.sent(2)
        c.says("answer", 3, answer, [item("details_answer", spec_check=fine if fixed else mismatch)])
        later = c.step(4)
        if fixed:
            assert any(r["action"] == "counter_at_target" for r in later), [r["action"] for r in later]
        else:
            o = c.offer()
            assert o["status"] == "escalated" and "still don't match" in o["record"]["reason"], o["record"]["reason"]
            assert not any(r["action"] == "counter_at_target" for r in later)


def test_messages_quote_what_they_are_about(tmp_path):
    """26 Oct: a question about the offer quotes the trader's offer, not their last answer; a counter quotes where
    they stated the price it answers; a Grade A check quotes where they said Grade A."""
    c = Chat(tmp_path)
    c.says("offer", 0, "Dell 5490 i5 8th 8/256 20 pcs 19k cash",
           [item(outcome="incomplete", missing="device_type, condition", condition=None)])
    c.step(2)
    c.says("laptop", 3, "laptop", [item("details_answer", outcome="incomplete", missing="condition", condition=None)])
    asked = c.step(5)[-1]
    assert asked["action"] == "ask_missing" and asked["reply_to"] == "offer", asked
    c.says("as-is", 6, "as is", [item("details_answer")])
    counter = next(r for r in reversed(c.step(8)) if r["action"] == "counter_at_target")  # DEC-177: a "noted" beside it
    assert counter["reply_to"] == "offer", counter

    g = Chat(tmp_path / "grade")
    g.says("offer", 0, "Dell 5490 i5 8th 8/256 20 pcs 15k cash", [item(outcome="incomplete", missing="condition, touch", condition=None)])
    g.step(2)
    g.says("grade", 3, "A grade", [item("details_answer", outcome="incomplete", missing="touch", condition="grade_a")])
    g.step(5)
    g.says("no-touch", 6, "no touch", [item("details_answer", outcome="near_target", tab="Winning", condition="grade_a")])
    check = [r for r in g.step(8) if r["action"] == "grade_a_check"][-1]
    assert check["reply_to"] == "grade", check


@pytest.mark.parametrize("counters, asks, handed_over", [
    (3, (), True),  # a new price after our three counters: a person negotiates
    (3, ("our_price",), True),  # "can you do better?" after our three counters
    (1, ("our_price",), False),  # after one counter, no new price from them: their best price asked (DEC-127)
])
def test_three_counters_then_a_person(tmp_path, counters, asks, handed_over):
    """DEC-063, DEC-083 (28 Oct): at most three counters on the ladder. A trader who still pushes after that,
    with a new price or a question about ours, goes to a person (Escalations) with the negotiation so far, and hears
    the closing message (DEC-118; "will check and get back" before it); a price question during it is part of that
    hand-over, not a separate Needs Reply row.
    A question without a new price after one counter asks for their best price (DEC-127); a second climbs
    (test_a_push_without_a_number_climbs_the_ladder_after_two_pushes)."""
    c = Chat(tmp_path)
    c.says("offer", 0, "Dell 5490 i5 8th 8/256 20 pcs 19k cash", [item()])
    first = c.offer()
    c.talk._save(first, counters=counters, last_counter=16000.0, last_terms="cash", waiting="counter", step=counters - 1,
                 since=(c.start + timedelta(minutes=1)).isoformat())
    revised = [item("price_revision", their_price_inr=18500.0, gst_terms="incl_gst", ratio=1.04 * 1.09,
                    extracted={"price_text": "18.5k", "gst_terms": "incl_gst", "price_kind": "per_unit"})]
    c.says("push", 5, "18.5k incl gst, can you do better?", revised if not asks else [], asks)
    out = c.step(7)
    offer = c.offer()
    counters_drafted = [r for r in out if r["action"] == "counter_at_target"]
    if handed_over:
        assert offer["status"] == "escalated" and offer["record"]["outcome"] == "needs_negotiation", offer["status"]
        assert "16k" in offer["record"]["reason"] and "counters" in offer["record"]["reason"], offer["record"]["reason"]
        assert not counters_drafted and [r["action"] for r in out if r["action"] in BURST_HOLDS] == ["handover_reply"]
        assert all(a["status"] == "with_offer" for a in c.store.asks(c.chat, ("open", "needs_reply", "with_offer"))), \
            c.store.asks(c.chat, ("open", "needs_reply", "with_offer", "answered"))
    else:
        assert offer["status"] == "open" and not counters_drafted, (offer["status"], out)
        assert [r["action"] for r in out].count("ask_best_price") == 1, out


@pytest.mark.parametrize("text, reply", [
    ("Hi sir", True), ("good morning ji", True), ("Namaste", True), ("hello 🙏", True),
    ("sure thank you", False), ("ok", False), ("hi, any requirement?", False),
])
def test_a_greeting_gets_a_hello_and_thanks_gets_nothing(tmp_path, text, reply):
    """DEC-065 (26 Oct): a greeting on its own gets a short hello asking for stock and rates; thanks, ok, or a
    greeting with something else in it gets no greeting back."""
    c = Chat(tmp_path)
    c.says("m", 0, text, [{"item_index": None, "intent": "other", "outcome": "not_an_offer", "tab": "Offers Log"}])
    hello = [r for r in c.step(2) if r["action"] == "acknowledge"]
    assert bool(hello) == reply, hello
    if reply:
        assert "stock" in hello[0]["text"] and hello[0]["reply_to"] is None, hello[0]
        assert not problems(msg(hello[0]["text"], "acknowledge", walk=None), ctx())


def test_a_question_that_went_leaves_the_offer_waiting_for_the_answer(tmp_path, monkeypatch):
    """26 Oct (fourth live test): after a question actually went, the status refresh saved the offer as it was
    before the send, so it stayed "waiting for a draft" and the chat fell silent after the trader's answer. A sent
    question leaves the offer waiting for that answer, and the answer brings the next question."""
    from types import SimpleNamespace

    from purchase_agent.njt import conversation

    class Channel:
        def send_text(self, phone, text, client_id=None, reply_to=None):
            return f"wamid.{client_id}"

    monkeypatch.setattr(conversation, "get_secrets", lambda: SimpleNamespace(agent_sending_enabled=True))
    c = Chat(tmp_path)
    c.talk.ch, c.talk.sending_enabled = Channel(), True
    c.says("offer", 0, "Dell 5490 i5 8th 8/256 20 pcs 19k cash",
           [item(outcome="incomplete", missing="device_type, touch", condition="as_is")])
    assert c.step(1)[-1]["status"] == "sent"
    st = c.offer()["state"]
    assert (st["waiting"], st["field"], st["asked"]) == ("ask", "device_type,touch", ["device_type", "touch"]), st
    c.says("laptop", 2, "laptop", [item("details_answer", outcome="incomplete", missing="touch", condition="as_is")])
    nxt = c.step(3)[-1]
    assert nxt["text"] == "Touch or non-touch?" and nxt["status"] == "sent", nxt


def test_the_offer_says_who_has_it(tmp_path):
    """26 Oct: "open" in the Offers Log said nothing. Each offer's status says, in words, who has it and what it
    waits for: here a counter waiting for a buyer's approval, and a lot handed to a person."""
    c = Chat(tmp_path)
    c.says("offer", 0, "Dell 5490 i5 8th 8/256 20 pcs 19k cash", [item()])
    c.step(2)
    assert c.offer()["record"]["stage"] == "Agent's counter waiting for your approval (Approve Replies)", c.offer()["record"]
    lot = Chat(tmp_path / "lot")
    lot.says("offer", 0, "full lot 3.8 lakh", [item(extracted={"price_kind": "lot"})])
    lot.step(2)
    assert lot.offer()["record"]["stage"] == "With a person: see Escalations", lot.offer()["record"]


def test_a_push_on_price_is_not_a_decline(tmp_path):
    """DEC-071 (26 Oct, sixth live test): "itna kam toh nahi ho payega, thoda badhao" after our counter was read
    as a decline that asks for our best price. The agent asked for their best rate, then closed the offer as lost and
    sent the closing reply. A decline that asks for a better price is a push on price: the offer stays open, the agent
    asks for their best price, and no closing reply goes."""
    c = Chat(tmp_path)
    c.says("offer", 0, "Dell 5490 i5 8th 8/256 20 pcs 19k cash", [item()])
    o = c.offer()
    c.talk._save(o, counters=1, last_counter=o["record"]["target_inr"], last_terms="cash", waiting="counter",
                 since=(c.start + timedelta(minutes=2)).isoformat())
    push = [{"item_index": None, "intent": "decline", "outcome": "not_an_offer", "tab": "Offers Log"}]
    c.says("push", 5, "itna kam toh nahi ho payega, thoda badhao", push, asks=("best_price",))
    c.store.save_records([{**push[0], "record_id": "push-1", "message_id": "push"},  # as a pass saves them
                          {"record_id": "push", "message_id": "push", "item_index": None, "intent": "question",
                           "asks": [{"kind": "best_price", "summary": "asks NJT to raise its price"}]}])
    c.step(7)
    actions = [r["action"] for r in c.step(8)]
    assert "ask_best_price" in actions and "declined_reply" not in actions, actions
    assert c.offer()["status"] == "open", c.offer()["status"]


def test_an_offer_that_wins_on_the_traders_price_hears_back(tmp_path):
    """DEC-072 (26 Oct, eighth live test): "hum 15k with gst se niiche nhi jaa payenge" after our counter was
    within the band, so the offer went to Winning, and the agent said nothing. An offer that reaches Winning on the
    trader's own price, revised or new, hears "Thanks sir, will get back to you shortly" once, quoting that message,
    never a price; one that accepted our counter hears it once too, not twice."""
    thanks = lambda text: CONFIRM.lower() in text.lower() and "pcs" in text  # the recap (DEC-078)  # noqa: E731

    def countered(c):
        o = c.offer()
        c.talk._save(o, counters=1, last_counter=o["record"]["target_inr"], last_terms="cash", waiting="counter",
                     since=(c.start + timedelta(minutes=2)).isoformat())

    c = Chat(tmp_path)
    c.says("offer", 0, "Dell 5490 i5 8th 8/256 20 pcs 19k cash", [item()])
    countered(c)
    c.says("rev", 5, "hum 15k with gst se niiche nhi jaa payenge",
           [item("price_revision", outcome="near_target", tab="Winning", their_price_inr=15000.0, ratio=1.04)])
    sent = [r for r in c.step(6) if thanks(r["text"])]
    assert [(r["action"], r["reply_to"]) for r in sent] == [("winning_reply", "rev")], sent
    assert len([r for r in c.step(7) if thanks(r["text"])]) == 1, "thanked twice"

    new = Chat(tmp_path / "new")  # a new As Is offer at target: no checks to ask first
    new.says("offer", 0, "Dell 5490 i5 8th 8/256 20 pcs 15k cash", [item(outcome="at_or_below_target", tab="Winning", ratio=0.98)])
    assert [r["action"] for r in new.step(1)] == ["winning_reply"]

    acc = Chat(tmp_path / "accept")
    acc.says("offer", 0, "Dell 5490 i5 8th 8/256 20 pcs 19k cash", [item()])
    countered(acc)
    ok = [{"item_index": None, "intent": "acceptance", "outcome": "not_an_offer", "tab": "Offers Log"}]
    acc.says("ok", 5, "ok done", ok)
    acc.store.save_records([{**ok[0], "record_id": "ok-1", "message_id": "ok"}])  # as a pass saves them
    acc.step(6)
    assert [r["action"] for r in acc.step(7)] == ["accepted_reply"]


def test_an_offer_njt_doesnt_need_hears_so(tmp_path):
    """DEC-074 (28 Oct): an offer not in NJT's To Purchase was closed in silence (spec §9 rule 6). It now
    hears "we don't need this right now", once, quoting it; with other items in the message that NJT does need, the
    reply names the ones it doesn't, and the others go on as usual."""
    texts = {*replies.NOT_NEEDED["en"], *replies.NOT_NEEDED["hi"]}
    c = Chat(tmp_path)
    c.says("dell", 0, "Dell 5490 i5 8th 8/256 20 pcs 19k cash", [item(outcome="not_in_demand", tab="Offers Log")])
    sent = c.step(1)
    assert [(r["action"], r["reply_to"]) for r in sent] == [("not_needed", "dell")] and sent[0]["text"] in texts, sent
    assert len(c.step(2)) == 1, "said twice"

    mixed = Chat(tmp_path / "mixed")
    mixed.says("two", 0, "Dell 5490 i5 8th 8/256 20 pcs 19k cash, HP 840 G5 i5 8th 8/256 10 pcs 18k cash",
               [item(), item(item_index=2, **HP, outcome="not_in_demand", tab="Offers Log")])
    sent = {r["action"]: r for r in mixed.step(1)}
    assert "counter_at_target" in sent and "840" in sent["not_needed"]["text"] and "5490" not in sent["not_needed"]["text"], sent
    for text in (*texts, sent["not_needed"]["text"]):  # nothing a guardrail stops: no price, nothing that commits NJT
        assert not problems(msg(text, "not_needed", walk=None), ctx()), text


BARE = {"brand": None, "model_raw": None, "cpu_tier": None, "price_text": "14k", "price_kind": "unknown", "gst_terms": "unknown"}


def reader(**words):
    """A stand-in for the "what did they mean?" call (DEC-076): a word in the reply → (field, value)."""
    from purchase_agent.njt.extract import Interpretation, Meaning

    def read(question, fields, said):
        text = " ".join(said).lower()
        hits = [Meaning(field=f, value=v) for w, (f, v) in words.items() if w in text and f in fields]
        return Interpretation(answers=hits, unclear=not hits)
    return read


DELL = {"item": 'Dell 5420 i5-11 16/512', "extracted": {"brand": "Dell", "model_raw": "5420", "cpu_tier": "i5", "cpu_gen": 11,
        "ram_gb": 16, "storage_gb": 512, "price_text": "29500", "gst_terms": "incl_gst", "price_kind": "per_unit"}}
E14 = {"item": 'Lenovo E14 i5-10 16/512', "extracted": {"brand": "Lenovo", "model_raw": "E14", "cpu_tier": "i5", "cpu_gen": 10,
       "ram_gb": 16, "storage_gb": 512, "price_text": "24000", "gst_terms": "incl_gst", "price_kind": "per_unit"}}
G7 = {"item": 'HP 840 G7 i7-10 16/512', "extracted": {"brand": "HP", "model_raw": "840 G7", "cpu_tier": "i7", "cpu_gen": 10,
      "ram_gb": 16, "storage_gb": 512, "price_text": "33000", "gst_terms": "incl_gst", "price_kind": "per_unit"}}
LIST = "lenovo e14 i5 10th gen 16/512 24000/-\ndell 5420 i5 11th gen 16/512 29500/-\nhp 840 g7 i7 10th gen 16/512 33000/-"


def asking(field, **over):
    return item(outcome="incomplete", missing=field, condition="as_is", **over)


def test_a_trader_who_sends_more_stock_instead_of_answering(tmp_path):
    """DEC-078 (28 Oct, the first real-pattern scenario): the agent asked "Laptop or desktop?"; the trader sent
    the full list instead, then corrections; each message counted as an unclear answer, and three offers went to a
    person. A message that doesn't answer keeps the question open. When the trader is quiet, it is asked again for
    every item still missing that detail, the new ones too; the same item sent again is the same offer; and one
    answer to a question that named several items is each of theirs."""
    c = Chat(tmp_path)
    c.says("one", 0, "dell 5420 i5 11th gen 16/512gb price 29500/- taxpaid", [asking("device_type", **DELL)])
    assert c.step(1)[-1]["text"] in replies.QUESTIONS["device_type"]["en"]
    c.sent(1)
    c.says("list", 2, LIST, [asking("device_type", item_index=1, **E14), asking("device_type", item_index=2, **DELL),
                             asking("device_type", item_index=3, **G7)])
    asked = c.step(3)[-1]
    assert not c.store.offers(c.chat, ("escalated",)), "went to a person"
    assert asked["action"] == "ask_missing" and all(w in asked["text"] for w in ("5420", "E14", "840")), asked["text"]
    threads = {o["thread_id"] for o in c.store.offers(c.chat, ("open",))}
    assert len(threads) == 3 and "one-1" in threads, threads  # the list's Dell is the first offer, sent again
    c.sent(3)
    keep = ("record_id", "message_id", "intent", "missing")  # as the jobs do: the answer joins the offer's details
    c.talk.carry = lambda m, r, before: {**before, **{k: r[k] for k in keep}}
    c.says("laptop", 4, "laptop", [item("details_answer", item="? ?/?", outcome="incomplete", missing="screen_in, touch",
                                        condition="as_is", extracted={**BARE, "device_type": "laptop"})])
    nxt = c.step(5)[-1]
    assert not [o for o in c.store.offers(c.chat, ("open",)) if o["state"].get("which")], "asked which offer"
    assert nxt["text"].startswith(replies.QUESTIONS["screen_in+touch"]["en"][0]) and "840" in nxt["text"], nxt["text"]


def test_prices_for_a_list_go_each_to_its_own_item(tmp_path):
    """Run 14 (28 Oct): two HP 840 G7s told apart only by generation were one offer to the linker, which read
    model numbers alone, and "26k" for the 12th-gen went to both, so the 10th-gen offer became a copy and its own
    "25.5k" started a new offer. A reply that names an item goes to that item only, told apart by processor,
    generation, RAM and storage where the model is the same; only a reply naming no item is every asked offer's."""
    c = Chat(tmp_path)
    c.talk.interpreter = reader()  # the list answers nothing
    gen12 = {"item": 'HP 840 G7 i7-12 16/512', "extracted": {**G7["extracted"], "cpu_gen": 12}}
    unpriced = lambda x: {**x, "extracted": {**x["extracted"], "price_text": None}}  # noqa: E731
    c.says("one", 0, "dell 5420 i5 11th 16/512 29500 incl gst", [asking("device_type", **DELL)])
    c.step(1)
    c.sent(1)
    c.says("list", 2, "hp 840 g7 i7 12th 16/512\ndell 5420 i5 11th 16/512\nlenovo e14 i5 10th 16/512\nhp 840 g7 i7 10th 16/512",
           [asking("price", item_index=n, **unpriced(x)) for n, x in enumerate((gen12, DELL, E14, G7), start=1)])
    c.step(3)
    c.sent(3)
    keep = ("record_id", "message_id", "intent", "missing")  # as the jobs do: the answer joins the offer's details
    c.talk.carry = lambda m, r, before: {**before, **{k: r[k] for k in keep},
                                         "extracted": {**before["extracted"], "price_text": r["extracted"]["price_text"]}}
    priced = [(gen12, "26k"), (DELL, "25k"), (E14, "20k"), (G7, "25.5k")]
    c.says("prices", 4, "26k\n25k\n20k\n25.5k",
           [item("details_answer", item_index=n, item=x["item"], outcome="incomplete", missing="device_type", condition="as_is",
                 extracted={**x["extracted"], "price_text": p}) for n, (x, p) in enumerate(priced, start=1)])
    offers = c.store.offers(c.chat, ("open",))
    got = sorted((o["record"]["extracted"]["model_raw"], o["record"]["extracted"]["cpu_gen"], o["record"]["extracted"]["price_text"])
                 for o in offers)
    assert got == sorted([("840 G7", 12, "26k"), ("5420", 11, "25k"), ("E14", 10, "20k"), ("840 G7", 10, "25.5k")]), got
    assert not [o for o in offers if o["state"].get("which")], "asked which offer"


I7 = {"item": "Dell i7-11 16/512", "extracted": {"brand": "Dell", "model_raw": None, "cpu_tier": "i7", "cpu_gen": 11,
      "ram_gb": 16, "storage_gb": 512, "price_text": "50k", "gst_terms": "incl_gst", "price_kind": "per_unit"}}


def test_offers_told_apart_by_touch_take_their_own_answers(tmp_path):
    """Run 16 (28 Oct): "both touch and non touch" made the Dell two offers, as it should; "14 inch, both"
    then came back as two items, touch and non-touch, but offers were told apart only by processor, generation, RAM
    and storage, so the agent asked "which offer?" and opened hidden threads that later answers stuck to. Offers are
    told apart by touch and screen size too (DEC-082)."""
    c = Chat(tmp_path)
    keep = ("record_id", "message_id", "intent", "missing", "outcome")  # as the jobs do: the answer joins the offer
    c.talk.carry = lambda m, r, before: {**before, **{k: r[k] for k in keep}, "extracted": {
        **before["extracted"], **{k: v for k, v in r["extracted"].items() if v is not None}}}
    c.says("offer", 0, "20 pieces of dell i7 11th 16/512 50k", [asking("screen_in, touch", **I7)])
    c.step(1)
    c.sent(1)

    def answer(n, touch, **more):
        return item("details_answer", item_index=n, item=I7["item"] + (" touch" if touch else ""), outcome="incomplete",
                    missing="" if more else "screen_in", condition="as_is", extracted={**I7["extracted"], "touch": touch, **more})
    c.says("both", 2, "multiple sizes, both touch and non touch", [answer(1, True), answer(2, False)])
    asked = c.step(3)[-1]
    assert asked["action"] == "ask_missing" and len(c.store.offers(c.chat, ("open",))) == 2, asked
    c.sent(3)
    c.says("14", 4, "14 inch, both", [answer(1, True, screen_in=14.0), answer(2, False, screen_in=14.0)])
    offers = c.store.offers(c.chat, ("open", "winning_pending_confirmation"))
    got = sorted(((o["record"]["extracted"]["touch"], o["record"]["extracted"].get("screen_in")) for o in offers), key=repr)
    assert got == [(False, 14.0), (True, 14.0)], got
    assert not [o for o in offers if o["state"].get("which")], "asked which offer"


def test_an_offer_split_off_in_an_answer_keeps_the_offers_details(tmp_path):
    """Run 17 (28 Oct): "14inch, both touch and non touch" split the Dell into a touch and a non-touch offer,
    but the model gave the non-touch one only part of the offer, so the agent asked its brand and RAM again. An offer
    split off in the same answer as the offer it comes from keeps what the answer leaves out (DEC-083)."""
    c = Chat(tmp_path)
    keep = ("record_id", "message_id", "intent", "missing", "outcome")
    c.talk.carry = lambda m, r, before: {**before, **{k: r[k] for k in keep}, "extracted": {
        **before["extracted"], **{k: v for k, v in r["extracted"].items() if v is not None}}}
    c.says("offer", 0, "20 pieces dell i7 11th 16/512 50k", [asking("screen_in, touch", **I7)])
    c.step(1)
    c.sent(1)
    partial = {**I7["extracted"], "brand": None, "ram_gb": None, "storage_gb": None, "touch": False, "screen_in": 14.0}
    c.says("both", 2, "14inch, both touch and non touch", [
        item("details_answer", item=I7["item"] + ' 14" touch', outcome="incomplete", missing="", condition="as_is",
             flags="references_previous", extracted={**I7["extracted"], "touch": True, "screen_in": 14.0}),
        item("details_answer", item_index=2, item='? i7-11 ?/? 14" non-touch', qty=None, outcome="incomplete",
             missing="brand, ram_gb, storage_gb", condition="as_is", flags="references_previous", extracted=partial)])
    split = next(o for o in c.store.offers(c.chat, ("open",)) if o["record"]["extracted"].get("touch") is False)
    e = split["record"]["extracted"]
    assert (e["brand"], e["ram_gb"], e["storage_gb"], split["record"]["qty"]) == ("Dell", 16, 512, 20), (e, split["record"]["qty"])


RYZEN = {"item": "ryzen_5 8/512", "their_price_inr": None, "ratio": None, "extracted": {
    "brand": None, "model_raw": None, "cpu_tier": "ryzen_5", "cpu_gen": None, "ram_gb": 8, "storage_gb": 512,
    "price_text": None, "price_kind": "unknown", "gst_terms": "unknown"}}


@pytest.mark.parametrize("second, minute, offers", [
    ("ryzen 5 good condition 8gb 512", 0.1, 1),  # the same machine again, a moment later: one offer
    ("ryzen 5 8gb 512gb 15k", 0.1, 2),  # a price one doesn't have: two offers (two batches)
    ("ryzen 5 8gb 512gb", 40, 1),  # DEC-211: with no price, within the hour, still that offer
    ("ryzen 5 8gb 512gb", 90, 2),  # long after: maybe another batch, kept apart
])
def test_the_same_bare_item_sent_twice_in_a_burst_is_one_offer(tmp_path, second, minute, offers):
    """DEC-106: "ryzen 5 8gb 512gb" then "ryzen 5 good condition 8gb 512" made two offers, since the same item needed a brand and a model; the trader's answer then fit both and went to a person.
    An item with no model, sent again within conversation.same_item_minutes with the same specs and no other price,
    is that offer."""
    c = Chat(tmp_path)
    c.says("a", 0, "ryzen 5 8gb 512gb", [asking("price", **RYZEN)])
    priced = {**RYZEN, "their_price_inr": 15000.0, "extracted": {**RYZEN["extracted"], "price_text": "15k"}}
    c.says("b", minute, second, [asking("price", **(priced if "15k" in second else RYZEN))])
    assert len({o["thread_id"] for o in c.store.offers(c.chat, ("open",))}) == offers


AIO = {"item": "HP aio i5 8th 8/256", "their_price_inr": 18000.0, "condition": "grade_a", "extracted": {
    "brand": "HP", "model_raw": None, "device_type": "aio", "cpu_tier": "i5", "cpu_gen": 8, "ram_gb": 8, "storage_gb": 256,
    "price_text": "18000", "price_kind": "per_unit", "gst_terms": "cash"}}
SAID_AGAIN = {"item": "aio i5 8th 8/256", "their_price_inr": None, "condition": None, "extracted": {
    "brand": None, "model_raw": None, "device_type": "aio", "cpu_tier": "i5", "cpu_gen": 8, "ram_gb": 8, "storage_gb": 256,
    "price_text": None, "price_kind": "unknown", "gst_terms": "unknown"}}


@pytest.mark.parametrize("minute, change, offers", [
    (20, {}, 1),  # at the recap, said again with no model or price: its offer
    (90, {}, 2),  # long after: maybe another batch
    (20, {"cpu_tier": "i7"}, 2),  # another processor: another item
])
def test_an_item_said_again_with_no_model_or_price_is_its_offer(tmp_path, minute, change, offers):
    """DEC-211 (20 Nov: the trader corrected our recap by restating the item with no model; a new offer with no price
    opened and everything was asked again): within conversation.restated_item_minutes, an item with no model and no
    price whose processor, RAM and storage are its offer's is that offer, one at the recap too. Invented messages."""
    c = Chat(tmp_path)
    c.says("a", 0, "HP all in one i5 8th 8/256 18000 cash A grade", [item(outcome="at_or_below_target", tab="Winning", **AIO)])
    again = {**SAID_AGAIN, "extracted": {**SAID_AGAIN["extracted"], **change}}
    c.says("b", minute, "aio i5 8th 8/256", [item(outcome="incomplete", missing="price", **again)])
    threads = {o["thread_id"] for o in c.store.offers(c.chat, ("open", "winning_pending_confirmation"))}
    assert len(threads) == offers, threads


@pytest.mark.parametrize("old_row", [{"attachment_kind": "spreadsheet", "row": 5}, {"flags": "text_stock_list"}],
                         ids=["a file's row", "a text list's item"])
def test_a_list_row_offer_from_before_lots_is_closed_without_a_question(tmp_path, old_row):
    """DEC-107: a build before lots made each row of a stock list its own offer; the next build kept them open,
    drafted one question for all of them and wrote their rows back to the Offers Log. A list row that
    belongs to no lot is closed at the next pass: no question, no row of its own, its drafts cancelled."""
    c = Chat(tmp_path)
    c.says("old", 0, "", [asking("price", status="incomplete", **old_row)])
    c.store.add_outgoing({"reply_id": "draft-68", "chat_id": c.chat, "phone": f"+{c.chat}", "offer_ids": ["old-1"],
                          "action": "ask_missing", "mode": "suggest", "text": "A few details please: …",
                          "status": "suggested", "detail": None, "created_at": c.start.isoformat(),
                          "label_numbers": [], "reply_to": None})  # the old build's question, waiting for a buyer
    out = c.step(1)
    assert [r["reply_id"] for r in c.store.outgoing(("cancelled",), c.chat)] == ["draft-68"]
    assert not [r for r in out if r["action"] == "ask_missing"], out
    o = c.store.offers(c.chat, ("open", "closed"))[0]
    assert o["status"] == "closed" and c.talk.changed[o["record"]["record_id"]].get("sheet_hidden"), o["status"]


def test_one_answer_naming_no_item_is_each_asked_offers(tmp_path):
    """DEC-082: whether a reply names an item is read from the trader's words, not from the fields the model copied
    from the offer: "14 inch, both", read as one item, answers every offer the question named."""
    c = Chat(tmp_path)
    keep = ("record_id", "message_id", "intent", "missing", "outcome")
    c.talk.carry = lambda m, r, before: {**before, **{k: r[k] for k in keep}, "extracted": {
        **before["extracted"], **{k: v for k, v in r["extracted"].items() if v is not None}}}
    cheaper = {**I7, "their_price_inr": 45000.0, "extracted": {**I7["extracted"], "price_text": "45k"}}
    c.says("a", 0, "dell i7 11th 16/512 50k", [asking("screen_in", **I7)])
    c.says("b", 0.2, "dell i7 11th 16/512 45k too", [asking("screen_in", **cheaper)])
    asked = c.step(1)[-1]
    assert asked["action"] == "ask_missing" and len(asked["offer_ids"]) == 2, asked
    c.sent(1)
    c.says("14", 2, "14 inch, both", [item("details_answer", item=I7["item"], outcome="incomplete", missing="",
                                           extracted={**I7["extracted"], "screen_in": 14.0})])
    offers = c.store.offers(c.chat, ("open", "winning_pending_confirmation"))
    assert [o["record"]["extracted"].get("screen_in") for o in offers] == [14.0, 14.0], offers
    assert not [o for o in offers if o["state"].get("which")], "asked which offer"


def test_a_reply_to_which_offer_opens_no_other_question(tmp_path):
    """Run 16 (28 Oct): replies to "which offer is this for?" were read as answers with items again: they
    stuck to the hidden offer waiting on that question, opened another such question, and the next one offered the
    same Dell twice. An offer waiting on "which offer?" takes no answers, and a reply opens no second such question
    while one waits (DEC-082)."""
    c = Chat(tmp_path)
    c.says("a", 0, "dell i7 11th 16/512 50k grade a", [item(**dict(I7, condition="grade_a"))])
    c.says("b", 0.2, "dell i7 11th 16/512 45k as is", [item(**dict(I7, their_price_inr=45000.0))])
    price = item("price_revision", their_price_inr=48000.0, **dict(I7, extracted={**I7["extracted"], "price_text": "48k"}))
    c.says("48", 1, "dell 48k", [price])
    waiting = lambda: [o["thread_id"] for o in c.store.offers(c.chat, ("open",)) if o["state"].get("which")]  # noqa: E731
    assert waiting() == ["48-1"], waiting()
    c.says("same", 2, "dell wala, same for both", [dict(price, intent="details_answer")])
    assert waiting() == ["48-1"], waiting()
    assert c.talk._latest(c.chat, "48-1")["record"]["message_id"] == "48", "the reply stuck to the waiting offer"


def test_which_offer_is_never_asked_between_offers_that_read_the_same(tmp_path):
    """Run 16 (28 Oct): "Is this for the Dell i7 11th 16/512 14" touch Grade A or the Dell i7 11th 16/512 14"
    touch Grade A?" The trader can't answer that. When the offers a price could be for read the same, a person takes
    it, with a holding reply (DEC-082)."""
    c = Chat(tmp_path)
    c.says("a", 0, "dell i7 11th 16/512 50k", [item(**I7)])
    c.says("b", 0.2, "dell i7 11th 16/512 45k", [item(**dict(I7, their_price_inr=45000.0))])
    for o in c.store.offers(c.chat, ("open",)):
        c.talk._save(o, counters=1, last_counter=40000.0, last_terms="incl_gst", waiting="counter",
                     since=(c.start + timedelta(minutes=0.5)).isoformat())
    price = item("price_revision", their_price_inr=48000.0, **dict(I7, extracted={**I7["extracted"], "price_text": "48k"}))
    c.says("48", 1, "dell 48k", [price])
    out = c.step(2)
    assert not [r for r in out if " or the " in r["text"]], [r["text"] for r in out]
    assert c.talk._latest(c.chat, "48-1")["status"] == "escalated"
    assert [r["action"] for r in out if r["action"].endswith("_hold")], out


def test_a_holding_reply_covers_the_next_only_in_a_burst(tmp_path):
    """Run 16 (28 Oct): the Acer went to a person with "Noted sir, will check and get back to you"; three
    minutes and several questions later the Lenovo went to a person too, and the trader heard nothing: the Acer's
    "Noted" covered it. A holding reply covers the next of its kind only when the agent sent nothing in between
    (five photos in a row still get one "Noted") (DEC-082). The Lenovo, asked about first, hears the closing message
    since DEC-118."""
    c = Chat(tmp_path)
    ask_njt = dict(outcome="ask_njt", tab="Escalations", reason="no sheet entry for this processor")
    c.says("acer", 0, "acer t4 8/256 10 pcs", [item(**ask_njt)])
    assert [r["action"] for r in c.step(1)].count("offer_hold") == 1
    c.sent(1)
    c.says("hp", 2, "hp 840 g5 8/256 10 pcs", [asking("price", **HP)])
    assert c.step(3)[-1]["action"] == "ask_missing"
    c.sent(3)
    c.says("rate", 4, "50k per piece", [item("details_answer", **dict(HP, **ask_njt))])
    assert "handover_reply" in [r["action"] for r in c.step(5)], "the HP heard nothing"


def _asks_for(key, text):
    options = replies.QUESTIONS.get(key, replies.CHECKS.get(key, {}))
    return any(q in text for lang in ("en", "hi") for q in options.get(lang, []))


def test_the_deal_breakers_go_first_and_the_rest_once_they_are_answered(tmp_path):
    """DEC-084 (1 Nov; NJT at the demo, 28 Oct: one question at a time is irritating, and every message costs): the
    questions go numbered in one message. DEC-154 (20 Nov: a twelve-question message went unanswered): the first
    asks only the deal-breakers (the rate, grade and working, GST, quantity); once the trader answers, the next asks
    the rest. An offer naming no model or brand is asked what it is with them."""
    c = Chat(tmp_path)
    c.says("offer", 0, "dell 5490 i5 8th 8/256 20 pcs", [item(outcome="incomplete", condition=None, their_price_inr=None,
                                                             missing="price, condition, working, screen_in, touch, storage_type, gst_terms")])
    out = c.step(1)
    asks = [r for r in out if r["action"] == "ask_missing"]
    assert len(asks) == 1, out
    text = asks[0]["text"]
    assert all(_asks_for(k, text) for k in ("price", "condition+working", "gst_terms")), text
    assert text.index("1.") < text.index("2.") < text.index("3."), text
    assert not any(_asks_for(k, text) for k in ("screen_in+touch", "storage_type")), text  # not yet
    c.sent(1)
    c.says("reply", 2, "18k as is all working cash", [item("details_answer", outcome="incomplete", condition="as_is",
                                                          missing="screen_in, touch, storage_type")])
    rest = c.step(3)[-1]["text"]
    assert all(_asks_for(k, rest) for k in ("screen_in+touch", "storage_type")), rest
    assert not any(_asks_for(k, rest) for k in ("price", "condition+working", "gst_terms")), rest
    assert rest.startswith(replies.ASK_MANY["en"]["more"]), rest  # new questions, not "Still need:"

    unnamed = Chat(tmp_path / "unnamed")
    unnamed.says("offer", 0, "laptops available 20 pcs", [item(outcome="incomplete", condition=None, their_price_inr=None,
                                                              missing="price, brand, cpu_tier, condition, working, ram_gb",
                                                              extracted={"price_text": None, "price_kind": "unknown"})])
    text = [r for r in unnamed.step(1) if r["action"] == "ask_missing"][0]["text"]
    assert all(_asks_for(k, text) for k in ("price", "brand", "cpu_tier", "condition+working")), text
    assert not _asks_for("ram_gb", text), text


def test_the_next_message_asks_only_what_the_reply_left_out(tmp_path):
    """DEC-084: after the trader answers, each question is checked against what the reply settled; the next message
    lists only what is still missing, with what the answers now call for (the Grade A checks after "grade a")."""
    c = Chat(tmp_path)
    c.says("offer", 0, "dell 5490 i5 8th 8/256 20 pcs", [item(outcome="incomplete", condition=None, their_price_inr=None,
                                                             missing="price, condition, working, screen_in, touch, gst_terms")])
    c.step(1)
    c.sent(1)
    c.says("reply", 2, "18k, grade a, all working", [item("details_answer", outcome="incomplete", condition="grade_a",
                                                           missing="screen_in, touch, gst_terms")])
    nxt = c.step(3)[-1]
    text = nxt["text"]
    assert _asks_for("screen_in+touch", text) and _asks_for("gst_terms", text), text
    assert not _asks_for("price", text) and not _asks_for("condition+working", text), text
    assert all(_asks_for(k, text) for k in ("paint", "display", "battery")), text  # the Grade A checks, now due
    assert not c.store.offers(c.chat, ("escalated",))


def test_several_offers_hear_one_message_naming_who_each_question_is_for(tmp_path):
    """DEC-084: offers missing different details get one message; a question that isn't for all of them says who."""
    c = Chat(tmp_path)
    c.says("a", 0, "dell 5490 i5 8th 8/256 20 pcs 19k", [item(outcome="incomplete", missing="gst_terms")])
    c.says("b", 0.2, "hp 840 g5 i5 8th 8/256 10 pcs 18k", [item(item_index=1, outcome="incomplete", condition=None,
                                                                 missing="condition, working, gst_terms", **HP)])
    asks = [r for r in c.step(1) if r["action"] == "ask_missing"]
    assert len(asks) == 1 and len(asks[0]["offer_ids"]) == 2, asks
    lines = asks[0]["text"].splitlines()
    screen = next(line for line in lines if _asks_for("condition+working", line))
    gst = next(line for line in lines if _asks_for("gst_terms", line))
    assert replies.label(HP) in screen and replies.label(RECORD) not in screen, screen
    assert replies.label(HP) not in gst, gst  # for both: no names


def test_minor_details_never_hold_an_offer_back(tmp_path):
    """DEC-084: the Grade A checks and the quantity are asked like the rest, but left unanswered after two asks they
    are noted as not answered and the offer goes on (here: its recap); only a detail the price needs goes to a person."""
    c = Chat(tmp_path)
    won = dict(HP, outcome="near_target", tab="Winning", ratio=1.03, their_price_inr=14500.0, condition="grade_a")
    c.says("offer", 0, "hp 840 g5 i5 8th 8/256 20 pcs 14.5k cash grade a", [item(**won)])
    other = [{"item_index": None, "intent": "other", "outcome": "not_an_offer", "tab": "Offers Log"}]
    for minute in (1, 3):
        asked = c.step(minute)[-1]
        assert all(_asks_for(k, asked["text"]) for k in ("paint", "display", "battery")), asked["text"]
        c.sent(minute)
        c.says(f"x{minute}", minute + 1, "aur bhi maal hai", other)
    out = c.step(5)
    assert not c.store.offers(c.chat, ("escalated",)), "went to a person over the Grade A checks"
    assert [r for r in out if r["action"] == "winning_reply"], out
    assert "details_not_answered" in c.offer()["record"]["flags"], c.offer()["record"]["flags"]


def test_a_question_left_unanswered_twice_goes_to_a_person(tmp_path):
    """DEC-078: a question the trader passes over is asked once more; passed over again, a person follows up."""
    c = Chat(tmp_path)
    c.says("one", 0, "dell 5420 i5 11th gen 16/512gb price 29500/- taxpaid", [asking("device_type", **DELL)])
    other = [{"item_index": None, "intent": "other", "outcome": "not_an_offer", "tab": "Offers Log"}]
    for minute in (1, 3):
        assert c.step(minute)[-1]["action"] == "ask_missing" and not c.store.offers(c.chat, ("escalated",))
        c.sent(minute)
        c.says(f"x{minute}", minute + 1, "aur bhi maal hai", other)
    c.step(5)
    assert c.store.offers(c.chat, ("escalated",)), "asked a third time"


def test_the_recap_goes_while_a_counter_waits_for_a_buyer(tmp_path):
    """Run 15 (28 Oct): three offers won while the Dell's counter waited for a buyer's approval, and their
    recap waited too, until the counter was approved. The recap is the one message that doesn't wait for a buyer
    (DEC-081): it goes once its offers have won, whatever the buyer decides on another offer's counter."""
    c = Chat(tmp_path)
    won = dict(HP, outcome="near_target", tab="Winning", ratio=1.03, their_price_inr=14500.0)
    c.says("offers", 0, "Dell 5490 i5 8th 8/256 20 pcs 19k cash\nHP 840 G5 i5 8th 8/256 20 pcs 14.5k cash",
           [item(), item(item_index=2, **won)])
    c.step(1)
    out = c.step(2)  # the next pass: the counter still waits for the buyer
    assert [(r["mode"], r["status"]) for r in out if r["action"] == "counter_at_target"] == [("approve", "waiting")], out
    assert [r for r in out if r["action"] == "winning_reply"], "the recap waited for the counter's approval"


def test_an_answer_keeps_its_quantity_on_a_winning_offer(tmp_path):
    """Run 15: "only 1", answering "How many pcs?", was dropped for offers already Winning (only the Grade A answers
    were kept), so their recap had no quantity."""
    c = Chat(tmp_path)
    won = dict(HP, outcome="near_target", tab="Winning", ratio=1.03, their_price_inr=14500.0)
    c.says("offer", 0, "HP 840 G5 i5 8th 8/256 14.5k cash", [item(qty=None, **won)])
    asked = c.step(1)[-1]
    assert asked["text"] in replies.QUESTIONS["qty"]["en"], asked
    c.sent(1)
    c.says("qty", 2, "only 1", [item("details_answer", qty=1, **won)])
    recap = [r for r in c.step(3) if r["action"] == "winning_reply"]
    assert recap and "1 pcs" in recap[0]["text"], recap


def test_a_price_after_our_counter_naming_no_item_is_for_the_countered_offer(tmp_path):
    """Run 15 (28 Oct): after our counter on the Dell and "What's the best you can do?", "27 with gst" was read
    as the HP's price (the recap had just said "HP ... at 27k"), so the Dell heard nothing. A reply that names none of
    the chat's items, after our counter or our ask for their best price, is for the countered offer (DEC-081)."""
    c = Chat(tmp_path)
    won = dict(HP, outcome="near_target", tab="Winning", ratio=1.03, their_price_inr=14500.0)
    c.says("offers", 0, "Dell 5490 i5 8th 8/256 20 pcs 19k cash\nHP 840 G5 i5 8th 8/256 20 pcs 14.5k cash",
           [item(), item(item_index=2, **won)])
    c.step(1)
    counter = next(r for r in c.store.outgoing(EVERY_SEND, c.chat) if r["action"] == "counter_at_target")
    c.talk._sent(counter, counter["text"], "wamid.counter", c.start + timedelta(minutes=2))  # a buyer approved it
    c.step(2)
    c.sent(2)
    c.says("low", 3, "no that is too low", [{"item_index": None, "intent": "other", "outcome": "not_an_offer",
                                             "tab": "Offers Log"}], asks=("best_price",))
    assert [r["action"] for r in c.step(4)][-1] == "ask_best_price"
    c.sent(4)
    c.says("27", 5, "27 with gst", [item("price_revision", **dict(won, their_price_inr=27000.0))])  # read as the HP's
    filed = [o for o in c.store.offers(c.chat, ("open", "winning_pending_confirmation")) if o["record"]["message_id"] == "27"]
    assert [o["thread_id"] for o in filed] == ["offers-1"], [o["thread_id"] for o in filed]


def test_a_winning_offer_hears_its_recap(tmp_path):
    """DEC-078 (28 Oct): a Winning offer's closing reply restates the offer as the agent has it, the trader's
    answers, config, quantity and price, subject to confirmation, so a misread detail is caught before NJT acts."""
    c = Chat(tmp_path)
    won = {**DELL, "extracted": {**DELL["extracted"], "touch": False, "gpu_gb": 0, "working": "working"}}
    c.says("offer", 0, "dell 5420 ...", [item(outcome="near_target", tab="Winning", ratio=1.03, qty=10,
                                              their_price_inr=27000.0, gst_terms="incl_gst", paint_check="fine", **won)])
    recap = [r for r in c.step(1) if r["action"] == "winning_reply"]
    assert len(recap) == 1, recap
    text = recap[0]["text"]
    for part in ("5420", "10 pcs", "27k", "non-touch", "no graphics card", "all working", "no paint needed"):
        assert part in text, (part, text)
    assert CONFIRM.lower() in text.lower() and not problems(msg(text, "winning_reply", walk=28500.0, phone=TRADER),
                                                             ctx(label_numbers=label_numbers([replies.label(won)]))), text


@pytest.mark.parametrize("said, settled", [("graphics card not available", True), ("bhai rate batao pehle", False)])
def test_a_reply_the_words_dont_settle_is_read_for_its_meaning(tmp_path, said, settled):
    """DEC-076 (28 Oct): "graphics card not available" answered "Any graphics card?", but a word list in code
    knew only "no", "integrated", "without" and "nahi", so the offer went to a person. A reply that doesn't settle the
    agent's question is read once more for what it means, and the offer goes on; a reply that means nothing for the
    question leaves it open, asked again (DEC-078)."""
    c = Chat(tmp_path)
    c.talk.interpreter = reader(**{"not available": ("gpu_gb", "0")})
    c.talk.carry = lambda m, r, before: {**r, "missing": "", "outcome": "above_band"}  # priced again, as the jobs do
    c.says("offer", 0, "Dell 5490 i5 8th 8/256 14 inch 20 pcs 19k cash as is", [item(outcome="incomplete", missing="gpu_gb")])
    asked = c.step(1)[-1]
    assert asked["text"] in {*replies.QUESTIONS["gpu_gb"]["en"], *replies.QUESTIONS["gpu_gb"]["hi"]}, asked
    c.sent(1)
    c.says("reply", 2, said, [{"item_index": None, "intent": "other", "outcome": "not_an_offer", "tab": "Offers Log"}])
    again = c.step(3)[-1]
    assert not c.store.offers(c.chat, ("escalated",))
    if not settled:
        assert again["text"] in {*replies.QUESTIONS["gpu_gb"]["en"], *replies.QUESTIONS["gpu_gb"]["hi"]}, again
    if settled:
        now = c.offer()
        assert now["record"]["extracted"]["gpu_gb"] == 0 and "reply_interpreted" in now["record"]["flags"], now["record"]
def test_a_mixed_answer_settles_its_question(tmp_path):
    """DEC-187 (23 Nov: "touch or non-touch?" asked again after the trader said both were in the lot): "mixed" is an
    answer the meaning check may give for touch and for the grade; it settles the question, priced on the agreed
    default (non-touch; As Is), flagged for the buyer, never asked again. Invented messages."""
    c = Chat(tmp_path)
    c.talk.interpreter = reader(mix=("touch", "mixed"))
    c.talk.carry = lambda m, r, before: {**r, "missing": "", "outcome": "above_band"}  # priced again, as the jobs do
    c.says("offer", 0, "Dell 5490 i5 8th 8/256 14 inch 20 pcs 19k cash as is", [item(outcome="incomplete", missing="touch")])
    assert _asks_for("touch", c.step(1)[-1]["text"])
    c.sent(1)
    c.says("reply", 2, "touch non touch mix hai", [{"item_index": None, "intent": "other", "outcome": "not_an_offer",
                                                   "tab": "Offers Log"}])
    again = c.step(3)
    now = c.offer()
    assert now["record"]["extracted"]["touch"] is False and "touch_mixed" in now["record"]["flags"], now["record"]
    assert not any(_asks_for("touch", r["text"]) for r in again[1:]), again


HP = dict(item=OTHER["item"], target_inr=14000.0, extracted={"brand": "HP", "model_raw": "840 G5", "price_text": "18k",
                                                              "gst_terms": "cash", "price_kind": "per_unit"})


@pytest.mark.parametrize("brand", ["lenovo", None])
def test_a_new_price_goes_to_the_offer_waiting_on_our_counter(tmp_path, brand):
    """DEC-073 (27 Oct, ninth live test): "hum 16k with gst kr skte" after our counter on a Lenovo T480, with an
    accepted Dell in Winning: read with only the brand, no model number, it matched neither offer by model and went
    to a person as "ambiguous". A new price goes to the offer our latest message was about (the counter), the brand
    telling offers apart first, an open offer before a Winning one: no question, no person."""
    c = Chat(tmp_path)
    c.says("dell", 0, "Dell 5490 i5 8th 8/256 20 pcs 15k cash", [item(outcome="accepted_counter", tab="Winning", ratio=0.98)])
    lenovo = {"item": 'Lenovo T480 i5-8 8/256 14"', "target_inr": 13245.0,
              "extracted": {"brand": "Lenovo", "model_raw": "T480", "price_text": "16k", "gst_terms": "plus_gst", "price_kind": "per_unit"}}
    c.says("t480", 5, "Lenovo T480 i5 8th 8/256 20 pcs 16k +gst", [item(**lenovo)])
    t480 = next(o for o in c.store.offers(c.chat, ("open",)) if o["record"]["message_id"] == "t480")
    c.talk._save(t480, counters=1, last_counter=13200, last_terms="plus_gst", waiting="counter",
                 since=(c.start + timedelta(minutes=7)).isoformat())
    c.says("16k", 10, "hum 16k with gst kr skte", [item("price_revision", item="Lenovo ? ?/?" if brand else "? ?/?",
                                                        their_price_inr=16000.0, outcome="above_band",
                                                        extracted={**BARE, "brand": brand, "price_text": "16k"})])
    assert not c.store.offers(c.chat, ("escalated",)), "went to a person"
    now = next(o for o in c.store.offers(c.chat, ("open",)) if o["thread_id"] == t480["thread_id"])
    assert now["record"]["message_id"] == "16k" and not now["state"].get("which"), now


def test_a_new_price_reopens_a_recent_offer(tmp_path):
    """DEC-071 (26 Oct): a new price that names no item, with no open offer in the chat, belongs to the
    trader's latest offer when it ended recently (decide.reopen_within_hours): that offer opens again with the
    price, its counters kept; no new offer, nothing asked."""
    c = Chat(tmp_path)
    c.says("offer", 0, "Dell 5490 i5 8th 8/256 20 pcs 19k cash", [item()])
    o = c.offer()
    c.talk._save(o, counters=1, last_counter=o["record"]["target_inr"], waiting="counter",
                 since=(c.start + timedelta(minutes=2)).isoformat())
    c.talk._lose(o, "trader_declined")
    c.says("14k", 10, "14k", [item("price_revision", their_price_inr=14000.0, extracted=BARE)])
    open_ = c.store.offers(c.chat, ("open",))
    assert [x["thread_id"] for x in open_] == [o["thread_id"]], open_
    assert "reopened" in open_[0]["record"]["flags"] and open_[0]["state"]["counters"] == 1, open_[0]
    assert not any(r["action"] == "ask_missing" for r in c.step(11)), "asked although the offer was reopened"


@pytest.mark.parametrize("answer, earlier", [("pehle wala", True), ("naya hai", False)])
def test_a_new_price_for_an_old_offer_asks_which(tmp_path, answer, earlier):
    """DEC-071: when the trader's latest offer ended longer ago, the agent asks whether the price is for that offer or
    a new one, quoting it; no person needed. "The earlier one": the price goes to that offer, which opens again.
    "New": it stays a new offer and its details are asked as for any other."""
    c = Chat(tmp_path)
    c.says("offer", 0, "Dell 5490 i5 8th 8/256 20 pcs 19k cash", [item()])
    old = c.offer()
    c.talk._lose(old, "no_reply")
    later = 60 * (c.s.decide["reopen_within_hours"] + 1)
    c.says("14k", later, "14k", [item("price_revision", their_price_inr=14000.0, extracted=BARE, outcome="incomplete",
                                      missing="device_type")])
    asked = c.step(later + 1)[-1]
    assert asked["action"] == "ask_missing" and "5490" in asked["text"] and (
        "earlier" in asked["text"] or "pehle" in asked["text"]), asked
    c.sent(later + 1)
    c.talk.interpreter = reader(pehle=("offer", "1"), naya=("offer", "new"))  # the model reads the answer (DEC-076)
    c.says("which", later + 2, answer, [{"item_index": None, "intent": "details_answer", "outcome": "not_an_offer",
                                          "tab": "Offers Log"}])
    nxt = c.step(later + 3)
    open_ = c.store.offers(c.chat, ("open",))
    if earlier:
        assert [x["thread_id"] for x in open_] == [old["thread_id"]], open_
        assert open_[0]["record"]["their_price_inr"] == 14000.0 and "reopened" in open_[0]["record"]["flags"]
    else:
        assert [x["thread_id"] for x in open_] != [old["thread_id"]] and len(open_) == 1, open_
        assert nxt[-1]["text"] in {*replies.QUESTIONS["device_type"]["en"], *replies.QUESTIONS["device_type"]["hi"]}, nxt[-1]


def test_a_detail_goes_to_the_offer_just_discussed(tmp_path):
    """DEC-077 (28 Oct): "with gst" right after "27000" was a detail for the offer just discussed, but a Winning
    offer from the day before stood beside it, neither waiting on a question: a tie, so the agent asked which. Real
    chats keep Winning offers for days. A reply goes to the offer the trader was just talking about when every other
    is older than conversation.recent_offer_minutes."""
    c = Chat(tmp_path)
    old = {"item": 'Dell 5480 i5-7 8/256 14"', "extracted": {"brand": "Dell", "model_raw": "5480", "price_text": "12k",
                                                            "gst_terms": "cash", "price_kind": "per_unit"}}
    c.says("old", -1500, "Dell 5480 i5 7th 8/256 20 pcs 12k cash", [item(**old, outcome="near_target", tab="Winning")])
    now = {"item": 'Dell 5420 i5-11 16/512 15"', "extracted": {"brand": "Dell", "model_raw": "5420", "price_text": "27000",
                                                              "gst_terms": "unknown", "price_kind": "per_unit"}}
    c.says("offer", 0, "dell 5420 i5 11th 16/512 27000", [item(**now, outcome="near_target", tab="Winning")])
    c.says("gst", 2, "with gst", [item("details_answer", item="? ?/?", outcome="incomplete", missing="device_type",
                                       extracted={**BARE, "price_text": None, "gst_terms": "incl_gst"})])
    every = ("open", "winning_pending_confirmation", "escalated", "closed", "lost")
    assert not [o for o in c.store.offers(c.chat, every) if o["thread_id"] == "gst-1"], "filed as an offer of its own"


@pytest.mark.parametrize("answer, ends", [("hp wala", "hp"), ("naya hai", "new"), ("pata nahi", "person")])
def test_a_new_price_that_could_be_two_offers_asks_which(tmp_path, answer, ends):
    """DEC-073 (27 Oct): a new price
    that names neither of two offers countered in one message. The agent asks "Is this for the <Dell> or the <HP>?",
    quoting it. The offer the answer names gets the price; "new" keeps it a new offer; an answer that names neither
    goes to a person."""
    c = Chat(tmp_path)
    c.says("two", 0, "Dell 5490 i5 8th 8/256 20 pcs 19k cash, HP 840 G5 i5 8th 8/256 10 pcs 18k cash",
           [item(), item(item_index=2, **HP)])
    hp_thread = next(o["thread_id"] for o in c.store.offers(c.chat, ("open",)) if o["record"]["item"] == OTHER["item"])
    for o in c.store.offers(c.chat, ("open",)):  # one counter message for both
        c.talk._save(o, counters=1, last_counter=o["record"]["target_inr"], last_terms="cash", waiting="counter",
                     since=(c.start + timedelta(minutes=2)).isoformat(), reply_id="counter-1")
    c.says("16k", 5, "16k last", [item("price_revision", item="? ?/?", their_price_inr=16000.0, outcome="incomplete",
                                       missing="device_type", extracted=BARE)])
    assert not c.store.offers(c.chat, ("escalated",)), "went to a person before asking"
    assert c.talk._latest(c.chat, "16k-1")["record"].get("sheet_hidden"), "shown before it was settled"
    asked = c.step(6)[-1]
    assert asked["action"] == "ask_missing" and "5490" in asked["text"] and "840" in asked["text"], asked
    assert asked["reply_to"] == "16k", asked
    c.sent(6)
    c.talk.interpreter = reader(hp=("offer", "2"), naya=("offer", "new"))  # the model reads the answer (DEC-076)
    c.says("which", 7, answer, [{"item_index": None, "intent": "other", "outcome": "not_an_offer", "tab": "Offers Log"}])
    c.step(8)
    hp = c.talk._latest(c.chat, hp_thread)
    escalated = c.store.offers(c.chat, ("escalated",))
    assert c.talk._latest(c.chat, "16k-1")["record"].get("sheet_hidden") == (ends == "hp")  # moved: never shown
    if ends == "hp":
        assert hp["record"]["their_price_inr"] == 16000.0 and hp["record"]["message_id"] == "16k", hp["record"]
    elif ends == "new":
        assert hp["record"]["their_price_inr"] != 16000.0 and not escalated
    else:
        assert [o["record"]["message_id"] for o in escalated] == ["16k"], escalated


def test_a_question_quoting_an_offer_is_about_that_offer(tmp_path):
    """26 Oct: a trader who quotes one of their offers and asks about our price means that offer. With two offers in
    negotiation, only the quoted one goes to a person; the question records which offer it was about."""
    from purchase_agent.core.message import Message

    c = Chat(tmp_path)
    c.says("a", 0, "Dell 5490 i5 8th 8/256 20 pcs 19k cash", [item()])
    c.says("b", 1, "HP 840 G5 i5 8th 8/256 10 pcs 17k cash", [item(**HP)])
    for o in c.store.offers(c.chat, ("open",)):
        c.talk._save(o, counters=3, step=2, last_counter=o["record"]["target_inr"], last_terms="cash", waiting="counter",
                     since=(c.start + timedelta(minutes=2)).isoformat())
    m = Message(message_id="ask", source="live", chat_id=c.chat, chat_name=f"+{c.chat}", sender="Trader", sender_role="trader",
                direction="inbound", sent_at=c.start + timedelta(minutes=5), text="best you can do on this?", msg_type="text",
                reply_to="b")  # quotes their own HP offer
    c.store.add_message(m)
    c.talk.take(m, [{"record_id": "ask", "message_id": "ask", "item_index": None, "intent": "question",
                     "asks": [{"kind": "our_price", "summary": "asks for a better price"}]}])
    c.step(7)
    status = {o["record"]["message_id"]: o["status"] for o in c.store.offers(c.chat, ("open", "escalated"))}
    assert status == {"a": "open", "b": "escalated"}, status
    assert c.store.asks(c.chat, ("with_offer",))[0]["about"] == "b-1"


def test_grade_and_working_go_together_and_the_grade_a_checks_join_once_the_grade_is_known(tmp_path):
    """DEC-064, DEC-084 (1 Nov): grade and working stay one question, asked first (DEC-154: the rest, touch here,
    after it); the three Grade A checks join the next message once the grade is known. A reply that answers part of it isn't
    "unclear": the next message asks the rest, and an answer to one check never settles the others."""
    c = Chat(tmp_path)
    c.says("offer", 0, "Dell 5490 i5 8th 8/256 20 pcs 15k cash",
           [item(outcome="incomplete", missing="condition, working, touch", condition=None)])
    first = c.step(2)[-1]
    assert _asks_for("condition+working", first["text"]) and not _asks_for("touch", first["text"]), first["text"]
    c.sent(2)
    c.says("grade", 3, "A grade", [item("details_answer", outcome="incomplete", missing="working, touch", condition="grade_a")])
    rest = c.step(5)[-1]
    assert c.offer()["status"] == "open", c.offer()["record"].get("reason")  # half an answer: not escalated
    assert all(_asks_for(k, rest["text"]) for k in ("working", "paint", "display", "battery", "touch")), rest["text"]
    assert not _asks_for("condition+working", rest["text"]), rest["text"]  # the grade is answered
    c.sent(5)
    c.says("some", 6, "yes all working, no scratches, non touch",
           [item("details_answer", outcome="above_band", missing="", condition="grade_a", paint="no scratches")])
    last = c.step(8)[-1]["text"]
    assert all(_asks_for(k, last) for k in ("display", "battery")), last  # not settled by the paint answer
    assert not any(_asks_for(k, last) for k in ("paint", "working", "touch")), last


@pytest.mark.parametrize("name, says, still, ready", [
    ("an offer with model, price and quantity", {"records": [item()]}, 25, 35),
    ("an offer without a price: more is coming", {"records": [item(outcome="incomplete", missing="price", their_price_inr=None,
                                                                   extracted={"price_text": None, "price_kind": "unknown"})]}, 25, 35),
    ("a full answer to the agent's question", {"answer": "condition"}, 25, 35),
    ("half an answer to a joint question", {"answer": "condition+working"}, 25, 35),
], ids=lambda v: v if isinstance(v, str) else "")
def test_the_agent_waits_for_the_trader_to_finish(tmp_path, name, says, still, ready):
    """DEC-132 (18 Nov, the first day on real traders): after 5 s the agent asked "What's your rate?" while the trader
    was still typing the price. It waits 30 s of quiet whatever the message (quiet_short_seconds and
    quiet_partial_seconds, DEC-066 and DEC-068, set to 30 like quiet_window_seconds). Seconds after the trader's
    message: nothing yet at `still`, the agent's next message by `ready`."""
    c = Chat(tmp_path)
    if "answer" in says:  # the agent's question went; the trader answers condition, and not working
        c.says("offer", 0, "Dell 5490 i5 8th 8/256 20 pcs 19k cash",
               [item(outcome="incomplete", missing="condition, working, touch", condition=None)])
        c.talk._save(c.offer(), waiting="ask", field=says["answer"], asked=[says["answer"]],
                     since=(c.start + timedelta(minutes=1)).isoformat())
        c.says("reply", 5, "A grade", [item("details_answer", outcome="incomplete", missing="working, touch", condition="grade_a")])
    else:
        c.says("offer", 5, "Dell 5490 i5 8th 8/256", says["records"])
    before = len(c.store.outgoing(EVERY_SEND, c.chat))
    assert len(c.step(5 + still / 60)) == before, c.store.outgoing(EVERY_SEND, c.chat)
    assert len(c.step(5 + ready / 60)) > before


def test_the_agent_greets_first_each_day_and_after_a_long_pause(tmp_path):
    """DEC-067, DEC-069 (26 Oct): the agent's first message to a trader each day is preceded by a greeting of
    its own for the time of day; later, after a pause of conversation.greet_after_pause_hours, by "Hello sir!";
    never in between. The message itself is unchanged. DEC-132 (18 Nov): a message waiting for a buyer's approval is
    greeted when it goes, never ahead of it."""
    ist = timezone(timedelta(hours=5, minutes=30))
    c = Chat(tmp_path, greetings=True, start=datetime(2026, 10, 26, 9, 0, tzinfo=ist))
    c.says("offer", 0, "Dell 5490 i5 8th 8/256 20 pcs 19k cash",
           [item(outcome="incomplete", missing="device_type, touch", condition="as_is")])
    greeting, asked = [r["text"] for r in c.step(1)]
    assert greeting == "Good morning sir!" and _asks_for("device_type", asked) and _asks_for("touch", asked), asked
    c.sent(1)
    c.says("laptop", 2, "laptop", [item("details_answer", outcome="incomplete", missing="touch", condition="as_is")])
    assert c.step(3)[-1]["text"] == "Touch or non-touch?"  # the same conversation: no greeting
    c.sent(3)
    c.says("no-touch", 30, "no touch", [item("details_answer")])  # complete and above the band: a counter
    before = len(c.store.outgoing(EVERY_SEND, c.chat))
    assert [r["action"] for r in c.step(31)[before:]] == ["counter_at_target", "offer_hold"]  # DEC-177
    c.says("later", 300, "Dell 7490 i5 8th 8/256 10 pcs 21k cash",
           [item(item="Dell 7490 i5-8 8/256 14\"", extracted={**item()["extracted"], "model_raw": "7490"})])
    before = len(c.store.outgoing(EVERY_SEND, c.chat))
    new = c.step(301)[before:]  # 4.5 hours after "no touch"
    # the counter waits for a buyer; the holding reply goes now (DEC-177), the greeting just before it (DEC-132)
    assert [(r["action"], r["mode"], r["text"][:10]) for r in new] == [
        ("counter_at_target", "approve", "Our rates,"), ("greeting", "auto", "Hello sir!"), ("offer_hold", "auto", "Noted sir,")], new
    c.talk.drafts([{"reply_id": new[0]["reply_id"], "approve": "TRUE"}], c.start + timedelta(minutes=305))  # approved
    after = c.store.outgoing(EVERY_SEND, c.chat)[before:]
    assert [r["action"] for r in after] == ["counter_at_target", "greeting", "offer_hold"], after  # greeted once


def test_no_reply_to_the_deal_breakers_ends_the_rest_with_them(tmp_path):
    """DEC-154: a trader who never answers the first message (the deal-breakers) isn't sent the rest 12 hours later,
    when the 24-hour window would close before our price: everything still missing ends at once, as when one
    message held it all (DEC-117: assumed, and our price first; else a person). Starts at 23:00 IST, so the nudge (13
    hours on) and the person (17 hours on) fall in the day, never in the night's wait (DEC-178), whenever it runs."""
    c = Chat(tmp_path, start=datetime(2026, 11, 24, 23, 0, tzinfo=timezone(timedelta(hours=5, minutes=30))))
    seen = []

    def assume(record: dict, fields: list[str]) -> dict:
        seen.extend(fields)
        return {**record, "status": "incomplete", "outcome": "incomplete", "missing": "price", "target_inr": 16000.0,
                "condition": "as_is", "extracted": {**record["extracted"], "touch": False, "ram_gb": 0},
                "flags": "touch_assumed, ram_assumed_none, condition_assumed_as_is, working_assumed"}

    c.talk.assume = assume
    c.says("offer", 0, "Dell 5490 i5 8th 20 pcs", [item(outcome="incomplete", missing="price, ram_gb, condition, working, touch",
                                                        their_price_inr=None, ratio=None, target_inr=None, condition=None)])
    first = [r for r in c.step(1) if r["action"] == "ask_missing"]
    assert len(first) == 1 and not _asks_for("ram_gb", first[0]["text"]), first
    c.sent(1)
    out = c.step(13 * 60)  # no reply within ask_timeout_hours, and no nudge yet (DEC-222): the nudge goes first
    assert [r["action"] for r in out] == ["ask_missing", "nudge"] and not seen, out
    out = c.step(17 * 60 + 1)  # nothing back 4 hours after the nudge (conversation.nudge_handover_hours)
    assert [r["action"] for r in out].count("ask_missing") == 1, out  # the rest was never sent
    assert sorted(seen) == ["condition", "ram_gb", "touch", "working"], seen
    assert [r for r in out if r["action"] == "counter_at_target"], out


def test_a_question_left_unanswered_goes_to_a_person_with_a_holding_reply(tmp_path):
    """DEC-062 (26 Oct): "display working fine", sent to "All pieces working?", didn't answer it, so the offer went
    to a person, but the trader heard nothing and sent the offer again. Now they hear it was noted, quoting their
    reply. Since DEC-078 a question goes to a person when it was passed over twice: this one went twice. Since
    DEC-117 only a detail with no safe default does (the generation here): working, touch, the grade (As Is, DEC-119)
    and the like are assumed."""
    c = Chat(tmp_path)
    c.says("offer", 0, "Dell 5490 i5 8th 8/256 20 pcs 19k cash", [item(outcome="incomplete", missing="cpu_gen")])
    c.talk._save(c.offer(), waiting="ask", field="cpu_gen", asked=["cpu_gen"], ask_times={"cpu_gen": 2},
                 since=(c.start + timedelta(minutes=1)).isoformat())
    c.says("reply", 3, "display working fine")  # read as no offer: the question isn't answered
    out = c.step(5)
    assert c.offer()["status"] == "escalated" and c.offer()["record"]["outcome"] == "unclear_after_ask"
    assert [(r["action"], r["reply_to"]) for r in out if r["action"] in BURST_HOLDS] == [("handover_reply", "reply")], out


def test_after_two_asks_the_agent_assumes_and_names_its_price_first(tmp_path):
    """DEC-117 (finish the flow, DEC-085; NJT's 11 Nov test: both offers went to a person after the rate was asked
    twice, while the trader asked for ours): the details still missing after two asks that have a safe default are
    assumed and priced (the pipeline, through the conversation's assume hook), and with no price of theirs the agent
    names its own first, on the ladder's first step (DEC-083), naming what it assumed (the grade: As Is, DEC-119).
    Assumed: a buyer approves it."""
    c = Chat(tmp_path)
    seen = []

    def assume(record: dict, fields: list[str]) -> dict:
        seen.extend(fields)
        return {**record, "status": "incomplete", "outcome": "incomplete", "missing": "price", "target_inr": 16000.0,
                "condition": "as_is", "extracted": {**record["extracted"], "touch": False, "gpu_gb": 0, "ram_gb": 0},
                "flags": "touch_assumed, gpu_assumed, ram_assumed_none, condition_assumed_as_is, working_assumed"}

    c.talk.assume = assume
    keys = ["price", "ram_gb", "condition+working", "touch", "gpu_gb"]
    c.says("offer", 0, "Dell 5490 i5 8th 20 pcs", [item(outcome="incomplete", missing="price, ram_gb, condition, working, touch, gpu_gb",
                                                        their_price_inr=None, ratio=None, target_inr=None, condition=None)])
    c.talk._save(c.offer(), waiting="ask", field=",".join(keys), asked=keys, ask_times={k: 2 for k in keys},
                 since=(c.start + timedelta(minutes=1)).isoformat())
    c.says("reply", 3, "rate you tell")  # answers none of them, the second time
    out = c.step(5)
    assert c.offer()["status"] == "open" and sorted(seen) == ["condition", "gpu_gb", "ram_gb", "touch", "working"], seen
    counter = [r for r in out if r["action"] == "counter_at_target"]
    assert len(counter) == 1 and counter[0]["mode"] == "approve", out
    text = counter[0]["text"]
    assert "15.2k" in text and all(w in text for w in ("As Is", "non-touch", "no graphics card", "no RAM")), text
    assert not problems(msg(text, walk_aways={LABEL: 16800.0}), ctx()), text


def test_a_barebone_is_asked_its_deal_terms_and_never_gets_our_price(tmp_path):
    """DEC-244 (10 Dec: a barebone with no price went to a buyer unasked): a barebone in the trader's words is asked
    its deal terms only, no Grade A checks; its price, never given, is never named by the agent (DEC-117 doesn't
    apply): a buyer prices it. Invented messages."""
    c = Chat(tmp_path)
    c.says("offer", 0, "Dell 5490 i5 8th no ram no ssd 20 pcs grade a cash",
           [item(outcome="incomplete", missing="price", their_price_inr=None, ratio=None, target_inr=16000.0,
                 condition="grade_a", flags="barebone_stated")])
    [ask] = [r for r in c.step(2) if r["action"] == "ask_missing"]
    assert ask["text"] == "What's your rate?", ask["text"]  # no Grade A check with it
    c.talk._save(c.offer(), waiting="ask", field="price", asked=["price"], ask_times={"price": 2},
                 since=(c.start + timedelta(minutes=1)).isoformat())
    c.says("reply", 3, "rate you tell")  # their price never comes; they ask for ours
    out = c.step(5)
    assert not [r for r in out if r["action"] == "counter_at_target"], [(r["action"], r["text"]) for r in out]
    assert c.offer()["status"] != "open", c.offer()["status"]  # a buyer's


def test_a_masked_price_is_an_open_quote_asked_once(tmp_path):
    """DEC-213 (NJT, 29 Nov: "1???/??", "14---/--", "????/??" mean the price is open, "bhav khula hai": ask for the
    exact best price for closing; the 19 Nov chat: asked twice, the trader felt unread): the price question for a
    masked price asks for their exact best price for closing, once; not given, the agent names its own price first
    (DEC-117), a buyer approving it. Invented messages."""
    c = Chat(tmp_path)
    c.says("offer", 0, "Dell 5490 i5 8th 8/256 20 pcs 1???/?? cash as is",
           [item(outcome="incomplete", missing="price", their_price_inr=None, ratio=None, target_inr=16000.0,
                 flags="price_hidden", extracted={**item()["extracted"], "price_text": "1???/??"})])
    first = c.step(2)[-1]["text"]
    assert "exact best price for closing" in first, first
    c.sent(2)
    c.says("again", 4, "ok sir", [{"item_index": None, "intent": "other", "outcome": "not_an_offer", "tab": "Offers Log"}])
    later = c.step(6)
    assert not any("exact best price for closing" in r["text"] for r in later if r["text"] != first), [r["text"] for r in later]
    counter = [r for r in later if r["action"] == "counter_at_target"]
    assert len(counter) == 1 and counter[0]["mode"] == "approve" and "15.2k" in counter[0]["text"], [r["text"] for r in later]


@pytest.mark.parametrize("price_first", ["after_asks", "when_asked"])
def test_a_trader_asking_for_our_rate_is_part_of_the_offer(tmp_path, price_first):
    """DEC-117: "rate you tell" while the agent waited for the trader's rate went to a person (Trader Questions) with
    "let me check with the team". It belongs to the offer: with negotiation.price_first after_asks the agent asks
    for their rate once more, and names its own when that goes unanswered too; when_asked, it names its own at once."""
    c = Chat(tmp_path)
    c.talk.s = c.s.model_copy(update={"negotiation": {**c.s.negotiation, "price_first": price_first}})
    c.says("offer", 0, "Dell 5490 i5 8th 8/256 20 pcs", [item(outcome="incomplete", missing="price", their_price_inr=None,
                                                              ratio=None)])
    c.talk._save(c.offer(), waiting="ask", field="price", asked=["price"], ask_times={"price": 1},
                 since=(c.start + timedelta(minutes=1)).isoformat())
    c.says("ask", 3, "rate you tell", asks=("our_price",))
    out = c.step(5)
    assert not c.store.asks(c.chat, ("needs_reply",)) and not [r for r in out if r["action"] == "escalation_hold"], out
    actions = [r["action"] for r in out]
    if price_first == "when_asked":
        assert "15.2k" in next(r for r in out if r["action"] == "counter_at_target")["text"], out
    else:
        assert "counter_at_target" not in actions and _asks_for("price", out[-1]["text"]), out


def test_asked_for_our_rate_the_agent_still_asks_what_else_it_needs(tmp_path):
    """DEC-117, price_first when_asked: an offer missing its price and touch, the trader asking for our rate: no
    person and never their rate again; the agent asks what else the price needs (touch), then names its own."""
    c = Chat(tmp_path)
    c.talk.s = c.s.model_copy(update={"negotiation": {**c.s.negotiation, "price_first": "when_asked"}})
    bare = dict(outcome="incomplete", their_price_inr=None, ratio=None)
    c.says("offer", 0, "Dell 5490 i5 8th 8/256 20 pcs", [item(missing="price, touch", **bare)])
    c.talk._save(c.offer(), waiting="ask", field="price,touch", asked=["price", "touch"], ask_times={"price": 1, "touch": 1},
                 since=(c.start + timedelta(minutes=1)).isoformat())
    c.says("ask", 3, "rate you tell", asks=("our_price",))
    out = c.step(5)
    assert c.offer()["status"] == "open" and _asks_for("touch", out[-1]["text"]), out
    assert not _asks_for("price", out[-1]["text"]), out[-1]["text"]
    c.sent(6)
    c.says("touch", 8, "non touch", [item("details_answer", missing="price", **bare)])
    out = c.step(10)
    assert "15.2k" in next(r for r in out if r["action"] == "counter_at_target")["text"], out
    assert out[-1]["action"] == "offer_hold", out  # DEC-177: the trader hears "noted" while a buyer decides


def test_an_offer_goes_to_a_person_once_with_what_the_agent_collected(tmp_path):
    """DEC-118 (finish the flow, DEC-085 (4)-(5)): an offer NJT's sheet can't price (Ask NJT) went to a person at once,
    unasked, and the trader heard "Noted sir". Its missing details are asked first; when the agent can do no more, it
    goes to a person once: the Escalations row says why, what was stated and what wasn't answered, and the trader hears
    one closing message, the offer as the agent has it and what is still to check, with no price."""
    c = Chat(tmp_path)
    c.says("offer", 0, "Asus i5 8th 8/256 20 pcs", [item(
        item="Asus i5-8 8/256", outcome="ask_njt", tab="Escalations", status="ask_njt", condition=None,
        missing="price, condition", reason="brand not in NJT's sheet", their_price_inr=None, ratio=None, target_inr=None)])
    assert c.offer()["status"] == "open", c.offer()  # collects first
    first = c.step(2)
    assert [r["action"] for r in first] == ["ask_missing"], first  # no "noted" yet
    c.sent(3)
    keys = ["price", "condition"]
    c.talk._save(c.offer(), waiting="ask", field=",".join(keys), asked=keys, ask_times={k: 2 for k in keys},
                 since=(c.start + timedelta(minutes=3)).isoformat())
    c.says("ok", 5, "ok sir")  # answers neither, the second time
    out = c.step(7)
    o = c.offer()
    assert (o["status"], o["record"]["outcome"]) == ("escalated", "ask_njt"), (o["status"], o["record"]["outcome"])
    note = o["record"]["reason"]
    assert "brand not in NJT's sheet" in note and "Not answered: price, grade" in note and "Stated: Asus" in note, note
    closing = [r for r in out if r["action"] == "handover_reply"]
    assert len(closing) == 1 and not [r for r in out if r["action"].endswith("_hold")], out
    text = closing[0]["text"]
    assert "We have your offer as: Asus i5 8th 8/256" in text and "Still to check" not in text, text  # DEC-194: what is left is the buyer's (Escalations)
    assert not problems(msg(text, "handover_reply", walk=None), ctx(label_numbers=label_numbers(["Asus i5 8th 8/256"]))), text


def test_a_new_price_with_a_question_is_one_negotiation(tmp_path):
    """DEC-068 (26 Oct): "can we do 15k incl gst" after our counter was read as a new price and as a general question;
    the price drew the second counter, the question a "will check" and a Trader Questions row. A question that comes
    with a new price during a negotiation is part of it: only the counter answers."""
    c = Chat(tmp_path)
    c.says("offer", 0, "Dell 5490 i5 8th 8/256 20 pcs 19k cash", [item()])
    c.talk._save(c.offer(), counters=1, last_counter=16000.0, last_terms="cash", waiting="counter",
                 since=(c.start + timedelta(minutes=1)).isoformat())
    c.says("push", 5, "can we do 15k incl gst",
           [item("price_revision", their_price_inr=15000.0, gst_terms="incl_gst", ratio=1.15,
                 extracted={"brand": "Dell", "model_raw": "5490", "price_text": "15k", "gst_terms": "incl_gst",
                            "price_kind": "per_unit"})], asks=("other",))
    actions = [r["action"] for r in c.step(7)]
    assert actions == ["counter_at_target", "offer_hold"], actions  # DEC-177
    assert [a["status"] for a in c.store.asks(c.chat, ("open", "needs_reply", "with_offer", "replying", "answered"))] \
        == ["with_offer"]


def test_a_hello_mid_conversation(tmp_path):
    """DEC-068 (26 Oct): a trader's hello in a conversation the agent has already greeted gets nothing more;
    after a long pause, with an offer open, just "Hello sir!" (no "please share your stock")."""
    ist = timezone(timedelta(hours=5, minutes=30))
    c = Chat(tmp_path, greetings=True, start=datetime(2026, 10, 26, 9, 0, tzinfo=ist))
    c.says("offer", 0, "Dell 5490 i5 8th 8/256 20 pcs 19k cash",
           [item(outcome="incomplete", missing="device_type, touch", condition="as_is")])
    assert [r["text"] for r in c.step(1)][0] == "Good morning sir!"
    c.sent(1)
    hello = {"item_index": None, "intent": "other", "outcome": "not_an_offer", "tab": "Offers Log"}
    c.says("hi", 2, "hello", [hello])
    assert not [r for r in c.step(3) if r["action"] == "acknowledge"]  # greeted a minute ago
    c.says("hi-later", 300, "hello", [hello])
    assert [r["text"] for r in c.step(301) if r["action"] == "acknowledge"] == ["Hello sir!"]


def test_a_counter_repeated_in_other_gst_terms_says_it_is_the_same_rate():
    """26 Oct: our counter was 11.4k + GST; the trader then quoted incl. GST, and "our rate stays at 12.4k incl. GST"
    read as a new number. The repeat names both, and still passes the guardrails."""
    plus = {**RECORD, "gst_terms": "plus_gst"}
    incl = {**RECORD, "gst_terms": "incl_gst"}
    text = replies.counter([(incl, 17400, (16000, "plus_gst"))], CONFIRM, "en", 0, "hold")
    assert "17.4k/pc incl. GST" in text and "16k/pc + GST" in text and "same" in text, text
    assert "same" not in replies.counter([(plus, 16000, (16000, "plus_gst"))], CONFIRM, "en", 0, "hold")
    for lang in ("en", "hi"):
        again = replies.counter([(incl, 17400, (16000, "plus_gst"))], CONFIRM, lang, 0, "hold")
        assert not problems(msg(again, walk=17500 * 1.09), ctx()), again


@pytest.mark.parametrize("text, allowed", [
    ("Yes, this is NewJaisa's purchase number. Please share your offers here.", True),
    ("Yes, we need around 50 pieces.", False),  # a number: never in a reply the LLM wrote
    ("We need around fifty pieces.", False),  # a number in words
    ("Ek lakh tak ho jayega.", False),  # in Hindi
    ("Sure, we'll take them.", False),  # sounds like a promise
    ("Payment will be made after checking.", False),  # commits NJT
    ("Please send the list. " * 20, False),  # too long
])
def test_llm_written_replies(text, allowed):
    found = problems(msg(text, "llm_reply", walk=None), ctx())
    assert (not found) == allowed, found


BUYER = "+919833333333"  # invented: an NJT buyer who gets alerts (DEC-049)


@pytest.mark.parametrize("name, phone, over, allowed", [
    ("a listed, allowlisted buyer", BUYER, {}, True),
    ("not in alerts.recipients", "+919844444444", {}, False),
    ("kill switch: .env off", BUYER, {"kill_env": False}, False),
    ("kill switch: Control tab off", BUYER, {"kill_sheet": False}, False),
    ("live sending off, not allowlisted", BUYER, {"allowed": set()}, False),
    ("live sending on, not allowlisted", BUYER, {"allowed": set(), "live_sending": True}, True),
])
def test_alert_recipients(name, phone, over, allowed):
    """DEC-049: alerts go only to alerts.recipients, only with the kill switch off, and while live sending is off only
    to allowlisted numbers (Hard rule 1)."""
    from purchase_agent.njt.guardrails import AlertContext, alert_problems

    c = AlertContext(**{**dict(kill_env=True, kill_sheet=True, live_sending=False, allowed={"919833333333"}), **over})
    assert (not alert_problems(phone, [BUYER, "+919855555555"], c)) == allowed


def test_a_reply_waiting_for_approval_alerts_at_once(tmp_path, monkeypatch):
    """DEC-068 (26 Oct): a reply waiting for a buyer's approval holds a trader up, so it is alerted in the
    run it appears, not in the next 30-minute digest; once only. Counts and the sheet's link, never a price."""
    from types import SimpleNamespace

    from purchase_agent.core.store import Store
    from purchase_agent.njt import alerts as alerts_module
    from purchase_agent.njt.alerts import Alerts

    sent = []

    class Channel:
        def send_template(self, to, template, language, placeholders, client_id=None, sender=None):
            sent.append((to, template, placeholders))
            return f"wamid.{client_id}"

    monkeypatch.setattr(alerts_module, "get_secrets", lambda: SimpleNamespace(agent_sending_enabled=True))
    s = get_settings()
    buyer = s.channel["allowed_test_recipients"][0]
    s = s.model_copy(update={"alerts": {**s.alerts, "enabled": True, "recipients": [buyer], "every_minutes": 30}})
    store = Store(tmp_path / "alerts.db")
    noon = datetime(2026, 10, 26, 12, 0, tzinfo=timezone(timedelta(hours=5, minutes=30)))
    store.add_alert({"alert_id": "digest-1150", "kind": "digest", "recipient": "1", "template": "t", "text": "1 escalation",
                     "created_at": (noon - timedelta(minutes=10)).isoformat(), "status": "sent", "category": None,
                     "cost_inr": None})  # the digest went 10 minutes ago: the next isn't due for 20
    store.add_outgoing({"reply_id": "r1", "chat_id": "919811111111", "phone": "+919811111111", "offer_ids": ["o1"],
                        "action": "counter_at_target", "mode": "approve", "text": COUNTER, "status": "waiting",
                        "detail": None, "created_at": noon.isoformat()})
    a = Alerts(s, store, Channel())
    a.tick(noon, True)
    assert len(sent) == 1 and "1 reply to approve" in sent[0][2][0] and "16k" not in " ".join(sent[0][2]), sent
    a.tick(noon + timedelta(minutes=1), True)
    assert len(sent) == 1, sent  # once


@pytest.mark.parametrize("at, inside", [("22:30", True), ("07:59", True), ("08:00", False), ("12:00", False),
                                        ("21:00", True)])
def test_alert_quiet_hours(at, inside):
    """No alert at night: quiet hours run past midnight (21:00 to 08:00)."""
    from purchase_agent.njt.alerts import quiet

    hours, minutes = map(int, at.split(":"))
    assert quiet(NOW.replace(hour=hours, minute=minutes), ["21:00", "08:00"]) == inside


@pytest.mark.parametrize("name, wrote_hours_ago, open_offer, hours, taken", [
    ("a quiet chat: a buyer opens a deal from the app", None, False, None, True),  # DEC-184: every message takes over
    ("the trader wrote two days ago", 48, False, None, True),
    ("DEC-099's switch: an intro to a quiet chat", None, False, 24, False),
    ("DEC-099's switch: the trader wrote two days ago", 48, False, 24, False),
    ("DEC-099's switch: the trader wrote two hours ago", 2, False, 24, True),
    ("DEC-099's switch: an open offer from two days ago", 48, True, 24, True),
])
def test_a_buyers_message_takes_over_the_chat(tmp_path, name, wrote_hours_ago, open_offer, hours, taken):
    """DEC-184 (28 Nov; reverses DEC-099's default): buyers now open deals from the Business app, and in a quiet chat
    the agent answered the trader over them (16 of 46 buyer messages on 27 Nov set no pause): every buyer message
    takes the chat over. DEC-099 (7 Nov) stays a switch (conversation.echo_takeover_hours): set, only a live chat."""
    from purchase_agent.core.message import Message

    c = Chat(tmp_path)
    c.talk.s = c.s = c.s.model_copy(update={"conversation": {**c.s.conversation, "echo_takeover_hours": hours}})
    if wrote_hours_ago is not None:
        c.says("t", -wrote_hours_ago * 60, *(("Dell 5490 i5 8th 8/256 20 pcs 19k cash", [item()]) if open_offer else
                                             ("Hi sir", [{"item_index": None, "intent": "other", "outcome": "not_an_offer",
                                                          "tab": "Offers Log"}])))
    echo = Message(message_id="echo", source="live", chat_id=c.chat, chat_name=f"+{c.chat}", sender="business app",
                   sender_role="staff", direction="echo", sent_at=c.start, text="Namaste, NJT's new number, please save it",
                   msg_type="text")
    c.store.add_message(echo)
    c.talk.on_echo(echo, c.start)
    assert (c.store.takeover_until(c.chat) is not None) == taken, name


def test_only_meta_signed_webhooks_are_kept_and_replies_reach_the_right_person(monkeypatch, tmp_path):
    """DEC-124: on Meta's Cloud API anyone can POST to our webhook URL, so a body is kept only when Meta signed it
    (X-Hub-Signature-256: HMAC-SHA256 of the raw body with the app secret); without the secret nothing is kept.
    Meta's verification GET is answered only with our verify token. A reply goes to exactly the person it answers:
    their number, or Meta's business-scoped user id when Meta gave no number, quoting their message. Invented
    numbers, ids and secrets only."""
    import hashlib
    import hmac
    import json
    from types import SimpleNamespace

    import httpx
    from fastapi.testclient import TestClient
    from pydantic import SecretStr

    from purchase_agent.core.channel import fake_meta
    from purchase_agent.core.channel.meta_cloud import MetaCloud
    from purchase_agent.core.store import Store
    from purchase_agent.webhook import app as webhook

    store = Store(tmp_path / "webhook.db")
    monkeypatch.setattr(webhook, "_store", lambda: store)
    secrets = SimpleNamespace(meta_app_secret=SecretStr("invented-app-secret"),
                              meta_verify_token=SecretStr("invented-verify-token"), webhook_secret=None)
    monkeypatch.setattr(webhook, "get_secrets", lambda: secrets)
    client = TestClient(webhook.app)
    body = json.dumps(fake_meta.inbound_body("Dell 5490 i5 8th 8/256 17.5k")).encode()
    signed = "sha256=" + hmac.new(b"invented-app-secret", body, hashlib.sha256).hexdigest()

    assert client.post("/webhooks/meta", content=body, headers={"X-Hub-Signature-256": signed}).status_code == 200
    assert store.count_pending() == 1
    for headers, sent in (({}, body), ({"X-Hub-Signature-256": "sha256=" + "0" * 64}, body),
                          ({"X-Hub-Signature-256": signed}, body.replace(b"17.5k", b"11.5k"))):  # unsigned, forged, altered
        assert client.post("/webhooks/meta", content=sent, headers=headers).status_code == 401
    assert store.count_pending() == 1
    secrets.meta_app_secret = None  # not set up: every body refused
    assert client.post("/webhooks/meta", content=body, headers={"X-Hub-Signature-256": signed}).status_code == 401
    ok = client.get("/webhooks/meta", params={"hub.mode": "subscribe", "hub.verify_token": "invented-verify-token",
                                              "hub.challenge": "1158201444"})
    assert (ok.status_code, ok.text) == (200, "1158201444")
    assert client.get("/webhooks/meta", params={"hub.mode": "subscribe", "hub.verify_token": "guess",
                                                "hub.challenge": "1"}).status_code == 403

    sent_bodies = []

    def graph(request: httpx.Request) -> httpx.Response:
        sent_bodies.append(json.loads(request.content))
        return httpx.Response(200, json={"messaging_product": "whatsapp", "messages": [{"id": "wamid.invented-out"}]})

    meta = MetaCloud("https://graph.example.invalid", "v27.0", fake_meta.PHONE_NUMBER_ID, "token",
                     transport=httpx.MockTransport(graph))
    assert meta.send_text("+91 98111 11111", "Our rate is 16k, subject to confirmation", reply_to="wamid.in-1") == "wamid.invented-out"
    meta.send_text("IN.13491208655302741918", "Noted sir")
    meta.send_template("919811111111", "njt_daily_requirements", "en", ["Sir", "Dell i5 8th 50"])
    phone, bsuid, template = sent_bodies
    assert phone["to"] == "919811111111" and "recipient" not in phone and phone["context"] == {"message_id": "wamid.in-1"}
    assert bsuid["recipient"] == "IN.13491208655302741918" and "to" not in bsuid
    assert template["template"]["name"] == "njt_daily_requirements" and [p["text"] for p in
           template["template"]["components"][0]["parameters"]] == ["Sir", "Dell i5 8th 50"]
    # DEC-125: a group is written to as a group, never as a person; Meta's group calls as documented
    meta.send_text(f"group:{fake_meta.GROUP_ID}", "Noted sir", reply_to="wamid.in-2")
    assert sent_bodies[-1]["recipient_type"] == "group" and sent_bodies[-1]["to"] == fake_meta.GROUP_ID
    assert "recipient" not in sent_bodies[-1] and sent_bodies[-1]["context"] == {"message_id": "wamid.in-2"}
    # DEC-126: our own id goes with every send (biz_opaque_callback_data) and comes back on its delivery reports, as
    # Infobip's client id did: a send whose answer never came is still settled by its report, and a requirement
    # message's follow-up ("-f") is told apart from the message itself
    meta.send_text("919811111111", "Noted sir", client_id="reply-1")
    meta.send_template("919811111111", "njt_daily_requirements", "en", ["Sir", "Dell i5 8th 50"], client_id="push-1-f")
    assert [b.get("biz_opaque_callback_data") for b in sent_bodies[-2:]] == ["reply-1", "push-1-f"]
    report = fake_meta.status_body("wamid.invented-out", "delivered")
    report["entry"][0]["changes"][0]["value"]["statuses"][0]["biz_opaque_callback_data"] = "push-1-f"
    [status] = meta.parse("delivery", report)
    assert (status.provider_message_id, status.status) == ("push-1-f", "delivered")
    [plain] = meta.parse("delivery", fake_meta.status_body("wamid.invented-out", "read"))
    assert (plain.provider_message_id, plain.status) == ("wamid.invented-out", "seen")  # not ours: Meta's id
    echo = json.dumps(fake_meta.echo_body("main dekh leta hoon")).encode()  # a buyer's reply from the Business app
    store.add_event("meta", "inbound", "{}")  # (the pending count before it)
    before = store.count_pending()
    secrets.meta_app_secret = SecretStr("invented-app-secret")
    signed_echo = "sha256=" + hmac.new(b"invented-app-secret", echo, hashlib.sha256).hexdigest()
    assert client.post("/webhooks/meta", content=echo, headers={"X-Hub-Signature-256": signed_echo}).status_code == 200
    assert store.count_pending() == before + 1


def test_a_groups_row_decides_for_that_group_only(tmp_path):
    """DEC-125: a trader's group is switched on, off, piloted and opted in by its own row on the Trader Groups tab,
    keyed by the group's id, as a trader's chat is by the Traders tab; the row's NJT members (numbers, or Meta's
    business-scoped ids) are kept to tell a buyer's message from the trader's. A DM trader is unaffected. Invented."""
    from purchase_agent import jobs

    c = Chat(tmp_path)
    tabs = {"Traders": [{"name": "Invented Trader", "phone": "+91 98111 11111", **ENABLED}],
            jobs.TRADER_GROUPS_TAB: [{"group_name": "Invented Traders", "group_id": "InventedG1", "trader": "Invented Trader",
                                      "njt_members": "+91 98000 00001, IN.55500000000000000001", **ENABLED},
                                     {"group_name": "Not made yet", "group_id": "", **ENABLED}],
            jobs.CONTROL.name: [{"sending_enabled": "TRUE"}], jobs.PENDING_REPLIES.name: [], jobs.LOTS: []}
    jobs.apply_sheet(tabs, c.talk)
    assert c.talk.traders["group:InventedG1"]["agent_enabled"] == "TRUE" and "919811111111" in c.talk.traders
    assert c.talk.group_members == {"group:InventedG1": {"919800000001", "IN.55500000000000000001"}}
    assert not any(k.startswith("group:") and k != "group:InventedG1" for k in c.talk.traders)  # no id: not a group yet


def test_a_number_written_without_91_is_still_that_traders_and_nothing_goes_to_bare_digits(tmp_path):
    """DEC-252 (14 Dec: 76 Traders rows had 10-digit numbers, "98111 22222", without India's 91; WhatsApp says
    919811122222, so the agent knew none of those traders: no replies, a second unticked row for each that wrote, and
    their requirement lists sent to the bare digits): a 10-digit Indian mobile is read with 91 in front, for knowing
    the trader, writing on their row and sending a list; no message goes to a number without a country code. Invented."""
    from types import SimpleNamespace
    from purchase_agent import jobs
    from purchase_agent.njt import guardrails
    from purchase_agent.njt.pushes import Pushes

    c = Chat(tmp_path)
    tabs = {"Traders": [{"name": "Invented Short", "phone": "98111 22222", **ENABLED},
                        {"name": "Invented Full", "phone": "+91 98111 33333", **ENABLED}],
            jobs.CONTROL.name: [{"sending_enabled": "TRUE"}], jobs.PENDING_REPLIES.name: [], jobs.LOTS: []}
    jobs.apply_sheet(tabs, c.talk)
    assert {"919811122222", "919811133333"} <= set(c.talk.traders) and "9811122222" not in c.talk.traders
    assert Pushes._chat({"phone": "98111 22222"}) == "919811122222"  # where its list goes
    context = c.talk._context("919811122222", NOW)
    assert not guardrails.recipient_problems("+919811122222", context)  # its own trader: enabled
    assert "no country code" in " ".join(guardrails.recipient_problems("+9811122222", context))
    assert guardrails.person_number("IN.1349000000000001") == "1349000000000001"  # a business-scoped id: untouched
    assert guardrails.person_number("+1 415 555 0100") == "14155550100"  # a number with its country code: as written
    seen = []
    jobs._set_trader(SimpleNamespace(set_where=lambda tab, col, match, values: seen.append(match("98111 22222")) or 1),
                     "919811122222", {"notes": "x"})
    assert seen == [True]  # the trader's own row, not a new one


def test_in_a_group_a_buyer_takes_over_only_the_offer_they_touch(tmp_path):
    """DEC-125: in a trader's group, NJT's buyers are members too. A buyer's "ok 👍" takes nothing over: it only holds
    the agent in that group for groups.buyer_quiet_minutes, so it never talks over a person. A buyer replying to an
    offer's message, or naming its model, takes that offer only (its unsent drafts cancelled); the other offer stays
    with the agent. The group row's paused_until pauses the whole group. Invented messages only."""
    from purchase_agent.core.message import Message
    from purchase_agent.njt.conversation import HUMAN, OPEN

    group = "group:InventedG1"
    quiet = get_settings().groups["buyer_quiet_minutes"]
    c = Chat(tmp_path)
    c.chat = group
    c.talk.traders = {group: ENABLED}
    hp = {**OTHER, "extracted": {"brand": "HP", "model_raw": "840 G5", "price_text": "17k", "gst_terms": "cash",
                                 "price_kind": "per_unit"}}
    c.says("dell", 0, "Dell 5490 i5 8th 8/256 20 pcs 19k cash", [item()])
    c.says("hp", 0.2, "HP 840 G5 i5 8th 8/256 20 pcs 17k cash", [item(**hp)])

    def buyer(mid, minute, text, reply_to=None):
        m = Message(message_id=mid, source="live", chat_id=group, chat_name="group", sender="NJT buyer",
                    sender_role="staff", direction="echo", sent_at=c.start + timedelta(minutes=minute), text=text,
                    msg_type="text", reply_to=reply_to)
        c.store.add_message(m)
        c.talk.on_echo(m, m.sent_at)

    def status(model):
        return next(o["status"] for o in c.store.offers(group, (OPEN, HUMAN))
                    if o["record"]["extracted"]["model_raw"] == model)

    buyer("b1", 1, "ok 👍")
    assert status("5490") == status("840 G5") == OPEN  # nothing taken over
    assert datetime.fromisoformat(c.store.takeover_until(group)) == c.start + timedelta(minutes=1 + quiet)  # only held
    buyer("b2", 2, "isko thoda kam karo", reply_to="dell")
    assert (status("5490"), status("840 G5")) == (HUMAN, OPEN)  # the offer replied to, only
    buyer("b3", 3, "840 G5 ka final kya hai?")
    assert status("840 G5") == HUMAN  # the offer named
    c.talk.traders = {group: {**ENABLED, "paused_until": "2099-01-01"}}
    assert c.talk._context(group, c.start).takeover_until.year == 2099  # the whole group, from its row


def test_the_full_requirement_list_goes_only_when_the_trader_asks(tmp_path, monkeypatch):
    """DEC-127 (17 Nov, the first live test on Meta): a trader's "Hello", their first reply to a morning list cut short
    ("+N more, reply LIST"), got the full list unasked. It goes only when they ask: "LIST", or a question about what
    NJT is buying (pushes.full_list_on_reply false). Invented requirements and numbers."""
    from types import SimpleNamespace

    from purchase_agent.core.message import Message
    from purchase_agent.njt import conversation
    from purchase_agent.njt.conversation import EVERY_SEND
    from purchase_agent.njt.demand import Requirement
    from purchase_agent.njt.pushes import Pushes

    class Channel:
        def send_template(self, to, template, language, placeholders, client_id=None):
            return f"wamid.{client_id}"

    monkeypatch.setattr(conversation, "get_secrets", lambda: SimpleNamespace(agent_sending_enabled=True))
    c = Chat(tmp_path)
    c.s = c.s.model_copy(update={"pushes": {**c.s.pushes, "enabled": True, "max_requirements_per_push": 2}})
    c.talk.s, c.talk.sending_enabled = c.s, True
    c.talk.traders = {c.chat: {**ENABLED, "name": "Invented Trader", "phone": f"+{c.chat}"}}
    demand = SimpleNamespace(active=[Requirement(req_id=str(n), type="replenishment", device="laptop", brands=frozenset({"dell"}),
                                                 processors=(), group="laptop", qty=10 + n) for n in range(6)])
    pushes = Pushes(c.s, c.store, Channel(), c.talk)
    [made] = pushes.push(demand, c.start, dry_run=False)
    assert made["more"] > 0  # the list was cut short

    def says(mid, minute, text):
        m = Message(message_id=mid, source="live", chat_id=c.chat, chat_name="t", sender="Trader", sender_role="trader",
                    direction="inbound", sent_at=c.start + timedelta(minutes=minute), text=text, msg_type="text")
        c.store.add_message(m)
        pushes.on_message(m, [], demand, m.sent_at)
        return [r for r in c.store.outgoing(EVERY_SEND, c.chat) if r["action"] == "requirement_list"]

    assert not says("hello", 5, "Hello"), "the list went unasked"
    assert says("list", 6, "LIST"), "the list didn't go when asked"


def test_the_agents_question_in_a_group_goes_to_the_group(tmp_path, monkeypatch):
    """DEC-125: the agent's reply in a trader's group is addressed to the group ("group:<id>", never "+group:<id>",
    which the guardrails would read as a number and Meta as a person) and passes the test list by the group's id.
    Invented messages only."""
    from types import SimpleNamespace

    from purchase_agent.njt import conversation

    class Channel:
        sent = []

        def send_text(self, to, text, client_id=None, reply_to=None):
            self.sent.append(to)
            return f"wamid.{client_id}"

    monkeypatch.setattr(conversation, "get_secrets", lambda: SimpleNamespace(agent_sending_enabled=True))
    group = "group:InventedG1"
    c = Chat(tmp_path)
    c.s = c.s.model_copy(update={"channel": {**c.s.channel, "allowed_test_recipients": [group]}})
    c.talk.s, c.talk.ch, c.talk.sending_enabled, c.chat = c.s, Channel(), True, group
    c.talk.traders = {group: ENABLED}
    c.says("offer", 0, "Dell 5490 i5 8th 8/256 20 pcs 19k cash", [item(outcome="incomplete", missing="condition",
                                                                        condition=None)])
    asked = [r for r in c.step(2) if r["action"] in ("ask_missing", "grade_check")]  # sent as the step makes it
    assert asked and {(r["phone"], r["status"]) for r in asked} == {(group, "sent")}, asked
    assert Channel.sent == [group]


def test_only_the_people_listed_get_into_a_traders_group(tmp_path):
    """DEC-125: a trader's group is made for its row (join approval on); Meta's group_create event puts its id and
    invite link on the row. A join request from a number on the row (the trader's, or NJT's people) is approved;
    anyone else's goes to Escalations once and waits, never let in by the agent, until a person adds their number to
    the row. A member joining is counted. A row already asked for isn't made twice. Invented names, numbers, ids."""
    from purchase_agent.core.channel import fake_meta
    from purchase_agent.core.store import Store
    from purchase_agent.njt import groups

    class Sheet:
        def __init__(self, rows):
            self.tabs, self.upserts = {groups.TRADER_GROUPS_TAB: rows, "Escalations": []}, 0

        def rows(self, tab):
            return [dict(r) for r in self.tabs.get(tab, [])]

        def set_where(self, tab, column, match, values):
            hit = [r for r in self.tabs[tab] if match(r.get(column, ""))]
            for r in hit:
                r.update({k: v(r.get(k, "")) if callable(v) else v for k, v in values.items()})
            return len(hit)

        def upsert(self, tab, rows, columns, buyer_columns=()):
            self.upserts += 1
            kept = {r["offer_id"]: r for r in [*self.tabs[tab], *rows]}
            self.tabs[tab] = list(kept.values())

    class Channel:
        def __init__(self):
            self.made, self.answered = [], []

        def create_group(self, subject, description=None, approval=True):
            self.made.append((subject, approval))
            return {"request_id": "fake-1"}

        def answer_join_requests(self, group_id, ids, approve):
            self.answered.append((group_id, list(ids), approve))

    sheet = Sheet([{"group_name": "Invented Traders", "group_id": "", "trader": "Invented Trader",
                    "trader_numbers": "+91 98111 11111", "njt_members": "+91 98000 00001", "notes": ""}])
    channel, store = Channel(), Store(tmp_path / "groups.db")
    groups.create_missing(sheet, channel, NOW)
    groups.create_missing(sheet, channel, NOW)  # asked for already: not made twice
    assert channel.made == [("Invented Traders", True)]
    gid = fake_meta.GROUP_ID
    for event in (fake_meta.group_created(gid, "Invented Traders"), fake_meta.join_request(gid, "919811111111"),
                  fake_meta.join_request(gid, "919899999999", "IN.10000000000000000077"), fake_meta.participant_added(gid)):
        store.add_group_event(gid, event["type"], event)
    groups.apply_events(sheet, channel, store, NOW)
    row = sheet.rows(groups.TRADER_GROUPS_TAB)[0]
    assert (row["group_id"], row["invite_link"]) == (gid, fake_meta.INVITE) and str(row["members_joined"]) == "1"
    assert [(a[0], len(a[1]), a[2]) for a in channel.answered] == [(gid, 1, True)]  # the trader only
    [escalation] = sheet.tabs["Escalations"]  # the stranger: for a person
    assert "919899999999" in escalation["summary"] and escalation["trader"] == "Invented Trader"
    groups.apply_events(sheet, channel, store, NOW)  # still waiting: not escalated again, not let in
    assert sheet.upserts == 1 and len(channel.answered) == 1 and len(store.group_events(unhandled=True)) == 1
    sheet.tabs[groups.TRADER_GROUPS_TAB][0]["njt_members"] += ", +91 98999 99999"  # a person lists them
    groups.apply_events(sheet, channel, store, NOW)
    assert [a[2] for a in channel.answered] == [True, True] and not store.group_events(unhandled=True)


def test_requirement_messages_go_to_a_traders_group_as_a_group(tmp_path, monkeypatch):
    """DEC-125: a Trader Groups row gets the requirement message as a Traders row does, sent to the group itself:
    plain text while the group's 24-hour window is open (no template to pay for), the template otherwise, and only to
    a row ticked opted_in. DEC-129: any member's message opens a group's window, an NJT buyer's too. A DM trader's
    message goes as before, one numbered line each since DEC-142. Invented names, numbers and ids only."""
    from types import SimpleNamespace

    from purchase_agent.core.message import Message
    from purchase_agent.njt import conversation
    from purchase_agent.njt.demand import Requirement
    from purchase_agent.njt.pushes import Pushes

    class Channel:
        def __init__(self):
            self.sent = []

        def send_template(self, to, template, language, placeholders, client_id=None):
            self.sent.append(("template", to, template))
            return f"wamid.out-{len(self.sent)}"

        def send_text(self, to, text, client_id=None, reply_to=None):
            self.sent.append(("text", to, text))
            return f"wamid.out-{len(self.sent)}"

    monkeypatch.setattr(conversation, "get_secrets", lambda: SimpleNamespace(agent_sending_enabled=True))
    c = Chat(tmp_path)
    open_, closed, unticked, by_buyer = "group:InventedG1", "group:InventedG2", "group:InventedG3", "group:InventedG4"
    c.s = c.s.model_copy(update={"pushes": {**c.s.pushes, "enabled": True},
                                 "channel": {**c.s.channel, "allowed_test_recipients": [
                                     *c.s.channel["allowed_test_recipients"], open_, closed, unticked, by_buyer]}})
    c.talk.s, c.talk.sending_enabled = c.s, True
    row = lambda gid, **more: {"group_name": gid, "group_id": gid.split(":")[1], "trader": "Invented Trader",  # noqa: E731
                               **ENABLED, **more}
    c.talk.traders = {c.chat: {**ENABLED, "name": "Invented Trader", "phone": f"+{c.chat}"},  # a DM trader
                      open_: row(open_), closed: row(closed), unticked: row(unticked, opted_in="FALSE"),
                      by_buyer: row(by_buyer)}
    c.store.add_message(Message(message_id="g1", source="live", chat_id=open_, chat_name="g", sender="Trader",
                                sender_role="trader", direction="inbound", sent_at=NOW - timedelta(hours=2),
                                text="sir kya chahiye aaj?", msg_type="text"))
    c.store.add_message(Message(message_id="g4", source="live", chat_id=by_buyer, chat_name="g", sender="NJT buyer",
                                sender_role="staff", direction="echo", sent_at=NOW - timedelta(hours=3),
                                text="good morning all", msg_type="text"))  # only an NJT buyer wrote: the window is open
    demand = SimpleNamespace(active=[Requirement(req_id="7", type="replenishment", device="laptop",
                                                 brands=frozenset({"dell"}), processors=(), group="laptop", qty=50)])
    channel = Channel()
    Pushes(c.s, c.store, channel, c.talk).push(demand, NOW, dry_run=False)
    sent = {to: (kind, what) for kind, to, what in channel.sent}
    assert sent[open_][0] == "text" and "Dell" in sent[open_][1]  # the window is open: plain text, no template
    assert sent[by_buyer][0] == "text"  # opened by the buyer's message
    assert sent[closed] == ("template", "njt_group_list_1")  # a group: its text-only list (DEC-146)
    assert sent[f"+{c.chat}"] == ("template", "njt_requirement_list_1")  # a DM trader: one numbered line each (DEC-142)
    assert unticked not in sent and not any(to.startswith("+group") for to in sent)


def test_with_live_sending_off_the_test_numbers_can_come_from_the_servers_env(tmp_path, monkeypatch):
    """DEC-131: with live sending off only the test numbers get messages: the config's list, and the numbers in
    .env's ALLOWED_TEST_RECIPIENTS (comma-separated), so real numbers never enter the repo. A trader ticked in the
    Traders tab and on neither list gets nothing, not even a draft; the buyers' alerts follow the same list.
    Invented numbers only."""
    from types import SimpleNamespace

    from purchase_agent.njt import alerts, conversation
    from purchase_agent.njt.guardrails import recipient_problems

    c = Chat(tmp_path)
    c.s = c.s.model_copy(update={"channel": {**c.s.channel, "live_sending": False}})
    c.talk.s = c.s
    tester, trader = "919822222222", "919833333333"
    c.talk.traders = {tester: ENABLED, trader: ENABLED}
    secrets = SimpleNamespace(agent_sending_enabled=True, allowed_test_recipients=" +91 98222 22222 , +91 98444 44444")
    for module in (conversation, alerts):
        monkeypatch.setattr(module, "get_secrets", lambda: secrets)
    assert not recipient_problems(f"+{tester}", c.talk._context(tester, NOW))
    assert recipient_problems(f"+{trader}", c.talk._context(trader, NOW)) == [
        "during testing the agent only messages the test numbers"]
    assert {"919811111111", tester, "919844444444"} <= alerts.Alerts(c.s, c.store, None)._switches(True).allowed


def _not_an_offer() -> list[dict]:
    return [{"item_index": None, "intent": "other", "outcome": "not_an_offer", "tab": "Offers Log"}]


@pytest.mark.parametrize("text, action", [
    ("who is this?", "who_reply"), ("Aap kaun ho", "who_reply"), ("Kaun?", "who_reply"), ("aap kis company se ho", "who_reply"),
    ("how did you get my number", "who_reply"), ("which company laptop chahiye", None), ("Stock hai", "stock_reply"),
    ("who gave you my number", "who_reply"), ("mera number kisne diya", "who_reply"), ("Which company?", "who_reply"),
    ("kaun si company hai", "who_reply"),
    ("Lot available sir", "stock_reply"), ("Stock nahi hai", "no_stock_reply"), ("ok", None),
])
def test_who_is_this_and_stock_hai_get_their_fixed_answers(tmp_path, text, action):
    """DEC-133, DEC-134 (18 Nov, the first day on real traders): "who is this?" got only "Good evening sir!" while the
    LLM's answer waited for a buyer's approval nobody gave; "Stock hai" (the requirement message's button) got silence.
    Each now gets a fixed answer of its own, sent by the agent, never a reply in its own words, and nothing is left
    for a person. "Stock nahi hai" has its own since DEC-232 (NJT, 1 Dec): let us know, or share the list."""
    c = Chat(tmp_path, greetings=True)
    c.says("m", 0, text, _not_an_offer(), asks=("other",) if action == "who_reply" else ())
    out = c.step(2)
    assert [r["action"] for r in out if r["action"] != "greeting"] == ([action] if action else []), out
    if action:
        assert (out[-1]["mode"], out[-1]["reply_to"]) == ("auto", "m"), out[-1]
    else:
        assert not out, out
    assert not c.store.asks(c.chat, ("open", "needs_reply"))


def test_stock_hai_during_an_offer_asks_nothing_more(tmp_path):
    """DEC-134: "Stock hai" while the agent is already talking about an offer of theirs isn't asked which models."""
    c = Chat(tmp_path)
    c.says("offer", 0, "840 G6 available", [item(outcome="incomplete", missing="price", their_price_inr=None)])
    c.says("stock", 1, "Stock hai", _not_an_offer())
    assert "stock_reply" not in [r["action"] for r in c.step(3)]


def test_an_opt_out_gets_the_confirmation_only(tmp_path):
    """DEC-136 (18 Nov): "Stop messages" (the requirement message's button) got the opt-out confirmation, then "Good
    evening sir!" and a drafted answer explaining how to stop: its words were read as a question as well. Now it gets
    the confirmation only."""
    from purchase_agent.core.message import Message
    from purchase_agent.njt.conversation import ASK_STATUSES
    from purchase_agent.njt.pushes import Pushes

    c = Chat(tmp_path, trader=dict(ENABLED), greetings=True)  # its own copy: the opt-out unticks opted_in
    m = Message(message_id="stop", source="live", chat_id=c.chat, chat_name="t", sender="Trader", sender_role="trader",
                direction="inbound", sent_at=c.start, text="Stop messages", msg_type="text")
    c.store.add_message(m)
    rows = [{"record_id": "stop", "message_id": "stop", "item_index": None, "intent": "question", "outcome": "not_an_offer",
             "tab": "Offers Log", "asks": [{"kind": "other", "summary": "asks how to stop the messages"}]}]
    c.talk.take(m, Pushes(c.s, c.store, None, c.talk).on_message(m, rows, None, m.sent_at))
    c.step(2)
    assert [r["action"] for r in c.store.outgoing(EVERY_SEND, c.chat)] == ["opt_out_confirmation"]
    assert not c.store.asks(c.chat, ASK_STATUSES)


def test_the_greeting_goes_with_a_message_and_a_requirement_message_counts_as_one(tmp_path):
    """DEC-132, DEC-135 (18 Nov): "Good evening sir!" went on its own, ahead of an answer that waited for a buyer's
    approval; and traders who had our 17:00 requirement message ("Hi Sir ji, good evening!") were greeted again by
    the agent's first reply. The greeting goes only with a message that goes now, and a requirement message sent
    today counts as the day's greeting."""
    from types import SimpleNamespace

    ist = timezone(timedelta(hours=5, minutes=30))
    c = Chat(tmp_path, greetings=True, start=datetime(2026, 11, 17, 17, 10, tzinfo=ist))
    c.talk.drafter = lambda m, context: SimpleNamespace(parsed=SimpleNamespace(can_answer=True, text="We buy used laptops."))
    c.says("q", 0, "what do you buy?", _not_an_offer(), asks=("other",))
    # the draft waits for a buyer; the holding reply goes now (DEC-177), and the greeting with it, never with the draft
    assert [(r["action"], r["mode"]) for r in c.step(1)] == [("llm_reply", "approve"), ("greeting", "auto"),
                                                             ("escalation_hold", "auto")]
    c = Chat(tmp_path / "second", greetings=True, start=datetime(2026, 11, 17, 17, 10, tzinfo=ist))
    c.store.add_push({"push_id": "p", "chat_id": c.chat, "trader": "t", "req_ids": [], "summary": "Dell i5 8th 50 pcs",
                      "more": 0, "template": "njt_new_requirements", "category": None, "status": "sent",
                      "created_at": (c.start - timedelta(minutes=10)).isoformat()})
    c.says("offer", 2, "Dell 5490 i5 8th 8/256 20 pcs 19k cash", [item(outcome="incomplete", missing="touch")])
    assert [r["action"] for r in c.step(3)] == ["ask_missing"]  # the 17:00 message greeted them already


def test_nothing_goes_while_a_newer_message_from_the_trader_is_unread(tmp_path):
    """DEC-132 (18 Nov): the price came in while the agent was deciding, and "What's your rate?" went a second later.
    Right before anything goes, the agent checks for a message of theirs not read yet: if there is one, nothing goes,
    the greeting included, and the next run reads it first."""
    c = Chat(tmp_path, greetings=True)
    c.talk.newer = lambda chat: True
    c.says("offer", 0, "Dell 5490 i5 8th 8/256 20 pcs", [item(outcome="incomplete", missing="price", their_price_inr=None)])
    assert [(r["action"], r["status"]) for r in c.step(2)] == [("ask_missing", "waiting")]
    assert c.talk.counts.get("held: the trader wrote again")


RYZEN_445 = {"item": 'HP 445R G6 Ryzen 5 8/256', "extracted": {"brand": "HP", "model_raw": "445R G6", "cpu_tier": "ryzen_5",
         "ram_gb": 8, "storage_gb": 256, "price_text": None, "gst_terms": "incl_gst", "price_kind": "unknown"}}


def test_one_price_naming_no_model_is_never_spread_over_different_models(tmp_path):
    """DEC-141 (18 Nov, the large-lot chat): one question asked the rate of ten different models; the trader answered
    with one price naming none, meant for some of them, and the agent set it on all ten (DEC-078's shared answer); a
    second price did the same. The rate is asked model by model; a price naming no model, after a question about
    different models, is never spread: the agent asks which models it is for, quoting it, and the models the answer
    names get it, each of them."""
    c = Chat(tmp_path)
    keep = ("record_id", "message_id", "intent", "missing", "outcome", "their_price_inr")
    c.talk.carry = lambda m, r, before: {**before, **{k: r[k] for k in keep}, "extracted": {
        **before["extracted"], **{k: v for k, v in r["extracted"].items() if v is not None}}}
    no_price = {"price_text": None, "price_kind": "unknown"}
    offers = [asking("price", item_index=n, their_price_inr=None, **{**x, "extracted": {**x["extracted"], **no_price}})
              for n, x in enumerate((DELL, E14, G7, RYZEN_445), start=1)]
    c.says("lot", 0, "5420, E14, 840 G7, 445R available", offers)
    asked = c.step(1)[-1]
    assert asked["text"].startswith(replies.PRICE_EACH["en"][0]) and len(asked["offer_ids"]) == 4, asked
    c.sent(1)
    c.says("rate", 2, "16500 incl gst", [item("details_answer", item="? ?/?", outcome="incomplete", missing="",
                                                     their_price_inr=16500.0,
                                                     extracted={**BARE, "price_text": "16500", "gst_terms": "incl_gst"})])
    priced = [o for o in c.store.offers(c.chat, ("open",)) if o["record"].get("their_price_inr") == 16500.0]
    assert [o["thread_id"] for o in priced] == ["rate-1"], "spread over the models"
    which = c.step(3)[-1]
    assert (which["text"], which["reply_to"]) == (replies.WHICH_MODELS["en"][0], "rate"), which
    c.sent(3)
    c.talk.interpreter = reader(**{"5420": ("offer", "1, 2")})  # "5420 and E14": the first two offers
    c.says("which", 4, "5420 and e14", [{"item_index": None, "intent": "other", "outcome": "not_an_offer", "tab": "Offers Log"}])
    c.step(5)
    got = {o["record"]["item"]: o["record"].get("their_price_inr") for o in c.store.offers(c.chat, ("open",))
           if o["thread_id"] != "rate-1"}
    assert got == {DELL["item"]: 16500.0, E14["item"]: 16500.0, G7["item"]: None, RYZEN_445["item"]: None}, got


@pytest.mark.parametrize("answer_too", [False, True], ids=["restated", "restated with an answer"])
def test_an_item_restated_is_its_offer_never_a_second_one(tmp_path, answer_too):
    """DEC-140 (18 Nov): an offer of a model with no brand written was asked its brand and grade; the trader restated
    it in full, with its brand, line and grade. With no brand on the first and the model written with its line on
    the second, it became a second offer, asked the rate again, and the first went
    to a person. A model that matches an open offer's, with no stated detail differing, is that offer; and one
    message read both as an offer and as an answer gives one record for the item."""
    c = Chat(tmp_path)
    keep = ("record_id", "message_id", "intent", "missing", "outcome", "condition")
    c.talk.carry = lambda m, r, before: {**before, **{k: r[k] for k in keep}, "extracted": {
        **before["extracted"], **{k: v for k, v in r["extracted"].items() if v is not None}}}
    t14 = {"brand": None, "model_raw": "T14 gen 2", "cpu_tier": "i5", "cpu_gen": 11, "ram_gb": 16, "storage_gb": 256,
           "price_text": "21k", "price_kind": "per_unit", "gst_terms": "cash"}
    c.says("t14", 0, "t14 gen 2 i5 11th 16/256 21k cash", [item(item="T14 gen 2 i5-11 16/256", outcome="incomplete",
                                                              missing="brand, condition", condition=None,
                                                              their_price_inr=21000.0, extracted=t14)])
    c.step(1)
    c.sent(1)
    full = {**t14, "brand": "Lenovo", "model_raw": "ThinkPad T14 Gen 2", "price_text": None, "price_kind": "unknown"}
    records = [item("new_offer", item="Lenovo ThinkPad T14 Gen 2 i5-11 16/256", outcome="incomplete", missing="price",
                    condition="grade_a", their_price_inr=None, extracted=full)]
    if answer_too:
        records.append(item("details_answer", item_index=2, item="Lenovo T14 Gen 2 i5-11 16/256", outcome="incomplete",
                            missing="", condition="grade_a", their_price_inr=None,
                            extracted={**t14, "brand": "Lenovo", "price_text": None}))
    c.says("again", 2, "lenovo thinkpad t14 gen2 i5-11 16/256 grade a", records)
    live = c.store.offers(c.chat, ("open", "escalated", "winning_pending_confirmation"))
    assert {o["thread_id"] for o in live} == {"t14-1"}, [(o["thread_id"], o["status"]) for o in live]
    latest = c.talk._latest(c.chat, "t14-1")["record"]
    assert (latest["condition"], latest["their_price_inr"]) == ("grade_a", 21000.0), latest


def test_the_requirement_list_puts_p1_first_and_brings_the_rest_round(tmp_path, monkeypatch):
    """DEC-173 (NJT's feedback, 26 Nov: a MacBook Air requirement never reached traders, as every list carried To
    Purchase's first 7 rows, so the 8th and later never went). P1 rows of the Priority Ranking column come first
    in every list; the other lines go by when the trader last saw each, never seen first and P2 before unranked, so
    the next list carries what the last one couldn't hold. Invented requirements and numbers."""
    from types import SimpleNamespace

    from purchase_agent.njt import conversation
    from purchase_agent.njt.demand import RANK, Requirement
    from purchase_agent.njt.pushes import Pushes

    class Channel:
        def send_template(self, to, template, language, placeholders, client_id=None):
            return f"wamid.{client_id}"

        def send_text(self, to, text, client_id=None, reply_to=None):
            return f"wamid.{client_id}"

    assert [int(m[1]) if (m := RANK.match(x)) else None for x in ("P1", "p2", " P3 ", "", "High")] == [1, 2, 3, None, None]
    monkeypatch.setattr(conversation, "get_secrets", lambda: SimpleNamespace(agent_sending_enabled=True))
    c = Chat(tmp_path)
    c.s = c.s.model_copy(update={"pushes": {**c.s.pushes, "enabled": True}})
    c.talk.s, c.talk.sending_enabled = c.s, True
    c.talk.traders = {c.chat: {**ENABLED, "name": "Invented Trader", "phone": f"+{c.chat}"}}
    brands = ("dell", "hp", "lenovo")
    demand = SimpleNamespace(active=[Requirement(req_id=str(n), type="replenishment", device="laptop", brands=frozenset({brands[n % 3]}),
                                                 processors=(), group="laptop", qty=10 * n,
                                                 rank={9: 1, 10: 2}.get(n))
                                     for n in range(1, 11)])
    pushes = Pushes(c.s, c.store, Channel(), c.talk)
    [first] = pushes.push(demand, NOW, dry_run=False)
    assert first["req_ids"] == ["9", "10", "1", "2", "3", "4", "5"] and first["more"] == 3, first
    [second] = pushes.push(demand, NOW + timedelta(days=3), dry_run=False)
    assert second["req_ids"] == ["9", "6", "7", "8", "10", "1", "2"], second  # P1 again, then the ones not yet seen
    off = c.s.model_copy(update={"pushes": {**c.s.pushes, "enabled": True, "rotate": False}})
    [plain] = Pushes(off, c.store, Channel(), c.talk).push(demand, NOW + timedelta(days=6), dry_run=True)
    assert plain["req_ids"] == [str(n) for n in range(1, 8)], plain  # the switch off: To Purchase's order


def test_the_requirement_list_goes_one_numbered_line_each(tmp_path, monkeypatch):
    """DEC-142 (NJT, 18 Nov): the list was one long line joined by "|", hard to read. A trader outside the 24-hour
    window gets njt_requirement_list_<n> (Meta-approved, n the lines shown), each requirement a variable on its own
    numbered line; one who wrote in the last 24 hours gets the same words as plain text, free. The plain text is the
    approved template's body word for word, and passes the guardrails. Invented requirements and numbers."""
    import re as _re
    from types import SimpleNamespace

    from purchase_agent.core.message import Message
    from purchase_agent.njt import conversation, templates
    from purchase_agent.njt.demand import Requirement
    from purchase_agent.njt.pushes import Pushes

    class Channel:
        def __init__(self):
            self.sent = []

        def send_template(self, to, template, language, placeholders, client_id=None):
            self.sent.append(("template", template, placeholders))
            return f"wamid.out-{len(self.sent)}"

        def send_text(self, to, text, client_id=None, reply_to=None):
            self.sent.append(("text", None, text))
            return f"wamid.out-{len(self.sent)}"

    monkeypatch.setattr(conversation, "get_secrets", lambda: SimpleNamespace(agent_sending_enabled=True))
    c = Chat(tmp_path)
    c.s = c.s.model_copy(update={"pushes": {**c.s.pushes, "enabled": True}})
    c.talk.s, c.talk.sending_enabled = c.s, True
    c.talk.traders = {c.chat: {**ENABLED, "name": "Invented Trader", "phone": f"+{c.chat}"}}
    demand = SimpleNamespace(active=[Requirement(req_id=str(n), type="replenishment", device="laptop", brands=frozenset({b}),
                                                 processors=(), group="laptop", qty=10 * n)
                                     for n, b in enumerate(("dell", "hp", "lenovo"), start=1)])
    channel = Channel()
    Pushes(c.s, c.store, channel, c.talk).push(demand, NOW, dry_run=False)
    [(kind, template, placeholders)] = channel.sent
    assert (kind, template, len(placeholders)) == ("template", "njt_requirement_list_3", 5), channel.sent
    body = next(x for x in templates.TEMPLATES[template][1] if x["type"] == "BODY")["text"]
    filled = _re.sub(r"\{\{(\d+)\}\}", lambda m: placeholders[int(m[1]) - 1], body)
    assert filled == replies.list_push(*placeholders[:2], placeholders[2:]), filled  # the same words both ways
    assert "\n1. " in filled and "\n3. " in filled

    c.store.add_message(Message(message_id="hi", source="live", chat_id=c.chat, chat_name="t", sender="Trader",
                                sender_role="trader", direction="inbound", sent_at=NOW + timedelta(hours=20),
                                text="good morning", msg_type="text"))  # they wrote: the window is open tomorrow morning
    channel.sent.clear()
    Pushes(c.s, c.store, channel, c.talk).push(demand, NOW + timedelta(hours=22), dry_run=False)
    [(kind, _, text)] = channel.sent
    assert kind == "text" and text == filled.replace(placeholders[1], "good morning"), text
    assert not problems(msg(text, "requirement_push", walk=None), ctx(label_numbers=label_numbers(["Dell", "HP", "Lenovo"])))

    # DEC-158 (23 Nov): no requirement message on Sundays or Karnataka's bank holidays; DEC-163: once in 3 days, at
    # 10:00 until the trader's own hour is known; after the pause the first round is spread over those 3 days
    channel.sent.clear()
    pushes, ist = Pushes(c.s, c.store, channel, c.talk), timezone(timedelta(hours=5, minutes=30))
    for day in (datetime(2026, 11, 29, 10, 5, tzinfo=ist), datetime(2026, 12, 25, 10, 5, tzinfo=ist)):  # Sunday, Christmas
        pushes.scheduled(demand, day)
    assert channel.sent == [] and set(pushes.counts) == {"requirement messages: none today (Sunday, DEC-158)",
                                                         "requirement messages: none today (Christmas, DEC-158)"}, pushes.counts
    for n in range(3):  # Monday to Wednesday
        day = datetime(2026, 11, 30, 10, 5, tzinfo=ist) + timedelta(days=n)
        pushes.scheduled(demand, day - timedelta(hours=1))  # 09:05: not their hour
        pushes.scheduled(demand, day)
    assert len(channel.sent) == 1, channel.sent  # once in the 3 days


def test_a_trader_a_buyer_has_hears_nothing_until_their_note_says_the_offers_are_done(tmp_path):
    """26 Nov, the Traders tab's buyer_has_it: ticked, the trader's open offer is the buyer's and nothing goes to them
    (their question waits for a person), a buyer's later reply never cuts the hold short. Unticked, the buyer's note
    (memory_notes) is read first: it doesn't say the offer is done, so Trader Questions asks and the trader still hears
    nothing (the same note isn't read twice); once a note says it is done, the agent takes their new messages, and the
    old offer stays the buyer's."""
    from types import SimpleNamespace

    from purchase_agent.core.message import Message

    c = Chat(tmp_path)
    c.talk.sheet_read = True
    c.says("o1", 0, "Dell 5490 i5 8th 8/256 20 pcs 19k cash", [item()])
    c.talk.traders = {c.chat: {**ENABLED, "buyer_has_it": "TRUE"}}
    held_at = c.start + timedelta(minutes=1)
    c.talk.buyer_holds(held_at)
    assert [o["status"] for o in c.store.offers(c.chat, ("open", "human_handling"))] == ["human_handling"]
    c.talk.on_echo(Message(message_id="b1", source="live", chat_id=c.chat, chat_name="t", sender="NJT", sender_role="staff",
                           direction="echo", sent_at=held_at, text="ok sir", msg_type="text"), held_at)
    assert datetime.fromisoformat(c.store.takeover_until(c.chat)) > held_at + timedelta(days=30)  # not cut to an hour
    c.says("q1", 5, "aapka office kahan hai?", asks=("other",))
    assert [r for r in c.step(6) if r["status"] != "cancelled"] == []  # nothing goes
    assert [a["status"] for a in c.store.asks(c.chat, ("needs_reply",))] == ["needs_reply"]  # their question: a person's

    reads = []
    c.talk.note_reader = lambda text: reads.append(text) or SimpleNamespace(offers_closed="unclear", why="only where he is")
    c.talk.traders = {c.chat: {**ENABLED, "buyer_has_it": "FALSE", "memory_notes": "He is in Pune now."}}
    c.talk.buyer_holds(held_at + timedelta(minutes=10))
    c.talk.buyer_holds(held_at + timedelta(minutes=11))  # the same note: not read again
    [hold] = [a for a in c.store.asks(c.chat, ("needs_reply",)) if a["kind"] == "buyer_hold"]
    assert len(reads) == 1 and "5490" in reads[0] and "He is in Pune now." in reads[0], reads
    assert "memory_notes" in hold["summary"] and "sends this trader nothing" in hold["action"], hold
    assert datetime.fromisoformat(c.store.takeover_until(c.chat)) > held_at + timedelta(days=30)  # still the buyer's

    c.talk.note_reader = lambda text: SimpleNamespace(offers_closed="yes", why="deal closed")
    c.talk.traders = {c.chat: {**ENABLED, "memory_notes": "He is in Pune now. 5490 deal closed on call."}}
    back = held_at + timedelta(minutes=20)
    c.talk.buyer_holds(back)
    assert datetime.fromisoformat(c.store.takeover_until(c.chat)) <= back
    assert [a["status"] for a in c.store.asks(c.chat, ("buyer_replied",)) if a["kind"] == "buyer_hold"] == ["buyer_replied"]
    c.says("o2", 30, "HP 840 G5 i5 8th 8/256 10 pcs 16k cash", [item(**{**OTHER, "model_raw": "840 G5"})])
    assert [o["status"] for o in c.store.offers(c.chat, ("open", "human_handling"))] == ["human_handling", "open"]


def test_a_call_puts_the_offers_with_a_person(tmp_path):
    """26 Nov: Meta reports no WhatsApp call made from the Business app, so the words around one are what the agent
    sees. The trader saying it was discussed on a call ("call pe baat hui"): the chat's open offers go to a person,
    their drafts cancelled, and Trader Questions asks what was agreed. A trader asking for a call: the same for the
    offers. A buyer's "as discussed on call" in a chat with nothing open (no takeover before, DEC-099) takes it over."""
    from purchase_agent.core.message import Message
    from purchase_agent.njt import replies

    c = Chat(tmp_path / "said")
    c.says("o1", 0, "Dell 5490 i5 8th 8/256 20 pcs 19k cash", [item()])
    c.step(2)
    c.says("c1", 10, "jo call pe baat hui uske hisaab se bhej dunga", asks=("other",))
    assert [o["status"] for o in c.store.offers(c.chat, ("open", "human_handling"))] == ["human_handling"]
    assert all(r["status"] == "cancelled" for r in c.store.outgoing(("waiting",), c.chat)) or not c.store.outgoing(("waiting",), c.chat)
    kinds = {a["kind"]: a for a in c.store.asks(c.chat, ("needs_reply",))}
    assert "call_discussed" in kinds and kinds["other"]["action"] == "discussed on a call: a person's", kinds

    c = Chat(tmp_path / "asked")
    c.says("o1", 0, "Dell 5490 i5 8th 8/256 20 pcs 19k cash", [item()])
    c.says("c1", 3, "please call me sir")
    assert [o["status"] for o in c.store.offers(c.chat, ("open", "human_handling"))] == ["human_handling"]
    [ask] = c.store.asks(c.chat, ("needs_reply",))
    assert ask["kind"] == "call_request" and "1 open offer moved to a person" in ask["action"], ask

    c = Chat(tmp_path / "buyer")
    at = c.start + timedelta(days=3)  # the trader hasn't written for days: a buyer's hello wouldn't take over
    c.talk.on_echo(Message(message_id="b1", source="live", chat_id=c.chat, chat_name="t", sender="NJT", sender_role="staff",
                           direction="echo", sent_at=at, text="As discussed on call, please send the photos", msg_type="text"), at)
    assert c.store.takeover_until(c.chat) and datetime.fromisoformat(c.store.takeover_until(c.chat)) > at
    for said in ("baat ho gayi thi call pe", "As per our call", "phone pe bataya tha", "spoke on the phone",
                 "as we have talk over the phone", "as we talk on call", "as per call same rate"):  # DEC-186: the last three
        assert replies.CALL_HAPPENED.search(said), said
    for said in ("call me", "koi baat nahi", "5490 i5 8th 19k", "phone number bhejo", "talk to you later", "i will call you"):
        assert not replies.CALL_HAPPENED.search(said), said


def test_many_models_of_one_message_are_named_once():
    """DEC-193 (20 Nov: three models times two processors read as six offers, all six named in every question): more
    than three items of one message are named once, as theirs, not listed; fewer are listed as before. Invented."""
    recs = [item(item=f"Dell {m} {c} 10th", message_id="m1") for m in ("3080", "5080", "7080") for c in ("i3", "i5")]
    text = replies.ask_many([("condition+working", recs), ("gst_terms", recs)])
    assert replies.YOUR_MESSAGE["en"] in text and "\n- " not in text, text
    assert not problems(msg(text, "ask_missing", walk=None), ctx()), text
    few = replies.ask_many([("condition+working", recs[:2]), ("gst_terms", recs[:2])])
    assert "\n- Dell 3080" in few and replies.YOUR_MESSAGE["en"] not in few, few


def test_a_reply_to_our_list_takes_the_item_from_our_line(tmp_path):
    """DEC-192 (24 Nov: a trader priced our requirement list line by line and was asked "Laptop or desktop? Which
    brand?"): an item matched to a requirement we sent takes what our line says of it, the device and its one
    brand, for what the trader left out; what they said wins. Invented requirements."""
    from types import SimpleNamespace

    from purchase_agent.njt.demand import Requirement
    from purchase_agent.njt.pushes import Pushes, requirement_line

    req = Requirement(req_id="7", type="b2b", device="laptop", brands=frozenset({"dell"}), processors=(), group="laptop",
                      model_text="5430", qty=20)
    demand = SimpleNamespace(active=[req], ref=lambda ids: "row 7", describe=lambda ids: requirement_line(req))
    push = {"push_id": "p1", "lines": [requirement_line(req)]}
    c = Chat(tmp_path)
    rec = item(item="5430 i5 12th", requirement_ids="7", outcome="incomplete", missing="device_type, brand",
               extracted={**item()["extracted"], "brand": None, "model_raw": "5430", "device_type": None})
    [matched] = Pushes(c.s, c.store, None, c.talk).matched(push, [rec], demand)
    assert matched["from_requirement"] == {"device_type": "laptop", "brand": "Dell"}, matched

    def carry(m, r, before):  # as the pipeline lays a reading over another (DEC-060), priced again
        left = [f for f in r["missing"].split(", ") if f and not r["extracted"].get(f)]
        return {**r, "missing": ", ".join(left)}

    c.talk.carry = carry
    c.says("reply", 0, "3. 5430 i5 12th @ 25500", [matched])
    now = c.store.offers(c.chat, ("open",))[-1]["record"]
    assert now["extracted"]["device_type"] == "laptop" and "item_from_our_list" in now["flags"], now
    assert not any(_asks_for("device_type", r["text"]) or _asks_for("brand", r["text"]) for r in c.step(2))


def test_fewer_questions_and_the_small_details_asked_once(tmp_path):
    """DEC-190 (18-27 Nov: follow-ups of 9 to 11 questions; traders wrote back about "AI questions" and "no meaning
    questions"): at most decide.max_questions (4) in one message, deal-breakers first, the rest in the next; touch,
    graphics card and screen size asked once, then DEC-117's default rather than a second ask. Invented messages."""
    import re as _re

    c = Chat(tmp_path, fewer=True)
    c.says("offer", 0, "Lenovo laptop i5 8th 8/256 20 pcs 15k", [item(outcome="incomplete", condition=None,
           missing="condition, working, gst_terms, touch, gpu_gb, screen_in")])
    first = c.step(2)[-1]["text"]
    assert 1 <= len(_re.findall(r"(?m)^\d+\. ", first)) <= 4, first
    d = Chat(tmp_path / "once", fewer=True)
    d.says("offer", 0, "Dell 5490 i5 8th 8/256 20 pcs 19k cash as is", [item(outcome="incomplete", missing="touch")])
    assert _asks_for("touch", d.step(1)[-1]["text"])
    d.sent(1)
    d.says("other", 3, "sir payment kab hoga", [{"item_index": None, "intent": "other", "outcome": "not_an_offer",
                                                "tab": "Offers Log"}])
    d.says("again", 40, "ok", [{"item_index": None, "intent": "other", "outcome": "not_an_offer", "tab": "Offers Log"}])
    later = d.step(42)
    assert sum(_asks_for("touch", r["text"]) for r in later) == 1, [r["text"] for r in later]  # never a second time


IST_TZ = timezone(timedelta(hours=5, minutes=30))


def _nudges(c, minute):
    return [r for r in c.step(minute) if r["action"] == "nudge"]


def test_a_stalled_chat_gets_one_nudge_quoting_our_question(tmp_path):
    """DEC-218 (NJT, 21 Nov: "don't let the conversation get killed ... after an hour you do like just reinitiate"):
    the trader silent an hour after our question hears one "Sir, any update on this?", quoting it; never a second in
    that silence; nothing before the hour, nor once they have written. Invented messages."""
    c = Chat(tmp_path, start=datetime(2026, 11, 30, 10, 0, tzinfo=IST_TZ))
    c.says("offer", 0, "Dell 5490 i5 8th 8/256 20 pcs 19k cash", [item(outcome="incomplete", missing="condition")])
    asked = c.step(2)[-1]
    c.sent(2)
    assert not _nudges(c, 40)
    nudge = _nudges(c, 65)
    assert len(nudge) == 1 and nudge[0]["text"] in replies.NUDGE["en"] + replies.NUDGE["hi"], nudge
    assert nudge[0]["reply_to"] == f"wamid.{asked['reply_id']}", nudge  # quotes our question
    assert not problems(msg(nudge[0]["text"], "nudge", walk=None), ctx())
    c.sent(65)
    assert len(_nudges(c, 200)) == 1  # the same one: never a second in this silence
    d = Chat(tmp_path / "wrote", start=datetime(2026, 11, 30, 10, 0, tzinfo=IST_TZ))
    d.says("offer", 0, "Dell 5490 i5 8th 8/256 20 pcs 19k cash", [item(outcome="incomplete", missing="condition")])
    d.step(2)
    d.sent(2)
    d.says("other", 10, "sir payment kab hoga", _not_an_offer())
    assert not _nudges(d, 75)  # they wrote after it: re-asking covers that (DEC-078)


@pytest.mark.parametrize("when, buyer_at", [
    ("day", 20),    # a buyer wrote after our question (the pause over by then)
    ("day", -60),  # a buyer wrote within guardrails.buyer_active_hours (3 h) of now, before it
    ("night", None),  # 22:00: the morning's first pass looks again
])
def test_no_nudge_in_a_chat_a_buyer_is_in_or_at_night(tmp_path, when, buyer_at):
    """DEC-218, with DEC-184 and DEC-185 (25-27 Nov: the agent asked about offers buyers were negotiating once the
    1-hour pause ended, and answered traders over buyers): no nudge in a chat a buyer wrote in since our message, or
    within buyer_active_hours; none at night. Invented messages."""
    from purchase_agent.core.message import Message
    start = datetime(2026, 11, 30, 22 if when == "night" else 11, 0, tzinfo=IST_TZ)
    c = Chat(tmp_path, start=start)
    c.says("offer", 0, "Dell 5490 i5 8th 8/256 20 pcs 19k cash", [item(outcome="incomplete", missing="condition")])
    c.step(2)
    c.sent(2)
    if buyer_at is not None:
        c.store.add_message(Message(message_id="b1", source="live", chat_id=c.chat, chat_name="t", sender="NJT",
                                    sender_role="staff", direction="echo", sent_at=start + timedelta(minutes=buyer_at),
                                    text="ok sir", msg_type="text"))
    assert not _nudges(c, 90), when


def test_an_evening_question_is_nudged_in_the_morning_before_a_person(tmp_path):
    """DEC-222 (the 29 Nov dry run: a question at 20:30 timed out at 08:30 and went to a person, its nudge held by the
    night, DEC-178, never sent): the timeout waits for the morning's nudge, and the offer goes to a person only
    conversation.nudge_handover_hours after it, if nothing comes back. Invented messages."""
    c = Chat(tmp_path, start=datetime(2026, 11, 30, 20, 30, tzinfo=IST_TZ))
    c.says("offer", 0, "Dell 5490 i5 8th 8/256 20 pcs 19k cash", [item(outcome="incomplete", missing="condition")])
    c.step(2)
    c.sent(2)
    assert not _nudges(c, 70)  # 21:40: the night holds it
    morning = c.step(725)  # 08:35, past ask_timeout_hours (12)
    assert [r["action"] for r in morning] == ["ask_missing", "nudge"], morning
    assert [(o["status"], o["state"]["waiting"]) for o in c.store.offers(c.chat)] == [("open", "ask")]
    c.sent(725)
    c.step(725 + 3 * 60)  # 11:35: still within the 4 hours after the nudge
    assert [(o["status"], o["state"]["waiting"]) for o in c.store.offers(c.chat)] == [("open", "ask")]
    c.step(725 + 4 * 60 + 1)  # 12:36: nothing back
    ended = c.store.offers(c.chat, ("open", "escalated", "closed", "lost", "winning_pending_confirmation"))
    assert [(o["status"], o["record"]["outcome"]) for o in ended] == [("escalated", "unclear_after_ask")], ended


def test_the_model_is_asked_once_when_the_offer_names_none(tmp_path):
    """DEC-210 (28 Nov: "asking for models should only come if they did not list models, and it should only
    be once"): an offer the pipeline marks as naming no model (which_model, while the ERP prices) is asked "Which model
    is it, sir?" in the first message, with the deal-breakers; not answered, it is never asked again and the offer goes
    on, priced on the engine (DEC-117's step, the pipeline's model_not_given). Invented messages."""
    c = Chat(tmp_path, fewer=True)
    given_up = []

    def assume(r, fields):  # as the pipeline prices it once the model is given up (Pipeline.assumed)
        given_up.append(fields)
        left = [f for f in (r.get("missing") or "").split(", ") if f and f not in fields]
        return {**r, "missing": ", ".join(left), "outcome": "incomplete" if left else "above_band",
                "flags": "model_not_given"}

    c.talk.assume = assume
    c.says("offer", 0, "Dell i5 8th 8/256 20 pcs 15k cash as is", [item(outcome="incomplete", missing="which_model")])
    first = c.step(2)[-1]["text"]
    assert any(q in first for q in replies.QUESTIONS["which_model"]["en"] + replies.QUESTIONS["which_model"]["hi"]), first
    c.sent(2)
    c.says("other", 3, "ok sir", [{"item_index": None, "intent": "other", "outcome": "not_an_offer", "tab": "Offers Log"}])
    later = c.step(60 * 13)  # past decide.ask_timeout_hours
    asked = [r for r in c.store.outgoing(EVERY_SEND, c.chat)
             if any(q in r["text"] for q in replies.QUESTIONS["which_model"]["en"])]
    assert len(asked) == 1, [r["text"] for r in c.store.outgoing(EVERY_SEND, c.chat)]
    assert given_up and "which_model" in given_up[0] and not any(o["status"] == "escalated" for o in c.store.offers(c.chat)), later
    named = Chat(tmp_path / "named", fewer=True)
    named.says("offer", 0, "Dell 5490 i5 8th 8/256 20 pcs 15k cash as is", [item(outcome="incomplete", missing="touch")])
    assert not any(q in r["text"] for r in named.step(2) for q in replies.QUESTIONS["which_model"]["en"])


def test_a_single_old_i3_hears_we_dont_buy_them(tmp_path):
    """DEC-201, DEC-210: a single i3 of 5th gen or older (the pipeline's not_bought) hears "Sorry sir, we don't buy i3
    5th gen and older.", once; nothing else is asked or countered. Invented messages."""
    c = Chat(tmp_path)
    c.says("offer", 0, "Dell 3440 i3 4th 4/500 10 pcs 4k", [item(outcome="not_bought", tab="Offers Log", missing="")])
    out = c.step(2)
    said = [r["text"] for r in out]
    assert sum(t in replies.NOT_BOUGHT["en"] + replies.NOT_BOUGHT["hi"] for t in said) == 1, said
    assert not any(r["action"] in ("ask_missing", "counter_at_target") for r in out), out
    assert not problems(msg(said[0], "not_bought", walk=None), ctx())


@pytest.mark.parametrize("text, shared", [
    ("Already shared with your team sir", True), ("sir details sent in the group", True),
    ("group me bhej diya hai", True), ("aapke team ko bhej diya", True), ("I already shared with your purchase team", True),
    ("shared the photos", False), ("I sent the list", False), ("send me your requirements", False),
])
def test_already_shared_with_the_team_is_noted_and_a_persons(tmp_path, text, shared):
    """DEC-211 (19 Nov: the trader had sent the details to NJT's staff in a group; the agent asked everything from
    scratch): "already shared with your team" or "in the group" hears "Noted sir, our team will check and get back to
    you.", the chat's open offers go to a person (nothing asked again) and Trader Questions gets a row. Invented messages."""
    assert bool(replies.SHARED_ALREADY.search(text)) == shared, text
    if not shared:
        return
    c = Chat(tmp_path)
    c.says("offer", 0, "Dell 5490 i5 8th 20 pcs", [asking("price")])
    c.says("shared", 1, text, [{"item_index": None, "intent": "other", "outcome": "not_an_offer", "tab": "Offers Log"}])
    out = c.step(3)
    said = [r["text"] for r in out]
    assert any(t in replies.SHARED_REPLY["en"] + replies.SHARED_REPLY["hi"] for t in said), said
    assert not any(r["action"] == "ask_missing" for r in out), out
    assert any(a["kind"] == "already_shared" for a in c.store.asks(c.chat, ("needs_reply",))), "no Trader Questions row"
    assert not c.store.offers(c.chat, ("open",))


def test_a_price_above_our_band_first_hears_it_is_high(tmp_path):
    """DEC-156 (NJT's feedback, 21 Nov; 18-27 Nov no counter reached a trader: each waited for a buyer's tick): a price
    above our band first hears "Your price is high sir, please share your best price.", on its own (no number), once
    per offer; their answer is judged as any new price, and still above the band the ladder goes on (DEC-083).
    Invented messages."""
    c = Chat(tmp_path, price_high=True)
    c.says("offer", 0, "Dell 5490 i5 8th 8/256 20 pcs 19k cash", [item()])
    first = c.step(2)
    assert [(r["action"], r["mode"]) for r in first] == [("price_high", "auto")], first
    assert any(first[0]["text"].startswith(t) for t in replies.PRICE_HIGH["en"] + replies.PRICE_HIGH["hi"]), first[0]["text"]
    assert not problems(msg(first[0]["text"], "price_high", walk=None), ctx())
    c.sent(2)
    c.says("rev", 5, "18.5k last", [item("price_revision", their_price_inr=18500.0, ratio=1.15,
                                         extracted={**item()["extracted"], "price_text": "18.5k"})])
    actions = [r["action"] for r in c.step(7)]
    assert "counter_at_target" in actions and actions.count("price_high") == 1, actions


def test_a_detail_sent_just_before_the_offer_is_its(tmp_path):
    """DEC-189 (25 Nov: the grade came two minutes before the offer, on its own, and was asked again): a detail naming
    no item (here the grade), sent within conversation.loose_detail_minutes before an offer, is that offer's; what
    the offer states wins. Invented messages."""
    c = Chat(tmp_path)

    def carry(m, r, before):  # as the pipeline lays a reading over another (DEC-060), priced again
        cond = r.get("condition") or before.get("condition")
        missing = [f for f in (r.get("missing") or "").split(", ") if f and not (f == "condition" and cond)]
        return {**r, "condition": cond, "missing": ", ".join(missing), "outcome": "incomplete" if missing else "above_band"}

    c.talk.carry = carry
    c.says("grade", 0, "A grade", [item(item="", outcome="needs_human", tab="Escalations", missing="device_type, brand, price", condition="grade_a",
                                        extracted={"brand": None, "model_raw": None, "price_text": None})])
    c.says("offer", 2, "Dell 5430 i5 12th 20 pcs 24k", [item(outcome="incomplete", missing="condition, working",
                                                             condition=None)])
    now = c.store.offers(c.chat, ("open",))[-1]["record"]
    assert now["condition"] == "grade_a" and "detail_from_previous_message" in now["flags"], now
    assert not any(_asks_for("condition+working", r["text"]) or _asks_for("condition", r["text"]) for r in c.step(3)),         c.store.outgoing(EVERY_SEND, c.chat)


def test_a_new_offer_in_a_chat_a_buyer_is_handling_is_theirs(tmp_path):
    """DEC-185 (25-26 Nov: three times the agent asked about an offer a buyer was negotiating, once its 1-hour pause
    ended): a new offer within guardrails.buyer_active_hours (3) of a buyer's last message in the chat is the buyer's,
    with no question from the agent; later on, the agent takes offers again. Invented messages."""
    from purchase_agent.core.message import Message

    c = Chat(tmp_path)
    echo = Message(message_id="b1", source="live", chat_id=c.chat, chat_name="t", sender="business app", sender_role="staff",
                   direction="echo", sent_at=c.start, text="Sir share best price, high", msg_type="text")
    c.store.add_message(echo)
    c.talk.on_echo(echo, c.start)
    c.says("o1", 90, "Dell 5491 i5 8th 8/256 15 pcs 17.5k cash", [item(outcome="incomplete", missing="condition", condition=None)])
    assert [o["status"] for o in c.store.offers(c.chat, ("open", "human_handling"))] == ["human_handling"]
    assert not [r for r in c.step(92) if r["action"] in ("ask_missing", "counter_at_target")]  # the 1-hour pause is over
    c.says("o2", 300, "Dell 7490 i5 8th 8/256 10 pcs 19k cash", [item(item="Dell 7490 i5-8 8/256",
           extracted={**item()["extracted"], "model_raw": "7490"}, outcome="incomplete", missing="condition", condition=None)])
    assert "open" in [o["status"] for o in c.store.offers(c.chat, ("open",))]  # 5 hours on: the agent's again


def test_an_answer_keeps_an_offer_a_buyer_is_handling_theirs(tmp_path):
    """9 Dec (DEC-185 undone by an answer): a trader answered an offer a buyer was handling, the offer went back to
    the agent and it asked RAM and storage: the check read the offer's status after marking it replaced. An answer
    keeps a buyer's offer the buyer's, with no question or counter from the agent. Invented messages."""
    from purchase_agent.core.message import Message

    c = Chat(tmp_path)
    echo = Message(message_id="b1", source="live", chat_id=c.chat, chat_name="t", sender="business app", sender_role="staff",
                   direction="echo", sent_at=c.start, text="Sir any i5 8th tiny?", msg_type="text")
    c.store.add_message(echo)
    c.talk.on_echo(echo, c.start)
    c.says("o1", 20, "Dell 5490 i5 8th 20 pcs 19k", [item(outcome="incomplete", missing="condition", condition=None)])
    c.says("a1", 110, "all as is", [item("details_answer", flags="references_previous")])  # the 1-hour pause is over
    assert [o["status"] for o in c.store.offers(c.chat, ("open", "human_handling"))] == ["human_handling"]
    assert not [r for r in c.step(112) if r["action"] in ("ask_missing", "counter_at_target", "price_high")]


def test_a_counter_names_its_item_when_the_message_it_quotes_holds_others(tmp_path):
    """DEC-238 (9 Dec: "0.3k/pc ... for this" quoted a four-line offer; the trader and NJT read it as the first
    line's price, and the buyer who ticked it saw neither the item nor the trader's price): a counter quoting a
    message with other items names its own; one alone needs no name. The Approve Replies note gives the item, their
    price and our target. Below 1,000 a price is in rupees ("Rs 300"), which the guardrails read as 300, never 300k.
    Invented messages."""
    c = Chat(tmp_path)
    hp = {**item()["extracted"], "brand": "HP", "model_raw": "840 G5"}
    c.says("o1", 0, "Dell 5490 i5 8th 20 pcs 19k\nHP 840 G5 i5 8th 10 pcs 15k",
           [item(), item(item_index=2, item=OTHER["item"], extracted=hp, outcome="needs_human", tab="Escalations")])
    [row] = [r for r in c.step(1) if r["action"] == "counter_at_target"]
    name = replies.label(item())
    assert row["text"].endswith(f"\n- {name}") and row["reply_to"] == "o1", row["text"]
    assert row["mode"] == "auto" or f"{name}: their price 19k, 20 pcs, our cash target 16k" in row["detail"], row["detail"]
    assert "\n- " not in COUNTER  # one item alone: the quoted message is it
    assert replies.shorthand(300) == "Rs 300" and replies.shorthand(17500) == "17.5k" and replies.shorthand(9850) == "9,850"
    assert prices("We can offer Rs 300/pc cash for this, subject to confirmation.", set()) == [300.0]


def test_counters_name_items_as_the_trader_did_in_their_order_and_terms(tmp_path):
    """DEC-240 (9 Dec: our price per model, as the trader listed them): a counter's lines name each item in the trader's
    own words from the line that offered it (cut before their quantity, price and terms; the grade added when they
    didn't say it), in the order they
    offered them; GST included is "taxpaid" for a trader who writes "tp" or "tax paid", "incl. GST" otherwise. At
    send, the guardrails find each line's item by those words: no price is read as above its walk-away. A line
    with no model or brand of its item in it keeps our label. Invented messages."""
    c = Chat(tmp_path)
    hp = {**item()["extracted"], "brand": "HP", "model_raw": "840 G5", "price_text": "17k tp", "gst_terms": "incl_gst",
          "raw_span": "HP 840 G5 i5 8th 8/256 10pcs 17k tp"}
    dell = {**item()["extracted"], "price_text": "19k tp", "gst_terms": "incl_gst", "raw_span": "Dell 5490 i5 8th 8/256 20 pcs 19k tp"}
    c.says("o1", 0, "HP 840 G5 i5 8th 8/256 10pcs 17k tp\nDell 5490 i5 8th 8/256 20 pcs 19k tp",
           [item(item_index=2, gst_terms="incl_gst", extracted=dell),  # handed over out of order: the order is theirs
            item(item_index=1, item=OTHER["item"], target_inr=14000.0, their_price_inr=17000.0, ratio=1.21, qty=10,
                 gst_terms="incl_gst", extracted=hp)])
    [row] = [r for r in c.step(1) if r["action"] == "counter_at_target"]
    lines = row["text"].splitlines()[1:]
    assert [x.split(": ")[0] for x in lines] == ["HP 840 G5 i5 8th 8/256 As Is", "Dell 5490 i5 8th 8/256 As Is"], row["text"]
    assert all(x.endswith("/pc taxpaid") for x in lines), row["text"]
    c.talk.send(row, row["text"], c.start + timedelta(minutes=2))
    after = next(r for r in c.store.outgoing(EVERY_SEND, c.chat) if r["reply_id"] == row["reply_id"])
    assert after["status"] == "blocked" and "switched off" in after["detail"], after  # the test's kill switch, only
    assert "most we can pay" not in after["detail"] and "highest price" not in after["detail"], after
    assert replies.gst_words({"gst_terms": "incl_gst"}) == " incl. GST"  # a trader who writes "incl gst", or neither
    assert replies.SAYS_TAX_PAID.search("4050 tp") and replies.SAYS_TAX_PAID.search("rate is tax paid")
    assert not replies.SAYS_TAX_PAID.search("tpm module") and replies.SAYS_INCL_GST.search("17.5 incl gst")
    assert replies.said_as("i5 8th 8/256 19k", {"extracted": {"brand": "Dell", "model_raw": "5490"}}) is None


def test_a_question_for_one_item_holds_no_other_items_counter(tmp_path):
    """DEC-240 (9 Dec: "no waiting"): an item at questions holds no other item's counter: it goes in the same pass.
    The question names its item, as the trader wrote it, since the message it quotes holds another (DEC-243).
    The trader's details answer that names no item ("8 256") is the asked item's, not the countered one's, though
    the counter went last. Invented messages."""
    c = Chat(tmp_path)
    hp = {**item()["extracted"], "brand": "HP", "model_raw": "840 G5", "raw_span": "HP 840 G5 i5 8th 10pcs 17k"}
    c.says("o1", 0, "Dell 5490 i5 8th 8/256 20 pcs 19k\nHP 840 G5 i5 8th 10pcs 17k",
           [item(), item(item_index=2, item=OTHER["item"], outcome="incomplete", missing="ram_gb, storage_gb",
                         their_price_inr=17000.0, ratio=None, extracted=hp)])
    rows = c.step(1)
    assert {"ask_missing", "counter_at_target"} <= {r["action"] for r in rows}
    [ask] = [r for r in rows if r["action"] == "ask_missing"]
    assert ask["text"].startswith("A few details please:\n- HP 840 G5 i5 8th") and ask["reply_to"] == "o1", ask["text"]
    c.sent(1)
    for row in [r for r in rows if r["action"] == "counter_at_target" and r["mode"] != "auto"]:  # as if ticked
        c.talk._sent(row, row["text"], f"wamid.{row['reply_id']}", c.start + timedelta(minutes=2))
    answer = {k: None for k in item()["extracted"]} | {"ram_gb": 8, "storage_gb": 256}
    c.says("a1", 3, "8 256", [{"item_index": 1, "intent": "details_answer", "extracted": answer, "outcome": "incomplete",
                               "tab": "Offers Log", "flags": "", "missing": ""}])
    [taken] = [r for r in c.taken if r.get("intent") == "details_answer" or r.get("thread_id")]
    assert taken.get("thread_id") == "o1-2", taken  # the HP, asked for its RAM and storage


def test_an_faq_row_answers_in_njts_own_words(tmp_path):
    """26 Nov, the FAQ tab: the model only picks the row; the agent drafts NJT's answer word for word for a buyer's
    tick (autonomy.faq_reply approve), times like "10 am" being no price. An answer the guardrails stop (it says
    "payment") goes to a person saying why, never to the trader; no row: as before (a person)."""
    c = Chat(tmp_path)
    c.talk.faqs = [{"question": "What are your working hours?", "answer": "We work 10 am to 7 pm, Monday to Saturday.",
                    "answer_hinglish": "", "active": "TRUE"},
                   {"question": "When do you pay?", "answer": "Payment within 2 days of pickup.", "active": "TRUE"}]
    picks, asked = iter([0, 1, None]), []
    c.talk.faq_picker = lambda m, summary, questions: asked.append(questions) or next(picks)
    c.says("q1", 0, "office timing kya hai?", asks=("other",))
    [faq] = [r for r in c.step(2) if r["action"] == "faq_reply"]
    # DEC-203 (28 Nov): on its own (autonomy.faq_reply auto); here only the test's kill switch holds it, never its words
    assert (faq["text"], faq["mode"]) == ("We work 10 am to 7 pm, Monday to Saturday.", "auto"), faq
    assert faq["status"] == "sent" or "sending is switched off" in (faq["detail"] or ""), faq
    assert asked[0] == ["What are your working hours?", "When do you pay?"]
    c.says("q2", 5, "payment kab karoge?", asks=("payment_pickup_po",))
    assert not [r for r in c.step(7) if r["action"] == "faq_reply" and r["reply_to"] == "q2"]
    stopped = next(a for a in c.store.asks(c.chat, ("needs_reply",)) if a["message_id"] == "q2")
    assert "can't go" in stopped["action"] and "payment" in stopped["action"], stopped
    c.says("q3", 10, "aapke paas godown hai?", asks=("other",))
    c.step(12)
    assert next(a for a in c.store.asks(c.chat, ("needs_reply",)) if a["message_id"] == "q3")  # no row: a person


def test_requirement_messages_one_deal_at_a_time_relevant_only_at_their_time(tmp_path, monkeypatch):
    """DEC-163 (NJT agreed, 25 Nov): no list while an offer of the trader's is under way (a message about it in the
    last 48 hours); only what's relevant (memory: not dealt in, or none this week, covering the whole line); at the
    hour the trader usually writes once they have written on 3 days, 10:00 until then, never in quiet hours (21:00 to
    08:00: then at 08:00). Invented numbers and requirements."""
    from types import SimpleNamespace

    from purchase_agent.core.message import Message
    from purchase_agent.njt import conversation, pushes as P
    from purchase_agent.njt.demand import Requirement
    from purchase_agent.njt.vocabulary import Cpu

    def req(i, group, brands, gens=(), models=()):
        return Requirement(req_id=i, type="replenishment", device="desktop" if group == "desktop" else "laptop",
                           brands=frozenset(brands), processors=tuple(Cpu("intel", "i5", g) for g in gens),
                           models=frozenset(models), group=group, qty=10)

    dell, hp = req("1", "laptop", {"dell"}, (8, 10)), req("2", "laptop", {"hp"}, (8,), {"840g5"})
    reqs = [dell, hp, req("3", "mac", {"apple"}), req("4", "desktop", {"dell"}, (7,))]

    def kept(*facts):
        return [r.req_id for r in reqs if not P.left_out(r, [{"kind": k, "subject": s, "value": v} for k, s, v in facts])]

    assert kept(("deals", "mac", "not_in")) == ["1", "2", "4"]
    assert kept(("stock", "8th gen", "none")) == ["1", "3", "4"]  # "i5 8th/10th" stays: the 10th isn't covered
    assert kept(("stock", "HP 840 G5", "none"), ("stock", "5420", "none")) == ["1", "3", "4"]
    assert kept(("deals", "dell", "only")) == ["1", "4"]
    assert kept(("deals", "laptop", "only")) == ["1", "2"]
    assert kept(("stock", "7th gen", "none"), ("stock", "graphics card", "none")) == ["1", "2", "3"]  # words not understood: kept

    class Channel:
        def __init__(self):
            self.sent = []

        def send_template(self, to, template, language, placeholders, client_id=None):
            self.sent.append(to)
            return f"wamid.out-{len(self.sent)}"

        def send_text(self, to, text, client_id=None, reply_to=None):
            self.sent.append(to)
            return f"wamid.out-{len(self.sent)}"

    monkeypatch.setattr(conversation, "get_secrets", lambda: SimpleNamespace(agent_sending_enabled=True))
    who = {"held": "919800000011", "late": "919800000012", "night": "919800000013", "new": "919800000014"}
    c = Chat(tmp_path)
    c.s = c.s.model_copy(update={"pushes": {**c.s.pushes, "enabled": True, "every_days": 1},
                                 "channel": {**c.s.channel, "allowed_test_recipients": [f"+{n}" for n in who.values()]}})
    c.talk.s, c.talk.sending_enabled = c.s, True
    c.talk.traders = {n: {**ENABLED, "name": "Invented Trader", "phone": f"+{n}"} for n in who.values()}
    ist = timezone(timedelta(hours=5, minutes=30))
    day = datetime(2026, 12, 1, 0, 5, tzinfo=ist)  # a Tuesday
    for d in (3, 2, 1):  # "late" wrote at 15:20 and "night" at 23:10 on the three days before (kept in UTC, as Meta's)
        for name, hh, mm in (("late", 15, 20), ("night", 23, 10)):
            at = (day - timedelta(days=d)).replace(hour=hh, minute=mm).astimezone(timezone.utc)
            c.store.add_message(Message(message_id=f"{name}{d}", source="live", chat_id=who[name], chat_name="t",
                                        sender="Trader", sender_role="trader", direction="inbound", sent_at=at,
                                        text="ok", msg_type="text"))
    c.store.save_offer("o1", who["held"], "t1", "open", {"sent_at": (day.replace(hour=10) - timedelta(hours=20)).isoformat()},
                       {"since": None})  # an offer of theirs discussed yesterday afternoon
    c.store.add_memory_fact({"fact_id": "f1", "trader_key": who["late"], "kind": "stock", "subject": "HP 840 G5",
                             "value": "none", "said_at": "2026-11-30T15:20:00+05:30", "origin": "trader",
                             "expires_at": "2026-12-07T15:20:00+05:30", "created_at": "2026-11-30T16:00:00+05:30"})
    channel, demand = Channel(), SimpleNamespace(active=[dell, hp])
    pushes, sent_at = P.Pushes(c.s, c.store, channel, c.talk), {}

    def run_day(start):
        for h in range(24):
            channel.sent.clear()
            pushes.scheduled(demand, start.replace(hour=h))
            sent_at.update({to.lstrip("+"): h for to in channel.sent})

    run_day(day)
    assert sent_at == {who["new"]: 10, who["late"]: 15, who["night"]: 8}, sent_at  # "held" waits for its deal
    assert pushes.counts.get("requirement message held: an offer under way (DEC-163)") == 1, pushes.counts
    assert [p["req_ids"] for p in c.store.pushes("chat_id = ?", (who["late"],))] == [["1"]]  # no 840 G5 this week
    sent_at.clear()
    run_day(day + timedelta(days=1))  # 44 hours after the offer was discussed: still held
    assert who["held"] not in sent_at, sent_at
    run_day(day + timedelta(days=2))  # 68 hours: gone quiet, the list goes
    assert sent_at.get(who["held"]) == 10, sent_at


@pytest.mark.parametrize("first, text, price, asked", [
    ("facts", "HP 840 G7 i5 10th 600 pcs available, display checking", None, ["rate", "gst", "location", "full_lot", "photos"]),
    ("facts", "HP 840 G7 i5 10th 600 pcs 14.5k with gst bill, full lot only", 14500.0, ["location", "photos"]),  # DEC-188: photos too
    ("collect", "HP 840 G7 i5 10th 600 pcs available, display checking", None, None),
], ids=["no price", "price and terms given", "asked first as before"])
def test_a_large_lot_goes_to_a_buyer_at_once_with_one_message_for_its_facts(tmp_path, first, text, price, asked):
    """DEC-143 (18 Nov): offers of hundreds of units, sold as seen, got three rounds of per-model questions (screen,
    touch, graphics card) before reaching a buyer as large lots (DEC-118 asked first). A text offer over the large-lot
    size goes to a buyer at once; the trader hears one message: "Noted sir" and the lot's facts it didn't give (the
    rate when none, cash or GST bill, where the material is, full lot or part), never a model's specs.
    decide.large_lot_first collect keeps DEC-118's way."""
    from purchase_agent.njt.replies import LOT_FACTS, OFFER_HOLD

    c = Chat(tmp_path)
    c.s = c.s.model_copy(update={"decide": {**c.s.decide, "large_lot_first": first}})
    c.talk.s = c.s
    big = item(outcome="large_lot", tab="Escalations", qty=600, their_price_inr=price, missing="screen_in, touch, gpu_gb",
               extracted={**item()["extracted"], "brand": "HP", "model_raw": "840 G7",
                          "price_text": "14.5k" if price else None, "gst_terms": "plus_gst" if price else "unknown"})
    c.says("lot", 0, text, [big])
    out = c.step(1)
    if asked is None:
        assert [r["action"] for r in out] == ["ask_missing"] and c.offer()["status"] == "open", out
        return
    assert c.offer()["status"] == "escalated"
    [hold] = out
    assert (hold["action"], hold["reply_to"]) == ("offer_hold", "lot"), hold
    assert hold["text"].startswith(OFFER_HOLD["en"][0]), hold["text"]
    assert [f for f in LOT_FACTS if LOT_FACTS[f]["en"] in hold["text"]] == asked, hold["text"]
    assert not any(q in hold["text"] for q in ("Screen size", "touch", "graphics")), hold["text"]
    assert not problems(msg(hold["text"], "offer_hold", walk=None), ctx())


@pytest.mark.parametrize("text, asks, words", [
    ("how did you get my number", None, "number"), ("who gave this no to u", None, "number"),
    ("from where you got my number", None, "number"), ("bhai mera number kisne diya", None, "number"),
    ("pehle ye batao", [{"kind": "other", "summary": "asks who shared their phone number"}], "number"),
    ("who is this?", None, "who"),
])
def test_how_did_you_get_my_number_hears_where_it_came_from(tmp_path, text, asks, words):
    """DEC-161 (23 Nov: "who gave this number to you?" went to a person and nobody answered; NJT asked for NewJaisa
    Technologies, Bangalore to be named): asked how we got their number, in English, Hinglish or words only the
    reading's summary knows, the trader hears who we are and where the number came from; asked who we are, who we
    are. Fixed words, sent on their own, passing the guardrails; nothing left for a person. Invented phrasings."""
    c = Chat(tmp_path)
    c.says("m", 0, text, [{**_not_an_offer()[0], "asks": asks}] if asks else _not_an_offer(), asks=() if asks else ("other",))
    out = [r for r in c.step(2) if r["action"] != "greeting"]
    assert [r["action"] for r in out] == ["who_reply"], out
    expected = replies.NUMBER_REPLY if words == "number" else replies.WHO_REPLY
    assert out[0]["text"] in (expected["en"][0], expected["hi"][0]), out[0]["text"]
    assert "NewJaisa Technologies, Bangalore" in out[0]["text"]
    assert not problems(msg(out[0]["text"], "who_reply", walk=None), ctx()), out[0]["text"]
    assert not c.store.asks(c.chat, ("open", "needs_reply"))


@pytest.mark.parametrize("text, asks, answered", [
    ("sir aapka email id kya hai", None, True), ("share your company details pls", None, True),
    ("email id?", None, True),
    ("pehle ye batao", [{"kind": "other", "summary": "asks for NJT's email ID to send the list"}], True),
    ("ok sir, list mail pe bhej diya", None, False), ("my email id is trader@example.com", None, False),
    ("for your info 40 pcs ready", None, False),
])
def test_asked_for_our_email_the_trader_hears_it(tmp_path, text, asks, answered):
    """DEC-175 (NJT's feedback, 26 Nov: share our email and details when asked): asked for our email or our
    details, in English, Hinglish or words only the reading's summary knows, the trader hears who we are and NJT's
    purchase email: fixed words, sent on their own, passing the guardrails, nothing left for a person. A trader
    saying they sent it by mail, or giving their own email, isn't asking for ours. Invented phrasings."""
    c = Chat(tmp_path)
    c.says("m", 0, text, [{**_not_an_offer()[0], "asks": asks}] if asks else _not_an_offer(), asks=() if asks else ("other",))
    out = [r for r in c.step(2) if r["action"] != "greeting"]
    if not answered:
        assert not any(replies.NJT_EMAIL in r["text"] for r in out), out
        return
    assert [r["action"] for r in out] == ["who_reply"], out
    assert out[0]["text"] in (replies.EMAIL_REPLY["en"][0], replies.EMAIL_REPLY["hi"][0]), out[0]["text"]
    assert replies.NJT_EMAIL in out[0]["text"] and "NewJaisa Technologies, Bangalore" in out[0]["text"]
    assert not problems(msg(out[0]["text"], "who_reply", walk=None), ctx()), out[0]["text"]
    assert not c.store.asks(c.chat, ("open", "needs_reply"))


def test_every_who_is_this_is_answered(tmp_path):
    """DEC-144 (18 Nov): every "who is this?" gets NJT's answer: asked again minutes later, it is answered again (no
    earlier answer covers it), and asked in words no fixed phrase knows, the reading's own summary of the question
    tells. Another question in the same message still gets its own answer."""
    c = Chat(tmp_path)
    c.says("q1", 0, "who is this?", _not_an_offer(), asks=("other",))
    assert [r["action"] for r in c.step(1)] == ["who_reply"]
    c.sent(1)
    c.says("q2", 3, "sir pehle batao aap kaun ho", _not_an_offer())
    out = c.step(4)
    assert [r["action"] for r in out] == ["who_reply", "who_reply"] and out[-1]["reply_to"] == "q2", out
    c.sent(4)
    asked = [{"kind": "other", "summary": "asks who is messaging them"},
             {"kind": "other", "summary": "asks where the stock should be delivered"}]
    c.says("q3", 20, "bhai ye msg kisne kiya, aur maal kahan bhejna hai", [{**_not_an_offer()[0], "asks": asked}])
    out = c.step(21)
    assert [r["reply_to"] for r in out if r["action"] == "who_reply"] == ["q1", "q2", "q3"], out
    left = c.store.asks(c.chat, ("open", "needs_reply", "replying"))
    assert [a["summary"] for a in left] == ["asks where the stock should be delivered"], left


def test_a_groups_list_is_text_only_in_its_own_words():
    """DEC-146 (19 Nov): Meta sends no interactive message to a group, so the list templates' quick-reply buttons
    would stop a group's requirement message outside its window. A group gets njt_group_list_<n>: text only, one
    numbered line each, in words and a footer of its own (Meta refuses a template whose body and footer repeat
    another's); its plain text in the window is the template's body word for word."""
    from purchase_agent.njt import templates

    def part(components, kind):
        return next((c["text"] for c in components if c["type"] == kind), None)

    for n in range(1, 8):
        group, dm = templates.TEMPLATES[f"njt_group_list_{n}"][1], templates.TEMPLATES[f"njt_requirement_list_{n}"][1]
        assert not [c for c in group if c["type"] == "BUTTONS"], group
        assert (part(group, "BODY"), part(group, "FOOTER")) != (part(dm, "BODY"), part(dm, "FOOTER"))
        assert part(group, "BODY") != part(dm, "BODY") and part(group, "FOOTER") != part(dm, "FOOTER")
        filled = re.sub(r"\{\{(\d+)\}\}", lambda m: f"<{m[1]}>", part(group, "BODY"))
        assert filled == replies.list_push("<1>", "<2>", [f"<{i}>" for i in range(3, n + 3)], group=True), filled


@pytest.mark.parametrize("outcome, says", [("large_lot", "offer_hold"), ("ask_njt", "handover_reply")])
def test_an_offer_the_agents_own_repricing_sends_to_a_person_is_told(tmp_path, outcome, says):
    """DEC-149 (19 Nov): a trader's answers left details unsettled, the agent assumed them (DEC-117) and priced the
    offer again; with the answer's "1000 pcs" it became a large lot and went to a person, and the trader heard
    nothing. Repricing that sends an offer to a person now tells the trader as any hand-over does: a large lot's
    facts message (DEC-143), anything else the closing message (DEC-118)."""
    c = Chat(tmp_path)
    c.s = c.s.model_copy(update={"decide": {**c.s.decide, "large_lot_first": "facts"}})
    c.talk.s = c.s

    def assume(record: dict, fields: list[str]) -> dict:
        return {**record, "status": "ask_njt" if outcome == "ask_njt" else "priced", "outcome": outcome,
                "tab": "Escalations", "missing": "", "qty": 1000, "flags": "touch_assumed, gpu_assumed"}

    c.talk.assume = assume
    keys = ["touch", "gpu_gb"]
    c.says("offer", 0, "HP 840 G7 i5 10th 8/256 16k", [item(outcome="incomplete", missing="touch, gpu_gb")])
    c.talk._save(c.offer(), waiting="ask", field=",".join(keys), asked=keys, ask_times={k: 2 for k in keys},
                 since=(c.start + timedelta(minutes=1)).isoformat())
    c.says("reply", 3, "a grade, plus gst")  # answers neither, the second time: assumed and priced again
    c.step(5)
    out = c.step(6)  # a large lot's facts message goes on the next pass
    assert c.offer()["status"] == "escalated"
    assert [r["action"] for r in out if r["action"] in ("offer_hold", "handover_reply")] == [says], out


@pytest.mark.parametrize("text, summary, out", [
    ("This isn't Ramesh's number, don't message me", "asks something", True), ("wrong number", "asks something", True),
    ("message mat karo", "asks something", True), ("not available", "asks something", False),
    ("do not have 5490 now", "asks something", False),
    ("pls dont share me these sir, you have the wrong person", "asks something", True),  # DEC-179
    ("sir pls ignore this", "asks to stop sending messages to this number", True),  # the reading's summary (DEC-179)
    ("stop asking robot questions", "asks NJT to stop sending automated questions", False),  # a complaint, not one
])
def test_asking_not_to_be_messaged_is_an_opt_out(tmp_path, text, summary, out):
    """DEC-150 (20 Nov): "this isn't X's number, don't message me" got an answer drafted for a buyer, which expired,
    and the person kept getting requirement messages. Asking not to be messaged, anywhere in a message, is an
    opt-out like STOP: the confirmation only, and no more requirement messages. DEC-179 (28 Nov: a trader who wrote
    that we had the wrong person kept getting them): more wordings, and the reading's own summary of the
    question; a complaint about the agent's questions isn't one. Invented phrasings."""
    from purchase_agent.core.message import Message
    from purchase_agent.njt.pushes import Pushes

    c = Chat(tmp_path, trader=dict(ENABLED))
    m = Message(message_id="m", source="live", chat_id=c.chat, chat_name="t", sender="Trader", sender_role="trader",
                direction="inbound", sent_at=c.start, text=text, msg_type="text")
    c.store.add_message(m)
    rows = [{"record_id": "m", "message_id": "m", "item_index": None, "intent": "other", "outcome": "not_an_offer",
             "tab": "Offers Log", "asks": [{"kind": "other", "summary": summary}]}]
    c.talk.take(m, Pushes(c.s, c.store, None, c.talk).on_message(m, rows, None, m.sent_at))
    c.step(2)
    actions = [r["action"] for r in c.store.outgoing(EVERY_SEND, c.chat)]
    assert ("opt_out_confirmation" in actions) == out, actions
    if out:
        assert actions == ["opt_out_confirmation"] and c.talk.traders[c.chat]["opted_in"] == "FALSE"


@pytest.mark.parametrize("device, words, asked", [
    ("laptop", "Dell 5490", {"paint", "display", "battery"}), ("aio", "HP 200 G4 all in one", {"paint", "display"}),
    ("desktop", "HP 600 G4 SFF", {"paint"}), ("desktop", "HP ProOne 400 AIO", {"paint", "display"}),
])
def test_the_grade_a_checks_ask_only_what_the_item_has(tmp_path, device, words, asked):
    """DEC-182 (20 Nov: an all-in-one's seller was asked about battery backup twice, an SFF desktop about screen marks):
    DEC-027's three checks for a Grade A offer, less what the item doesn't have: no battery on a desktop or an
    all-in-one, no screen on a desktop. Invented offers."""
    c = Chat(tmp_path)
    x = {**item()["extracted"], "device_type": device, "model_raw": words}
    c.says("offer", 0, f"{words} i5 8th 8/256 20 pcs 15k cash, grade A",
           [item(item=words, outcome="incomplete", missing="", condition="grade_a", extracted=x)])
    text = c.step(2)[-1]["text"]
    assert {k for k in ("paint", "display", "battery") if _asks_for(k, text)} == asked, text


def test_the_agents_own_messages_wait_for_the_morning(tmp_path):
    """DEC-178 (17 messages the agent started itself went 21:00-08:00, 18-27 Nov): at night a message the agent
    starts waits; answering a trader who just wrote goes as ever; the held one goes in the morning, while WhatsApp's
    24 hours last. Invented messages."""
    ist = timezone(timedelta(hours=5, minutes=30))
    c = Chat(tmp_path, start=datetime(2026, 11, 20, 20, 30, tzinfo=ist))
    c.says("offer", 0, "Dell 5490 i5 8th 8/256 20 pcs", [item(outcome="incomplete", missing="price", their_price_inr=None)])
    assert c.step(1)[-1]["status"] != "waiting"  # 20:31: daytime, an answer
    late = c.start + timedelta(hours=3)  # 23:30, the trader quiet for 3 hours: the agent's own message
    rid = c.talk._out(c.chat, [], "escalation_hold", None, "Sure sir, will check and get back to you.", late)
    assert c.store.outgoing_by_id(rid)["status"] == "waiting" and c.talk.counts.get(
        "held: night (the agent's own message waits for the morning)")
    c.says("hi", 240, "sir rate?", _not_an_offer())  # 00:30: they write; the answer goes at once
    awake = c.talk._out(c.chat, [], "escalation_hold", None, "Sure sir, will check and get back to you.",
                        c.start + timedelta(minutes=241))
    assert c.store.outgoing_by_id(awake)["status"] != "waiting"
    c.talk.drafts([], c.start + timedelta(hours=11, minutes=35))  # 08:05
    assert c.store.outgoing_by_id(rid)["status"] != "waiting"


def test_a_large_lots_facts_are_asked_once_and_never_what_it_said(tmp_path):
    """DEC-180 (23 Nov: a price "+ tax", then "Cash or with GST bill?"; 20-21 Nov the same facts asked twice): a large
    lot's message asks only what none of its messages gave ("+ tax" is GST terms), and a fact once asked isn't asked
    again when the trader writes about the lot again. Invented messages."""
    from purchase_agent.njt.replies import LOT_FACTS

    c = Chat(tmp_path)
    x = {**item()["extracted"], "brand": "HP", "model_raw": "840 G7", "price_text": "14k", "gst_terms": "unknown"}
    c.says("lot", 0, "HP 840 G7 i5 10th 600 pcs 14k + tax", [item(outcome="large_lot", tab="Escalations", qty=600,
                                                                 their_price_inr=14000.0, extracted=x)])
    [hold] = [r for r in c.step(2) if r["action"] == "offer_hold"]
    assert not any(LOT_FACTS["gst"][lang] in hold["text"] for lang in ("en", "hi")), hold["text"]  # "+ tax" said it
    assert LOT_FACTS["location"]["en"] in hold["text"], hold["text"]
    c.sent(2)
    c.says("again", 30, "HP 840 G7 600 pcs, all working", [item(outcome="large_lot", tab="Escalations", qty=600,
                                                                their_price_inr=14000.0, extracted=x)])
    again = [r for r in c.step(32) if r["action"] == "offer_hold"][1:]
    assert not any(LOT_FACTS[f]["en"] in r["text"] for r in again for f in LOT_FACTS), again  # asked once


def test_small_repeats_go_once(tmp_path):
    """28 Nov: "we don't need this right now" went twice when the trader said the item again; "Stock hai" read as
    unclear got "noted" and the models question. Each goes once. Invented messages."""
    c = Chat(tmp_path)
    unwanted = item(item="Dell 7430 i7 12th 16/256", outcome="not_in_demand", extracted={**item()["extracted"], "model_raw": "7430"})
    c.says("offer", 0, "Dell 7430 i7 12th 16/256 3 pcs 33k", [unwanted])
    c.step(2)
    c.sent(2)
    c.says("again", 40, "7430 is painted", [{**unwanted, "intent": "details_answer"}])
    told = [r for r in c.step(42) if r["action"] == "not_needed"]
    assert len(told) == 1, told
    d = Chat(tmp_path / "stock")
    d.says("stock", 0, "Stock hai", [{"item_index": None, "intent": "other", "outcome": "needs_human", "tab": "Escalations"}])
    assert [r["action"] for r in d.step(2)] == ["stock_reply"], d.store.outgoing(EVERY_SEND, d.chat)


@pytest.mark.parametrize("flag, reply", [("mail_sent", "MAIL_SENT_REPLY"), ("trader_email", "EMAIL_NOTED")])
def test_a_mail_mention_hears_its_own_words(tmp_path, flag, reply):
    """DEC-181 (28 Nov): a trader who sent something by email hears "Noted sir, will check the mail and get back to
    you."; one who wrote their email address, "Noted sir, thanks." (DEC-176 puts both on Escalations)."""
    c = Chat(tmp_path)
    c.says("m", 0, "mail kar diya sir" if flag == "mail_sent" else "trader@example.com",
           [{"item_index": None, "intent": "other", "outcome": "needs_human", "tab": "Escalations", "flags": flag}])
    out, texts = c.step(2), getattr(replies, reply)
    assert [r["action"] for r in out] == ["offer_hold"] and out[0]["text"] in texts["en"] + texts["hi"], out
    assert not problems(msg(out[0]["text"], "offer_hold", walk=None), ctx()), out[0]["text"]


def test_a_draft_waiting_for_a_buyer_has_the_trader_hear_noted_at_once_and_once(tmp_path):
    """DEC-177 (11 drafts waited for a buyer's tick 18-27 Nov and none got it; the holding reply came only when one
    expired, outside WhatsApp's 24 hours): the trader hears "will check" when the draft is made; if the draft then
    expires, no second holding reply."""
    from types import SimpleNamespace

    c = Chat(tmp_path)
    c.talk.drafter = lambda m, context: SimpleNamespace(parsed=SimpleNamespace(can_answer=True, text="We buy used laptops."))
    c.says("q", 0, "what do you buy?", _not_an_offer(), asks=("other",))
    assert [r["action"] for r in c.step(1)] == ["llm_reply", "escalation_hold"]
    c.talk.drafts([], c.start + timedelta(hours=25))  # never approved: expired
    c.step(25 * 60 + 1)
    holds = [r for r in c.store.outgoing(EVERY_SEND + ("expired",), c.chat) if r["action"] == "escalation_hold"]
    assert len(holds) == 1, holds  # expired ones too: none drafted again after the 24 hours (11 Dec)


def test_a_message_due_after_whatsapps_24_hours_is_not_drafted_again_and_again(tmp_path):
    """11 Dec: a Winning offer's check came due as the trader's 24 hours ran out. Drafted, it was blocked, expired, and
    drafted again at every pass (272 times in 45 minutes). Past the 24 hours nothing is drafted: a Winning offer stays
    Winning and its checks wait for the trader's next message; an open offer goes to a person, as an expired draft's
    did. Invented messages."""
    c = Chat(tmp_path)
    c.says("offer", 0, "Dell 5490 i5 8th 8/256 20 pcs 15k cash A grade",
           [item(outcome="at_or_below_target", tab="Winning", condition="grade_a", their_price_inr=15000.0, ratio=0.94)])
    late = 25 * 60  # the agent's first look at the chat comes after the 24 hours
    for minute in (late, late + 1, late + 2):
        c.talk.drafts([], c.start + timedelta(minutes=minute))
        c.step(minute)
    assert not c.store.outgoing(EVERY_SEND + ("expired",), c.chat), c.store.outgoing(EVERY_SEND + ("expired",), c.chat)
    assert c.offer()["status"] == "winning_pending_confirmation"
    c.says("ok", late + 5, "ok", _not_an_offer())  # the trader writes again: the 24 hours start over
    asks = [r for r in c.step(late + 6) if r["action"] == "grade_a_check"]
    assert len(asks) == 1 and _asks_for("battery", asks[0]["text"]), asks

    c2 = Chat(tmp_path / "open")
    c2.says("offer", 0, "Dell 5490 i5 8th 8/256 20 pcs", [item(outcome="incomplete", missing="price", their_price_inr=None)])
    c2.step(late)
    assert not c2.store.outgoing(EVERY_SEND + ("expired",), c2.chat)
    assert c2.offer()["status"] == "escalated", c2.offer()["status"]


def test_photos_sent_with_an_offer_go_on_its_row_and_a_burst_makes_one_row(tmp_path):
    """DEC-152 (19 Nov): photos and videos of the laptops (the agent doesn't read them) went to Escalations one row
    each, saying only "Photo or file: photo"; 7 of 8 came within 30 minutes of the trader's own offer. Sent within
    conversation.photo_offer_minutes after an offer, a photo goes on that offer's row (its link, photos_sent) with
    no row or holding reply of its own; photos with no offer around them make one row for the burst, saying what
    they are and what to do. Invented messages and links."""
    from purchase_agent.core.message import Message

    c = Chat(tmp_path)

    def says(mid, minute, rows, kind="text"):  # as the jobs do: what take() returns is saved
        m = Message(message_id=mid, source="live", chat_id=c.chat, chat_name="t", sender="Trader", sender_role="trader",
                    direction="inbound", sent_at=c.start + timedelta(minutes=minute), text="" if kind != "text" else "x",
                    msg_type="image" if kind != "text" else "text", attachment_kind=None if kind == "text" else kind)
        c.store.add_message(m)
        rows = [{**r, "message_id": mid, "record_id": f"{mid}-{n}", "sent_at": m.sent_at.isoformat()}
                for n, r in enumerate(rows, start=1)]
        out = c.talk.take(m, rows)
        c.store.save_records(out)
        return out

    def media(mid, kind="photo"):
        return [{"item_index": None, "intent": "other", "outcome": "attachment_linked", "tab": "Escalations",
                 "attachment_kind": kind, "media_ref": f"https://drive.example/{mid}",
                 "reason": "a photo, not a stock list (the reader saw: three laptops on a table)"}]

    says("offer", 0, [item(outcome="incomplete", missing="touch")])
    with_offer = says("p1", 2, media("p1"), "photo") + says("v1", 3, media("v1", "video"), "video")
    assert {r["tab"] for r in with_offer} == {"Offers Log"} and all(r["outcome"] == "details_added" for r in with_offer)
    offer = c.offer()["record"]
    assert offer["media_ref"] == "https://drive.example/p1 https://drive.example/v1" and "photos_sent" in offer["flags"]
    assert "offer" not in (c.store.holds_due().get(c.chat) or {})  # no "Noted sir" for each photo

    lone = says("p2", 60, media("p2"), "photo")[0]  # an hour later, no offer around it: a person
    assert lone["tab"] == "Escalations" and lone["reason"].endswith("then ask what they're offering"), lone["reason"]
    again = says("p3", 61, media("p3"), "photo")[0]  # the same burst: on p2's row
    assert (again["tab"], again["outcome"]) == ("Offers Log", "details_added")
    row = c.store.records_for("p2")[0]
    assert row["media_ref"] == "https://drive.example/p2 https://drive.example/p3" and row["reason"].startswith("2 photos"), row


@pytest.mark.parametrize("text, reply, kind", [
    ("please call me sir", "call_reply", "call_request"),
    ("I want to discuss with you sir", "call_reply", "call_request"),  # DEC-216
    ("sir aapse baat karni hai", "call_reply", "call_request"),
    ("ok sir talk to you later", None, None),  # a goodbye
    ("Stock nahi hai, 98222 33333 ispe message dalo", "referral_reply", "referral"),
    ("ok sir", None, None),
])
def test_a_call_request_or_another_number_goes_to_a_person(tmp_path, text, reply, kind):
    """DEC-153 (20 Nov chat review): "please call for details" and "no stock, message this other number" got
    nothing, and nobody was told. A call request hears "Sure sir, our team will call you." and a referral "Thanks
    sir, noted." (DEC-155: and that our messages to this number stop), each with a row on Trader Questions for a person (the number given in its summary); no reply in
    the agent's own words besides. Invented numbers."""
    c = Chat(tmp_path)
    c.says("m", 0, text, _not_an_offer(), asks=("other",) if kind else ())
    out = [r for r in c.step(2) if r["action"] != "greeting"]
    assert [r["action"] for r in out] == ([reply] if reply else []), out
    asks = c.store.asks(c.chat, ("open", "needs_reply", "replying"))
    if kind:
        assert [(a["kind"], a["status"]) for a in asks] == [(kind, "needs_reply")], asks
        assert kind != "referral" or "+91 98222 33333" in asks[0]["summary"]
    else:
        assert not asks


def test_another_number_to_message_stops_the_requirement_messages_to_this_one(tmp_path, monkeypatch):
    """DEC-155 (20 Nov: a trader asked for the messages on another number): a referral unticks opted_in for the
    trader's own number, with a dated note for the Traders tab; the trader hears that our messages here stop, and the
    Trader Questions row says so. Until the tab shows it, the daily list skips them anyway. Their own messages are
    still answered (agent_enabled stays). Invented numbers."""
    from types import SimpleNamespace

    from purchase_agent.njt import conversation
    from purchase_agent.njt.pushes import Pushes

    c = Chat(tmp_path, trader=dict(ENABLED))
    pushes = Pushes(c.s, c.store, None, c.talk)

    def listed():
        with monkeypatch.context() as mp:  # sending on only for this check: nothing is sent
            mp.setattr(conversation, "get_secrets", lambda: SimpleNamespace(agent_sending_enabled=True))
            mp.setattr(c.talk, "sending_enabled", True)
            return pushes.recipients(c.start)

    assert listed(), "a trader who gets the daily list"
    c.says("m", 0, "98222 33333 pe message dalo regular", _not_an_offer())
    out = [r for r in c.step(2) if r["action"] != "greeting"]
    assert [r["action"] for r in out] == ["referral_reply"], out
    assert out[0]["text"] in (replies.REFERRAL_REPLY["en"][0], replies.REFERRAL_REPLY["hi"][0]), out
    trader = c.talk.traders[c.chat]
    assert (trader["opted_in"], trader["agent_enabled"]) == ("FALSE", "TRUE"), trader
    (u,) = c.store.unsynced_trader_updates()
    assert (u["phone"], u["fields"]) == (c.chat, {"opted_in": False}) and "+91 98222 33333" in u["note"], u
    (a,) = c.store.asks(c.chat, ("needs_reply",))
    assert "stopped" in a["summary"] and "opted_in" in a["action"], a
    c.talk.traders = {c.chat: dict(ENABLED)}  # the Traders tab read again before the untick reached it
    assert not listed()

