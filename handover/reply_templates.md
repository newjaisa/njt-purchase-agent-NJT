# Reply templates

What the agent says to traders inside the 24-hour window. Every message is one of these fixed texts, filled from structured fields in `njt/replies.py`, except replies to plain questions, which the LLM drafts within strict limits (below; DEC-046). The LLM never writes a price. Every message passes `njt/guardrails.py` before it goes. Pushes and follow-ups outside the window are WhatsApp templates: see `WHATSAPP_TEMPLATES.md`.

Examples below are invented.

## How it reads

- **Like NJT's buyers.** They write short, plain English on WhatsApp ("is this available ?", "Ok brand ?"): 98% of their messages in the exports. The agent does the same.
- **In the trader's language.** English by default; Hinglish (in English letters) when the trader's newest message of 3+ words has two common Hindi words. About 5% of traders' messages do (exports, 23 Oct). The Traders tab's `language` column (english / hinglish) or `conversation.reply_language` can fix it. Hinglish uses "hum" and "aap" forms ("batate hain"), so no gender is assumed.
- **Quoting, not naming.** A message about one of the trader's messages quotes it, as a person replies on WhatsApp (Meta's `context.message_id`). A question about one item names nothing. One question covering several items lists them below it (DEC-034). More than 3 items of a stock list: "(for the items in your list)".
- **Not the same words every time.** The common lines have two phrasings, taken in turn per chat.
- **"Sir" and "ji"** only in holding and closing replies, never in questions.

## Questions (`ask_missing`, autonomy: auto)

Numbered, in one message (DEC-084), the deal-breakers first (DEC-154): the first message asks only the rate (per piece or for the lot), grade and working, GST terms and the quantity (`decide.ask_first`; with them, laptop or desktop, brand and processor when the offer names no model or brand). Once those went, the next message asks what is left of them and everything else, in `decide.ask_order`, with the Grade A checks once the grade is known. When only the quantity is left of the deal-breakers, everything goes together. A trader who doesn't answer the first message at all isn't sent the rest: everything still missing ends together, as below. Grade and working, and screen size and touch, stay one question each. One question alone is sent as it is.

| | English | Hinglish |
|---|---|---|
| the first message: the deal-breakers | A few details please:<br>1. What's your rate?<br>2. Grade A or as-is? And are all pieces working?<br>3. GST included, GST extra, or cash?<br>4. How many pcs? | Kuch details chahiye:<br>1. Rate kya hai?<br>… |
| several offers | the offers listed once at the top; a question that isn't for all of them ends "(for the HP 840 G5 i5 8th 8/256)" | "(… ke liye)" |
| after the reply, only new questions: the rest | A few more details please:<br>1. Screen size? And touch or non-touch?<br>2. SSD or HDD?<br>3. Any paint or body scratches?<br>… | Kuch aur details chahiye:<br>1. … |
| after the reply, asking again what it left open (with whatever else is due) | Still need:<br>1. GST included, GST extra, or cash?<br>2. Screen size? And touch or non-touch?<br>… | Ye bhi bata dijiye:<br>1. … |

Each question is checked against the reply. A question asked twice without an answer, or any once the asking is stuck (3 messages, or 2 replies in a row that answer nothing), stops: a detail the price needs goes to a person with "Noted sir…"; a Grade A check or the quantity is noted as not answered and the offer goes on.

Earlier (until 1 Nov): one per message; only screen size and touch share one (DEC-034). Asked in this order, deal-breakers first (`decide.ask_order`), each once. A reply that doesn't answer (more stock, a correction) leaves the question open: once the chat is quiet it is asked again, for every offer still missing that detail, new ones too; passed over twice, a person follows up (`decide.max_asks`, DEC-078). One answer to a question that named several offers answers each of them.

| Missing | English | Hinglish |
|---|---|---|
| price | What's your rate? / What's the price? | Rate kya hai? / Aapka rate kya hai? |
| price, for several different models in one message (DEC-141) | What's your rate for each model? | Har model ka rate kya hai? |
| price, when they gave an MRP | That's the MRP. What's your rate? | Ye MRP hai. Aapka rate kya hai? |
| price, when digits are hidden ("1x,xxx", "14---/--", "????/??": an open quote), asked once | Please share your exact best price for closing, sir. | Sir, closing ke liye exact best price share kijiye. |
| laptop or desktop (not for a laptop line's model, "dell 5420", "840 G7", "T480": DEC-080) | Laptop or desktop? | Laptop hai ya desktop? |
| brand | Which brand? | Kaunsa brand hai? |
| processor | Which processor, i3, i5 or i7? | Processor kaunsa hai, i3, i5 ya i7? |
| generation | Which generation? / Which gen? | Kaunsi generation hai? |
| RAM | How much RAM? | RAM kitni hai? |
| RAM type | DDR3, DDR4 or DDR5 RAM? | RAM DDR3, DDR4 ya DDR5 hai? |
| storage | How much storage? | Storage kitni hai? |
| storage type | SSD or HDD? | SSD hai ya HDD? |
| storage type, two drives | Which drive is the SSD and which the HDD? | Kaunsi drive SSD hai aur kaunsi HDD? |
| condition | Grade A or as-is? | Grade A hai ya as-is? |
| working | All pieces working? | Saare pieces working hain? |
| screen and touch | Screen size? And touch or non-touch? | Screen size kya hai? Touch hai ya non-touch? |
| graphics | Any graphics card? If yes, how many GB? | Graphics card hai? Hai to kitne GB? |
| per piece or lot | Is that rate per piece or for the whole lot? | Ye rate per piece hai ya poore lot ka? |
| GST | GST included, GST extra, or cash? | GST include hai, GST extra hai, ya cash? |

Several items lacking the same detail share one question:

> Grade A or as-is?
> \- Dell Latitude 5490 i5 8th 8/256 14"
> \- HP EliteBook 840 G5 i5 8th 8/256 14"

**Grade and working together** (DEC-064): when both are missing, one question: "Grade A or as-is? And are all pieces working?" (Hinglish: "Grade A hai ya as-is? Aur saare pieces working hain?"). A reply that answers only one of them isn't unclear: the other is asked on its own.

Every question quotes the trader's offer, not their last answer (DEC-065).

**Which offer** (DEC-071; NJT may change the wording): a new price that names no item ("14k"), with no open offer in the chat, when the trader's latest offer ended more than `decide.reopen_within_hours` (24) ago: "Is this for the Dell Latitude 5480 i5 7th 8/256 you sent earlier, or a new offer?" (Hinglish: "Ye pehle wale Dell Latitude 5480 i5 7th 8/256 ke liye hai, ya naya offer hai?"). It quotes their message and never repeats the price. "The earlier one", however it is said (the model reads it, DEC-076): the price goes to that offer, which opens again. Anything else: a new offer, asked for its details. No answer: closed in the Offers Log, no person needed. Ended within 24 hours: no question, the offer just opens again with the new price.

**Which of the open offers** (DEC-073; NJT may change the wording): a new price or answer that could be for more than one open offer, after the agent told them apart by model, brand and its own latest message: "Is this for the Lenovo T480 i5 8th 8/256 14" or the Dell Latitude 5480 i5 7th 8/256 14"?" (Hinglish: "Ye Lenovo T480 … ya Dell Latitude 5480 … ke liye hai?"). It quotes their message, never the price. The model reads which offer the answer means (DEC-076: "lenovo wala", "pehla", "T480"); "new" keeps it a new offer; an answer that names neither goes to a person. More than three offers (DEC-141): "Which models is this rate for, sir?" (Hinglish: "Ye rate kaun se models ka hai?"; "Which models is this for, sir?" for a quantity), as our question just named them. The answer may name several: each gets the price. A price or quantity naming no model, answering one question about different models, always comes here: it is never set on every model the question named (other answers, "all A grade", "14 inch both", still are).

**Quantity** (`decide.ask_quantity`, DEC-056): "How many pcs?" / "How many pieces do you have?" (Hinglish: "Kitne pcs hain?"), after the missing details and before a counter, for an offer that doesn't state one. Any reply settles it, as a Grade A check's does, so it never holds the offer back. A stated quantity also lets a counter pass the `auto_counter` gates.

## Grade A checks (`grade_a_check`, DEC-027; autonomy: as ask_missing, so auto)

Asked of Grade A offers right after the grade is known, one per message, each quoting where the trader said Grade A (DEC-064, DEC-065, DEC-069: grouped, one reply let a trader skip some). Any reply settles the check it answers. Only the checks the item has (DEC-182): no battery question for a desktop or an all-in-one, no screen question for a desktop (an all-in-one keeps it). A Winning offer stays Winning while they are asked; the answers are added to it. NJT may change the wording.

| Check | English | Hinglish |
|---|---|---|
| paint | Any paint or body scratches? | Body pe paint ya scratches hain? |
| screen | Any scratches or marks on the screen? | Screen pe koi scratch ya mark hai? |
| battery | Battery backup 2 hours or more (health 75%+)? | Battery backup 2 hours ya zyada hai (health 75%+)? |

## Counters (`counter_at_target`: auto when every gate holds, else approve)

Three counters on a ladder (DEC-083): the first 5% below NJT's target, the second at target, the third 5% above it, at the walk-away (`negotiation.ladder`), each a step up only after the trader came down since our last one, or pushed twice without a number ("too low", "you tell me", "increase"): the first push after each counter hears "What's your best price?", the second gets the next step (`negotiation.climb_on_push`, DEC-127); a trader only restating their price hears our rate stays, which uses no step (DEC-086). Still pushing after our best, or after two "our rate stays" in a row, a person takes over. A counter quotes where the trader stated the price it answers, or their question about ours ("what can you offer me"). Each per piece, in the trader's own GST terms ("+ GST", "incl. GST" / "GST ke saath", "cash"), rounded down to 100, never above the walk-away (target + 5%). It goes on its own when every gate in `autonomy.auto_counter` holds (DEC-046); otherwise a buyer approves it in Approve Replies, where the draft says why in plain words, and may edit it; an edited text passes the same checks. It quotes the message where the trader stated the price it answers. At most 2 counters per offer; a trader still pushing after the second goes to a person with the negotiation so far, and hears "Sure sir, will check and get back to you." (DEC-063). Prices are written in thousands (11.5k); below 1,000 in rupees (Rs 800), never 0.8k (DEC-238). No counter is made on a target at the pricing sheet's lowest price, or for a price over twice the target: a buyer prices those (DEC-237).

| | English | Hinglish |
|---|---|---|
| one item, the first counter (quoting their offer) | Our rate for this is 11.5k/pc + GST, subject to confirmation. / We can offer 11.5k/pc + GST for this, subject to confirmation. | Is pe humara rate 11.5k/pc + GST hai, subject to confirmation. |
| the second, after they came down | We can go up to 12.2k/pc + GST for this, subject to confirmation. | Hum 12.2k/pc + GST tak ja sakte hain, subject to confirmation. |
| the third, after they came down again | Our best for this is 12.8k/pc + GST, subject to confirmation. | Is pe humara best rate 12.8k/pc + GST hai, subject to confirmation. |
| they didn't come down | Our rate stays at 11.5k/pc + GST, subject to confirmation. | Humara rate 11.5k/pc + GST hi hai, subject to confirmation. |
| again, the trader now quoting other GST terms (DEC-063) | Our rate stays at 13.3k/pc incl. GST (same as 12.2k/pc + GST), subject to confirmation. | Humara rate 13.3k/pc GST ke saath (12.2k/pc + GST ke barabar) hi hai, subject to confirmation. |
| several items | Our rates, subject to confirmation:<br>Dell Latitude 5490 i5 8th 8/256 14": 11.5k/pc + GST<br>HP EliteBook 840 G6 i5 8th 8/256 14": 12.7k/pc + GST. Later steps: "We can go up to these rates", "Our best rates", "Our rates stay", or "Our rates now" when the items moved differently | Humare rates, subject to confirmation:<br>… |
| the item as the trader named it (DEC-240): each line in their own words, in their order; "taxpaid" for a trader who writes "tp" or "tax paid" | Our rates, subject to confirmation:<br>HP 800 G4 i5 8th SFF As Is: 9.5k/pc taxpaid<br>Dell 7050 i5 7th micro As Is: 8.8k/pc taxpaid | Humare rates, subject to confirmation:<br>… |
| a question about one item of a message that offered several (DEC-243): the item is named under the heading | A few details please:<br>- HP 840 G5 i5 8th<br>1. How much RAM?<br>2. How much storage? | … |
| one item of a message that offered several (DEC-238): the item is named under the sentence; the same for "Your price is high sir" | We can offer 11.5k/pc + GST for this, subject to confirmation.<br>- Dell Latitude 5490 i5 8th 8/256 14" | Is pe humara rate 11.5k/pc + GST hai, subject to confirmation.<br>- Dell Latitude 5490 i5 8th 8/256 14" |

**Our price first, and what was assumed (DEC-117, finish the flow).** A detail still not given after two asks is assumed when it has a safe default (As Is for the grade, DEC-119; non-touch, no graphics card, all pieces working, the screen from the model's specs or 14", no RAM, no SSD, cash) and named with our price; a detail without one (the processor, its generation) still goes to a person. With no price of theirs, the agent names its own on the ladder's first step, once their rate was asked twice (`negotiation.price_first`: after_asks), or as soon as they ask for ours (when_asked). Anything assumed: a buyer approves the counter.

| | English | Hinglish |
|---|---|---|
| one item | Our rate for this is 15.2k/pc cash, subject to confirmation. Assuming 14" screen, As Is, non-touch, no graphics card, no RAM. | Is pe humara rate 15.2k/pc cash hai, subject to confirmation. Ye maan ke: 14" screen, As Is, non-touch, graphics card nahi, RAM nahi. |
| several items | Dell Latitude 5490 i5 8th no RAM/256 14": 15.2k/pc cash (assuming no RAM, non-touch) | … (maan ke: RAM nahi, non-touch) |

"Subject to confirmation" stays in English in both: Hard rule 3 requires it, and traders use the phrase. No counter for a lot (DEC-026, DEC-061): stock lists (a file, a picture of a list, or more than 15 items pasted as text) and one price for the whole batch get questions, then the lot's own offer below once a buyer approves it; a lot seller's normal offers are countered, each approved by a buyer.

**A lot's offer (DEC-116, `lot_quote`: approve; never on its own).** Drafted in Approve Replies at the buyer's `our_offer` on the Lots tab, or at NJT's As Is quote when every unit is priced and the trader doesn't already ask that or less; in the trader's terms (cash: the quote ÷ 1.09), rounded down to a thousand; quoting their list. Nothing above the drafted amount may go, edited or not.

| | English | Hinglish |
|---|---|---|
| a lot | For your list of 120 pcs, our offer for the full lot is 12.43 lakh, as is, GST included, subject to confirmation. | Aapki 120 pcs ki list ke liye full lot ka humara offer 12.43 lakh hai, as is, GST included, subject to confirmation. |
| a trader on cash | … is 11.4 lakh, as is, cash, subject to confirmation. | … 11.4 lakh hai, as is, cash, subject to confirmation. |

## Stock lists (B4; autonomy: `document_items`, so suggest)

Items read from a PDF, a spreadsheet or a picture of a list get the same questions and Grade A checks, but only as suggestions in Approve Replies, after any question about the chat's other offers: a buyer sends them from the app, or not. When a question covers more than 3 items of a list it says so instead of naming them:

> Grade A or as-is?
> (for the items in your list)

## Requirement list (`requirement_list`, autonomy: auto; B3)

Sent when a trader asks for it: "LIST" (the push's "+N more, reply LIST"), or a question about what NJT is buying (`pushes.full_list_on_reply` off, DEC-127). Never a price.

The requirement message (each trader at most once in 3 days, at their hour, since DEC-163; one a day at 10:00 before) is a template (`WHATSAPP_TEMPLATES.md`); to a trader who wrote in the last 24 hours it goes as plain text in the same words, one numbered line each (DEC-142):

> Hi Sir ji, good morning! Hamari requirements ye hain:
>
> 1\. Dell/HP i5 8th/10th 50 pcs
> 2\. (Urgent) HP 840 G5/G6 i5 8th 40 pcs
>
> Aapke paas stock ho to model, config, condition (Grade A ya as-is), qty aur rate yahin bhejiye. Poori list ke liye LIST likhiye.

A trader's group gets its own words, as its text-only templates have them (DEC-146): "Namaste Sir ji, good morning! Is group ke liye NewJaisa ki requirements: … Stock ho to model, config, condition (Grade A ya as-is), qty aur rate isi group mein bhejiye. Poori list chahiye to LIST likhiye."

> We're buying these right now:
> \- Dell/HP/Lenovo i5 8th/10th, i7 8th, Ryzen 5 5000 series 60 pcs
> \- Dell 7490/5490 i7 8th 120 pcs
> Send model, config, condition (Grade A or as-is), qty and your rate.

Hinglish: "Abhi humein ye chahiye: … Model, config, condition (Grade A ya as-is), qty aur rate bhejiye."

## NJT's FAQ answer (`faq_reply`, autonomy: approve)

When a row of the FAQ tab answers a trader's question (a general one, pickup or inspection; never a price): NJT's own `answer`, word for word (`answer_hinglish` for a trader the agent writes to in Hinglish, when filled), for a buyer's tick in Approve Replies. The model only picks the row (prompt `faq_v1`). The guardrails check it as every message: an answer naming a price or reading like a commitment ("payment", "PO", "advance", "confirmed"…) never goes; the question goes to Trader Questions saying why.

## Promise reminder (memory, `promise_reminder`; auto)

When something a trader said they would send or do falls due (memory: up to two reminders, 2 days apart), and their last message was within 24 hours. It names everything due in the chat at once, in a few words, never a quantity or a price:

> Hello sir, any update on the stock list you mentioned?

Hinglish: "Sir, stock list ka kya update hai?" A promise that named nothing in particular ("will check and update"):

> Hello sir, any update on what you mentioned?

Hinglish: "Sir, aapne jo bola tha uska kya update hai?" Outside the 24 hours the approved template `njt_promise_followup` goes instead (`WHATSAPP_TEMPLATES.md` section 2c); in a group, or when it can't go, a person follows up from Trader Questions.

## Opt-out confirmation (`opt_out_confirmation`, autonomy: auto; B3)

Once, after STOP (or a variant in `pushes.stop_words`, the "Stop messages" button among them), or a message asking not to be messaged anywhere in it ("wrong number", "wrong person", "don't message me", "don't share me", "message mat karo"; DEC-150, DEC-179; the reading's own summary of such a message too, but not a complaint about the agent's questions), quoting it. The trader gets no more pushes or follow-ups. It is the only reply: the message isn't also read as a question, and no greeting goes with it (DEC-136).

> Ok, no more requirement messages from us. You can still send offers here anytime.

Hinglish: "Theek hai, ab requirement messages nahi bhejenge. Offers kabhi bhi yahan bhej sakte hain."

## When the trader asks something (DEC-046)

| They ask | The agent | Autonomy |
|---|---|---|
| what NJT needs, how many | the requirement list (above); asked in words, at most once a day ("LIST" always) | `requirement_list`: auto |
| NJT's price | the counter, when their offer is above target | as the counter |
| a better price, without a number ("thoda badhao"), or turning down our price ("itna kam nahi hoga", "not possible"; DEC-071: a push on price, never a decline), after our counter | What's your best price? / What's the best you can do? (Hinglish: Aapka best rate kya hai? / Best rate kya hoga?), once per counter; the next push without a number gets the next counter (DEC-127) | `ask_best_price`: auto |
| who we are ("who is this?", "aap kaun ho", "which company?" as the whole message; DEC-133, DEC-161) | This is NewJaisa Technologies, Bangalore. We buy used laptops and desktops in bulk, and this is our purchase number for requirements and dealings. (Hinglish: Ye NewJaisa Technologies, Bangalore ka purchase number hai. Hum used laptops aur desktops bulk mein khareedte hain; requirements aur dealings isi number pe.) Fixed words, never the LLM's. Every time it is asked (DEC-144): asked again later, answered again; asked in words the fixed phrases don't know ("kis company se", "introduce yourself", "kaun?"), the reading's summary of the question tells. "Which company" alone is a brand question, not this. Another question in the same message still gets its own answer | `who_reply`: auto |
| how we got their number ("how did you get my number", "who gave you my number", "mera number kisne diya", and the reading's summary of it; DEC-161) | This is NewJaisa Technologies, Bangalore. We buy used laptops and desktops in bulk. Your number is from NewJaisa's supplier contacts, and this is our purchase number for requirements and dealings. (Hinglish: Ye NewJaisa Technologies, Bangalore hai. Hum used laptops aur desktops bulk mein khareedte hain. Aapka number NewJaisa ke supplier contacts se hai, aur ye hamara purchase number hai requirements aur dealings ke liye.) | `who_reply`: auto |
| our email or our details ("your email id?", "aapka mail id kya hai", "share your company details", and the reading's summary of it) | This is NewJaisa Technologies, Bangalore. Our email is procurement@newjaisa.com, and this is our purchase number for requirements and dealings. (Hinglish: Ye NewJaisa Technologies, Bangalore hai. Hamara email procurement@newjaisa.com hai, aur ye hamara purchase number hai requirements aur dealings ke liye.) Every time it is asked. A trader saying they sent something by mail, or giving their own email, isn't asking for ours | `who_reply`: auto |
| a call ("please call me", "call karo", "call for details"; DEC-153) | Sure sir, please allow us some time, we will connect with you shortly. (Hinglish: Ji, thoda time dijiye, hum jaldi aapse connect karenge.) and a row on Trader Questions for a person to call | `call_reply`: auto |
| another number to contact ("no stock, message this number"; DEC-153) | Thanks sir, noted. We'll stop our messages on this number. (Hinglish: Thanks ji, note kar liya. Is number pe messages band kar rahe hain.) The requirement messages to this number stop (opted_in unticked on the Traders tab, with a note; DEC-155), and a row on Trader Questions says so, the number in its summary. In a group: "Thanks sir, noted." and the row only | `referral_reply`: auto |
| payment, pickup, PO, photos, inspection | a holding reply (below) and a row in Trader Questions | `escalation_hold`: auto |
| anything else | a reply the LLM drafts, or Trader Questions when it can't answer from the facts | `llm_reply`: approve |

## Holding and closing replies (DEC-056)

Nothing in them commits NJT. Only the recap carries a price: the trader's own, or our counter they accepted, always "subject to confirmation" and never above the walk-away (DEC-078). Each quotes the trader's message. Holding replies go by kind (a question, an offer or photo, a stock list), so a "Noted" never stops a "Got the list"; one of the same kind within 10 minutes covers the next, so five photos in a row get one "Noted", quoting the last (`conversation.hold_same_kind_minutes`, DEC-058), but only when nothing else went in between (DEC-082).

| When | English | Hinglish | Autonomy |
|---|---|---|---|
| a question only a person can answer, and a question whose answer the model drafted for a buyer's tick (at once, not when the draft expires; no second one) | Sure sir, will check and get back to you. / Let me check with the team and get back to you, sir. | Ji, check karke batate hain. / Ji, team se check karke batate hain. | `escalation_hold`: auto |
| an offer or a photo (not of a list) goes to a person (Ask NJT, Grade B, a large lot, a newer processor, a link that can't be told…), and a counter left for a buyer's tick (at once) | Noted sir, will check and get back to you. | Note kar liya ji, check karke batate hain. | `offer_hold`: auto |
| the trader says they sent (or will send) something by email | Noted sir, will check the mail and get back to you. | Mail check karke batate hain ji. | `offer_hold`: auto; a row on Escalations: check the purchase inbox |
| the trader writes their email address | Noted sir, thanks. | Note kar liya ji, thank you. | `offer_hold`: auto; a row on Escalations: note the address |
| a large lot's message, after its other facts, unless the trader sent pictures already | Please share photos and the QC list. | Photos aur QC list bhej dijiye. | with the large lot's holding reply |
| a trader answers touch or grade with "mixed" | no question again: priced as non-touch, or As Is, and flagged for the buyer | | |
| a photo or video of the laptops sent within 30 minutes after their offer (DEC-152) | nothing: it goes on that offer's row (its link, "photos sent") | | `conversation.photo_offer_minutes`. Photos with no offer around them: one "Noted sir" and one Escalations row for the burst, saying what they are and what to do |
| ... a large lot (a text offer over `decide.large_lot_qty` units or `large_lot_value_inr`; DEC-143): a buyer at once, never per-model questions, and in the same message the lot's facts it didn't give, once | Noted sir, will check and get back to you.<br>Meanwhile, please share:<br>1. What's your rate? (only when it has none)<br>2. Cash or with GST bill?<br>3. Where is the material?<br>4. Full lot only, or can we take part of it? | Note kar liya ji, check karke batate hain.<br>Tab tak ye bata dijiye:<br>1. Rate kya hai?<br>2. Cash ya GST bill ke saath?<br>3. Maal kahan hai?<br>4. Pura lot hi dena hai, ya kuch part bhi de sakte hain? | `decide.large_lot_first`: facts; collect: asked everything first, as DEC-118. One fact alone follows the first line without a number |
| an offer the agent asked about or countered goes to a person (DEC-118, finish the flow): one message for the chat's offers handed over together, quoting the message; never a price | Thanks sir. We have your offer as: Dell Latitude 5490 i5 8th 8/256 14", no graphics card, 20 pcs. Our team will get back to you shortly. (An offer it couldn't name: "Thanks sir, we have your offer. Our team will get back to you shortly.") | Thanks ji. Aapka offer humare paas aise hai: … Team aapko jaldi batayegi. | `handover_reply`: auto. Several offers: one line each. What is still to check is the buyer's, on Escalations, not the trader's. An offer the agent never talked about still hears "Noted sir". Also when the agent's own repricing (details assumed after the asks, or a reply read for its meaning) sends the offer to a person; a large lot then hears its facts message (DEC-149) |
| a stock list arrives (a file, or a picture read as a list) | Got the list, thanks sir. Will check and get back to you. | List mil gayi ji, check karke batate hain. | `list_hold`: auto. The one list reply that goes on its own: no price, no commitment |
| ... and the lot's facts its caption didn't give, in the same message, once (DEC-091); for a lot written as text with one price for the whole batch, the first line is "Noted sir, will check and get back to you." (DEC-094) | Meanwhile, please share:<br>1. Cash or with GST bill?<br>2. Where is the material?<br>3. Full lot only, or can we take part of it? | Tab tak ye bata dijiye:<br>1. Cash ya GST bill ke saath?<br>2. Maal kahan hai?<br>3. Pura lot hi dena hai, ya kuch part bhi de sakte hain? | `lot_facts`: auto. One fact alone follows the first line without a number. What the trader says next about the lot goes on its row in the Lots tab, and they hear "Noted sir, thanks." (Hinglish: "Note kar liya ji, thanks."; `lot_ack`: auto, DEC-151), never swallowed by "Got the list" |
| an offer's specs don't match its model (the web spec check, DEC-095), before any counter or recap, once | Please recheck the specs sir: as far as we know the Latitude 5490 came with i3, i5 or i7 7th or 8th gen. Is that right? | Specs ek baar check kar lijiye: hamari jaankari mein the Latitude 5490 came with i3, i5 or i7 7th or 8th gen. Sahi hai? | the first question of the round (`ask_missing`). Their answer is read again: specs that now match go on as usual; still not matching, a person takes the offer |
| the trader accepts our counter: the recap at our counter's price (DEC-078) | Thanks sir. We have your offer as: HP 840 G6 i5 8th 8/256 14" Grade A, non-touch, no graphics card, all working, 10 pcs, at 18.5k/pc incl. GST, subject to confirmation. Will get back to you shortly. Several offers: one line each, then "All subject to confirmation." | Thanks ji. Aapka offer humare paas aise hai: …, subject to confirmation. Thodi der mein batate hain. | `accepted_reply`: auto |
| the offer reaches Winning on the trader's own price, revised or new (DEC-072): once, after its Grade A checks; the recap at their price (DEC-078). Only what the agent knows is stated; a lot's line has no price. It doesn't wait for a buyer's approval of another offer's counter (DEC-081) | as above | as above | `winning_reply`: auto |
| an offer not in NJT's To Purchase (DEC-157), once per item, quoting it | Ok sir, will be checking. With other items NJT needs: "Ok sir, will be checking the <item>." | Ok ji, check karte hain. | `not_needed`: auto |
| a single i3 of 5th gen or older (DEC-201, DEC-210), quoting it | Sorry sir, we don't buy i3 5th gen and older. | Sorry sir, hum i3 5th gen aur usse purane nahi lete. | `not_bought`: auto |
| "already shared with your team" or "in the group" (DEC-211): the offers go to a person | Noted sir, our team will check and get back to you. | Noted ji, humari team check karke batayegi. | with the holding replies |
| a stalled chat (DEC-218): our question, counter or ask unanswered for an hour, quoted; once per silence, never in a chat a buyer is in, for a lot, at night or outside the 24 hours | Sir, any update on this? | Sir, iska koi update? | on its own (`autonomy.nudge`) |
| the model, when the offer names none, once, in the first question message, while ERP pricing is on (DEC-210) | Which model is it, sir? | Kaunsa model hai sir? | with `ask_missing` |
| a price above our band, before our first counter (DEC-156), once per offer, never for a lot | Your price is high sir, please share your best price. | Aapka rate high hai ji, apna best rate bataiye. | `price_high`: auto: no number; their answer, or anything they write next, and the counters go on |
| the trader declines: ends the deal ("nahi dena", "sold out"; DEC-071), not turning down our price | No problem sir, do share if anything else comes up. | Koi baat nahi ji, aur kuch ho to bhejiye. | `declined_reply`: auto |
| (a message of its own, just before the agent's message: DEC-069) the agent's first message to a trader each day, and its first after a 4-hour pause (DEC-067). Only with a message that goes now: a draft waiting for a buyer is greeted when it goes (DEC-132). A requirement message sent that day counts as the day's greeting (DEC-135) | "Good morning sir!" / "Good afternoon sir!" / "Good evening sir!" ("Hello sir!" before 05:00 and from 21:00); after a pause, "Hello sir!"; "Hello!" alone when the message already says sir | the same with "ji" | `conversation.greetings`: on. No names |
| a greeting on its own ("hi sir", "good morning"; DEC-065) | Hello sir, please share your stock and rates. | Namaste ji, apna stock aur rate bhej dijiye. | `acknowledge`: auto. Thanks and ok get nothing |
| "Stock hai" (the requirement message's button), "lot available", "available", with no model and no offer of theirs being discussed (DEC-134) | Thank you sir, which models do you have? Please share model, specs, quantity, rate and photos. | Thank you ji, kaun se models hain? Model, specs, quantity, rate aur photos bhej dijiye. | `stock_reply`: auto. "Stock nahi hai": the next row |
| "Stock nahi hai", "abhi material nahi hai", "no stock", "not available", "sold out" on its own, with no offer of theirs being discussed (DEC-232, NJT's feedback) | No problem sir. Whenever you have stock, do let us know or share the list. | Koi baat nahi ji. Jab stock aaye to bata dijiye ya list share kar dijiye. | `no_stock_reply`: auto, once per `pushes.every_days` (3) per chat; `conversation.no_stock_reply` |

No holding reply goes while a person is handling the chat.

## LLM-drafted replies (prompt `reply_v2`)

In the trader's language, one or two short sentences, the way a buyer chats, only from these facts: this is NewJaisa's purchase number; NewJaisa buys used laptops in bulk; offers can come as text, PDF or Excel with model, config, condition, quantity and price; "LIST" gets the requirement list, "STOP" stops requirement messages. Code blocks a draft with any digit or number word (English or Hindi: "fifty", "ek", "pachaas", "hazaar"), a banned phrase, a promise-like word ("we'll take", "sure", "final", "zaroor", "bilkul"…: `guardrails.llm_reply_banned`) or more than 300 characters. Pending Replies shows the question each draft answers. For example:

> Haan ji, ye NewJaisa ka purchase number hai. Offers yahan bhej sakte hain.

## Off by default (`autonomy`)

| Action | Message |
|---|---|
| acknowledge | Thanks, we have noted your offer and will get back to you. |

## What a message may never say (guardrails)

No commitment, in English or Hinglish: "confirmed", "deal done", "we will buy", "PO", "payment", "advance", "pakka", "final hai", "le lenge", "le lete hain", "ho jayega", "fix hai", "pakki", "manjoor" and the rest of `guardrails.banned_phrases`. No price outside a counter, and none without "subject to confirmation". `test_guardrails.py` checks that every fixed reply above, in both languages, passes these checks.

## Excess spares (EXI, DEC-234)

- Asked once per list, when a trader quotes our excess list but no item, quantity and price can be read: "Sir, please send your price one item per line: item number, quantity and your price per piece, for example 3 20 900. Or fill your prices on the link we sent."
- Every other excess message (the list, ERP's counter, the agreed order) is ERP's own text (`nj_features.excess.sales_rfq.rfq_message`, `sales_bid._counter_message`, `_agreed_message`).
