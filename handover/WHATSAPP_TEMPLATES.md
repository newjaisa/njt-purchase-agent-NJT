# WhatsApp message templates (reworked to NJT's review, 7 Nov)

Business-initiated messages need Meta-approved templates. That covers the requirement messages, and anything sent more than 24 hours after a trader's last message. Free-form replies are only allowed inside the 24-hour window; their wording is in `reply_templates.md`. Templates are registered on the purchase number's WhatsApp account in NJT's Meta business and approved by Meta. All six below were submitted on 16 Nov 2026, as written here, and approved, all as marketing (Meta moved the three asked as utility). `uv run python -m purchase_agent.njt.templates --status` shows them; `--submit` sends any the account lacks. The wording in `njt/templates.py` must match this page.

Reworked 7 Nov to NJT's review of the first drafts: a greeting with the trader's name and the time of day; the day's requirements every morning at 10:00, in as much Hinglish as reads naturally; at 17:00 only the requirements added since, or marked High Priority in To Purchase (DEC-096).

**When they go, since 25 Nov (DEC-163, agreed with NJT):** each trader gets the list at most once in 3 days, at the hour they usually write (10:00 until the agent has seen them write on 3 days; never 21:00 to 08:00), not while a deal with them is under way (an offer with a message in the last 48 hours), never on Sundays or Karnataka bank holidays, and only the requirements relevant to them (`HANDOVER.md` section 2b). The templates' words are unchanged. Section 2c adds the promise reminder (memory), approved as utility.

Notes for submission:
- **Category:** Meta decides at review and treats anything unclear as marketing; a line such as "aaj kuch units close karte hain" is promotional. Submitting as `MARKETING` avoids a rejection that would delay going live; marketing is the dearer category. Record whatever Meta assigns (`pushes.categories`).
- **Language:** `en`. The text is Hinglish in Latin script, which is common for Indian businesses under `en`; if Meta objects, it can be resubmitted.
- **Variables:** never at the very start or end of the text, never two side by side, and far fewer than the fixed words (Meta's rules as providers describe them). Each value stays on one line: no line breaks, no long runs of spaces.
- Meta asks for sample values when you submit, so examples are given below. They are invented.
- No em dashes, no emojis, no prices.
- Meta refuses a body that ends with a variable (a full stop after it doesn't help), and one with too few words for its variables (16 Nov: both alert texts below were reworded for this).

---

## 0. Trader intro and opt-in (not a template)

NJT staff post this in their existing trader groups or send it from their own phones. The trader's first message to the new number opens the 24-hour window and serves as their opt-in. Record it in the Traders tab.

> Hi, this is NewJaisa. Our purchase requirements will now come from +91XXXXXXXXXX. Please save it and send "Hi" there to get them. You can send offers there anytime, and reply STOP there to stop requirement messages.

A wa.me link with prefilled text makes this one tap: `https://wa.me/91XXXXXXXXXX?text=Hi`

## 0a. `njt_intro_requirements` (a trader's first message from this number)

Approved by Meta. Not sent by the agent: its automatic use as a trader's first message was removed on 11 Nov and can be put back if needed. Kept here so the approved wording is on record.

Body:
> Namaste {{1}} ji! Ye NewJaisa ka naya purchase number hai, please save kar lijiye. Aaj ki requirements: {{2}}. Stock ho to model, config, condition (Grade A ya as-is), qty aur rate yahin bhejiye.

Footer: `Reply STOP to stop these messages`

Quick-reply buttons: `Stock hai` · `Stock nahi hai` · `Stop messages`

| Variable | Meaning | Sample |
|---|---|---|
| {{1}} | the greeting name (`pushes.greet_as`, "Sir") | Ramesh |
| {{2}} | one-line requirement list | Dell/HP i5 8th/10th 50 pcs \| HP 840 G5/G6 i5 40 pcs \| +2 more, reply LIST |

## 1. `njt_daily_requirements` (the one-line list; replaced by section 2a's numbered lists since 18 Nov)

The day's open requirements, to every opted-in trader whose item groups match them (laptop, desktop, Mac, Chromebook, all-in-one).

Body:
> Good morning {{1}} ji! Aaj ki requirements: {{2}}. Stock ho to model, config, condition (Grade A ya as-is), qty aur rate bhejiye. Aaj kuch units close karte hain!

Footer: `Reply STOP to stop these messages`

Quick-reply buttons: `Stock hai` · `Stock nahi hai` · `Stop messages`

| Variable | Meaning | Sample |
|---|---|---|
| {{1}} | trader name | Ramesh |
| {{2}} | one-line requirement list | Dell/HP i5 8th/10th 50 pcs \| HP 840 G5/G6 i5 40 pcs \| +2 more, reply LIST |

When the trader replies (any button or text), the window opens. The full list goes as free text only when they ask for it: "LIST", or a question about what NJT is buying.

## 2. `njt_new_requirements` (at 17:00, only when there is something new; not sent since 19 Nov, DEC-148: one message a day)

Only the requirements added to To Purchase since the last message to that trader, or marked High Priority there; none at all when there are none. High Priority lines come first, marked `(Urgent)`.

Body:
> Hi {{1}} ji, {{2}}! Nayi requirement: {{3}}. Stock ho to rate aur qty bhejiye, jaldi close karna hai.

Footer: `Reply STOP to stop these messages`

Quick-reply buttons: `Stock hai` · `Stock nahi hai` · `Stop messages`

| Variable | Meaning | Sample |
|---|---|---|
| {{1}} | trader name | Ramesh |
| {{2}} | the time of day's greeting | good evening (17:00) |
| {{3}} | one-line list of what's new | (Urgent) HP 840 G6 i5 8th 30 pcs \| Lenovo T480 i5 8th 20 pcs |

The earlier follow-up (`njt_requirement_followup`, sent once a day after a push nobody answered) is no longer needed: the trader's next list is the reminder (at most once in 3 days since 25 Nov, DEC-163). It stays out of the submission unless NJT wants it.

## 2a. `njt_requirement_list_1` to `njt_requirement_list_7` (one requirement per line)

Submitted 18 Nov 2026, because NJT found the one-line list hard to read, and approved by Meta the same day as marketing. Since DEC-142 the agent sends them for the requirement message (the 10:00 one until 25 Nov, each trader's own hour since, DEC-163) to a trader outside the 24-hour window (`pushes.list_template`); a trader who wrote in the last 24 hours gets the same words as plain text, with no template to pay for (`pushes.free_form_in_window`). Traders' groups keep their one-line templates (groups have their own number), and get numbered lines when their window is open.

A variable can't hold a line break, and can't be sent empty. So the numbered lines are part of the template's own text, and there is one template for each list length, from 1 to 7 (`pushes.max_requirements_per_push`). A list of 3 goes as `njt_requirement_list_3`. A list longer than 7 shows its first 7, and the last sentence points to LIST for the rest. Every list has the same wording, with the time of day in {{2}} (the 17:00 message isn't sent since 19 Nov).

Header: `NewJaisa requirements`

Body (`njt_requirement_list_3`; the others differ only in the number of lines):
> Hi {{1}} ji, {{2}}! Hamari requirements ye hain:
>
> 1\. {{3}}
> 2\. {{4}}
> 3\. {{5}}
>
> Aapke paas stock ho to model, config, condition (Grade A ya as-is), qty aur rate yahin bhejiye. Poori list ke liye LIST likhiye.

Footer: `Reply STOP to stop these messages`

Quick-reply buttons: `Stock hai` · `Stock nahi hai` · `Stop messages`

| Variable | Meaning | Sample |
|---|---|---|
| {{1}} | the greeting name (`pushes.greet_as`, "Sir") | Ramesh |
| {{2}} | the time of day's greeting | good morning |
| {{3}} onwards | one requirement each, on its own line; urgent ones first, marked `(Urgent)` | Dell Latitude 5490/5400 i5 8th 50 pcs |

The whole message with its lines filled in must stay within Meta's 1,024 characters for a body, so a very long line is shortened.

## 2b. `njt_group_list_1` to `njt_group_list_7` (a trader's group, text only)

Built and submitted 19 Nov 2026 (DEC-146): `_1` to `_6` approved by Meta the same day, as marketing; `_7` still in review. Meta sends no interactive message to a group, so the list templates' quick-reply buttons would stop a group's requirement message outside its 24-hour window. A group gets these instead: text only, one numbered line each, as `groups.list_template`. Meta refuses a template whose body and footer repeat another's, so they have words and a footer of their own. Inside the group's window it gets the same words as plain text.

Header: `NewJaisa requirements`

Body (`njt_group_list_3`; the others differ only in the number of lines):
> Namaste {{1}} ji, {{2}}! Is group ke liye NewJaisa ki requirements:
>
> 1\. {{3}}
> 2\. {{4}}
> 3\. {{5}}
>
> Stock ho to model, config, condition (Grade A ya as-is), qty aur rate isi group mein bhejiye. Poori list chahiye to LIST likhiye.

Footer: `Reply STOP to stop requirement messages in this group`

No buttons. Variables as section 2a.

## 2c. `njt_promise_followup` and `njt_promise_followup_hi` (a trader's promise, outside their 24 hours)

Approved by Meta as utility. Memory's reminder (`HANDOVER.md` section 2a) when something a trader said they would send or do falls due and their 24-hour window has closed (`memory.reminder_template`); inside the window the reminder goes as plain text (`reply_templates.md`). {{1}} is the greeting's name (`pushes.greet_as`), {{2}} what they promised, in a few words naming the thing, never a quantity or a price ("stock list", "5420 offer"). The Hinglish one goes to a trader the agent writes to in Hinglish.

> Hi {{1}} ji, following up on the {{2}} you mentioned. Please share an update here when it's ready.

> Namaste {{1}} ji, aapne {{2}} ke baare mein bola tha. Koi update ho to yahin bhej dijiye.

At most two per promise, 2 days apart; never at night, on Sundays or bank holidays, in a group (a person follows up there), or to a trader who opted out.

## 3. `njt_offer_followup`

For a trader who went quiet after NJT's counter, when the 24-hour window has closed. The price in {{3}} must pass the same guardrail as any price message: it must be the computed counter, never above walk-away.

Body:
> Hi {{1}}, about your {{2}}: our rate was Rs {{3}}/pc, subject to confirmation. Let us know if it works.

| Variable | Meaning | Sample |
|---|---|---|
| {{1}} | trader name | Ramesh |
| {{2}} | item summary | Dell 5490 i5 8th 8/256, 60 pcs |
| {{3}} | counter price | 16,500 |

## 4. Opt-out confirmation (free text, inside the window)

> Ok, no more requirement messages from us. You can still send offers here anytime.

Hinglish, when the trader writes Hinglish: "Theek hai, ab requirement messages nahi bhejenge. Offers kabhi bhi yahan bhej sakte hain." ("Done" is a banned phrase, so it never starts with it.)

## 5. `njt_buyer_alert` (to NJT's buyers, DEC-049)

**Not sent:** buyer alerts are switched off (`alerts.enabled: false`). When on: sent at most every 30 minutes, only when something new needs a person. Counts and the sheet's link only: never a price, a trader's name or a message. Expected category: utility.

Body:
> NJT purchase agent: {{1}} need you. Open the sheet {{2}} to see them.

| Variable | Meaning | Sample |
|---|---|---|
| {{1}} | what's new since the last alert | 3 escalations, 2 trader questions, 1 reply to approve or send |
| {{2}} | the purchase sheet's link | https://docs.google.com/spreadsheets/d/… |

## 6. `njt_daily_summary` (to NJT's buyers, DEC-049)

**Not sent:** switched off with the buyer alerts. When on: once a day at 09:00, for the day before; none after a day with nothing in it.

Body:
> Good morning! NJT purchase agent summary for {{1}}: {{2}}. Open the sheet {{3}} to see the details.

| Variable | Meaning | Sample |
|---|---|---|
| {{1}} | the day | 18 Oct |
| {{2}} | its numbers | 42 offer items, 6 Winning, 3 Lost, 5 escalated, 81% handled by the agent |
| {{3}} | the purchase sheet's link | https://docs.google.com/spreadsheets/d/… |

## 7. `njt_excess_list` (NJT selling its excess spares, EXI, DEC-234)

**Not approved yet.** Create it in WhatsApp Manager (Message templates > Create): `purchase_agent.njt.templates --submit` doesn't submit it, because a document header needs a sample file uploaded through Meta's resumable upload. Expected category: marketing (it offers goods for sale). Language: English (`en`). Until it is approved, a trader outside the 24 hours gets the list by email only (ERP falls back).

Header: **Document** (sample: any small `.xlsx`, e.g. `NewJaisa-Excess-sample.xlsx`). The agent sends the trader's own Excel in it.

Body:
> Hi {{1}}, NewJaisa has {{2}} excess spare parts for you this week, tested, with a 7-day DOA replacement. The list is attached. Reply here with item number, quantity and your price per piece, one item per line (for example 3 20 900), or fill your prices on this link: {{4}}. Prices valid till {{3}}. Orders are processed first come, first served.

Footer: `Reply STOP to stop these messages`

| Variable | Meaning | Sample |
|---|---|---|
| {{1}} | the supplier's name | Invented Spares Co |
| {{2}} | number of items on their list | 18 |
| {{3}} | valid till | Tue 22 Dec |
| {{4}} | their own price link | https://erp.newjaisa.com/excess_offer?token=… |
