"""The agent's reply templates (spec §10): fixed wording filled with structured fields. The LLM never writes an
outgoing message's price, and every price in one comes from `counter_prices`, never above the walk-away (Hard
rule 3). The wording is in handover/reply_templates.md.

Written the way NJT's buyers write on WhatsApp (DEC-056): short and plain, in English, or in Hinglish (Roman script)
when the trader writes Hinglish (`language`). A message about one item quotes the trader's own message and names
nothing; one covering several lists them. The common lines have two phrasings, taken in turn (`seed`), so a
trader doesn't read the same words every time. Hinglish uses "hum" forms ("batate hain"), so no gender is assumed.

- ask: one question per message; only a linked pair shares one (screen size + touch); one question covers
  every item that lacks the detail (DEC-034)
- grade_a_check: DEC-027's three checks for Grade A offers, one per message, after everything else
- counter: NJT's price per item, in the trader's own GST terms, "subject to confirmation"
- holding replies, after an acceptance or a decline: nothing that commits NJT, never a price
- acknowledge: a hello back to a greeting; not_needed: an offer NJT doesn't need (DEC-074)
"""

from __future__ import annotations

import math
import re

from purchase_agent.njt import plain

# Common Hindi words in Roman script. Two of them in a message of 3+ words make it Hinglish: 5.3% of traders' messages
# in NJT's exports (23 Oct); NJT's own buyers wrote English 98% of the time
_HINDI = frozenset("""hai hain nahi nhi nai kya kitna kitne kitni bhai bhaiya ji chahiye chaiye bhejo bhej karo kar
karna karke hoga hogi wala wale wali sab abhi mein mai aur ka ki ke ko se haan han theek thik accha acha achha kab kaha
kahan kaun kaunsa konsa batao bata dena milega chalega bol bolo dekh dekho kal aaj yaar humko hum aap apna apka aapka
mera tera lena lo diya dete denge sakte sakta raha rahe tha thoda thodi badhao badha kam zyada jyada bas sahi bhi
ye yeh wo woh vo na karoge karenge karunga kardo doge dunga loge lenge lunga milegi milenge chalo ruko rukiye bhejna
bhejiye dijiye kijiye bataiye boliye samjho samajh pata kuch koi kaisa kaise kyu kyun kyon tak agar lekin phir wapas
waise aise yaha yahan waha wahan mere mujhe humein unko usko isko iska uska unka""".split())


_WORD = re.compile(r"(?<![a-z0-9])[a-z]+(?![a-z0-9])")  # a word on its own: not the "h" of 8750H or the "th" of 8th


def language(texts: list[str]) -> str:
    """The trader's language, from their messages, oldest first: "hi" (Hinglish) when the newest one with 3+ words
    has two common Hindi words, else "en". A buyer answers in the language they were just written to."""
    for text in reversed(texts):
        words = _WORD.findall(text.lower())
        if len(words) >= 3:
            return "hi" if sum(w in _HINDI for w in words) >= 2 else "en"
    return "en"


def pick(options: dict[str, list[str]], lang: str, seed: int) -> str:
    texts = options.get(lang) or options["en"]
    return texts[seed % len(texts)]


QUESTIONS = {
    "price": {"en": ["What's your rate?", "What's the price?"], "hi": ["Rate kya hai?", "Aapka rate kya hai?"]},
    "which_model": {"en": ["Which model is it, sir?"], "hi": ["Kaunsa model hai sir?"]},  # DEC-210: asked once
    "device_type": {"en": ["Laptop or desktop?"], "hi": ["Laptop hai ya desktop?"]},
    "brand": {"en": ["Which brand?"], "hi": ["Kaunsa brand hai?"]},
    "cpu_tier": {"en": ["Which processor, i3, i5 or i7?"], "hi": ["Processor kaunsa hai, i3, i5 ya i7?"]},
    "cpu_gen": {"en": ["Which generation?", "Which gen?"], "hi": ["Kaunsi generation hai?"]},
    "ram_gb": {"en": ["How much RAM?"], "hi": ["RAM kitni hai?"]},
    "ram_type": {"en": ["DDR3, DDR4 or DDR5 RAM?"], "hi": ["RAM DDR3, DDR4 ya DDR5 hai?"]},
    "storage_gb": {"en": ["How much storage?"], "hi": ["Storage kitni hai?"]},
    "storage_type": {"en": ["SSD or HDD?"], "hi": ["SSD hai ya HDD?"]},
    "condition": {"en": ["Grade A or as-is?"], "hi": ["Grade A hai ya as-is?"]},
    "working": {"en": ["All pieces working?"], "hi": ["Saare pieces working hain?"]},
    "condition+working": {"en": ["Grade A or as-is? And are all pieces working?"],  # DEC-064
                          "hi": ["Grade A hai ya as-is? Aur saare pieces working hain?"]},
    "screen_in": {"en": ["What screen size?"], "hi": ["Screen size kya hai?"]},
    "touch": {"en": ["Touch or non-touch?"], "hi": ["Touch hai ya non-touch?"]},
    "screen_in+touch": {"en": ["Screen size? And touch or non-touch?"], "hi": ["Screen size kya hai? Touch hai ya non-touch?"]},
    "gpu_gb": {"en": ["Any graphics card? If yes, how many GB?"], "hi": ["Graphics card hai? Hai to kitne GB?"]},
    "price_kind": {"en": ["Is that rate per piece or for the whole lot?"], "hi": ["Ye rate per piece hai ya poore lot ka?"]},
    "gst_terms": {"en": ["GST included, GST extra, or cash?"],  # plainer than "+ GST, incl. GST or cash"
                  "hi": ["GST include hai, GST extra hai, ya cash?"]},
    "gst_rate": {"en": ["Is the GST extra 9% or 18%?"], "hi": ["GST extra 9% hai ya 18%?"]},  # PUR-CR-024
    "qty": {"en": ["How many pcs?", "How many pieces do you have?"], "hi": ["Kitne pcs hain?"]},  # never blocks the offer
}
# The same question, worded for what the trader wrote (all the items asked about share it)
PRICE_MRP = {"en": ["That's the MRP. What's your rate?"], "hi": ["Ye MRP hai. Aapka rate kya hai?"]}
# DEC-213 (NJT, 29 Nov): a masked price ("1???/??", "14---/--") is an open quote ("bhav khula hai"): asked once
PRICE_HIDDEN = {"en": ["Please share your exact best price for closing, sir."],
                "hi": ["Sir, closing ke liye exact best price share kijiye."]}
TWO_DRIVES = {"en": ["Which drive is the SSD and which the HDD?"], "hi": ["Kaunsi drive SSD hai aur kaunsi HDD?"]}
PRICE_EACH = {"en": ["What's your rate for each model?"], "hi": ["Har model ka rate kya hai?"]}  # DEC-141
CHECKS = {  # DEC-027: asked of Grade A offers once the grade is known, with the other questions (DEC-084)
    "paint": {"en": ["Any paint or body scratches?"], "hi": ["Body pe paint ya scratches hain?"]},
    "display": {"en": ["Any scratches or marks on the screen?"], "hi": ["Screen pe koi scratch ya mark hai?"]},
    "battery": {"en": ["Battery backup 2 hours or more (health 75%+)?"], "hi": ["Battery backup 2 hours ya zyada hai (health 75%+)?"]},
}
LIST_NAMED = 3  # a question names at most this many items of a stock list
YOUR_LIST = {"en": "(for the items in your list)", "hi": "(list ke items ke liye)"}
# DEC-193 (20 Nov: "3080 | 5080 | 7080, i3 / i5" read as six offers, all six named in every question): more than
# LIST_NAMED items of one message, named once as theirs; no count (a bare number could read as a price)
YOUR_MESSAGE = {"en": "(for the models in your message)", "hi": "(aapke message ke models ke liye)"}
GST_WORDS = {"en": {"plus_gst": " + GST", "plus_gst_9": " + GST", "plus_gst_18": " + GST", "incl_gst": " incl. GST", "cash": " cash"},
             "hi": {"plus_gst": " + GST", "plus_gst_9": " + GST", "plus_gst_18": " + GST", "incl_gst": " GST ke saath", "cash": " cash"}}
TAX_PAID = " taxpaid"  # DEC-240: GST included, in the words of a trader who writes "tp" or "tax paid"
SAYS_TAX_PAID = re.compile(r"\btax\s*-?\s*paid\b|\d\s*k?\s*(?:/-)?\s*t\.?p\b\.?", re.I)  # "3350 tp", "17.5k tp", "tax paid"
SAYS_INCL_GST = re.compile(r"\bincl(?:\.|uding|usive)?\s*(?:of\s*)?gst\b|\bwith\s*gst\b|\bgst\s*(?:incl|inclusive|included)\b"
                           r"|\bgst\s*ke\s*saath\b", re.I)


def gst_words(record: dict, lang: str = "en", terms: str | None = None) -> str:
    """A price's GST terms in our message (" + GST", " incl. GST", " cash"); GST included is " taxpaid" when the
    trader writes it that way (record["gst_said"], set by the conversation from their messages: DEC-240). terms: other
    terms than the record's (an earlier counter's)."""
    terms = terms if terms is not None else record.get("gst_terms") or ""
    if terms == "incl_gst" and record.get("gst_said") == "taxpaid":
        return TAX_PAID
    return GST_WORDS.get(lang, GST_WORDS["en"]).get(terms, "")


_SAID_CUT = re.compile(r"@|\s[–—-]+\s|\b\d+\s*(?:nos?|pcs?|pieces?|units?|qty)\b|\bqty\b|(?:\brs\.?|₹|\binr)\s*\d"
                       r"|\b\d+(?:\.\d+)?\s*k\b|\+\s*gst|\bincl|\bcash\b|\bt\.?p\b|\btax\s*paid|\brate\b|\bprice\b", re.I)


_GRADE_SAID = re.compile(r"\bgrade\b|\bas[\s-]*is\b|\ba\+|\bimport", re.I)


def said_as(raw_span: str | None, record: dict, condition: str | None = None) -> str | None:
    """2E (DEC-240; 9 Dec: our price per model, as the trader listed them): the item as the trader named it in
    their line ("Dell 5490 i5 8th 8/256"), cut before their quantity, price or terms, with the grade
    our price is for (condition) when their words don't say one. None when that leaves nothing usable (no model or
    brand of the item in it, or too long): our label."""
    text = " ".join((raw_span or "").split())
    if price := ((record.get("extracted") or {}).get("price_text") or "").strip():
        text = text.split(price)[0] if price in text else text
    if cut := _SAID_CUT.search(text):
        text = text[: cut.start()]
    text = text.strip(" -–—:,.;/*")
    x = record.get("extracted") or {}
    known = [w.lower() for w in (x.get("model_raw"), x.get("brand")) if w and w.lower() != "other"]
    if not text or len(text) > 60 or not any(w in text.lower() for w in known):
        return None
    grade = {"grade_a": "Grade A", "as_is": "As Is"}.get(condition or "")
    return f"{text} {grade}" if grade and not _GRADE_SAID.search(text) else text


def name(record: dict) -> str:
    """The item in a counter: as the trader named it (record["said_as"], DEC-240), else our label."""
    return record.get("said_as") or label(record)
CONDITIONS = {"grade_a": "Grade A", "as_is": "As Is"}  # in the item's name: a Grade A and an As Is item differ
COUNTER_ONE = {"en": ["Our rate for this is {price}, {confirmation}.", "We can offer {price} for this, {confirmation}."],
               "hi": ["Is pe humara rate {price} hai, {confirmation}."]}
COUNTER_AGAIN = {"en": ["Our rate stays at {price}, {confirmation}."], "hi": ["Humara rate {price} hi hai, {confirmation}."]}
# DEC-083: the ladder's steps up, the last one our best; still never a commitment
COUNTER_UP = {"en": ["We can go up to {price} for this, {confirmation}."], "hi": ["Hum {price} tak ja sakte hain, {confirmation}."]}
COUNTER_BEST = {"en": ["Our best for this is {price}, {confirmation}."], "hi": ["Is pe humara best rate {price} hai, {confirmation}."]}
COUNTERS = {"first": COUNTER_ONE, "up": COUNTER_UP, "best": COUNTER_BEST, "hold": COUNTER_AGAIN, "revised": COUNTER_UP}
SAME_RATE = {"en": "{now} (same as {before})", "hi": "{now} ({before} ke barabar)"}  # the rate in the trader's new GST terms
COUNTER_MANY = {"first": {"en": ["Our rates, {confirmation}:"], "hi": ["Humare rates, {confirmation}:"]},
                "up": {"en": ["We can go up to these rates, {confirmation}:"], "hi": ["Hum in rates tak ja sakte hain, {confirmation}:"]},
                "best": {"en": ["Our best rates, {confirmation}:"], "hi": ["Humare best rates, {confirmation}:"]},
                "hold": {"en": ["Our rates stay, {confirmation}:"], "hi": ["Humare rates wahi hain, {confirmation}:"]},
                "revised": {"en": ["Our rates now, {confirmation}:"], "hi": ["Humare rates ab, {confirmation}:"]}}
# DEC-117: what was assumed after the asks, named with our price (the GST terms show in the price itself)
ASSUMING = {"en": "Assuming {what}.", "hi": "Ye maan ke: {what}."}
ASSUMING_SHORT = {"en": "assuming", "hi": "maan ke:"}
ASSUMED_WORDS = {"en": {"condition_assumed_as_is": "As Is", "touch_assumed": "non-touch", "gpu_assumed": "no graphics card", "working_assumed": "all pieces working",
                        "ram_assumed_none": "no RAM", "storage_assumed_none": "no SSD"},
                 "hi": {"condition_assumed_as_is": "As Is", "touch_assumed": "non-touch", "gpu_assumed": "graphics card nahi", "working_assumed": "saare pieces working",
                        "ram_assumed_none": "RAM nahi", "storage_assumed_none": "SSD nahi"}}
SCREEN_WORDS = {"en": '{size}" screen', "hi": '{size}" screen'}
BEST_PRICE = {"en": ["What's your best price?", "What's the best you can do?"],  # DEC-046: never a price
              "hi": ["Aapka best rate kya hai?", "Best rate kya hoga?"]}
# Holding and closing replies (DEC-056): "sir" / "ji" here only, never in questions; nothing that commits NJT
ESCALATION_HOLD = {"en": ["Sure sir, will check and get back to you.", "Let me check with the team and get back to you, sir."],
                   "hi": ["Ji, check karke batate hain.", "Ji, team se check karke batate hain."]}
OFFER_HOLD = {"en": ["Noted sir, will check and get back to you."], "hi": ["Note kar liya ji, check karke batate hain."]}
# DEC-181: a trader who sent (or will send) something by email, and one who wrote their email address (DEC-176)
MAIL_SENT_REPLY = {"en": ["Noted sir, will check the mail and get back to you."], "hi": ["Mail check karke batate hain ji."]}
EMAIL_NOTED = {"en": ["Noted sir, thanks."], "hi": ["Note kar liya ji, thank you."]}
LIST_HOLD = {"en": ["Got the list, thanks sir. Will check and get back to you."], "hi": ["List mil gayi ji, check karke batate hain."]}
# DEC-116: NJT's price for a whole lot, sent only once a buyer ticks approve; the amount in lakhs, in the trader's terms
LOT_QUOTE = {"en": "For your list of {units} pcs, our offer for the full lot is {amount} lakh, as is, {terms}, {confirmation}.",
             "hi": "Aapki {units} pcs ki list ke liye full lot ka humara offer {amount} lakh hai, as is, {terms}, {confirmation}."}
LOT_TERMS = {"cash": "cash", "gst": "GST included"}
DAY_GREETING = {"morning": "Good morning", "afternoon": "Good afternoon", "evening": "Good evening",
                "other": "Hello"}  # DEC-067: how the agent's first message of the day, or after a long pause, opens
ADDRESS = {"en": "sir", "hi": "ji"}
GREETED = re.compile(r"^(good (morning|afternoon|evening)|hello)\b", re.IGNORECASE)  # a message opening with one


def day_greeting(lang: str, part: str) -> str:
    """DEC-067, DEC-069: the agent's greeting, a message of its own: "Good morning sir!", "Hello ji!"."""
    return f"{DAY_GREETING[part]} {ADDRESS.get(lang, 'sir')}!"


GREETING = re.compile(  # DEC-065: a message that is only a greeting ("hi sir", "good morning ji", "namaste 🙏")
    r"^\W*(hi+|hel+o+|hey+|hlo|good\s*(morning|afternoon|evening|day)|gm|namaste|namaskar|ram\s*ram|jai\s*shri\s*ram"
    r"|salaa?m|assalam\w*(\s*alaikum)?)(\s+(sir|ji|bhai|bhaiya|team|njt|dear|all))*\W*$", re.IGNORECASE)
GREETING_REPLY = {"en": ["Hello sir, please share your stock and rates."],
                  "hi": ["Namaste ji, apna stock aur rate bhej dijiye."]}
HELLO = {"en": ["Hello sir!"], "hi": ["Hello ji!"]}  # DEC-068: a trader's hello mid-conversation
# DEC-133: "who is this?" and its kin, anywhere in the message: NJT's fixed answer, sent on its own (no LLM, no approval).
# DEC-144: more ways of asking. "Which company" counts only as the whole message (DEC-161): with more words, traders ask
# it of a laptop's brand
WHO_IS = re.compile(
    r"\b(who\s*(is|r|are|s)\s*(this|u|you|there|it)|who'?s\s*(this|there|it)|whose\s*(number|no|this)|may\s*i\s*know\s*who"
    r"|(aap|ap|tum|kaun|kon)\s*(kaun|kon)\s*(hai|ho|bol)|(kaun|kon)\s*(hai|ho|bol\s*rahe)|(ur|your)\s*good\s*name"
    r"|(how|where)\s*(did|do)\s*(you|u)\s*get\s*my\s*(number|no)|(mera|my)\s*number\s*(kahan|kaha|kidhar)\s*se|number\s*(kahan|kaha|kidhar)\s*se\s*(mila|liya)"
    r"|(from|of)\s*which\s*company|which\s*company\s*(is\s*this|are\s*you|r\s*u|se)|kis\s*company\s*se"
    r"|(your|ur|aapki|apki|aap\s*ki)\s*company|introduce\s*(yourself|urself)|(your|ur)\s*name|(apna|aapka|apka)\s*naam"
    r"|is\s*this\s*new\s*jaisa)\b"
    r"|^\W*(who|kaun|kon|who\s*u|u\s*r|aap\s*kaun)\W*$"
    r"|^\W*(which|kaun\s*si|kon\s*si|konsi)\s*company(\s*(hai|ho|se|sir|ji|is\s*this|are\s*you|r\s*u))*\W*$", re.IGNORECASE)
# DEC-144: the reading's own English summary of a question that asks who we are, whatever words the trader used
WHO_ASKED = re.compile(r"\bwho\s+(is|are|the\s+sender|this|we|they)\b|\bidentity\b|\bintroduc|\bcompany\s+name\b"
                       r"|\bwhose\s+number\b|\bgot\s+(their|his|her|my)\s+(number|contact)", re.IGNORECASE)
WHO_REPLY = {"en": ["This is NewJaisa Technologies, Bangalore. We buy used laptops and desktops in bulk, and this is our "
                    "purchase number for requirements and dealings."],  # DEC-161: who NJT is, and where
             "hi": ["Ye NewJaisa Technologies, Bangalore ka purchase number hai. Hum used laptops aur desktops bulk mein "
                    "khareedte hain; requirements aur dealings isi number pe."]}
# DEC-161: how did we get their number (in English or Hinglish, or the reading's summary of it): who we are and where
# the number came from (wording chosen 24 Nov)
NUMBER_ASKED = re.compile(
    r"\b((how|where|from\s*where)\s*(did|do|have)?\s*(you|u)\s*(get|got|found|find|have)\s*(my|this|mera)\s*(number|no|num|contact)"
    r"|who\s*(gave|shared|give|share|provided|sent)\s*(you|u)?\s*(my|this|mera)\s*(number|no|num|contact)"
    r"|(kisne|kis\s*ne)\s*(diya|di|share\s*kiya|bheja)\s*(aapko\s*)?(mera|ye|yeh)?\s*(number|no)"
    r"|(number|no)\s*(aapko\s*)?(kisne|kis\s*ne)\s*(diya|di|share\s*kiya|bheja)"
    r"|(mera|my)\s*(number|no)\s*(kahan|kaha|kidhar)\s*se|(number|no)\s*(kahan|kaha|kidhar)\s*se\s*(mila|liya)"
    r"|(kahan|kaha|kidhar)\s*se\s*(mila|liya)\s*(mera|my)?\s*(number|no))\b", re.IGNORECASE)
NUMBER_SUMMARY = re.compile(r"\bwho\s+(shared|gave|provided|passed)\b.*\b(number|contact)|\b(how|where)\b.*\b(got|get|found|obtained)\b"
                            r".*\b(number|contact)|\bsource\s+of\s+(their|his|her|my|the)\s+(phone\s+)?(number|contact)",
                            re.IGNORECASE)
NUMBER_REPLY = {"en": ["This is NewJaisa Technologies, Bangalore. We buy used laptops and desktops in bulk. Your number is "
                       "from NewJaisa's supplier contacts, and this is our purchase number for requirements and dealings."],
                "hi": ["Ye NewJaisa Technologies, Bangalore hai. Hum used laptops aur desktops bulk mein khareedte hain. "
                       "Aapka number NewJaisa ke supplier contacts se hai, aur ye hamara purchase number hai requirements "
                       "aur dealings ke liye."]}
# DEC-175 (NJT's feedback, 26 Nov: share our email and details when a trader asks; the email given 27 Nov):
# asked for our email or our details, in English, Hinglish or words only the reading's summary knows: who we are and the
# purchase email. A trader saying they'll send something by mail, or giving their own details, isn't asking for ours
NJT_EMAIL = "procurement@newjaisa.com"
_YOUR = r"(your|ur|yr|aapka|apka|aap\s*ka|aapki|apki|aap\s*ki|company\s*ka|company\s*ki|official|purchase|njt|newjaisa)"
EMAIL_ASKED = re.compile(
    r"\b((e-?mail|mail|gmail)\s*(id|address|adress)"  # "email id", "mail id?", "email address"
    rf"|{_YOUR}\s*(e-?mail|mail|gmail)\b"  # "your email", "aapka mail"
    r"|(e-?mail|mail)\s*(kya|kaun\s*sa|konsa|batao|bataiye|btao)\b"  # "mail kya hai", "email batao"
    rf"|{_YOUR}\s*(company\s*)?(details|detail)\b)"  # "your details", "aapki company details" (not "for your info")
    r"|\b(e-?mail|mail)\s*\?", re.IGNORECASE)  # "email?"
# "your email" asks for it; "on your email", "to your mail" says something went there (DEC-176)
EMAIL_YOURS = re.compile(rf"(?<!\bon )(?<!\bto )(?<!\bin )(?<!\bat )\b{_YOUR}\s*((e-?mail|mail|gmail)|(company\s*)?(details|detail))\b",
                         re.IGNORECASE)
# an email address written out ("@ 15000", "@16.5k" are prices, not addresses)
EMAIL_ADDRESS = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)*\.[A-Za-z]{2,}\b")
_MAIL = r"(e-?\s?mail|mail|gmail|inbox)"
# DEC-176: a trader saying they sent, or will send, something by email ("mail kar diya", "sent on mail", "check mail")
MAIL_SENT = re.compile(
    rf"\b{_MAIL}\s*(kar|kr|kiya|kia|kardiya|krdiya|kardia|krdia|kar\s*diya|kr\s*diya|kar\s*di|kr\s*di|kar\s*dia|kar\s*dunga|"
    rf"kr\s*dunga|kar\s*denge|karunga|karta|karte|bhej|bheja|bheji|sent|send\s*kar|share\s*kar|forward)"
    rf"|\b(sent|send|sending|shared|share|sharing|forwarded|forward|dropped|bhej|bheja|bheji|bhejta|bhejunga|bhejenge)\b"
    rf".{{0,30}}?\b(on|to|in|via|by|through|over|pe|par|per)\s*(your\s*|ur\s*|aapke\s*|apke\s*|the\s*|my\s*|ek\s*)?{_MAIL}\b"
    rf"|\b{_MAIL}\s*(pe|par|per)\s*(bhej|send|sent|share|dekh|check|hai|h\b)"
    rf"|\b(check|chk|dekh\s*lo|dekh\s*lijiye|dekhiye|see|open)\s*(your\s*|ur\s*|the\s*|apna\s*|aapka\s*)?{_MAIL}\b"
    rf"|\bmailed\b|\b(will|i'?ll|shall|i\s*will)\s*(e-?\s?mail|mail)\b", re.IGNORECASE)
EMAIL_THEIRS = re.compile(rf"{EMAIL_ADDRESS.pattern}|\b(my|mera|meri|mere|hamara|hamari|humara|on|to|par|pe|in)\s*(e-?mail|mail|gmail)\b"
                          r"|\b(on|to|in|at)\s*(your|ur|aapke|apke)\s*(e-?mail|mail|gmail)\b"
                          r"|\b(e-?mail|mail|gmail)\s*(pe|par|se|kar|karunga|karta|kiya|bheja|sent)\b", re.IGNORECASE)


def mail_mention(text: str) -> str | None:
    """DEC-176: "trader_email" when the trader writes an email address (theirs: a buyer asked for it, or they give
    it), "mail_sent" when they say they sent or will send something by email; None otherwise, and None when they
    ask for ours (DEC-175 answers that). Either goes to Escalations for a person."""
    text = text or ""
    if email_asked(text):
        return None
    if EMAIL_ADDRESS.search(text):
        return "trader_email"
    return "mail_sent" if MAIL_SENT.search(text) else None


def email_asked(text: str) -> bool:
    """DEC-175: does the trader ask for our email or details? "your email" always; otherwise not when the words are
    about their own mail ("my mail id is ...", "will send on mail", an address written out)."""
    text = text or ""
    if EMAIL_YOURS.search(text):
        return True
    return not EMAIL_THEIRS.search(text) and bool(EMAIL_ASKED.search(text))


EMAIL_SUMMARY = re.compile(
    r"\b(e-?mail|mail)\s+(id|address)\b"
    r"|\b(our|njt'?s?|newjaisa'?s?|your|the\s+company'?s?|the\s+buyer'?s?)\s+(e-?mail|contact\s+details|company\s+details|details)\b"
    r"|\bcompany\s+details\b", re.IGNORECASE)
EMAIL_REPLY = {"en": [f"This is NewJaisa Technologies, Bangalore. Our email is {NJT_EMAIL}, and this is our purchase "
                      "number for requirements and dealings."],
               "hi": [f"Ye NewJaisa Technologies, Bangalore hai. Hamara email {NJT_EMAIL} hai, aur ye hamara purchase "
                      "number hai requirements aur dealings ke liye."]}
# DEC-134: "stock hai" (the requirement message's button), "lot available", with no model: which models they have.
# "Stock nahi hai" never matches: it has NO_STOCK (DEC-232)
STOCK = re.compile(
    r"^\W*((yes|haan?|ji)\W*)?((ready\s*)?stock\s*(hai|he|h|available|availble|avl|ready)?|(lot|maal|material)\s*(hai|available|availble|avl)"
    r"|available(\s*(hai|he|h))?|in\s*stock|we\s*have\s*(the\s*)?stock|we\s*supply\s*in\s*bulk)(\s+(sir|ji|bhai|bhaiya))*\W*$",
    re.IGNORECASE)
# DEC-150: asking not to be messaged, anywhere in the message: an opt-out, as STOP ("this isn't X's number, don't
# message me" got a drafted answer that expired, and kept getting requirement messages)
OPT_OUT_ASKED = re.compile(
    r"\b((don'?t|do\s*not|pls\s*don'?t|please\s*don'?t)\s+(message|msg|text|contact|disturb)\b"
    r"|(don'?t|do\s*not)\s+send\s+(me|us|any|more|messages?|msgs?)\b|stop\s+(sending|messaging|messages|msgs|texting)\b"
    r"|wrong\s+(number|num|person|contact)\b|not\s+(my|his|her|\w+'?s?)\s+(number|num)\b|remove\s+(me|my\s+number|this\s+number)\b"
    r"|(don'?t|do\s*not|pls\s*don'?t|please\s*don'?t)\s+(share|forward)\s+(me|to\s+me|my\s+number)\b"  # DEC-179
    r"|(message|msg|messages|msgs)\s+(mat|na|nahi|nhi)\s+(karo|bhejo|bhejna|karna|kare)\b|mat\s+bhej\w*|unsubscribe)",
    re.IGNORECASE)
# DEC-179: the reading's own summary of a message asking not to be messaged, whatever the words ("asks to stop sending
# messages to this number"); a complaint about the agent's questions ("stop sending AI-generated queries") isn't one
OPT_OUT_SUMMARY = re.compile(
    r"\bstop\s+(sending\s+(them\s+|him\s+|her\s+)?(messages|msgs|requirement\w*|lists?)|messaging|contacting)\b"
    r"|\bnot\s+to\s+(message|contact)\b|\bwrong\s+(person|number|contact)\b|\bremove\s+(their|his|her|the)\s+(number|contact)\b"
    r"|\bunsubscrib\w*", re.IGNORECASE)
# DEC-153: a trader asking for a call, or giving another number to contact: a person (Trader Questions) and a reply
CALL_ME = re.compile(
    r"\b(call\s*me|pls\s*call|plz\s*call|please\s*(do\s*)?call|do\s*call|call\s*back|callback|give\s*(me\s*)?a\s*call"
    r"|call\s*(karo|kariye|karein|kar\s*do|kar\s*lo|karna)|phone\s*(karo|kariye|kar\s*do)|ring\s*me|call\s*for\s*(more\s*)?details"
    # DEC-216 (B3): wanting to talk is asking for a call ("I want to discuss with you", "aapse baat karni hai");
    # "talk to you later" is a goodbye
    r"|(want|wanna|need|like)\s+to\s+(discuss|talk|speak)|can\s+(we|i)\s+(discuss|talk|speak)|let'?s\s+(discuss|talk)"
    r"|(discuss|talk|speak)\s+(with|to)\s+(you|u)\b(?!\s+(later|tomorrow|kal))|aap\s*(se|sey|sy)\s+baat"
    r"|baat\s+(karni|karna|krni|krna)\s+(hai|h|he)|baat\s+(karo|kro|kariye|kijiye|kar\s*lo|kar\s*lijiye))\b",
    re.IGNORECASE)
# 26 Nov: a call already happened (the trader's or a buyer's words): the offers discussed are a person's. Meta reports
# no call made from the WhatsApp Business app, so these words are what the agent can see of one
CALL_HAPPENED = re.compile(
    r"\b(as\s+discussed|as\s+per\s+(our|the)\s+(call|talk|discussion|conversation)|after\s+(our|the)\s+call"
    r"|(discussed|spoke|spoken|talked|told\s+you)\s+(on|over)\s+(the\s+)?(call|phone)|we\s+(spoke|talked)\b"
    r"|(i|you)\s+called\s+(you|me)|you\s+called|i\s+called"
    r"|(call|phone)\s+(pe|par|pr|me|mein|mai)\s+(baat|bola|bataya|batay[ae]|discuss|confirm|tay)\w*"
    r"|baat\s+(ho\s+)?(gayi|gai|gyi|ho\s+chuki|hui|huyi)|(call|phone)\s+(kiya|kia)\s+(tha|thha)"
    r"|(call|phone)\s+aaya\s+tha|jaisa\s+(call|phone)\s+(pe|par)|jo\s+(call|phone)\s+(pe|par)"
    # DEC-186 (25 Nov: "as we have talk on ..." wasn't caught): talk/talked/spoke, on or over a call, said any way
    r"|(talk|talks|talked|talking|spoke|speak|discuss)\s+(on|over|in)\s+(the\s+)?(call|phone)"
    r"|as\s+(we|i)\s+(have\s+|had\s+)?(talk|talked|spoke|discussed|discuss)\b|as\s+per\s+(call|phone|talk|discussion))",
    re.IGNORECASE)
PHONE = re.compile(r"(?<!\d)(?:\+?91[\s-]?)?([6-9]\d{4})[\s-]?(\d{5})(?!\d)")  # an Indian mobile number
CONTACT_WORDS = re.compile(r"\b(message|msg|whats\s*app|whatsapp|contact|ping|bhejo|bhej|dalo|daalo|send|call|connect|baat)\b",
                           re.IGNORECASE)
# DEC-191 (NJT's feedback, G5, 21 Nov): a little time, then a person calls (was "our team will call you", DEC-153)
CALL_REPLY = {"en": ["Sure sir, please allow us some time, we will connect with you shortly."],
              "hi": ["Ji, thoda time dijiye, hum jaldi aapse connect karenge."]}
REFERRAL_REPLY = {"en": ["Thanks sir, noted. We'll stop our messages on this number."],  # DEC-155: the list stops here
                  "hi": ["Thanks ji, note kar liya. Is number pe messages band kar rahe hain."]}
REFERRAL_NOTED = {"en": ["Thanks sir, noted."], "hi": ["Thanks ji, note kar liya."]}  # in a group: nothing stops (DEC-153)


def contact_asked(text: str, own: str = "") -> tuple[str, str | None] | None:
    """DEC-153: ("call", a number given or None) for a trader asking for a call; ("referral", the number) for one
    giving another number to contact; None otherwise. A number that is the chat's own (`own`'s digits) is no
    referral."""
    numbers = [a + b for a, b in PHONE.findall(text or "")]
    other = next((f"+91 {n[:5]} {n[5:]}" for n in numbers if not str(own).endswith(n)), None)
    if CALL_ME.search(text or ""):
        return "call", other
    if other and CONTACT_WORDS.search(text or ""):
        return "referral", other
    return None


# DEC-232 (NJT's feedback, 1 Dec): no stock, said on its own ("stock nahi hai", "abhi material nahi hai", "no
# stock", "not available", "sold out"): let us know when it comes in, or share the list. A longer message isn't one
NO_STOCK = re.compile(
    r"^\W*((sir|ji|bhai|bhaiya|no|nahi|nhi)\W*)*((abhi|filhaal|currently|right\s*now|as\s*of\s*now|today)\W*)?"
    r"((stock|maal|material|items?|laptops?)\s*(abhi\s*)?(nahi|nhi|nai|nahin|ni|not)\s*(hai|he|h|hain|available|availble|avl)?"
    r"|(no|out\s*of|nil)\s*stock|not\s*(available|availble|avl|in\s*stock)|sold\s*out)"
    r"(\s+(sir|ji|bhai|bhaiya|abhi|now|currently|filhaal))*\W*$", re.IGNORECASE)
NO_STOCK_REPLY = {"en": ["No problem sir. Whenever you have stock, do let us know or share the list."],
                  "hi": ["Koi baat nahi ji. Jab stock aaye to bata dijiye ya list share kar dijiye."]}
LOT_ACK = {"en": ["Noted sir, thanks."], "hi": ["Note kar liya ji, thanks."]}  # DEC-151: their answers about a lot
# DEC-191 (NJT's feedback, G1, 21 Nov): photos too
STOCK_REPLY = {"en": ["Thank you sir, which models do you have? Please share model, specs, quantity, rate and photos."],
               "hi": ["Thank you ji, kaun se models hain? Model, specs, quantity, rate aur photos bhej dijiye."]}
ACCEPTED = {"en": ["Thanks sir, will get back to you shortly."], "hi": ["Thanks ji, thodi der mein batate hain."]}
DECLINED = {"en": ["No problem sir, do share if anything else comes up."], "hi": ["Koi baat nahi ji, aur kuch ho to bhejiye."]}
ACKNOWLEDGE = "Thanks, we have noted your offer and will get back to you."  # off, not built
# DEC-078: a Winning offer restated, so a misread detail is caught: config, the trader's answers, quantity, price
RECAP = {"en": ("Thanks sir. We have your offer as: {lines}, {confirmation}. Will get back to you shortly.",
                "Thanks sir. We have your offers as:\n{lines}\nAll {confirmation}. Will get back to you shortly."),
         "hi": ("Thanks ji. Aapka offer humare paas aise hai: {lines}, {confirmation}. Thodi der mein batate hain.",
                "Thanks ji. Aapke offers humare paas aise hain:\n{lines}\nSab {confirmation}. Thodi der mein batate hain.")}


def recap_line(r: dict, price: bool = True) -> str:
    """The offer as the agent has it, in a line: the item, touch, graphics card, working, the Grade A answers, the
    quantity, and (price) the trader's price per piece with its GST terms (DEC-078)."""
    e = r.get("extracted") or {}
    parts = [label(r)]
    if e.get("touch") is not None and not re.search(r"(?<![a-z-])(non-)?touch\b", parts[0]):  # unless the label says it
        parts.append("touch" if e["touch"] else "non-touch")
    if e.get("gpu_gb") is not None:
        parts.append(f"{e['gpu_gb']} GB graphics" if e["gpu_gb"] else "no graphics card")
    if (e.get("working") or "") in ("working", "not_working"):
        parts.append("all working" if e["working"] == "working" else "not working")
    for key, (name, words) in plain.CHECKS.items():
        if meaning := words.get(r.get(key) or e.get(key) or ""):
            parts.append(f"{name}: {meaning}")
    if r.get("qty"):
        parts.append(f"{r['qty']} pcs")
    flags = str(r.get("flags") or "")
    told = "(as discussed)" if "terms_from_buyer_note" in flags else "(as you mentioned)"  # DEC-217: a buyer's note
    if "condition_from_memory" in flags and r.get("condition") in ("grade_a", "as_is"):  # memory: said back, once
        parts[0] = label({**r, "condition": None})
        parts.append(f"{'Grade A' if r['condition'] == 'grade_a' else 'As Is'} {told}")
    if price and r.get("their_price_inr") and e.get("price_kind") != "lot":  # never a price for a lot (DEC-026)
        said = f" {told}" if "gst_terms_from_memory" in flags else ""
        parts.append(f"at {shorthand(r['their_price_inr'])}/pc{gst_words(r)}{said}")
    return ", ".join(parts)


PROMISE_REMINDER = {"en": "Hello sir, any update on the {what} you mentioned?",  # memory: once, when it falls due
                    "hi": "Sir, {what} ka kya update hai?"}
PROMISE_REMINDER_VAGUE = {"en": "Hello sir, any update on what you mentioned?",  # a promise that named nothing ("will update")
                          "hi": "Sir, aapne jo bola tha uska kya update hai?"}
VAGUE_PROMISES = {"update", "an update", "reply", "a reply", "details", "info", "information", "answer", "it", "that",
                  "confirmation", "status"}


def promise_reminder(what: str | list[str], lang: str = "en") -> str:
    """One reminder naming everything due in the chat ("the stock list and the photos"); a promise that named
    nothing in particular ("will check and update") is asked after in general words."""
    names = _named(what)
    if not names or all(n.lower() in VAGUE_PROMISES for n in names):
        return PROMISE_REMINDER_VAGUE.get(lang, PROMISE_REMINDER_VAGUE["en"])
    return PROMISE_REMINDER.get(lang, PROMISE_REMINDER["en"]).format(what=promised(what, lang))


def promised(what: str | list[str], lang: str = "en") -> str:
    """The promises named in a line ("stock list and photos"); vague ones left out when another names something."""
    names = _named(what)
    if specific := [n for n in names if n.lower() not in VAGUE_PROMISES]:
        names = specific
    joiner = " aur " if lang == "hi" else " and "
    return names[0] if len(names) == 1 else ", ".join(names[:-1]) + joiner + names[-1]


def _named(what: str | list[str]) -> list[str]:
    return [" ".join(str(w).split()) for w in ([what] if isinstance(what, str) else what) if str(w).strip()]


def recap(records: list[dict], confirmation: str, lang: str = "en") -> str:
    one, many = RECAP.get(lang, RECAP["en"])
    lines = [recap_line(r) for r in records]
    if len(lines) == 1:
        return one.format(lines=lines[0], confirmation=confirmation)
    return many.format(lines="\n".join(f"- {line}" for line in lines), confirmation=confirmation)


# DEC-118 (finish the flow): an offer handed to a person after the agent asked about it or countered it, the
# chat's offers of one pass together: the offer as the agent has it and what is still to check; never a price
CLOSING = {"en": ("Thanks sir. We have your offer as: {lines}.{todo} Our team will get back to you shortly.",
                  "Thanks sir. We have your offers as:\n{lines}\nOur team will get back to you shortly."),
           "hi": ("Thanks ji. Aapka offer humare paas aise hai: {lines}.{todo} Team aapko jaldi batayegi.",
                  "Thanks ji. Aapke offers humare paas aise hain:\n{lines}\nTeam aapko jaldi batayegi.")}
STILL_TO_CHECK = {"en": "Still to check: {what}.", "hi": "Abhi check karna hai: {what}."}
STILL_TO_CHECK_SHORT = {"en": "still to check: {what}", "hi": "abhi check karna hai: {what}"}


# DEC-194: an offer the agent couldn't name ("other 32/1000", "your item"): no line, just that we have it
CLOSING_BARE = {"en": "Thanks sir, we have your offer. Our team will get back to you shortly.",
                "hi": "Thanks ji, aapka offer humare paas hai. Team aapko jaldi batayegi."}


def _named_line(text: str) -> str:
    """DEC-194: a recap line without the placeholders an unnamed item leaves ("other", "your item")."""
    text = re.sub(r"\bother\b\s*", "", text).strip(" ,")
    return "" if not re.search(r"[A-Za-z]{2,}", text) or text.startswith("your item") else text  # "32/1000": no item


def closing(records: list[dict], todo: dict[str, str], lang: str = "en") -> str:
    """DEC-118: the closing message. DEC-194 (28 Nov: up to ten "still to check" items, and placeholders): the offers
    as the agent has them, nothing of what is still to check (the buyer sees it: todo is kept for them), never a
    placeholder; an offer it couldn't name, just that we have it."""
    one, many = CLOSING.get(lang, CLOSING["en"])
    lang = lang if lang in STILL_TO_CHECK else "en"

    def line(r: dict) -> str:
        what = assumed(r, lang)
        return recap_line(r, price=False) + (f" ({ASSUMING_SHORT[lang]} {what})" if what else "")
    lines = [x for r in records if (x := _named_line(line(r)))]
    if not lines:
        return CLOSING_BARE[lang]
    if len(lines) == 1:
        return one.format(lines=lines[0], todo="")
    return many.format(lines="\n".join(f"- {x}" for x in lines))


# DEC-074: an offer not in NJT's To Purchase. "this" when the message had nothing else; else the items named
# DEC-157 (NJT's feedback, G6, 21 Nov; was DEC-075's "Thanks sir, we don't need this right now. Will message you when
# we do."): NJT's own words, the door left open
NOT_NEEDED = {"en": ["Ok sir, will be checking."], "hi": ["Ok ji, check karte hain."]}
# DEC-211 (19 Nov: the details were with NJT's staff in a group, and the agent asked everything from scratch): the
# trader says they already gave them to NJT's team or group; plain "already sent" (this chat) isn't it
SHARED_ALREADY = re.compile(
    r"\b(?:shared|sent|given|told|forwarded|discussed)\s+(?:it\s+|this\s+|them\s+|(?:the\s+|all\s+)?details?\s+|all\s+)?"
    r"(?:with|to|in|on)\s+(?:your|ur|the|ap(?:ke|ki)|aap(?:ke|ki))?\s*(?:purchase\s+)?"
    r"(?:team|group|staff|colleague|office|guys|people|buyer)s?\b"
    r"|\bgroup\s+(?:me|mein|mai|pe|par|pr)\s+(?:bhej|bheja|share|daal|dal|diya|de\b|bata)\w*"
    r"|\b(?:aap|ap|apke|aapke|aap\s+ke|ap\s+ke|your|ur)\s+(?:team|staff|log|bande|office)\s+(?:ko|me|mein|mai)\s+"
    r"(?:bhej|bheja|share|de\b|diya|bata)\w*",
    re.IGNORECASE)
SHARED_REPLY = {"en": ["Noted sir, our team will check and get back to you."],
                "hi": ["Noted ji, humari team check karke batayegi."]}
NOT_BOUGHT = {"en": ["Sorry sir, we don't buy i3 5th gen and older."],  # DEC-201, DEC-210
              "hi": ["Sorry sir, hum i3 5th gen aur usse purane nahi lete."]}
NOT_NEEDED_SOME = {"en": ["Ok sir, will be checking the {items}."], "hi": ["Ok ji, {items} check karte hain."]}


def not_needed(records: list[dict], everything: bool, lang: str = "en", seed: int = 0) -> str:
    """The reply for offers NJT doesn't need: "this" when they were all the message offered, else named."""
    if everything:
        return pick(NOT_NEEDED, lang, seed)
    return pick(NOT_NEEDED_SOME, lang, seed).format(items=" and ".join(label(r) for r in records))


def label(record: dict) -> str:
    """The item as the trader described it: brand, model, processor, RAM/storage, screen (from the record's
    summary, without unknown parts or the graphics note). Never a price."""
    summary = (record.get("item") or "").split(" gpu ")[0].removesuffix(" dead")
    condition = CONDITIONS.get(record.get("condition") or "")
    words = [re.sub(r"^(i\d)-(\d+)$", r"\1 \2th", w) for w in summary.split() if "?" not in w]
    words = [w.replace("ryzen_", "Ryzen ").replace("_pro", " Pro") if w.startswith("ryzen_") else w for w in words]
    words = [re.sub(r"/0$", "/no SSD", re.sub(r"^0/", "no RAM/", w)) if "/" in w else w for w in words]  # DEC-117
    return " ".join(words + ([condition] if condition else [])) or "your item"


def about(text: str, records: list[dict], lang: str, named: bool = False) -> str:
    """A question or request about these items: alone for one item (the message quotes the trader's own), the items
    listed below it for several; "for the items in your list" for more than LIST_NAMED items of a stock list sent as
    a file (B4), which a buyer sends (autonomy.document_items: suggest). named: the quoted message holds other items
    too, so one item is named as well (DEC-238)."""
    labels = list(dict.fromkeys(name(r) for r in records))  # our label, or the trader's words for a counter's item
    if len(labels) <= 1:
        return f"{text}\n- {labels[0]}" if named and labels else text
    if len(labels) > LIST_NAMED and all(r.get("attachment_kind") in ("pdf", "spreadsheet", "photo")  # DEC-121
                                        or "text_stock_list" in (r.get("flags") or "") for r in records):  # DEC-061
        return f"{text}\n{YOUR_LIST.get(lang, YOUR_LIST['en'])}"
    if len(labels) > LIST_NAMED and len({r.get("message_id") for r in records}) == 1:  # DEC-193
        return f"{text}\n{YOUR_MESSAGE.get(lang, YOUR_MESSAGE['en'])}"
    return text + "".join(f"\n- {name}" for name in labels)


def _two_drives(record: dict) -> bool:
    return bool(re.search(r"\d(?: (?:ssd|nvme|hdd))? \+ \d", record.get("item") or ""))


def _all_flagged(records: list[dict], flag: str) -> bool:
    return bool(records) and all(flag in (r.get("flags") or "") for r in records)


# DEC-084: every missing detail in one numbered message; a follow-up lists only what is still missing
# DEC-091: a lot's own facts, asked once with the list's holding reply; never a price
LOT_FACTS = {"rate": {"en": "What's your rate?", "hi": "Rate kya hai?"},  # DEC-143: a large lot's, when it has none
             "gst": {"en": "Cash or with GST bill?", "hi": "Cash ya GST bill ke saath?"},
             "location": {"en": "Where is the material?", "hi": "Maal kahan hai?"},
             "full_lot": {"en": "Full lot only, or can we take part of it?",
                          "hi": "Pura lot hi dena hai, ya kuch part bhi de sakte hain?"},
             # DEC-188 (NJT's feedback, 23 Nov: photos and the QC-done list for a large lot): a large lot's, last
             "photos": {"en": "Please share photos and the QC list.", "hi": "Photos aur QC list bhej dijiye."},  # never "done": a commitment word
             # DEC-191 (NJT's feedback, G3, 21 Nov): a list's, last
             "list_photos": {"en": "Please share photos too.", "hi": "Photos bhi bhej dijiye."}}
LOT_FACTS_HEAD = {"en": "Meanwhile, please share:", "hi": "Tab tak ye bata dijiye:"}


def lot_hold(facts: list[str], lang: str = "en", seed: int = 0, base: dict | None = None) -> str:
    """DEC-091: "Got the list" ("Noted" for a price for a whole lot written as text, DEC-094) and, in the same
    message, the lot's facts the trader's message didn't give, numbered."""
    text = pick(base or LIST_HOLD, lang, seed)
    if not facts:
        return text
    if len(facts) == 1:
        return f"{text} {LOT_FACTS[facts[0]].get(lang, LOT_FACTS[facts[0]]['en'])}"
    lines = [f"{n}. {LOT_FACTS[f].get(lang, LOT_FACTS[f]['en'])}" for n, f in enumerate(facts, start=1)]
    return text + "\n" + LOT_FACTS_HEAD.get(lang, LOT_FACTS_HEAD["en"]) + "\n" + "\n".join(lines)


ASK_MANY = {"en": {"first": "A few details please:", "again": "Still need:", "more": "A few more details please:"},
            "hi": {"first": "Kuch details chahiye:", "again": "Ye bhi bata dijiye:", "more": "Kuch aur details chahiye:"}}
ONLY_FOR = {"en": " (for the {items})", "hi": " ({items} ke liye)"}


SPEC_RECHECK = {"en": "Please recheck the specs sir: as far as we know {found}. Is that right?",  # DEC-104: not "confirm", a banned word
                "hi": "Specs ek baar check kar lijiye: hamari jaankari mein {found}. Sahi hai?"}


def question(field: str, records: list[dict], lang: str = "en", seed: int = 0) -> str:
    """The question for one detail, naming no items."""
    if field == "spec":  # DEC-095: what the web check found, as the trader is asked to recheck it
        found = next(((r.get("spec_check") or {}).get("mismatches") for r in records
                      if (r.get("spec_check") or {}).get("mismatches")), [])
        return SPEC_RECHECK.get(lang, SPEC_RECHECK["en"]).format(found="; ".join(found) or "these specs don't match the model")
    options = CHECKS.get(field) or QUESTIONS[field]
    if field == "price" and _all_flagged(records, "price_is_mrp"):
        options = PRICE_MRP
    elif field == "price" and _all_flagged(records, "price_hidden"):
        options = PRICE_HIDDEN
    elif field == "price" and len({label(r) for r in records}) > 1:  # DEC-141: so one price isn't for them all
        options = PRICE_EACH
    elif field == "storage_type" and records and all(_two_drives(r) for r in records):
        options = TWO_DRIVES
    return pick(options, lang, seed)


def ask(field: str, records: list[dict], lang: str = "en", seed: int = 0, named: bool = False) -> str:
    return about(question(field, records, lang, seed), records, lang, named)


def ask_many(questions: list[tuple[str, list[dict]]], lang: str = "en", seed: int = 0, again: bool = False,
             more: bool = False, named: bool = False) -> str:
    """DEC-084: every question in one message, numbered, in the order given (deal-breakers first). One question alone
    reads as before. Several items are named once at the top; a question that isn't for all of them names its own.
    The heading: "Still need:" when it asks something again, "A few more details please:" for new questions after an
    earlier message (DEC-154: the rest after the deal-breakers). named: the quoted message holds other items too, so
    one item is named as well (DEC-243); items as the trader named them when the records carry it (name)."""
    if len(questions) == 1:
        return ask(questions[0][0], questions[0][1], lang, seed, named)
    records = [r for _, recs in questions for r in recs]
    labels = list(dict.fromkeys(name(r) for r in records))
    words = ASK_MANY.get(lang, ASK_MANY["en"])
    lines = []
    for n, (field, recs) in enumerate(questions, start=1):
        text = question(field, recs, lang, seed)
        names = list(dict.fromkeys(name(r) for r in recs))
        if len(labels) > 1 and len(names) < len(labels) and len(names) <= LIST_NAMED:
            text += ONLY_FOR.get(lang, ONLY_FOR["en"]).format(items=", ".join(names))
        lines.append(f"{n}. {text}")
    return about(words["again" if again else "more" if more else "first"], records, lang, named) + "\n" + "\n".join(lines)


def best_price(records: list[dict], lang: str = "en", seed: int = 0) -> str:
    return about(pick(BEST_PRICE, lang, seed), records, lang)


# DEC-156 (NJT's feedback, 21 Nov): above our band, before any counter of ours: never a number
# DEC-218 (NJT, 21 Nov: "don't let the conversation get killed"): one nudge, quoting our unanswered message
NUDGE = {"en": ["Sir, any update on this?"], "hi": ["Sir, iska koi update?"]}
PRICE_HIGH = {"en": ["Your price is high sir, please share your best price."],
              "hi": ["Aapka rate high hai ji, apna best rate bataiye."]}


def price_high(records: list[dict], lang: str = "en", seed: int = 0, named: bool = False) -> str:
    return about(pick(PRICE_HIGH, lang, seed), records, lang, named)


# Which offer a new price is for. Never the price itself: the question quotes their message. One earlier offer
# that ended a while ago (DEC-071), or several open ones it could be (DEC-073)
WHICH_OFFER = {"en": ["Is this for the {item} you sent earlier, or a new offer?"],
               "hi": ["Ye pehle wale {item} ke liye hai, ya naya offer hai?"]}
WHICH_OF = {"en": ["Is this for the {items}?"], "hi": ["Ye {items} ke liye hai?"]}
WHICH_JOIN = {"en": (", the ", " or the "), "hi": (", ", " ya ")}
WHICH_LISTED = 3  # DEC-141: more offers than this, and the question asks which models instead of naming them all
WHICH_MODELS = {"en": ["Which models is this rate for, sir?"], "hi": ["Ye rate kaun se models ka hai?"]}
WHICH_MODELS_ANY = {"en": ["Which models is this for, sir?"], "hi": ["Ye kaun se models ke liye hai?"]}


def which_offer(offers: list[dict], lang: str = "en", seed: int = 0, rate: bool = True) -> str:
    if len(offers) == 1:
        return pick(WHICH_OFFER, lang, seed).format(item=label(offers[0]))
    if len(offers) > WHICH_LISTED:  # our question just named them: the trader names theirs (DEC-141)
        return pick(WHICH_MODELS if rate else WHICH_MODELS_ANY, lang, seed)
    names, (comma, last) = [label(o) for o in offers], WHICH_JOIN.get(lang, WHICH_JOIN["en"])
    return pick(WHICH_OF, lang, seed).format(items=comma.join(names[:-1]) + last + names[-1])


def lot_quote(units: int, amount: float, terms: str, confirmation: str, lang: str = "en") -> str:
    """DEC-116: NJT's price for a whole lot (rupees, rounded down to a thousand, so never above the amount a buyer
    saw), in lakhs: "For your list of 120 pcs, our offer for the full lot is 12.43 lakh, as is, GST included, ...".
    terms: "cash" or "gst" (GST included)."""
    lakh = math.floor(amount / 1000) / 100
    return LOT_QUOTE[lang if lang in LOT_QUOTE else "en"].format(units=units, amount=f"{lakh:g}", terms=LOT_TERMS[terms],
                                                                confirmation=confirmation)


def shorthand(price: float) -> str:
    """Trade shorthand: 17500 → 17.5k, 18000 → 18k, 9850 → 9,850; below 1,000 in rupees, "Rs 300", never "0.3k"
    (9 Dec: a trader didn't understand it, DEC-238), nor a bare 300, which reads as 300k."""
    p = int(price)
    if p < 1000:
        return f"Rs {p}"
    return f"{p / 1000:g}k" if p % 100 == 0 else f"{p:,}"


def assumed(record: dict, lang: str = "en") -> str:
    """DEC-117: what the agent assumed for an offer after its questions ran out, in words ("non-touch, no graphics
    card, 14" screen"); "" when nothing. The GST terms show in the price itself."""
    flags = {f.strip() for f in (record.get("flags") or "").split(",")}
    words = ASSUMED_WORDS.get(lang, ASSUMED_WORDS["en"])
    out = [w for f, w in words.items() if f in flags]
    screen = (record.get("extracted") or {}).get("screen_in")
    if screen and flags & {"screen_assumed", "screen_from_model"}:
        out.insert(0, SCREEN_WORDS[lang if lang in SCREEN_WORDS else "en"].format(size=f"{screen:g}"))
    return ", ".join(out)


def counter_prices(record: dict, gst_divisors: dict[str, float], factor: float, tolerance_pct: float,
                   walk_away_factor: float | None) -> tuple[float, float] | None:
    """(counter, walk-away) per piece in the trader's GST terms, from the cash target the ratio compares with: the
    counter at target × factor (the ladder's step, DEC-083), rounded down to 100, so it never exceeds the walk-away.
    None without a target."""
    target = record.get("target_inr")
    if not target:
        return None
    divisor = gst_divisors.get(record.get("gst_terms") or "unknown", 1.0)
    walk_away = target * (walk_away_factor or 1 + tolerance_pct / 100) * divisor
    counter = math.floor(min(target * factor * divisor, walk_away) / 100) * 100
    return counter, walk_away


def counter(lines: list[tuple], confirmation: str, lang: str = "en", seed: int = 0, move: str = "first",
            named: bool = False) -> str:
    """NJT's price: one item in a sentence (the message quotes the trader's offer), several one line each, named.
    Each line is (record, price) or (record, price, was): was is our earlier counter (price, GST terms) when the
    trader has since changed their GST terms, so the repeat says it is the same rate (26 Oct).
    move (DEC-083): first, up (a step up the ladder), best (its last step), hold (our earlier counter stands: the
    trader didn't come down), revised (several items moving differently). named: the quoted message holds other
    items too, so one item is named below the sentence (DEC-238)."""
    def price(record: dict, value: float, was: tuple | None = None) -> str:
        now = f"{shorthand(value)}/pc{gst_words(record, lang)}"
        if not was or was[1] == (record.get("gst_terms") or "unknown"):
            return now
        before = f"{shorthand(was[0])}/pc{gst_words(record, lang, was[1] or '')}"
        return SAME_RATE.get(lang, SAME_RATE["en"]).format(now=now, before=before)
    if len(lines) == 1:
        text = pick(COUNTERS.get(move, COUNTER_ONE), lang, seed).format(price=price(*lines[0]), confirmation=confirmation)
        text = f"{text} {ASSUMING[lang].format(what=what)}" if (what := assumed(lines[0][0], lang)) else text
        return f"{text}\n- {name(lines[0][0])}" if named else text
    body = "\n".join(dict.fromkeys(f"{name(line[0])}: {price(*line)}" + (f" ({ASSUMING_SHORT[lang]} {what})" if (what := assumed(line[0], lang)) else "")
                     for line in lines))  # one line per name and price (two models on one line of theirs)
    return pick(COUNTER_MANY.get(move, COUNTER_MANY["first"]), lang, seed).format(confirmation=confirmation) + "\n" + body


# --- pushes (B3, spec §12): the templates' wording lives in Meta (handover/WHATSAPP_TEMPLATES.md); these previews are
# what the outbox and the Pushes tab record. The free-text replies below are sent inside the 24-hour window.
# DEC-096: the requirement templates as approved (handover/WHATSAPP_TEMPLATES.md), for the outbox and the guardrails
PUSH_PREVIEW = ("Good morning {name} ji! Aaj ki requirements: {summary}. Stock ho to model, config, condition (Grade A ya "
                "as-is), qty aur rate bhejiye. Aaj kuch units close karte hain!")
NEW_PREVIEW = "Hi {name} ji, {greeting}! Nayi requirement: {summary}. Stock ho to rate aur qty bhejiye, jaldi close karna hai."
FOLLOW_UP_PREVIEW = "Hi {name}, any stock for this? {summary}. If yes, send your rate and qty."
# DEC-142: the requirement list one numbered line each: the njt_requirement_list_<n> templates' words (templates.py),
# and the same as plain text to a trader who wrote in the last 24 hours
LIST_PUSH = ("Hi {name} ji, {greeting}! Hamari requirements ye hain:\n\n{lines}\n\nAapke paas stock ho to model, config, "
             "condition (Grade A ya as-is), qty aur rate yahin bhejiye. Poori list ke liye LIST likhiye.")


# DEC-146: a trader's group: the njt_group_list_<n> templates' words (text only, their own wording), and the same as
# plain text while the group's window is open
GROUP_LIST_PUSH = ("Namaste {name} ji, {greeting}! Is group ke liye NewJaisa ki requirements:\n\n{lines}\n\nStock ho to "
                   "model, config, condition (Grade A ya as-is), qty aur rate isi group mein bhejiye. Poori list chahiye "
                   "to LIST likhiye.")


def list_push(name: str, greeting: str, lines: list[str], group: bool = False) -> str:
    return (GROUP_LIST_PUSH if group else LIST_PUSH).format(
        name=name, greeting=greeting, lines="\n".join(f"{n}. {line}" for n, line in enumerate(lines, start=1)))
REQUIREMENT_LIST = {"en": "We're buying these right now:\n{lines}\nSend model, config, condition (Grade A or as-is), qty and your rate.",
                    "hi": "Abhi humein ye chahiye:\n{lines}\nModel, config, condition (Grade A ya as-is), qty aur rate bhejiye."}
OPT_OUT = {"en": "Ok, no more requirement messages from us. You can still send offers here anytime.",
           "hi": "Theek hai, ab requirement messages nahi bhejenge. Offers kabhi bhi yahan bhej sakte hain."}


def requirement_list(lines: list[str], lang: str = "en") -> str:
    return REQUIREMENT_LIST.get(lang, REQUIREMENT_LIST["en"]).format(lines="\n".join(f"- {line}" for line in lines))
