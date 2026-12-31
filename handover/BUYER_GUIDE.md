# Buyer guide: working with the purchase agent

For NJT's buyers. Updated 3 Dec 2026.

The agent answers traders on NJT's purchase number. It reads their offers (text, and stock lists sent as files or pictures), prices them against NJT's target, asks for what is missing, counters within NJT's limits, and records every offer in the Google Sheet "NJT Purchase Agent". **It never buys.** It never accepts an offer or promises a payment, a PO or a delivery, and every price it sends says "subject to confirmation". You confirm every deal.

You work in two places: the sheet, and the WhatsApp Business app on the purchase number (the same number the agent uses).

## 1. Every day

Check these tabs a few times a day, in this order. In each, the newest row is on top.

| Tab | What is there | What you do |
|---|---|---|
| **Escalations** | offers and messages that need a person: an offer the agent can't price, a large lot, a question it can't answer, an email, photos with no offer. Each row has the reason and a suggested next step. | Write your name in `assigned_buyer`, deal with it (reply to the trader from the app if needed), tick `resolved`. |
| **Approve Replies** | messages waiting for your tick: counters, lot offers, and answers the agent drafted. For a counter or an answer, the trader has already heard "will check and get back to you". A row whose `mode` says it is a suggestion is for you to send yourself from the app. | Read `draft_text`. To change it, type your version in `edited_text`. Tick `approve`: it goes within seconds. A draft you leave unticked is never sent, and lapses when WhatsApp's 24 hours run out. |
| **Past Replies** | Approve Replies rows that are done (sent, cancelled, expired or not delivered), moved here a day after they were made | Nothing: it is the record. |
| **Trader Questions** | questions the agent couldn't answer, traders who asked for a call, other numbers they gave | Reply or call, then tick `handled`. |
| **Winning** | offers at or near NJT's target, waiting for you | Confirm the deal with the trader yourself, then set `status` to `bought` or `dropped`. |
| **Lost** | offers that ended without a deal: the trader declined, didn't reply, or stayed above our price | Read it; nothing to tick. |
| **Lots** | every stock list, quoted as one lot. `quotation` opens NJT's quotation template filled with the lot; `file_link` is the trader's own file. | Decide. To make an offer, write it in `our_offer` in lakhs (`10.5`, or `10.5 cash`; GST included when it says neither and the trader didn't). When every unit is priced, the agent drafts NJT's As Is quote by itself. Either way the message waits in Approve Replies and goes only when you tick approve, never above the drafted amount. |
| **Control** | `sending_enabled`, and `sources_warning`: anything that needs a look (NJT's files, the ERP, WhatsApp) | If a warning stays, tell whoever looks after the agent. |

The **Offers Log** has every offer, whatever happened to it: its outcome, status, flags (anything assumed or unusual, in words), NJT's target at both grades, and `price_source` (whose price the target is).

**When the ERP is in charge** (Purchase Settings, Bot Data Source = ERP Primary) the same work is in the ERP, not in the Sheet: approve messages in **Agent Review** (Approve, or Edit & Approve), see every price we offered and what the trader said on the **Purchase Bid**, and make an offer for a full lot in the bid's **Our Offer for the Full Lot**. An accepted price waits on the bid for your approval. With *Sheets + ERP Mirror* the ERP only shows it: keep approving in the Sheet.

**GST:** when a trader writes "900+" or "GST extra", the agent asks whether it is 9% or 18% and compares only once it knows.

## 2. Talking to a trader yourself

- **For a quick reply, just answer from the WhatsApp Business app.** The agent stops in that chat for 30 minutes, and the trader's open offers become yours: it won't come back to them. A new offer within 3 hours of your last message is yours too. The agent records it and asks nothing.
- **For longer (a call, a deal you are running), tick `buyer_has_it` on the Traders tab.** The agent sends that trader nothing (no questions, counters, reminders or requirement lists) until you untick it. Everything they send is still recorded.
- **Before you untick it, write in `memory_notes` how the deals ended** ("bought", "dropped", "agent can continue"). The agent reads the note first. If it doesn't say, a row on Trader Questions asks you, and the trader hears nothing meanwhile.
- **After a call, put what matters later in `memory_notes`:** their language, GST terms or grade for all their stock, singles or lots, what they deal in, the best time to call. The agent uses it from then on. Amounts in a note are ignored: prices always come from NJT's target.

## 3. The Traders tab

| Column | Meaning |
|---|---|
| `phone` | The trader's WhatsApp number. With or without +91 and spaces: a 10-digit mobile is read as Indian. A number on two rows: the lower row counts. |
| `agent_enabled` | Ticked: the agent talks to this trader. Unticked: it says nothing to them (still records everything). |
| `opted_in` | Ticked: they get NJT's requirement lists. A trader who asks to stop is unticked by the agent. |
| `buyer_has_it` | Ticked while you handle the trader yourself (section 2). |
| `memory_notes` | Your notes, read by the agent (section 2). |
| `memory` | What the agent remembers about the trader (their terms, what they deal in, stock, promises), written by the agent. It is locked: write in `memory_notes` instead. |
| `lot_seller` | Ticked: every counter to them waits for your approval. |
| `auto_counter` | Not needed since 10 Dec: the agent's first two counters to every trader go without your tick when the offer is safe (their price at most 1.5 times our target, the deal at most 5 lakh, nothing assumed). A lot seller's counters, and any other, wait for your tick on Approve Replies. |
| `language` | English or Hinglish; blank: as the trader writes. |
| `laptop`, `desktop`, `mac`, `chromebook`, `aio` | What they deal in: the requirement lines they get. None ticked: all. The agent changes these, with a dated note, when a trader says so. |
| `notes` | Your notes, and the agent's dated notes. |

- **A new number that sends an offer** is added by the agent at the bottom, with `agent_enabled` unticked and a dated note. Tick `agent_enabled` if the agent should answer them.
- **Fill in a row one cell at a time.** A whole row pasted in is refused, because its `memory` cell is locked.

## 4. Requirement lists

The agent sends NJT's open requirements from the To Purchase sheet:
- each trader at most once in 3 days, at the hour they usually write (10:00 until it knows), never between 21:00 and 08:00, on Sundays or on Karnataka bank holidays;
- only what they deal in, and none while a deal with them is under way;
- up to 7 numbered lines, P1 rows of the Priority Ranking column first, urgent rows marked (Urgent).

To change what goes out, change the To Purchase sheet. The Pushes tab shows what was sent.

## 5. The FAQ tab

Questions and answers in NJT's own words (`question`, `answer`, `answer_hinglish`, tick `active`). When a trader asks something the agent has no fixed answer for, it sends the matching row's answer word for word. Keep prices and commitment words (payment, PO, advance, confirmed) out of the answers: a row with one is never sent, and the question comes to Trader Questions instead.

## 6. What traders hear from the agent

- A short holding reply when a person must look ("Noted sir, will check and get back to you.").
- Questions about what is missing, numbered, in one message.
- "Your price is high sir, please share your best price." before any counter, then counters below target, at target and just above, always "subject to confirmation".
- A recap of a good offer, then your confirmation.
- When it hands an offer to you: "Thanks sir. We have your offer as: … Our team will get back to you shortly."

Every message it can send is in `reply_templates.md`. It writes no messages of its own at night (21:00 to 08:00); a trader who wrote in the last 30 minutes still gets an answer.

## 7. Stopping it

- **One trader:** untick `agent_enabled` on the Traders tab, or tick `buyer_has_it`.
- **Everything, at once:** untick `sending_enabled` on the Control tab. Nothing goes to any trader until it is ticked again. Messages are still read and recorded.
