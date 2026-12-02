"""Lakshya's own message wording, word for word. Do not edit without his OK."""
from __future__ import annotations

CALENDLY = "https://calendly.com/aman-trypigeon/30min"

# --- opener (Nov 17, Lakshya's wording; Lakshya's account says "I'm a 19 year old founder building Pigeon" since Nov 25)
OPENER_Q = "Would you be open to me putting this list together for free?"
OPENER = ("Hey {first}\n\n"
          "Came across {brand_intro} and really liked how you're {specific}. Curious, how are you currently getting your products in front of new customers?\n\n"
          "{intro}, an AI agent that helps D2C brands acquire customers through Reddit. It finds people actively asking for product recommendations, "
          "discussing problems your product solves, or looking for alternatives. It helps you reach them through personalised DMs and get your brand "
          "discovered through relevant posts and comments.\n\n"
          "I'd love to send you 10 real Reddit threads where people could be potential customers for {brand}, along with suggestions on how to engage with them. {q}")
OPENER_INTRO = {"Lakshya": "I'm a 19 year old founder building Pigeon", "Thea": "I'm on the team building Pigeon"}
MARK_OPENER = "potential customers for"


def opener(account: str, first: str, brand: str, specific: str) -> str:
    b = (brand or "").strip()
    return OPENER.format(first=first, brand_intro=b or "what you're building", specific=specific.strip().rstrip("."),
                         intro=OPENER_INTRO[account], brand=b or "you", q=bold(OPENER_Q))


# --- call booking (hourly sync wording, Dec 2 2026)
CALLBOOK = "sure {first}! {aman} will take the call\n\ngrab any slot that works for you here: {link}"
CALLBOOK_PROPOSED = "sure {first}! {aman} will take the call\n\ncould you book that slot here so it's on both calendars: {link}"

# --- call reminder (Nov 17)
REMINDER = ("Hey {first}, just wanted to check in and remind you about our call at {time} {zone}. "
            "Looking forward to speaking with you!")

# --- plain yes to the list (Nov 17)
PLAIN_YES = ("Absolutely, Happy to put this together for you.\n"
             "Before I start, I'd love to understand a little more about {brand} so I can make the research relevant.\n\n"
             "Are you currently using Reddit to acquire customers or build brand visibility, or is it a channel you haven't explored yet?")

# --- finished list (Nov 17)
LIST = ("Hey {first}! As promised, here's the list of Reddit conversations we found for {brand}.\n\n"
        "These are people actively looking for recommendations, comparing alternatives or discussing problems your products solve. "
        "I've included links to each discussion and suggestions on how {brand} could join the conversation and reach these potential customers.\n\n"
        "Take a look and let me know what you think. If anything needs changing or you'd like us to focus on a different audience, "
        "just let me know and I'll refine the list.\n\n"
        "Also, would you be open to a quick call this week? I can show you how Pigeon finds more of these opportunities and helps grow your brand's presence on Reddit.")

# --- no-reply sequence (Nov 17), FU1..FU5, two days apart
FU = [
    ("Hey {first}, just following up!\n\n"
     "There are already people on Reddit asking for recommendations and looking for products in {brand_s} category. "
     "Most brands simply aren't part of those conversations, which means they're missing potential customers who are already interested in buying.\n\n"
     "That's exactly what we're helping brands tap into with Pigeon. Would love to show you a few examples for {brand}!"),
    ("Something worth considering: people on Reddit often share exactly what they're looking for, what they're struggling with and which products they're comparing.\n\n"
     "Instead of spending more on ads to find potential customers, {brand} could engage with people who are already showing interest in products like yours.\n\n"
     "Pigeon helps identify these conversations and reach those people through personalised outreach."),
    ("There's also a brand visibility opportunity on Reddit.\n\n"
     "When people ask for product recommendations or discuss problems your product solves, {brand} can become part of those relevant conversations through useful posts and comments.\n\n"
     "This helps potential customers discover your brand while they're actively researching products in your category."),
    ("Hey {first}, here's what I'd love to put together for {brand}:\n\n"
     "• 10 Reddit threads where people are actively looking for products like yours.\n"
     "• The specific customer needs and problems being discussed.\n"
     "• Suggestions for how {brand} could engage with each conversation.\n\n"
     "This would give you a practical look at potential customers and marketing opportunities you might currently be missing on Reddit. Happy to do it for free!"),
    ("Hey {first}, I'll make this my last follow-up!\n\n"
     "I genuinely think Reddit could be an interesting channel for {brand} to find potential customers and build visibility beyond paid ads.\n\n"
     "If you'd like me to put together those 10 relevant Reddit opportunities, just let me know. Otherwise, no worries at all!\n\n"
     "And if you'd prefer not to receive any more messages from me, just let me know and I won't follow up again."),
]

# Markers used to recognise our own templated messages in a thread (dedupe across this agent and the cloud tasks)
MARK_CALLBOOK = "calendly.com/aman-trypigeon"
MARK_REMINDER = "remind you about our call at"
MARK_PLAIN_YES = "Happy to put this together for you"
MARK_LIST = "here's the list of Reddit conversations we found"


def brand_forms(brand: str | None) -> dict:
    """{brand}, {brand_s} (possessive). 'you'/'your' when the brand isn't clear (Lakshya's rule)."""
    b = (brand or "").strip()
    if not b:
        return {"brand": "you", "brand_s": "your"}
    return {"brand": b, "brand_s": b + ("'" if b.endswith("s") else "'s")}


def fill(tpl: str, first: str, brand: str | None = None, **kw) -> str:
    d = brand_forms(brand)
    d.update(first=first, **kw)
    return tpl.format(**d)


def fu_text(step: int, first: str, brand: str | None) -> str:
    """step is 1..5"""
    return fill(FU[step - 1], first, brand)


def bold(s: str) -> str:
    """Unicode sans-serif bold (used for the opener's last question)."""
    o = []
    for ch in s:
        c = ord(ch)
        if 65 <= c <= 90:
            o.append(chr(0x1D5D4 + c - 65))
        elif 97 <= c <= 122:
            o.append(chr(0x1D5EE + c - 97))
        elif 48 <= c <= 57:
            o.append(chr(0x1D7EC + c - 48))
        else:
            o.append(ch)
    return "".join(o)
