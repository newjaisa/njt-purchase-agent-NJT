# NJT Purchase Agent: handover

For whoever runs or changes the agent: what it is, how it works, where everything is and how to run it. Updated 2 Dec 2026 for the code live on NJT's server that day (`pipeline_version` 0.108.1, 687 tests passing).

Installing, running and updating it on NJT's server is in `DEPLOYMENT.md`.

## 1. What it does

A WhatsApp purchase agent on NJT's purchase number (+91 76192 78001, on Meta's WhatsApp Cloud API directly, since 16 Nov 2026; buyers keep the same number in the WhatsApp Business app). For every trader who messages the number and is switched on in the sheet, it:
1. reads each message (text, and stock lists sent as PDF, Excel or CSV files or as pictures) and finds every item offered;
2. prices each item with NJT's ERP (its own price, through a pricing API inside the ERP) or, for what the ERP can't price, NJT's quotation model, and checks it against what NJT needs to buy;
3. asks for whatever is missing, the deal-breakers first and at most 4 questions in a message; after two asks it assumes NJT's agreed defaults and says so;
4. negotiates within NJT's limits: first a request for the trader's best price, then three counters, below target, at target, then above it;
5. quotes a stock list as one lot for the buyers, and sends the lot's offer to the trader once a buyer approves it;
6. records every offer in the Google Sheet as Winning, Lost or Escalated, with a reason;
7. remembers what each trader told us that matters later, and follows up on what they promised to send (section 2a);
8. sends NJT's requirements to each trader at most once in 3 days, at the hour they usually write, only what is relevant to them, and not while a deal with them is under way (section 2b).

It is assistive only. It never accepts an offer, never promises a payment, a purchase order or a delivery, and every price it sends is "subject to confirmation" and never above the walk-away. A buyer confirms every deal. Photos of devices and voice notes are stored and linked, not read; a picture of a stock list is read like a file.

## 2. How one message goes through

1. **Meta** sends the message to the agent's webhook on NJT's server (`https://13-203-52-185.sslip.io/purchase-agent/webhooks/meta`: nginx, passing `/purchase-agent/` to the agent on the server's port 8000). The webhook checks Meta's signature, stores it in a few milliseconds and answers Meta at once.
2. **Reading.** OpenAI's model (`gpt-6.1-sol`, low effort) reads the message with the last two days of the chat (up to 50 messages), the trader's memory (section 2a), their open offers and the question the agent last asked (prompt `extract_v17`; `extract_v16` with memory off). An item whose words, model or price aren't in the message itself was taken from the chat's history: it is never an offer of its own and goes to a person (flagged `item_not_in_message`). Stock lists go to the list prompt (`document_v7`): a PDF's pages, a spreadsheet's rows, or a picture. A picture of a list or table is read row by row; a photo of the devices gives no items, and nothing is ever read off a device, its badge, sticker or screen. The model returns the items and their fields; it never sets a price.
3. **Normalising and pricing** (code only): the item's fields are cleaned (the brand from a model family, a laptop from a laptop line), then priced. While `erp_pricing.source` is `erp` (since 2 Dec), the As Is target is NJT's ERP's own price for the offer, through the pricing API inside the ERP, and the Grade A target too once the API returns it (its cash target the quote / 1.18); the Offers Log's `price_source` says which. Until NJT deploys that API, and for what the ERP can't price (a model or value it lacks, the ERP not answering), the target comes from NJT's Target-ROCE model, using the master quotation sheet (a Google Sheet, exported and checked whenever it is edited) and the ROCE template read from NJT's Drive. GST: a cash or "+ GST" price counts at × 1.09 against the GST-inclusive target. `pricing_logic.md` has the rules. A ThinkPad number written alone (T14, T480, E14) is a Lenovo laptop and an HP laptop number with its generation (840 G5, 445R G6) an HP one; a laptop with no screen written takes its model's one size; "A+", "A++" and "A+++" are Grade A; a price between 20,000 and 50,000 that doesn't say per piece or for the lot is per piece, never asked (DEC-137 to DEC-139).
4. **Demand:** the item is matched against the To Purchase tab (Item_group, Brand, Model or "e.g Model", Processor, qty, Price Range or "Purchase Price Range"). A column named Priority or High Priority holding High, Yes or Urgent marks a row as urgent. The tab's "Priority Ranking" column (P1, P2) sets the order of requirement lines: P1 rows first in every list, then the rest by when the trader last saw each (never seen first, P2 before unranked), so what one list can't hold goes in the next (`pushes.rotate`). An offer NJT doesn't need hears "Ok sir, will be checking." (NJT's own words).
5. **Outcome and tab:** incomplete, Winning (at or near target), above the band (counter), a lot (the Lots tab), or a person (Escalations) for what the agent can't handle.
6. **Conversation** (`njt/conversation.py`), once the trader has been quiet for 30 seconds, and never while a newer message of theirs is still unread:
   - one holding reply for a burst of messages: "Got the list" for a stock list, "Noted" for an offer or a photo going to a person, "Let me check with the team" for a question only a person can answer;
   - a photo or video of the laptops (never read) sent within 30 minutes after an offer from the chat goes on that offer's row (its link, "photos sent"), with no row or reply of its own; photos with no offer around them make one Escalations row for the burst, saying what they are (the reader's own words for a photo) and what to do;
   - fixed answers, sent at once: "who is this?" in any words gets "This is NewJaisa Technologies, Bangalore. We buy used laptops and desktops in bulk, and this is our purchase number for requirements and dealings.", and "how did you get my number?" the same with where the number came from (DEC-161); "Stock hai" with no model gets "which models do you have?", and "Stock nahi hai" on its own "No problem sir. Whenever you have stock, do let us know or share the list." (once in 3 days); "please call me" gets "Sure sir, please allow us some time, we will connect with you shortly." and another number to contact "Thanks sir, noted. We'll stop our messages on this number." (the requirement messages to this number stop: opted_in unticked on the Traders tab with a note, ticked again by a person if they meant both; DEC-155), both with a row on Trader Questions for a person; "wrong number", "wrong person" or "don't message me" is an opt-out like STOP; answers about a lot get "Noted sir, thanks."; a masked price ("14---") is asked once for the exact best price for closing; a single i3 of 5th gen or older hears "Sorry sir, we don't buy i3 5th gen and older." (in a lot it is valued at 500 a unit); "already shared with your team" gets "Noted sir, our team will check and get back to you." and goes to a person; an email address or a mail mention gets its own reply and an Escalations row; asked for our email or details, the trader hears who we are and NJT's purchase email;
   - the day's greeting goes only with a message that goes now, and a requirement message counts as one;
   - missing details: one numbered message, the deal-breakers first (the rate, grade and working, GST, quantity; what the item is too when no model or brand is named), the rest once the trader answers (DEC-154; no answer at all, and nothing more is asked); at most 4 questions in a message, and touch, the graphics card, the screen size and the model each asked once; while the ERP prices, an offer naming no model is asked "Which model is it, sir?" once, and one whose model the ERP holds only what the ERP prices by (the processor, RAM, storage and the deal terms); each answer checked, the next message only what is left; several different models are asked their rate model by model, and a price or quantity naming no model, after a question about different models, is never spread over them: the agent asks which models it is for; the same model sent again (with or without its line or brand) is the same offer;
   - still missing after two asks: NJT's defaults are assumed (As Is, non-touch, no graphics card, all working, cash, no RAM, no SSD, the screen from the model's specs or 14"), named in our message with the price ("Assuming …"), and that counter waits for a buyer's approval. The processor and its generation have no default;
   - no price from the trader after two asks: the agent names its own, on the ladder's first step; a trader asking for our rate meanwhile is part of the offer, not a question for a person;
   - Grade A offers: the checks for what the item has, paint, screen and battery (no battery question for a desktop or an all-in-one, no screen question for a desktop);
   - above the band: first "Your price is high sir, please share your best price.", once per offer; then the ladder, 5% below target, at target, then 5% above, each step after the trader came down, or pushed twice without a number ("too low", "you tell me": the first push after a counter hears "What's your best price?", the second gets the next step); "our rate stays" when they only restate their price;
   - Winning: a recap of the offer as the agent has it, subject to confirmation;
   - a large lot (a text offer over 100 units or ₹5 lakh): a buyer at once, with no per-model questions; the trader hears "Noted sir" and the lot's facts they didn't give (the rate if none, cash or GST bill, where the material is, full lot or part), then photos and the QC list;
   - an offer only a person can price (Ask NJT, Grade B, a processor and RAM type that don't go together): the agent first asks what is missing, then hands it over once, with a note in Escalations of what was stated, assumed and not answered and its prices; the trader hears one closing message ("Thanks sir. We have your offer as: … Still to check: … Our team will get back to you shortly."), never a price; the same when the agent's own repricing (details assumed after the asks, or a reply read for its meaning) sends the offer to a person;
   - a lot: its missing facts asked once (cash or GST bill, where the material is, full lot or part); its offer drafted for a buyer (section 4);
   - a stalled chat: the trader silent an hour after our question, counter or ask hears one "Sir, any update on this?", once per silence; never in a chat a buyer is in, for a lot, or outside the 24 hours;
   - at night (21:00 to 08:00) a message the agent starts itself (a nudge, a reminder, a requirement message) waits for the morning; a reply to a trader who wrote in the last 30 minutes still goes.
7. **Spec check** (`njt/specs.py`): for a text offer that names its model, one web search per model (OpenAI's web search, manufacturer pages first, cached) gives the configurations it shipped with; code compares the offer's processor, screen, touch, graphics card and RAM with them. A model named without its generation isn't a mismatch on a newer processor. A mismatch: the trader is asked once to recheck before any counter or recap; still not matching, a person takes the offer. A lot's rows aren't searched: their stated generation is checked against NJT's model table (`lots.model_cpu`) and a mismatch is noted on the quotation line. The Offers Log's `spec_check` column and each quotation line show the result with its source.
8. **Guardrails** (`njt/guardrails.py`) check every message before it goes (section 6).
9. **The sheet** is updated within seconds; buyers approve counters and lot offers there.

## 2a. What the agent remembers (memory)

- **What is kept.** Once a chat has been quiet for 10 minutes, a second model (`gpt-6-luna`, prompt `memory_v3`) reads its new messages and keeps the facts the trader said that matter later: GST terms or grade for all their stock, what they deal in or don't, stock they have, don't have or have coming (kept 7 days), their language, city and how to reach them, and what they promised to send or do ("kal list bhejta hu"). Each fact is dated and quotes the trader's own words; one whose quote isn't in the message it cites is dropped. Never a price, an offer or an amount, and nothing from NJT's or the agent's own messages.
- **How it is used.** The reader sees the trader's memory with every message. GST terms or a grade a trader said for all their stock fill what a later offer leaves out: said back to them ("Grade A (as you mentioned)"), flagged, and a counter never goes on its own on a remembered term. The requirement messages leave out what memory heard a trader doesn't deal in or doesn't have this week (section 2b).
- **Promises.** Each gets up to two reminders, the first 2 days after its time (or after it was said, when it had none), the second 2 days later; then it is dropped. A new time ("Monday tak") moves it, twice at most. Inside the 24-hour window the reminder is text ("Hello sir, any update on the stock list you mentioned?"); outside it, the approved template `njt_promise_followup` (`njt_promise_followup_hi` in Hinglish); in a group, or when it can't go, a row on Trader Questions for a person. Never at night (21:00 to 08:00), on Sundays or Karnataka bank holidays, while a buyer has the chat, to a trader who opted out, or within 3 hours of the trader's last message.
- **In the sheet.** The Traders tab's `memory` column shows what the agent remembers about each trader, rewritten as it changes. It is locked: only the agent's account and the sheet's owner can edit it, and every 30 minutes the agent writes back any cell that differs from what it holds. So a whole Traders row pasted or written by any other account is refused (its `memory` cell is part of it): fill in the other cells only.
- **Buyers' notes.** A note typed in `memory_notes` is shown to the reader with the trader's messages, and read once by a small model (prompt `note_facts_v1`) into the same facts: language, GST terms or grade for all their stock, singles or lots, what they deal in or don't, calls and the best time to reach them. Each fact quotes the note; amounts are hidden from it and never kept, nor another number, a promise or stock. A note's fact replaces what the chats gave before it; what the trader says afterwards replaces it again. Clearing the note keeps its facts; a new note changes only what it restates. A term a note gave is said back "(as discussed)". `memory.read_notes`.
- **Holidays.** Karnataka's bank holidays come from RBI's site (its Bengaluru office), fetched by the agent at most every 14 days (`njt/holidays.py`); the `holidays` list in config is the fallback. The Control tab warns when the current year has none.

## 2b. Requirement messages

Agreed with NJT on 25 Nov (they were one a day at 10:00 before):
- **One deal at a time:** no list to a trader while an offer of theirs is still under way (open, Winning and waiting for NJT, or with a person) and had a message, theirs, the agent's or a buyer's, in the last 48 hours.
- **Once in 3 days** per trader, counted from the last list they got (one they asked for too). After a pause, the first round is spread over the 3 days.
- **Only what is relevant:** the item groups ticked for them on the Traders tab, less the requirements memory heard they don't deal in or don't have this week; a line is left out only when what they said covers all of it ("no 7th gen" keeps a line asking for 7th or 10th gen). None to a trader who has left the business.
- **At their time:** the hour they most often write, once they have written on 3 days in the last 30; 10:00 until then; never between 21:00 and 08:00 (an hour in between goes at 08:00).
- **Days off:** none on Sundays or Karnataka bank holidays; the traders due that day get it the next working day. An hour the agent was down isn't made up: those traders get it at their hour the next day.

The message itself is unchanged: up to 7 numbered lines, urgent rows first and marked (Urgent); outside the 24-hour window the approved template `njt_requirement_list_<n>`, inside it the same words as text. A trader who asks for the list ("LIST", or what NJT is buying) gets it at any time.

## 2c. When a buyer handles a trader (calls, buyer_has_it)

Meta reports no WhatsApp call made from the WhatsApp Business app (and a phone call never reaches WhatsApp), so the agent can't see a call itself. What it does instead:
- **A buyer's message from the app** takes the chat over for an hour and makes every open offer the buyer's; the agent never comes back to those offers. Every buyer message counts, an introduction into a quiet chat too. A new offer within 3 hours of a buyer's last message in the chat is the buyer's as well: recorded, with no question from the agent (`guardrails.buyer_active_hours`).
- **Words about a call** from the trader ("call pe baat hui", "as discussed", "phone kiya tha"): the chat's open offers go to a person, their drafts are cancelled, and Trader Questions asks what was agreed. A trader asking for a call ("please call me") moves the open offers to a person too.
- **`buyer_has_it`** on the Traders tab: tick it while you handle a trader yourself. The agent sends them nothing (questions, counters, reminders, requirement messages), their open offers are yours, everything is still recorded; a buyer's 1-hour pause never cuts it short. Write what was agreed in `memory_notes`.
- **Unticking it** hands the trader back. The agent first reads `memory_notes` (prompt `buyer_note_v1`): when it says the offers you handled are done (bought, dropped, closed, "agent can continue"), the agent takes the trader's new messages, and those offers stay yours. When it doesn't say, a row on Trader Questions asks you to write how they ended, and the trader still hears nothing until a note says they are done.

## 2d. NJT's FAQ

The FAQ tab holds NJT's own questions and answers (`question`, `answer`, `answer_hinglish`, ticked `active`). When a trader asks something the agent has no fixed answer for (a general question, pickup or inspection), the model only picks the FAQ row that answers it, or none (prompt `faq_v1`); the agent then sends NJT's answer word for word, in Hinglish when the row has one and the trader writes so, on its own (`autonomy.faq_reply`: auto; approve puts it in Approve Replies for a buyer's tick). An answer naming a price, or reading like a commitment (payment, PO, advance, confirmed), never goes: the question goes to Trader Questions saying why, so NJT can reword the row. No row answers it: as before, a person.

## 2e. NJT's excess spares (EXI, DEC-234)

NJT also sells its excess spare parts (RAM, SSDs, adaptors, other parts) to traders on this number. NJT's ERP decides everything about the sale (`nj_features.excess`): the list, each price, every counter and agreed quantity. The agent only carries the words (`njt/excess.py`):
- **The list goes out** when ERP posts it to `/erp/send` with an `excess` block: the trader's Excel (`NewJaisa-Excess-<RFQ>.xlsx`, a numbered line per part) and their own price link. Inside the 24 hours: the file, then ERP's text; outside them: the template `njt_excess_list` (`WHATSAPP_TEMPLATES.md` §7). Refused while `excess.enabled` is off, `AGENT_SENDING_ENABLED` is off, to a non-test number while `live_sending` is off, to staff, or to a trader who said STOP. Each list is kept (`excess_lists` in the database) for 1 day past its valid-till date (`excess.grace_days`).
- **Replies come in** three ways, read by code before the purchase reader sees them: a WhatsApp reply quoting the list message; our Excel sent back with "Your price" (and "Your qty") filled; numbered lines, one per part, "item qty price" ("3 20 900"), or "item price" for the full quantity. A quoted reply in words is read by the model (`excess_reply_v1`), which may only point to list lines and copy the trader's own numbers. Anything else from the trader is the purchase agent's, as always.
- **ERP answers**: the lines go to ERP's `excess.agent_api.submit_quote`; ERP books or counters them (first come, first served) and returns its message, which the agent sends through the sending locks (not the purchase price checks: NJT is selling, every price is ERP's). A quoted reply with no line the agent can read gets one ask for the format per list. Every such message has a record flagged `excess_quote` (outcome not an offer), with what happened in `reason`; ERP not answering puts it with a person (Escalations).

## 3. Running it

On NJT's server the agent is the systemd service `njt-purchase-agent`, run from `~/njt-purchase-agent-NJT` and restarted automatically if it stops; nginx passes Meta's calls to it. Installing and updating: `DEPLOYMENT.md`.

| To | Run (on the server, in `~/njt-purchase-agent-NJT`) |
|---|---|
| See whether it runs | `systemctl status njt-purchase-agent` |
| Restart, stop or start it | `sudo systemctl restart njt-purchase-agent` (or `stop`, `start`; a pass in progress finishes first) |
| Follow its log | `tail -f data/logs/serve.log` |
| See where Meta sends the number's webhooks, and the app's fields | `uv run python -m purchase_agent.webhook.subscriptions show` |
| Send them to another address for a while (a test), and back | `subscriptions set --url https://<address>`, then `subscriptions clear` |
| Change the app's own address or fields | the app's dashboard, WhatsApp > Configuration (`DEPLOYMENT.md` §5) |
| See the WhatsApp templates' review status and category; submit any the account lacks | `uv run python -m purchase_agent.njt.templates --status` (`--submit`) |
| See OpenAI spend | `uv run python -m purchase_agent.core.llm` |
| Set up every tab of a new, empty sheet | `uv run python -m purchase_agent.jobs --setup-sheet <sheet id>` |
| PO deadlines from To Purchase | `uv run python -m purchase_agent.njt.po_tracking` |
| Requirement messages, preview only | `uv run python -m purchase_agent.njt.pushes --dry-run` (what each trader's list would hold now, whatever their day and hour) |
| What the agent remembers: one trader, all of it (with the words each fact rests on, promises and their reminders, what the reader sees); or every trader at once. Read only, safe while it runs | `uv run python -m purchase_agent.njt.memory --show <number>` or `--all` (add `--history` for what ended and why) |
| Karnataka bank holidays from RBI, now (the agent also checks every 14 days) | `uv run python -m purchase_agent.njt.holidays --year 2027 --save` |
| Run the tests | `uv run pytest` |

`uv` is in `~/.local/bin`. Run one copy only: a second one can't take the port and stops. The log never holds message text or phone numbers.

On a laptop, for development: `uv run python -m purchase_agent.simulate` plays an invented conversation on a fake Meta (nothing sent); `uv run python -m purchase_agent.serve --log data/logs/serve.log --quick-tunnel` runs against the real number through a temporary Cloudflare address (`subscriptions set --url` it, `clear` after). Never do that while the server runs: Meta would send the number's messages to the laptop instead.

What the log tells you:
- `serving: provider meta …` at each start: the agent is up.
- `webhook inbound: kept in 15 ms, 2.6 s after meta had it`: a message arrived. A minute or more after Meta had it means Meta's first try failed and it retried: check the service and nginx.
- `run: {...}`: one pass, with what it did and how long each part took.

## 4. The sheet ("NJT Purchase Agent")

| Tab | What it is | Who works in it |
|---|---|---|
| Offers Log | one row per offer item, with its outcome, status and reason; NJT's target at both grades (Grade A and As Is) for every offer the engine can price, its grade stated or not; a lot's row shows its units, NJT's quotes and the trader's ask | read by everyone |
| Winning | offers at or near target, waiting for a buyer to confirm | buyers mark them bought or dropped |
| Lost | offers that ended | read |
| Escalations | offers and messages a person must handle, with the reason, what the agent collected and a suggested next step; among them a trader who wrote an email address (note it) or says they sent something by email (check the purchase inbox) | buyers |
| Lots | every lot (a stock list sent as a file or a picture, a message listing more than 15 items, or one price for the whole batch), one row per lot, quoted as a whole: NJT's quote As Is (GST included), its cash equivalent and the Grade A quote, in lakhs. Its quotation is NJT's own quotation template filled with the lot, filed in the Quotations folder of NJT's shared drive and linked on the row (`file_link`): Summary columns A-P are the quote (the part to share with a seller, after hiding or deleting column R onward), R onward the template's own formulas over the Assumptions sheet, which holds the numbers the agent priced with (the master's selling prices, RAM and storage rates, K, C and GST); a line's processor, RAM, storage, touch, working and grade have drop-downs and it recalculates; beside each line the agent's quotes and a Check (0 while the line is as the agent priced it); then Details (a row per unit) and the seller's original sheets. Every unit of the list is in the quotation: monitors, printers and other non-computers as lines with no price, to price by hand. An inspection (QC) sheet in the file is joined to the list by serial number, and what it found (RAM, storage, not working) prices those units. A row giving only its model gets its processor from NJT's model table (`lots.model_cpu`) or a guess flagged for the buyer to check, its brand from the model family (or none: still priced), and RAM and storage from the base config (8 GB, 256 GB SSD). As NJT's own lot quotations do: a storage size the pricing sheet lacks adds nothing, an SSD of 240-270 GB counts as 256, a size with no type counts as a hard disk, and the device type comes from the model's name (a laptop when the name doesn't tell). Pictures of one list sent together are one lot (`documents.join_picture_bursts`): the same sender, each within `documents.join_picture_gap_seconds` (60) of the one before, no caption after the first, nothing typed in between, the lot not yet quoted to the trader. Each picture is read on its own; their lines go into the first picture's quotation, whose Ref Sheet column says which picture each line came from, and its Lots row says how many pictures and the units in each; one "Got the list" goes. Each picture keeps its own record (its Offers Log outcome: part of a list sent as several pictures). The same file or picture sent again is the same lot; a price for the whole list sent just after it ("full lot 12 lakh") goes on its row, as does what the trader says next about the lot (their price, GST terms, full lot or part). **The lot's offer:** a buyer enters `our_offer` (lakhs, in the trader's terms), or, when every unit is priced, NJT's As Is quote is drafted; either waits in Approve Replies and reaches the trader only when a buyer ticks approve, never above the drafted amount | buyers fill in decision, our_offer and notes |
| Approve Replies | counters and lot offers waiting for a buyer's tick (every counter while `pricing.rules_confirmed` is off; since it is on, a counter past a limit of `autonomy.auto_counter`, with an assumed detail, or to a trader ticked `lot_seller`), and suggested questions for list items | buyers tick `approve`, may edit (a lot's offer never above the drafted amount) |
| Trader Questions | traders' questions the agent couldn't answer, calls they asked for, and other numbers they gave to contact | buyers: reply or call, then tick handled |
| Traders | one row per trader, in the order buyers use it (name and phone stay in view): **day to day** `buyer_has_it` (tick while you handle the trader yourself, section 2c), `memory_notes` (your note, read by the agent) and `memory` (what the agent remembers, written by it, section 2a); **switches** `agent_enabled`, `opted_in`, auto-counter, lot seller, language (a dropdown); **deals in** the item groups (laptop, desktop, mac, chromebook, aio; none ticked: all); **the agent's log** `notes`, `opted_in_at` and `pilot` (hidden: unused while every trader is live). When a trader says they don't, only or also deal in a group, or have left the business, the agent changes the ticks (or unticks agent_enabled) and adds a dated note (prompt `trader_profile_v1`, `pushes.profile_updates`). A number not on the tab that sends an offer is added once, agent_enabled unticked, with a dated note: tick it for the agent to answer them (`conversation.add_unlisted_traders`). The agent finds columns by name, so they may be moved | NJT; buyers tick `buyer_has_it` and type in `memory_notes` |
| FAQ | NJT's questions and answers, sent word for word when a row answers a trader (section 2d) | NJT |
| Pushes | requirement messages sent (section 2b): each trader at most once in 3 days, at their hour, urgent rows first and marked (Urgent) | read |
| Autonomy | how much the agent handled against how much went to a person | read |
| PO Tracking | PO and goods deadlines from To Purchase | read |
| Control | `sending_enabled`: untick to stop all sending at once; `last_job_run` and `pipeline_version` show it is running and which version; `sources_warning` says what needs a look: NJT's files, the ERP not answering, the webhooks (no message or status from Meta, the app off the WhatsApp account, an account change) | NJT |

The Offers Log's last column, `price_source`, says whose target an offer has: NJT's ERP, or the engine and why. While the ERP prices (`erp_pricing.source: erp`), each value it lacks is one Escalations row ("ERP value missing"), counting the offers that waited on it, and says when it was added.

Every shared tab (Offers Log, Winning, Lost, Escalations, Lots, Approve Replies, Trader Questions, Pushes) ends with a `channel` column: DM or Group. Every column header has a note saying what the column holds (hover over it). The agent writes only to this sheet. It never writes to NJT's pricing, To Purchase or ERP sheets.

## 5. Settings that matter (`config/njt.yaml`)

Every rule is a setting, with a comment saying what it does.

| Setting | Now | What it does |
|---|---|---|
| `channel.live_sending` | on (every trader, 18 Nov) | off: no message to any trader, every offer goes to a person; only the test numbers (`allowed_test_recipients`, and `ALLOWED_TEST_RECIPIENTS` in `.env`) get messages. On: the agent messages traders ticked in the Traders tab |
| `channel.pilot_traders_only` | off (every trader, 18 Nov) | on: replies only to traders ticked `pilot` (everyone is still recorded) |
| `erp_pricing.source` | erp | an offer's As Is target is NJT's ERP's price, through its pricing API (`handover/pricing_logic.md`); the engine prices the rest. Needs `ERP_MCP_API_KEY` in `.env`; while the API doesn't answer, the engine prices everything (the Control tab says so) and the ERP is tried again every `erp_pricing.refresh_minutes`. `engine`: off |
| `erp_pricing.ask_only_what_it_prices`, `also_ask` | on; none (a model's ERP value covers its graphics card) | while the ERP prices, an offer naming a model it holds is asked only the processor, RAM, storage and the deal terms (touch only for a model with a touch row of its own), plus these; off: the engine's questions first |
| `erp_pricing.timeout_seconds`, `refresh_minutes`, `max_offers` | 8, 60, 500 | an ERP slower than this: the engine prices the offer; how often the ERP's names are read; a longer stock list goes in parts |
| `watchdog.*` | on; 10:00-20:00, 3 h, 3 sends | the Control tab warns when the purchase number is quiet for 3 hours of 10:00-20:00 (added up across nights), of messages sent with no delivery status back, of the app off the WhatsApp account and of Meta's changes to the number's account, its webhook settings included. Other numbers' events don't count (DEC-250) |
| `lots.old_i3_max_gen`, `old_i3_unit_inr` | 5, 500 | an i3 of this generation or older: in a lot, this a unit; alone, not bought ("we don't buy i3 5th gen and older") |
| `pricing.ddr4_and_ddr5_gens` | 12, 13 | these generations take DDR4 or DDR5 |
| `lots.row_alternatives` | lower | a list row giving alternatives ("i3/i5", "10th/11th") is one line, its quantity once, priced at the lower option; `none`: left for a person |
| `pricing.priced_brands` | all | the brands the engine prices (its template has no brand term); a list, e.g. Dell, HP, Lenovo, sends the others to Ask NJT |
| `conversation.nudge_after_minutes`, `autonomy.nudge` | 60; auto | the trader silent this long after our question, counter or ask: one "Sir, any update on this?" quoting it, once per silence; never in a chat a buyer wrote in since, or within `guardrails.buyer_active_hours`, for a lot, at night or outside the 24 hours. A question unanswered for `decide.ask_timeout_hours` waits for its nudge (an evening one: the morning's), and goes to a person only `conversation.nudge_handover_hours` (4) after it |
| `conversation.restated_item_minutes` | 60 | an item said again with no model and no price, within this of its offer (one at the recap too), is that offer |
| `pricing.rules_confirmed` | on (10 Dec, DEC-246) | counters within the limits below go without a buyer's tick; off: every counter waits for a tick |
| `autonomy.auto_counter.trader_column` | none (10 Dec, DEC-247) | every trader's counters may go on their own; `auto_counter`: only traders ticked in that column of the Traders tab. A lot seller's always wait |
| `autonomy.auto_counter` `max_ratio`, `max_value_inr`, `max_round` | 1.5, 5 lakh, 2 | a counter goes on its own only for a price up to 1.5x our target, a deal up to 5 lakh, and our first two counters; past any of them it waits for a buyer's tick (over 2x target, no counter at all: `decide.max_ratio_to_counter`) |
| `negotiation.ladder` | 0.95, 1.00, 1.05 | the three counters as a share of target |
| `negotiation.max_holds` | 2 | "our rate stays" in a row before a person |
| `negotiation.climb_on_push` | on | pushes on price without a number climb the ladder, two per step: the first after each counter hears "What's your best price?", the second gets the next step |
| `negotiation.price_first` | after_asks | the trader gave no price: after two asks the agent names its own (when_asked: also as soon as they ask for ours; off: never) |
| `conversation.finish_flow` | on | an offer reaches a person once, after the agent asked what it could and assumed what it may, with one closing message to the trader |
| `decide.assume_after_asks` | As Is, non-touch, no graphics card, working, cash, no RAM, no SSD, 14" | what is assumed for a detail still missing after two asks |
| `decide.max_asks`, `max_ask_rounds`, `max_idle_replies` | 2, 3, 2 | when the questions stop |
| `decide.ask_first`, `ask_first_unnamed` | which_model (while the ERP prices), price, price_kind, condition, working, gst_terms, qty; device_type, brand, cpu_tier | asked first, the rest once the trader answers (DEC-154); `[]` asks everything at once |
| `decide.ask_timeout_hours`, `lost_after_hours` | 12, 48 | no answer to a question: a person; no reply after a counter: Lost |
| `pricing.price_kind_by_size_inr`, `price_kind_in_band` | 20000, 50000; assume | a price that doesn't say per piece or for the lot: per piece below the first, for the lot above the second; between, per piece (for the lot only when that gives at least 8,000 a piece and per piece would be over twice the target) |
| `decide.large_lot_qty`, `large_lot_value_inr`, `large_lot_first` | 100, 500000, facts | a text offer over either goes to a buyer at once, the trader asked only the lot's facts (collect: asked everything first) |
| `conversation.quiet_window_seconds`, `quiet_short_seconds`, `quiet_partial_seconds` | 30, 30, 30 | how long the trader must be quiet before the agent answers |
| `conversation.photo_offer_minutes` | 30 | a photo or video sent within this long after an offer goes on that offer's row |
| `conversation.echo_takeover_hours` | null | every buyer message from the Business app pauses the agent in that chat; a number: only in a chat the trader wrote in within that many hours |
| `guardrails.buyer_active_hours` | 3 | a new offer in a chat a buyer wrote in within this many hours is the buyer's: the agent asks nothing about it |
| `decide.max_questions`, `decide.ask_once` | 4; touch, graphics card, screen size, the model | at most this many questions in one message; these details asked once, then the agreed default instead of a second ask |
| `autonomy.price_high` | auto | a price above the band hears "your price is high, please share your best price" before the agent's first counter |
| `conversation.loose_detail_minutes` | 10 | a detail sent on its own (the grade, GST terms, a quantity) this long before an offer is that offer's |
| `conversation.night_hours`, `night_reply_minutes` | 21:00-08:00, 30 | at night a message the agent starts itself waits for the morning; an answer to a trader who wrote within 30 minutes goes |
| `pricing.device_from_model` | on | a laptop line's model is read as a laptop, flagged |
| `specs.enabled`, `specs.recheck`, `specs.lots` | on, on, off | the web spec check for text offers, and the trader asked once to recheck a mismatch; not for a lot's rows |
| `lots.check_generation`, `lots.model_cpu` | on; NJT's model table | a lot row's processor from its model, and a stated generation checked against it |
| `documents.join_picture_bursts`, `documents.join_picture_gap_seconds` | on, 60 | pictures of one list sent together are one lot, one quotation and one "Got the list"; off: each picture its own lot |
| `senders.njt_senders_file` | `data/raw/njt_senders.txt` | for exported chats only (the offline pipeline, the profile, the eval): NJT's staff by the names the exports give them, one per line, kept out of the repo; without the file their messages read as a trader's |
| `documents.image_enabled`, `llm.image_detail` | on, high | a trader's picture is read: a list or table written out (a screenshot, a photo of a printed or handwritten list) becomes a lot, as a file does; a photo of the laptops gives no rows and is linked for a person. Each picture costs one reading |
| `autonomy.*` | see file | per message kind: off, suggest, approve or auto (`lot_quote`: approve; `handover_reply`: auto; `faq_reply`: approve) |
| `llm.model`, `llm.reasoning_effort`, `llm.store` | gpt-6.1-sol, low, on | the OpenAI model; `store` keeps calls in OpenAI's dashboard logs |
| `media.store`, `media.gdrive_folder_id`, `lots.quotation_folder_id` | gdrive; the Media and Quotations folders in NJT's shared drive "NJT Quotations" | photos, files and lot quotations are copied there and linked in the sheet (the service account is a member of the shared drive: it may add files and move them to the bin, not delete them) |
| `pushes.enabled`, `alerts.enabled` | on, off | requirement messages on the rules in section 2b (back on 25 Nov with memory, DEC-164, after a pause from 24 Nov); alerts off |
| `pushes.every_days`, `deal_hold_hours`, `default_hour`, `their_time_min_days`, `their_time_days`, `quiet_hours` | 3, 48, 10, 3, 30, 21:00-08:00 | the timing of requirement messages (section 2b, DEC-163); `every_days` 0: only by the command |
| `memory.enabled`, `memory.model`, `memory.quiet_minutes` | on, gpt-6-luna, 10 | what the agent remembers about each trader (section 2a, DEC-164) |
| `memory.context_hours`, `context_max`, `card_max_chars` | 48, 50, 1600 | what the reader sees: two days of the chat, and the trader's memory |
| `memory.standing_terms`, `memory.stock_days` | on, 7 | GST terms or grade said for all stock fill later offers; stock facts kept 7 days |
| `memory.reminders`, `reminder_after_days`, `reminders_max`, `postponements_max`, `reminder_template` | on, 2, 2, 2, njt_promise_followup | promise reminders (section 2a); no template: a Trader Questions row outside the 24-hour window |
| `holidays`, `holiday_check.every_days` | RBI's 2026 list, 14 | no promise reminders or requirement messages on these days (nor on Sundays); the agent fetches each year's list from RBI |
| `pushes.greet_as` | Sir | the name in the requirement messages' greeting; empty: the Traders tab's name |
| `pushes.daily_cap` | 1900 | different traders sent a template in any 24 hours, as Meta's messaging limit counts them (250 for a new business, 2,000 and up after verification; see WhatsApp Manager). Keep it above the number of traders: below it the same traders keep the places |
| `pushes.new_only_priority` | off | on: the command's "new" kind (`pushes --kind new`, what each trader hasn't had today) carries only urgent rows |
| `pushes.list_template`, `pushes.free_form_in_window`, `groups.list_template` | njt_requirement_list, on, njt_group_list | the requirement message one numbered line each: the template for its number of lines outside the 24-hour window, the same words as plain text inside it; a group's own text-only templates |
| `pushes.full_list_on_reply` | off | on: the full requirement list also goes after a trader's first reply to a list cut short; off, only when they ask ("LIST", or a question about what NJT is buying) |
| `capture.enabled`, `capture.destinations` | on; Vero's bucket | the data capture: an add-only record of everything the agent sees and does (messages, every AI call in full, prices, decisions, replies, buyers' edits, outside calls), one file per hour on the server under `data/capture/`, never deleted, uploaded to the listed buckets under 10-year retention; tables built from it each night at 02:00. A destination with `enabled: false` gets nothing (its files stay on the disk). `capture.backup_days` (2): the database's daily copy also goes there, under `backups/`, deleted after 2 days by the bucket's lifecycle rule |
| `excess.enabled`, `list_template`, `grace_days`, `require_agent_enabled` | off, njt_excess_list, 1, off | NJT's excess spares list and the replies to it (section 2e, DEC-234) |
| `versions.pipeline_version` | 0.109.0 | on every record, with the model, prompt and config hash; shown on the Control tab |

Secrets (OpenAI, Meta's token and app secret, the webhook verify token, Google, the sending switch, the data capture's upload key) live in `.env`, never in the code (`DEPLOYMENT.md` §2).

## 6. Rules that never change

These are enforced in code and covered by tests:
- **Sending is locked down:** only with `live_sending` on, only to traders with `agent_enabled`, never while the kill switch is off or a buyer has taken over the chat (every buyer message from the WhatsApp Business app pauses the agent in that chat for 30 minutes, DEC-159, DEC-184, DEC-248; `conversation.echo_takeover_hours` set to a number would limit that to chats the trader wrote in within that many hours).
- **Never commits NJT:** no message may accept, order, pay or promise delivery; banned phrases are blocked (`guardrails.banned_phrases`), and every fixed message text is tested against them.
- **Prices come from code, never from the model:** a message with a price must be a counter, a recap or a lot's offer, say "subject to confirmation", and stay at or below the walk-away. A lot's price goes only as the offer a buyer approved, never above the drafted amount.
- **Coverage is 100%:** every trader message gets a record; every offer item gets a row with an outcome; a lot is one offer, its units in its quotation.
- **NJT's data stays private:** chats, traders, prices and NJT's files live in `data/`, which never leaves the server or goes into the code.
- **Official channels only:** Meta's WhatsApp Cloud API; never WhatsApp Web or app automation.

## 7. The code

`src/purchase_agent/`, with `core/` reusable for any client and `njt/` holding everything NJT-specific:

| Part | What it does |
|---|---|
| `serve.py` | runs the webhook and the jobs in one process; `--log`, and `--quick-tunnel` for testing on a laptop |
| `webhook/app.py`, `webhook/subscriptions.py` | receives Meta's calls (signed), keeps each one, wakes the jobs; shows where Meta sends them and sets the number's own address |
| `jobs.py` | one pass: read new messages, price, decide, reply, write the sheet |
| `pipeline.py` | message → records (extraction, normalising, pricing, demand, outcome, lots); also runs offline over chat exports |
| `core/channel/` | Meta's Cloud API (`meta_cloud.py`) and its local stand-in for development (`fake_meta.py`) behind one interface (`base.py`). The Infobip channel used until 16 Nov 2026 is kept in git at tag `infobip-final` |
| `core/llm.py` | the OpenAI calls: structured output, files and pictures, a local cache, cost logging |
| `core/store.py`, `core/sinks.py` | the SQLite database; the sheet and CSV writers |
| `core/documents.py`, `core/media.py`, `core/google_files.py` | stock lists in parts (PDF, Excel, CSV, pictures); stored files; NJT's Drive files |
| `core/capture.py`, `core/capture_ship.py`, `njt/shaping.py`, `capture_backfill.py` | the data capture: the hourly add-only files, their upload to the bucket, the nightly tables, and a one-off copy of the database's history into it |
| `njt/memory.py`, `njt/holidays.py` | what the agent remembers about each trader, its checks, and promise reminders; Karnataka bank holidays from RBI |
| `njt/extract.py`, `njt/prompts/` | what the model is asked, versioned |
| `njt/normalise.py`, `njt/vocabulary.py` | cleaning fields; brands, processors, model lines |
| `njt/erp_map.py`, `njt/erp_pricing.py` | an offer named as NJT's ERP names it; the ERP's price through its API, the engine for the rest, one Escalations row per value the ERP lacks |
| `watchdog.py` | the watch on Meta's webhooks (the Control tab's warnings) |
| `njt/metrics.py` | the metrics NJT asked for, from the daily tables: reply times (and, from each send's own record, why the slower answers waited), the AI's cost per message and per deal, time to settle, how often a person stepped in |
| `njt/pricing.py`, `njt/pricing_extras.py`, `njt/sources.py` | the Target-ROCE engine; Mac, Chromebook and graphics; NJT's files, checked and versioned |
| `njt/demand.py`, `njt/decide.py` | To Purchase matching; outcomes and tabs |
| `njt/specs.py`, `njt/lots.py`, `njt/lot_workbook.py` | the web spec check; lots: grouping, the inspection join, the model table, quotation lines and totals; the quotation workbook |
| `njt/conversation.py`, `njt/replies.py`, `njt/guardrails.py` | the conversation; every fixed message text; the checks before sending |
| `njt/pushes.py`, `njt/alerts.py`, `njt/po_tracking.py`, `njt/plain.py` | pushes; buyer alerts; PO deadlines; the sheet's plain words |
| `njt/groups.py`, `njt/templates.py`, `njt/profiles.py`, `njt/column_notes.py` | traders' groups on the Cloud API; the WhatsApp templates on Meta (review status, submitting the missing ones); what a trader says about their own business, applied to the Traders tab; the note on each sheet column's header |
| `njt/pricing_legacy.py`, `njt/erp.py` | the first engine, on the Price Finder sheet (its RAM check and rounding still used, and its tests); a read-only look at NJT's ERP, not part of pricing |
| `config.py`, `core/message.py`, `core/whatsapp_export.py`, `profile.py`, `simulate.py` | the settings and their hash; the message record both paths share; exported chats and their profile; an invented conversation on the fake Meta |

Code comments cite decision numbers (DEC-…); each comment states the rule itself, and `DECISION_LOG.md` lists every decision the code uses. Changing the code safely: `DEVELOPMENT.md`.

## 8. Tests

`uv run pytest`: five files (687 tests on 3 Dec, with NJT's pricing files present), covering pricing against NJT's own sheets, outcomes, coverage, the chat-export parser, and the conversation and guardrails. The pricing tests read NJT's files from `data/raw/pricing/` and are skipped without them.

## 9. Other documents

| File | Holds |
|---|---|
| `handover/BUYER_GUIDE.md` | for NJT's buyers: the sheet day to day, taking over a chat, the Traders tab |
| `handover/DEPLOYMENT.md` | the server, installing, updating, troubleshooting |
| `handover/DATA_CAPTURE.md` | the agent's add-only record: what it holds, its upload to S3, setting up a bucket, the daily tables |
| `handover/DEVELOPMENT.md` | changing the agent: setting up, the rules the code keeps, versions, tests, shipping |
| `handover/DECISION_LOG.md` | the decisions the code uses, one line each |
| `handover/ERP_PRICING_API.md` | the pricing API inside NJT's ERP: deploying, the key, its methods, how the agent uses it |
| `handover/reply_templates.md` | every message the agent can send, in English and Hinglish |
| `handover/pricing_logic.md` | how an offer is priced: by NJT's ERP (the method, its fallbacks) and by the engine that reproduces NJT's sheets, for offers and lots |
| `handover/WHATSAPP_TEMPLATES.md` | the templates Meta must approve (pushes, alerts) |

## 10. Not in this version

- Target prices from NJT's ERP are switched on (`erp_pricing.source: erp`), to be checked on the live agent; they need NJT's pricing API deployed in its ERP (`api/agent_pricing.py`; not yet deployed on 2 Dec). Until it answers, prices come from the master quotation sheet as `pricing_logic.md` describes. Grade A stays the engine's until our API returns the ERP's Grade A price (DEC-233): the agent takes it then, with no deploy of its own.
- Group chats are built (each trader's own group, on a second number) but not live: they need NJT's groups number on the Cloud API with Meta's green tick. Voice notes are stored and linked, not transcribed; photos of devices are linked, not read.
- Screenshots of one list are joined only when sent together (each within a minute of the one before, nothing else between them); otherwise each picture is its own lot, a picture showing a single line too.
- A processor and RAM type that can't go together goes to a person; the trader isn't asked to recheck it.
- Taking over a chat by replying from the WhatsApp Business app works: Meta's echoes arrive from NJT's number and pause the agent (DEC-126, DEC-184). Replies from WhatsApp for Windows or WearOS never reach the agent, so they don't pause it.
- The pilot report and UAT: NJT runs the acceptance test and writes the pilot report (DEC-207); `njt/metrics.py` gives the numbers NJT asked for.
- Buyer alerts are built, and their templates approved, but switched off (`alerts.enabled`): nobody is told when Escalations, Trader Questions or Approve Replies get a new row.
