# Decision log: the decisions the code uses

For developers. Updated 3 Dec 2026 (`pipeline_version` 0.108.1).

The code's comments cite the decision behind a rule (`DEC-…`). This page lists every decision the code and `config/njt.yaml` use today, one line each, grouped by what it is about. Each line gives the rule as it stands now: where a later decision changed part of an earlier one, the line says today's rule and names the later one. Decisions the code cites only as history (replaced since: the first WhatsApp partner, the first hosting and public address, the first negotiation cap, a per-item lots tab) and the evaluation's labelling rules are left out. Settings in backticks are in `config/njt.yaml`. "Where" names the files that cite it most.

## Pricing and demand

| Decision | Rule | Where |
|---|---|---|
| DEC-019 | The engine prices on NJT's Target-ROCE model: the buy price at the standard config is K × selling price − C, then the offered RAM and storage are swapped in. | `njt/pricing.py`, `config/njt.yaml` |
| DEC-020 | GST terms are compared on NJT's GST-inclusive target (`pricing.gst_compare_divisors`; the basis is DEC-054's). Terms not stated are asked, and counted as cash, flagged, once the asks run out. | `config/njt.yaml`, `pipeline.py` |
| DEC-021 | A RAM type the trader doesn't state follows the generation: DDR3 below 6th gen, DDR4 from 6th to 12th, DDR5 from 13th (`pricing.ram_ddr4_from_gen`), flagged. A stated type wins. | `config/njt.yaml`, `njt/vocabulary.py` |
| DEC-022 | A storage type not stated follows the size: 128, 240, 256, 480, 512 GB are SSD; 160, 320, 500, 750 GB are HDD; 250 GB is HDD below 10th gen; 1 TB is HDD, flagged. "SSD", "NVMe" or "M.2" written is SSD. | `config/njt.yaml`, `njt/vocabulary.py` |
| DEC-023 | Grade A and As Is are priced. Grade B goes to a person, unpriced. "Import" isn't a grade: the trader is asked Grade A or As Is. | `njt/pricing.py`, `pipeline.py` |
| DEC-030 | Demand comes from To Purchase: B2B rows by model, replenishment rows by brand, processors and price range. | `config/njt.yaml`, `njt/demand.py` |
| DEC-031 | The engine uses the quotation template's formula, its quote GST-inclusive. The old sheet's RAM check stays: an impossible processor and RAM combination gets no price (`impossible_config`) and goes to a person. | `njt/pricing.py` |
| DEC-033 | NJT's master quotation sheet is the engine's main source (selling prices, K and C, RAM and storage rates, GST); the template gives only what the master lacks. | `njt/pricing.py`, `njt/lot_workbook.py` |
| DEC-037 | NJT's files (the master, the template, To Purchase) are read from NJT's Drive, read only, checked every 15 minutes and on demand (`purchase_agent.njt.sources`). | `config/njt.yaml`, `njt/sources.py` |
| DEC-038 | A new version of an NJT file is vetted before use: one that fails its checks isn't used, the last good one stays, and the Control tab says why (`njt/sources.py`). | `jobs.py`, `njt/sources.py` |
| DEC-047 | NJT buys desktops: matched to desktop rows, priced on the template's desktop tables, asked and countered like laptops (`demand.desktops_enabled`). | `config/njt.yaml`, `njt/extract.py` |
| DEC-054 | Cash vs GST: the target includes GST, a cash price counts at × 1.09 against it (`pricing.cash_gst_factor`), a "+ GST" price like cash while traders bill 9%, an "incl GST" price as quoted. | `config/njt.yaml`, `njt/conversation.py` |
| DEC-074 | A To Purchase row whose Brand says "Any" or "All" fits any brand. | `njt/demand.py` |
| DEC-097 | NJT's master quotation sheet is a Google Sheet, read by Drive export whenever it changes, and vetted before use. | `njt/sources.py`, `config/njt.yaml` |
| DEC-122 | A Ryzen the template has no row for is priced as the nearest Intel tier, the lower (`pricing.ryzen_as_intel`). | `config/njt.yaml`, `config.py` |
| DEC-168 | 12th and 13th gen take DDR4 and DDR5: both valid, each at its own rate (`pricing.ddr4_and_ddr5_gens`). | `config/njt.yaml`, `config.py` |
| DEC-172 | RAM is valued as the ERP values it: for a processor of 5th gen or later, RAM that isn't a DDR4 row is priced on the "<size> DDR4" row. | `njt/erp_map.py` |
| DEC-195 | Targets come from NJT's ERP through our API inside it, on the Item Wizard's own calculation: the As Is buy price. The engine is the fallback (`erp_pricing.source`). | `pipeline.py`, `njt/erp_pricing.py` |
| DEC-196 | When the ERP can't price, the engine does, and NJT is told: one Escalations row per value the ERP lacks. | `njt/erp_map.py`, `njt/erp_pricing.py` |
| DEC-198 | Grade A in the ERP is NJT's to add; until the API returns it, the engine's Grade A target (flagged `grade_a_from_engine`). | `njt/erp_pricing.py`, `pipeline.py` |
| DEC-199 | The API is sent the RAM by its type, as the ERP names it ("8 GB DDR4"), compatible with the processor; the ERP's own logic is NJT's to keep. | `njt/erp_map.py` |
| DEC-201 | An old i3 (5th gen or older) in a lot is valued at 500 a unit (`lots.old_i3_max_gen`); a single one isn't bought (DEC-210). | `pipeline.py`, `config/njt.yaml` |
| DEC-209 | The ERP build's own calls: a barebone (no RAM or no disk) is priced on the engine, never through the ERP; the API's key goes in an `X-Purchase-Agent-Key` header (`ERP_MCP_API_KEY`). | `config/njt.yaml`, `config.py` |
| DEC-231 | ERP pricing is on before NJT's API is live: until it answers, the engine prices every offer (flagged `erp_unavailable`, the Control tab says why) and the ERP is tried again every hour. | `config/njt.yaml` |
| DEC-233 | Grade A from the ERP through our API (`grade_a_cost`): its cash target is the price / 1.18 (`erp_pricing.grade_a_cash_factor`); the engine's Grade A until it comes back (`erp_pricing.grade_a`). | `njt/erp_pricing.py`, `config/njt.yaml` |

## Reading messages

| Decision | Rule | Where |
|---|---|---|
| DEC-036 | "Import" isn't a condition value: it is read as unstated, so Grade A or As Is is asked. | `njt/extract.py`, `njt/normalise.py` |
| DEC-051 | Only whole computers are items: not phones, accessories or parts sold alone. An MRP or list price isn't the offer's price. | `njt/vocabulary.py`, `njt/pricing.py` |
| DEC-052 | The reading's output cap is 16,000 tokens (`llm.max_output_tokens`), stock lists 32,000 a part; an answer cut off at the cap is a failure of its own. | `config/njt.yaml`, `core/llm.py` |
| DEC-053 | A message naming a processor on more than 50 lines is read in parts of at most 50 (`extraction.item_lines_per_call`), each part seeing the whole message. | `config/njt.yaml`, `config.py` |
| DEC-060 | An answer or a revision is laid over its offer as read: each field the new message states wins, the rest keep their values (`carry_over` in `pipeline.py`). | `njt/conversation.py`, `pipeline.py` |
| DEC-076 | The model reads meanings; code decides: what the trader says is read for its meaning, and code turns it into values and flags. | `njt/conversation.py`, `njt/extract.py` |
| DEC-080 | A model of a laptop-only line ("Latitude 5490", "840 G7", "T480") is a laptop, flagged `device_from_model`. | `config/njt.yaml`, `njt/normalise.py` |
| DEC-082 | Offers are told apart by touch and screen size as well as processor, generation, RAM and storage. | `njt/conversation.py`, `pipeline.py` |
| DEC-095 | The web spec check: one web search per model (manufacturer pages first, cached) gives its shipped configurations; a mismatch is asked once, then goes to a person (`njt/specs.py`). | `pipeline.py`, `njt/conversation.py` |
| DEC-105 | The web spec check covers every generation of a model named without its generation. | `njt/specs.py` |
| DEC-106 | The same item with no model, sent again moments later, is one offer. | `config/njt.yaml`, `njt/conversation.py` |
| DEC-137 | A price between 20,000 and 50,000 that doesn't say per piece or for the lot is per piece, never asked, flagged (`pricing.price_kind_in_band`). | `config/njt.yaml`, `njt/normalise.py` |
| DEC-138 | A ThinkPad number written alone names Lenovo, an HP laptop number with its generation names HP, and a model's one screen size is used. | `config/njt.yaml`, `njt/vocabulary.py` |
| DEC-139 | "A+", "A++" and "A+++" are Grade A, flagged (`pricing.a_plus_is_grade_a`). | `njt/normalise.py`, `config/njt.yaml` |
| DEC-140 | A restated item is its offer: the same model as an open offer, with nothing stated that differs. | `njt/conversation.py` |
| DEC-189 | A detail sent on its own just before an offer (the grade, GST terms, a quantity) is that offer's (`conversation.loose_detail_minutes`). | `njt/conversation.py`, `config/njt.yaml` |
| DEC-192 | A reply to our requirement list ("1. … @18000", "Offer 1") is that requirement's offer, its device, brand and model taken from our line. | `njt/conversation.py`, `njt/pushes.py` |
| DEC-211 | An answer changes only the specs its own message says; an item said again with no model or price within `conversation.restated_item_minutes` is its offer; "already shared with your team" is noted and goes to a person; a watchdog on Meta's webhooks warns on the Control tab (`watchdog.*`). | `njt/conversation.py`, `pipeline.py` |
| DEC-242 | Approve Replies rows that are done (Sent, Cancelled, Expired, Not delivered) move to the Past Replies tab a day after they were made (`outputs.past_replies_after_hours`), checked hourly; rows waiting, held, failed or unconfirmed stay. | `jobs.py`, `core/sinks.py`, `core/store.py` |
| DEC-245 | The logs (Offers Log, Winning, Lost, Escalations, Lots, Approve Replies, Past Replies, Trader Questions, Pushes) show the newest row on top: new rows go under the header; `--setup-sheet` turns a tab still oldest first round once (run it with the agent stopped). Traders, FAQ, Control, Autonomy and PO Tracking are unchanged. | `core/sinks.py`, `njt/decide.py`, `jobs.py` |
| DEC-230 | Options that share words count as written in the message ("Latitude 7470 | 7480" holds "Latitude 7480"), so they aren't flagged as taken from the chat's history. | `pipeline.py` |

## Questions to traders

| Decision | Rule | Where |
|---|---|---|
| DEC-027 | Grade A offers are asked three checks: paint or body scratches, screen scratches, battery backup 2 hours or more (health 75%+); only those the item has (DEC-182). | `njt/conversation.py`, `njt/replies.py` |
| DEC-032 | Ask, don't assume: a detail the price depends on is asked, never assumed up front; defaults apply only after the asks run out (DEC-117). | `config/njt.yaml`, `njt/normalise.py` |
| DEC-034 | Questions follow `decide.ask_order`, the deal-breakers first, and asks never count as counters. Linked questions share a line (screen size and touch). All in one message since DEC-084. | `config/njt.yaml`, `njt/conversation.py` |
| DEC-041 | An open question or a draft holds the chat until it is answered; a counter waiting for an answer doesn't hold new offers back. | `njt/conversation.py` |
| DEC-064 | Grade and working are asked together ("Grade A or as-is? And are all pieces working?", `decide.ask_together`). | `config/njt.yaml`, `njt/conversation.py` |
| DEC-073 | Which offer an answer is for: the one it quotes; else what it names (a model number, else the brand); else the offer NJT's latest message was about. Still unclear, the trader is asked which. | `njt/conversation.py`, `njt/extract.py` |
| DEC-077 | A reply naming nothing goes to the offer the trader was just talking about, when every other offer was last discussed longer ago than `conversation.recent_offer_minutes`. | `njt/conversation.py`, `config/njt.yaml` |
| DEC-078 | A message that doesn't answer our question keeps it open, asked again once the chat is quiet. The same item sent again is its offer. One answer to a question about several offers answers each. | `njt/conversation.py`, `config/njt.yaml` |
| DEC-079 | A reply that names an item goes to that item only; only a reply naming no item answers every offer the question named. | `njt/conversation.py`, `njt/extract.py` |
| DEC-084 | Every missing detail goes in one numbered message, in `decide.ask_order`, with a check after each reply; the next message asks only what is left. | `njt/conversation.py`, `config/njt.yaml` |
| DEC-117 | Finish the flow, part 1: a detail still missing after the asks is assumed when it has a safe default (As Is, non-touch, no graphics card, working, cash, the model's screen), flagged and named in our message ("Assuming …"); that counter waits for a buyer. | `njt/conversation.py`, `config/njt.yaml` |
| DEC-119 | A grade not given after two asks is assumed As Is (the lower target), flagged and named with our price. | `config/njt.yaml`, `njt/conversation.py` |
| DEC-141 | One price or quantity is never spread over different models: the trader is asked which models it is for. | `njt/conversation.py`, `njt/replies.py` |
| DEC-154 | The first question message asks only the deal-breakers (`decide.ask_first`: the rate, grade and working, GST terms, quantity; the model while the ERP prices), the rest once the trader answers. | `njt/conversation.py`, `config/njt.yaml` |
| DEC-182 | Grade A checks only for what the item has: no battery question for a desktop or an all-in-one, no screen question for a desktop. | `njt/conversation.py` |
| DEC-187 | A mixed answer settles its question: some touch and some not is touch "mixed", flagged, priced on the default. | `njt/conversation.py`, `njt/plain.py` |
| DEC-190 | At most 4 questions in one message (`decide.max_questions`); touch, the graphics card and the screen size are asked once, then the defaults (`decide.ask_once`). | `config/njt.yaml`, `njt/conversation.py` |
| DEC-193 | Options in one message (several models, several processors) stay one offer to ask about, not an offer per combination. | `njt/replies.py` |
| DEC-210 | While the ERP prices, an offer naming no model is asked "Which model is it, sir?", once; a single old i3 hears "Sorry sir, we don't buy i3 5th gen and older." and stays on the Offers Log only. | `pipeline.py`, `config/njt.yaml` |
| DEC-213 | A masked price ("14---") is an open quote: asked once, "Please share your exact best price for closing, sir." | `njt/conversation.py`, `njt/normalise.py` |
| DEC-214 | The brand isn't asked when the model places it (its family, or the ERP's one brand for it); every brand is priced (`pricing.priced_brands: all`). | `njt/erp_map.py`, `pipeline.py` |
| DEC-215 | While the ERP prices, a model it holds is asked only what the ERP prices by: processor, RAM and storage, with the deal terms (`erp_pricing.ask_only_what_it_prices`). | `pipeline.py`, `config/njt.yaml` |
| DEC-218 | One nudge for a stalled chat: an hour after our question, counter or ask, "Sir, any update on this?", once per silence, never in a buyer's chat, for a lot or at night (`conversation.nudge_after_minutes`, `autonomy.nudge`). | `njt/conversation.py`, `config/njt.yaml` |
| DEC-229 | The graphics card isn't asked while the ERP prices (`erp_pricing.also_ask: []`): NJT puts it in the model's value. | `config/njt.yaml`, `pipeline.py` |

## Negotiation and outcomes

| Decision | Rule | Where |
|---|---|---|
| DEC-024 | The tolerance above target is 5%: within it an offer is Winning (`pricing.tolerance_pct`). | `config/njt.yaml` |
| DEC-046 | The agent acts on its own where it is safe. A counter goes on its own only past every gate in `autonomy.auto_counter`. The model drafts short answers to plain questions, with no numbers (`autonomy.llm_reply`). A question only a person can answer gets a holding reply. | `config/njt.yaml`, `njt/guardrails.py` |
| DEC-246 | Counters go on their own (`pricing.rules_confirmed` on, 10 Dec) for traders ticked `auto_counter`: our first two counters, the trader's price at most 1.5x our target (`max_ratio`, was 1.30), the deal at most 5 lakh (`max_value_inr`, was 3 lakh), nothing assumed. A counter past a limit is still drafted and goes once a buyer ticks it; over 2x target, or an offer over 100 units or 5 lakh, a buyer negotiates. | `config/njt.yaml` |
| DEC-247 | Every trader is in the automatic counters (`autonomy.auto_counter.trader_column` none): the Traders tab's `auto_counter` tick is no longer needed. A lot seller's counters still wait for a buyer (DEC-061). | `config/njt.yaml`, `njt/guardrails.py` |
| DEC-062 | An offer the agent can't take further goes to a person with a holding reply, never left silent. | `njt/conversation.py` |
| DEC-063 | After our last counter, a trader still pushing goes to a person with the negotiation so far: their prices, our counters, the target and the walk-away (the steps: DEC-083, DEC-086). | `njt/conversation.py`, `config/njt.yaml` |
| DEC-071 | Turning down NJT's price ("not possible" after our counter) is a push on price, never a decline: the offer stays open. | `njt/conversation.py`, `config/njt.yaml` |
| DEC-072 | An offer that reaches Winning on the trader's own price hears the recap, as an accepted counter does. | `njt/conversation.py`, `config/njt.yaml` |
| DEC-081 | The recap doesn't wait for a buyer: a Winning offer past its Grade A checks hears it even while a counter waits for approval. | `njt/conversation.py`, `njt/extract.py` |
| DEC-083 | Counters climb a ladder (`negotiation.ladder`: 0.95, 1.00, 1.05 × target), each step only after the trader came down, in their GST terms, rounded down to 100, never above the walk-away. | `njt/conversation.py`, `njt/replies.py` |
| DEC-085 | Finish the flow: an offer reaches a person once, when the agent has done all it can (built as DEC-117 and DEC-118; `conversation.finish_flow`). | `config/njt.yaml`, `njt/conversation.py` |
| DEC-086 | A hold ("Our rate stays at…") uses no step of the ladder. A trader still pushing after our best, or after two holds, goes to a person. | `njt/conversation.py`, `config/njt.yaml` |
| DEC-118 | Finish the flow, part 2: an offer only a person can price (Ask NJT, Grade B, an impossible config) is first asked what it lacks, then handed over once with a note of what was stated, assumed and not answered; the trader hears one closing message, never a price. | `njt/conversation.py`, `config/njt.yaml` |
| DEC-127 | A push on price without a number ("too low", "you tell me"): the first after a counter hears "What's your best price?", the second gets the next step (`negotiation.climb_on_push`). | `njt/conversation.py`, `njt/pushes.py` |
| DEC-143 | A large lot (over `decide.large_lot_qty` units or `decide.large_lot_value_inr`) goes to a buyer at once, with one message for the facts it didn't give (`decide.large_lot_first: facts`). | `njt/conversation.py`, `config/njt.yaml` |
| DEC-156 | A price above our band first hears "Your price is high sir, please share your best price.", once per offer, before any counter (`autonomy.price_high`). | `njt/conversation.py`, `config/njt.yaml` |
| DEC-180 | A large lot's facts are asked once, never what any of its messages gave. | `njt/conversation.py`, `njt/lots.py` |
| DEC-188 | A large lot goes to a buyer at once; its one message asks for photos and the QC list with the facts it lacks. | `njt/decide.py`, `njt/conversation.py` |
| DEC-241 | An item the trader calls a barebone or without processor (`decide.barebone_words`, in its own line, or in a message offering one item) goes to a buyer with "Noted sir, will check and get back to you": no processor, RAM or storage questions, no counter (since DEC-244: once the deal terms are given). | `pipeline.py`, `njt/decide.py`, `config/njt.yaml` |
| DEC-244 | A barebone in the trader's words (DEC-241) is first asked the deal terms it lacks (the rate, grade and working, GST, quantity), never what the item is, and goes to a buyer once they are given; the agent never names its own price for one. | `njt/decide.py`, `pipeline.py`, `njt/conversation.py` |
| DEC-237 | No counter, and no Winning, on a target at the pricing sheet's lowest price (`target_at_floor`: a desktop with no RAM and no disk lands there), nor when the trader's price is over `decide.max_ratio_to_counter` (2) times the target: Escalations, a buyer prices it. | `njt/decide.py`, `pipeline.py` |

## Fixed replies

| Decision | Rule | Where |
|---|---|---|
| DEC-056 | Replies read like a person on NJT's purchase team: English, or Hinglish when the trader writes it (the Traders tab's `language` overrides), quoting the message they answer. Every fixed text is in `njt/replies.py`. | `config/njt.yaml`, `njt/conversation.py` |
| DEC-058 | Holding replies go by kind, each quoting its message: a question only a person can answer, an offer or photo going to a person, a stock list. | `njt/conversation.py`, `config/njt.yaml` |
| DEC-065 | Each message quotes what it is about; a draft waiting for approval says why in plain words; statuses are in words. | `config/njt.yaml`, `njt/conversation.py` |
| DEC-067 | The agent's first message to a trader each day opens with the time of day ("Good morning sir!"), or "Hello sir" after a long pause. | `njt/conversation.py`, `config/njt.yaml` |
| DEC-069 | The greeting goes as a message of its own, before the agent's message. Each pass logs how long each step took. | `config/njt.yaml`, `jobs.py` |
| DEC-075 | An offer NJT doesn't need hears the not-needed reply once, quoting it, its items named when the message also offered what NJT needs (the wording: DEC-157). | `config/njt.yaml`, `njt/replies.py` |
| DEC-104 | The spec recheck question avoids "confirm" (a banned phrase): it ends "Is that right?". | `njt/replies.py`, `njt/specs.py` |
| DEC-115 | One holding reply for a burst: a list's, an offer's and a question's cover each other within `conversation.hold_same_kind_minutes`. | `njt/conversation.py` |
| DEC-133 | "Who is this?" in any words gets a fixed answer naming NewJaisa (the wording: DEC-161). | `njt/conversation.py`, `config/njt.yaml` |
| DEC-134 | "Stock hai" or "lot available" with no model gets "Thank you sir, which models do you have? Please share model, specs, quantity, rate and photos." | `njt/conversation.py`, `config/njt.yaml` |
| DEC-135 | A requirement message that went to a trader that day counts as the day's greeting. | `njt/conversation.py` |
| DEC-136 | An opt-out gets its confirmation only: it isn't read as a question, and no greeting goes with it. | `njt/conversation.py`, `njt/pushes.py` |
| DEC-144 | Every "who is this?" gets the answer, asked again later too. | `njt/conversation.py`, `njt/replies.py` |
| DEC-149 | An offer the agent's own repricing sends to a person tells the trader, as any hand-over does. | `njt/conversation.py` |
| DEC-150 | A message asking not to be messaged ("wrong number", "don't message me", "remove my number") is an opt-out, like STOP. | `njt/conversation.py`, `njt/pushes.py` |
| DEC-151 | A trader's answers about a lot hear "Noted sir, thanks.", several in a row one. | `njt/conversation.py`, `config/njt.yaml` |
| DEC-152 | A photo or video sent within `conversation.photo_offer_minutes` (30) after an offer goes on its row; other photos make one Escalations row per burst, saying what they are; "Noted sir", once per burst. | `njt/conversation.py`, `pipeline.py` |
| DEC-153 | A call request and a referral to another number each get a row on Trader Questions (the call reply's wording: DEC-191). | `njt/conversation.py`, `njt/replies.py` |
| DEC-157 | An offer NJT doesn't need hears "Ok sir, will be checking." (NJT's words). | `njt/replies.py` |
| DEC-161 | "Who is this?" and "how did you get my number?" each get a fixed answer naming NewJaisa Technologies, Bangalore. | `njt/conversation.py`, `njt/replies.py` |
| DEC-175 | Asked for our email or our details, the trader hears who we are and NJT's purchase email. | `njt/conversation.py`, `njt/replies.py` |
| DEC-176 | An email address written, or something sent by email, makes an Escalations row: the address to note, or the inbox to check. | `njt/replies.py`, `njt/conversation.py` |
| DEC-177 | A draft left for a buyer's tick has the trader hear the holding reply at once. | `njt/conversation.py` |
| DEC-179 | More opt-out wordings ("wrong person", "don't share me", the reading's own summary of one); a complaint about the agent's questions isn't one. | `njt/replies.py`, `njt/pushes.py` |
| DEC-181 | A mail mention hears its own words ("Noted sir, will check the mail and get back to you."); an email address hears "Noted sir, thanks.". | `njt/conversation.py`, `njt/replies.py` |
| DEC-191 | "Stock hai" and lists ask for photos too; a call request hears "Sure sir, please allow us some time, we will connect with you shortly." | `njt/replies.py`, `njt/conversation.py` |
| DEC-194 | A shorter hand-to-person message: what we have, and that the team will get back, with no long list of what is still to check. | `njt/replies.py` |
| DEC-203 | NJT's FAQ tab answers questions the agent has no fixed answer for, word for word and on its own (`autonomy.faq_reply: auto`). | `config/njt.yaml` |
| DEC-232 | "Stock nahi hai" on its own hears "No problem sir. Whenever you have stock, do let us know or share the list.", once per requirement round (`conversation.no_stock_reply`). | `njt/conversation.py`, `config/njt.yaml` |
| DEC-240 | Counter lines name each item as the trader wrote it (their line, cut before quantity, price and terms; the grade added when they didn't say it; our label otherwise), in the order they offered them, each going as soon as it is priced, a question out for another item holding none back; a details answer naming no item goes to the item asked for those details. GST included reads "taxpaid" for a trader who writes "tp" or "tax paid", "incl. GST" otherwise. | `njt/replies.py`, `njt/conversation.py` |
| DEC-243 | A question about one item of a message that offered several names the item under its heading, in the trader's words. | `njt/replies.py`, `njt/conversation.py` |
| DEC-238 | A counter or "Your price is high" about one item of a message that offered several names the item; prices below 1,000 are written in rupees ("Rs 800"); a counter waiting for a buyer's tick says, per item, the trader's price, the quantity and our cash target. | `njt/replies.py`, `njt/conversation.py` |

## Lots and stock lists

| Decision | Rule | Where |
|---|---|---|
| DEC-026 | Lots are in scope: recorded and priced for the buyers. No lot price goes to a trader without a buyer's approval (DEC-116). | `njt/conversation.py`, `njt/guardrails.py` |
| DEC-043 | Excel, CSV and old .xls stock lists are read like PDFs (`documents.xlsx_enabled`), with a row limit beside the page limit. | `njt/conversation.py` |
| DEC-045 | Stock lists as they arrive: in a workbook with several sheets only the trader's original (named with "SRC") is read (`documents.source_sheet_marker`); a list with one row per device becomes one row per distinct device with its count (`documents.merge_repeated_rows`); a model family names the brand when none is written, flagged (`pricing.brand_from_model`); both grades' targets are shown for the buyer, never compared or sent. | `pipeline.py`, `config/njt.yaml` |
| DEC-048 | Paperwork isn't escalated: the list reader says what a file is (stock list, invoice, delivery document, statement, certificate, PO), and paperwork stays on the Offers Log. | `njt/extract.py`, `njt/decide.py` |
| DEC-061 | Whether an offer is a lot is decided by the offer: a stock list file, a text offering more than `decide.text_list_over_items` (15) items, or one price for the whole batch. | `config/njt.yaml`, `njt/conversation.py` |
| DEC-091 | A stock list is one lot, quoted as a whole: one Offers Log row, one Lots row, and a quotation workbook holding every unit. | `pipeline.py`, `njt/conversation.py` |
| DEC-092 | A lot row's processor comes from its model when the row doesn't say: NJT's model table (`lots.model_cpu`), else a guess flagged for the buyer. | `pipeline.py`, `config/njt.yaml` |
| DEC-093 | Lot rows follow NJT's lot quotations for storage and device type: an SSD of 240-270 GB is 256, a size with no type a hard disk, a size the sheet lacks adds nothing; the device type from the model's name. | `njt/pricing.py`, `pipeline.py` |
| DEC-094 | A text listing more than 15 items, or with one price for the batch, is a lot too, on the Lots tab. A price that doesn't say per piece or for the lot is read from its size. | `njt/conversation.py`, `config/njt.yaml` |
| DEC-107 | A stock-list row that belongs to no lot is closed at the start of each pass, with no question and no sheet row. | `njt/conversation.py`, `njt/decide.py` |
| DEC-108 | A price for a whole batch that names no device, sent while the chat has a lot open, goes on that lot's row. | `njt/conversation.py`, `njt/lots.py` |
| DEC-110 | A stock-list row is priced without a brand, as NJT's lot quotations are; its brand from the model family when known. | `pipeline.py`, `njt/lots.py` |
| DEC-111 | Every unit of a stock list is in its quotation: non-computers as lines with no price, to price by hand. | `pipeline.py`, `njt/decide.py` |
| DEC-112 | The same stock list sent again (the same file) is the same lot. | `njt/conversation.py` |
| DEC-113 | A list's web spec searches are capped (`specs.max_models_per_lot`), when lots are searched at all (DEC-120). | `pipeline.py`, `njt/specs.py` |
| DEC-114 | A stock list's inspection (QC) sheet is joined to it by serial number, and what it found prices those units. | `pipeline.py`, `njt/lots.py` |
| DEC-116 | A lot gets NJT's price once a buyer approves it: the agent drafts the full-lot offer (or the buyer's `our_offer`), sent only on a buyer's tick, never above the drafted amount. | `njt/conversation.py`, `njt/guardrails.py` |
| DEC-120 | No web spec check for a lot's rows (`specs.lots: false`): their generation is checked against NJT's model table instead. | `config/njt.yaml`, `pipeline.py` |
| DEC-121 | A picture of a list or table is read like a file and quoted as a lot (`documents.image_enabled`). A photo of the devices is linked only: nothing is ever read off a device. | `njt/conversation.py`, `core/documents.py` |
| DEC-123 | A lot's quotation is NJT's own quotation template filled with the lot: the Summary is the quote, the Assumptions sheet holds the numbers it priced with, and its lines recalculate. | `njt/lot_workbook.py`, `pipeline.py` |
| DEC-197 | Lots are priced through the same ERP API, a whole list in one call, each line the ERP's price or the engine's, flagged. | `pipeline.py`, `njt/erp_pricing.py` |
| DEC-220 | Lists on the ERP: a generation read from the processor number ("i5-10310U" is 10th); a row with alternatives ("i3/i5") stays one line, priced at the lower (`lots.row_alternatives`); a row's device from the ERP's record of its model; the inspection's processor wins. | `pipeline.py`, `njt/lots.py` |
| DEC-221 | A list row naming a server, a switch or a printer (and no computer) isn't an item; the maker written just before a model is read as its brand. NJT's metrics come from the daily tables (`njt/metrics.py`). | `pipeline.py`, `njt/lots.py` |
| DEC-225 | Pictures of one stock list sent together are one lot (`documents.join_picture_bursts`): the same sender, each within 60 s of the one before, no caption after the first, nothing else between them. | `njt/conversation.py`, `core/store.py` |

## Buyers and takeover

| Decision | Rule | Where |
|---|---|---|
| DEC-099 | Which buyer messages take a chat over is a switch, `conversation.echo_takeover_hours`: null since DEC-184, so every one does. | `njt/conversation.py`, `config/njt.yaml` |
| DEC-159 | A buyer's message from the WhatsApp Business app pauses the agent in that chat (`guardrails.takeover_pause_hours`): 1 hour, 30 minutes since DEC-248. | `config/njt.yaml` |
| DEC-248 | The pause after a buyer's message is 30 minutes (was 1 hour). The trader's open offers stay the buyer's after it, and a new offer within 3 hours of the buyer's message is still theirs (DEC-185). | `config/njt.yaml` |
| DEC-184 | Every buyer message from the app pauses the agent (`conversation.echo_takeover_hours: null`). | `config/njt.yaml`, `njt/conversation.py` |
| DEC-185 | A chat a buyer is handling stays theirs for 3 hours after their last message: a new offer then is the buyer's, with no question from the agent (`guardrails.buyer_active_hours`). | `njt/conversation.py`, `config/njt.yaml` |
| DEC-186 | Words about a call that happened send the offers discussed to a person. | `njt/replies.py` |
| DEC-216 | Wanting to talk ("I want to discuss with you") is a call request. | `njt/replies.py` |
| DEC-185 (fixed 9 Dec) | A trader's answer to an offer a buyer is handling keeps it the buyer's (before, the answer gave it back to the agent). | `njt/conversation.py` |

## Requirement messages

| Decision | Rule | Where |
|---|---|---|
| DEC-042 | A requirement is one line: brands, models as NJT wrote them, processors grouped by tier ("i5 8th/10th"). | `config/njt.yaml` |
| DEC-096 | No follow-up template: the trader's next list is the reminder (`pushes.max_follow_ups: 0`). | `njt/pushes.py`, `njt/demand.py` |
| DEC-098 | A trader's words about their own business (dealing only or also in a group, having left the business) update the Traders tab with a dated note (`pushes.profile_updates`). | `jobs.py`, `njt/extract.py` |
| DEC-101 | Meta's messaging limit counts different people in a rolling 24 hours (`pushes.daily_cap`). | `config/njt.yaml`, `njt/pushes.py` |
| DEC-102 | A requirement message holds up to 7 lines (`pushes.max_requirements_per_push`); a longer list shows its first 7 and points to LIST. | `config/njt.yaml` |
| DEC-142 | One numbered line per requirement: outside the 24-hour window the approved template for that many lines (`njt_requirement_list_<n>`), inside it the same words as text (`pushes.free_form_in_window`). | `config/njt.yaml`, `njt/pushes.py` |
| DEC-146 | A trader's group gets its list as `njt_group_list_<n>`: text only, one numbered line each. | `config/njt.yaml`, `njt/pushes.py` |
| DEC-155 | Another number given to message stops the requirement messages to this one: `opted_in` unticked with a note, and "Thanks sir, noted. We'll stop our messages on this number." | `njt/conversation.py`, `njt/pushes.py` |
| DEC-158 | No requirement messages or promise reminders on Sundays or Karnataka bank holidays (from RBI, `njt/holidays.py`; the `holidays` list in config as the fallback). | `njt/pushes.py`, `config/njt.yaml` |
| DEC-163 | Requirement messages: one deal at a time (none while an offer of theirs had a message in 48 hours), at most once in 3 days, only what is relevant, at the trader's usual hour (10:00 until known), never 21:00-08:00 (`pushes.*`). | `njt/pushes.py`, `config/njt.yaml` |
| DEC-173 | Requirement lists put To Purchase's Priority Ranking P1 rows (and High Priority rows) first, then the rest in rotation, P2 before unranked (`pushes.rotate`). | `njt/pushes.py`, `njt/demand.py` |

## Memory

| Decision | Rule | Where |
|---|---|---|
| DEC-164 | Per-trader memory: after a chat goes quiet, a second model keeps the facts that matter later (terms for all their stock, what they deal in, stock, language, promises), dated and quoting the trader, never a price; a promise gets up to two reminders (`memory.*`). | `config/njt.yaml`, `njt/conversation.py` |
| DEC-217 | A buyer's `memory_notes` is read into memory's facts (language, terms for all stock, what they deal in, calls), never an amount, kept when the note is cleared; the `memory` column is locked. | `jobs.py`, `njt/memory.py` |

## Sending, channel and running

| Decision | Rule | Where |
|---|---|---|
| DEC-014 | The reading model and its effort come from config (`llm.model`, `llm.reasoning_effort`): `gpt-6.1-sol`, low. | `config/njt.yaml` |
| DEC-018 | Before anything goes out in a chat, the agent waits for the trader to be quiet there (`conversation.quiet_window_seconds`, 30 s since DEC-059 and DEC-132); each new message restarts the wait. Recording is never delayed. | `config/njt.yaml`, `njt/conversation.py` |
| DEC-057 | One process, `purchase_agent.serve`, runs the webhook and the jobs together on one machine. | `jobs.py`, `serve.py` |
| DEC-059 | A reply about 30 s after the trader's last message: a pass runs as each message arrives and as its quiet time ends, and several new messages are read at once (`extraction.parallel_reads`). | `config/njt.yaml`, `jobs.py` |
| DEC-066 | Whether the trader seems done with an offer (a full answer, an acceptance) decides when the agent acts; the quiet time is 30 s in every case (DEC-132). | `njt/conversation.py`, `config/njt.yaml` |
| DEC-068 | Speed: NJT's pricing files and To Purchase stay loaded between passes, and a complete message's reply goes in the pass that read it. | `njt/conversation.py`, `jobs.py` |
| DEC-070 | The webhook keeps each message on a worker thread and answers Meta at once; the log has a line per message. | `jobs.py`, `serve.py` |
| DEC-088 | For testing on a laptop, `serve --quick-tunnel` opens a temporary Cloudflare address (`serve.cloudflared`). | `serve.py`, `config/njt.yaml` |
| DEC-103 | Photos, files and quotations go to NJT's shared drive "NJT Quotations" (its Media and Quotations folders); the agent's account adds and moves files, never deletes them. | `config/njt.yaml` |
| DEC-124 | Meta's Cloud API is the channel (`core/channel/meta_cloud.py`), behind the same interface as the fake Meta used for development. | `config.py`, `webhook/app.py` |
| DEC-125 | Traders' WhatsApp groups (a group per trader, on a second number) are built, not live: a group's messages are read into a chat of its own. | `jobs.py`, `njt/conversation.py` |
| DEC-126 | The agent runs on Meta's Cloud API directly, on NJT's purchase number. Buyers keep the number in the WhatsApp Business app (coexistence), and their messages arrive as echoes. | `core/channel/meta_cloud.py`, `config/njt.yaml` |
| DEC-129 | Groups: two numbers on one agent and one webhook (`groups.phone_number_id`). | `core/channel/meta_cloud.py`, `jobs.py` |
| DEC-130 | In a trader's group, who is who comes from its Trader Groups row only: the trader's numbers and NJT's members, never a guess. | `jobs.py`, `njt/decide.py` |
| DEC-131 | Test numbers that may get messages while live sending is off go in `.env` (`ALLOWED_TEST_RECIPIENTS`). | `config/njt.yaml`, `njt/guardrails.py` |
| DEC-132 | 30 s of quiet whatever the trader's message. Right before anything goes, a newer message of theirs not yet read holds it. | `njt/conversation.py`, `config/njt.yaml` |
| DEC-145 | Live for every trader ticked `agent_enabled` (`channel.live_sending` on, `channel.pilot_traders_only` off). | `config/njt.yaml` |
| DEC-178 | A message the agent starts itself waits for the morning in `conversation.night_hours` (21:00-08:00), unless the trader wrote in the last 30 minutes. | `config/njt.yaml`, `njt/conversation.py` |
| DEC-222 | A question unanswered for `decide.ask_timeout_hours` waits for its nudge (an evening one: the morning's) and goes to a person `conversation.nudge_handover_hours` (4) after it; each send records how long the trader waited and why (`reply_timing`); a number not on the Traders tab that sends an offer is added, unticked (`conversation.add_unlisted_traders`). | `njt/conversation.py`, `config/njt.yaml` |
| DEC-224 | The data capture is the agent's only log, beside the server's `data/logs/serve.log` (`capture.*`). | `core/capture_ship.py`, `watchdog.py` |
| DEC-239 | The Control tab warns when the last `watchdog.reading_failures` (3) AI calls all failed (no credit, a bad key): a warning only, cleared by the next call that works. | `watchdog.py`, `core/llm.py` |
| DEC-249 | Past WhatsApp's 24 hours no message is drafted (none could go): an open offer goes to a person, a Winning offer waits, and what it waited for goes once the trader writes again. Before, such a draft expired and was drafted again at every pass. | `njt/conversation.py` |
| DEC-250 | The webhook watch counts only the purchase number's events (another number on a shared WhatsApp account no longer hides its silence), adds up its quiet hours across nights, and warns when its webhook settings change. | `watchdog.py`, `core/store.py` |
| DEC-252 | A 10-digit Indian mobile on the Traders tab is read with 91 in front, for knowing the trader, writing on their row and sending their requirement list; no message goes to a number without a country code. | `njt/guardrails.py`, `jobs.py`, `njt/pushes.py` |
| DEC-253 | Messages a trader sends in the same second are read with each other: a message's context holds those sent in its second that came in before it (WhatsApp times messages to the second). | `core/store.py`, `jobs.py`, `njt/conversation.py` |
| DEC-254 | (PUR-CR-024, Vishesh, 31 Dec 2026) **GST extra is 9% or 18%: asked, never assumed.** "900+" or "GST extra" without a rate asks "Is the GST extra 9% or 18%?"; the rate is read by code from the trader's words, never by the model alone; until told, the price isn't compared or countered. At 18% a price counts as × 1.18 against the quote. GST terms not answered after the asks go to a person (was: cash). Cash stays at 9%. **Working in the ERP:** a message for approval is one Agent Review (its `agent_ref`), approved there, sent once, marked Sent; every price we offer is an Offer Round on the Purchase Bid; an accepted price waits there for a person (the agent approves no bid); a buyer's offer for a lot is read from the bid. While the ERP is in charge and doesn't answer, nothing is sent. | `njt/gst.py`, `njt/erp_sync.py`, `njt/normalise.py`, `pipeline.py`, `njt/conversation.py`, `config/njt.yaml` |

## The sheet and records

| Decision | Rule | Where |
|---|---|---|
| DEC-028 | PO deadlines from To Purchase: a PO within 5 days of a row's Date Added, the goods within 10 (the PO Tracking tab). | `config/njt.yaml`, `jobs.py` |
| DEC-049 | Buyer alerts on WhatsApp (a digest at most every 30 minutes, a daily summary) are built and switched off (`alerts.enabled`); the sheet is the record. | `simulate.py`, `jobs.py` |
| DEC-109 | A lot's Offers Log row shows its units, the average As Is and Grade A targets per priced unit, and the trader's ask. | `njt/decide.py` |
| DEC-128 | A row of a stock list never gets a sheet row of its own: the lot's row and its quotation carry it. | `njt/decide.py` |
| DEC-147 | Every shared tab ends with a `channel` column: DM or Group. | `njt/decide.py`, `pipeline.py` |
| DEC-174 | The Offers Log shows NJT's target at both grades for every offer the engine can price: for the buyer only, never compared or sent. | `pipeline.py` |

## Selling NJT's excess spares (EXI)

| Decision | Rule | Where |
|---|---|---|
| DEC-234 | NJT's excess spares list (ERP's weekly Excess Sales RFQ) goes on the purchase number: ERP posts it to `/erp/send` with an `excess` block and the trader's Excel; inside the 24 hours the file and ERP's text, outside them the approved template `njt_excess_list` (document header). While a list is open in a chat, a reply quoting it, our Excel sent back, or numbered lines ("3 20 900") is read by code (a quoted reply in words by prompt `excess_reply_v1`, its prices only as the trader wrote them) and goes to ERP's `excess.agent_api.submit_quote`, never to the purchase reader; ERP decides every price and the agent sends ERP's answer through the sending locks (both kill switches, test numbers, staff, a buyer's takeover, the 24 hours). Off until `excess.enabled`. | `njt/excess.py`, `webhook/app.py`, `jobs.py` |
