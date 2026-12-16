"""The basic profanity screen for gamer tags and arcade initials (#363): a short blocklist, no dependency. It is a screen, not a moderator: look-alike characters are folded
(`4`→a, `3`→e, `0`→o, ...), a tag is refused when a listed word is in it, and initials (three letters) are refused when they are, or spell, a listed word. It will miss things
and it will refuse the odd innocent tag; the owner can extend `WORDS`."""
import re

LOOKALIKES = str.maketrans({"0": "o", "1": "i", "3": "e", "4": "a", "5": "s", "7": "t", "8": "b", "@": "a", "$": "s", "!": "i"})

# Whole-word and substring checks both use this list. Four letters and up are matched anywhere inside a tag; shorter ones only as the whole tag (so "ass" does not sink "class").
WORDS = frozenset({
    "fuck", "fuk", "shit", "cunt", "bitch", "bastard", "asshole", "dick", "cock", "pussy", "whore", "slut", "nigger", "nigga", "faggot", "fag", "retard", "rape", "rapist",
    "nazi", "hitler", "penis", "vagina", "boob", "tits", "twat", "wank", "piss", "damn", "crap", "sex", "ass", "cum", "fck", "fuc", "kkk",
})
SHORT = 3  # a word this long or shorter only counts as the whole tag


def _fold(text: str) -> str:
    return re.sub(r"[^a-z]", "", text.lower().translate(LOOKALIKES))


def is_clean(text: str) -> bool:
    """True when nothing in `text` is on the blocklist."""
    folded = _fold(text)
    if not folded:
        return True
    for word in WORDS:
        if len(word) <= SHORT:
            if folded == word:
                return False
        elif word in folded:
            return False
    return True
