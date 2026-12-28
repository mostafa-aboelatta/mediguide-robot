"""Fast emergency phrases, with simple negation handling.

The phrase list in assistant/config.py catches clear emergencies instantly, without
the LLM. A phrase does not count when a negation ("no", "don't", "not"...) comes just
before it in the same part of the sentence, so "I don't have chest pain now" is not
an emergency. The LLM still judges every message too, so this only removes the
obvious false alarms. When in doubt it still triggers.
"""
import re

from llm import config

# A new clause starts after punctuation or these joining words.
_CLAUSE_BREAK = re.compile(r"[.,;:!?]|\b(but|and|although|though|however|except)\b", re.I)
_WINDOW = 4   # how many words before the phrase are checked for a negation


def _negated(before):
    clause = _CLAUSE_BREAK.split(before)[-1].lower()
    words = re.findall(r"[a-z']+", clause)[-_WINDOW:]
    window = " ".join(words)
    for neg in config.NEGATIONS:
        if re.search(r"(?<![a-z'])" + re.escape(neg) + r"(?![a-z'])", window):
            return True
    return False


def emergency_phrase(text):
    """The first emergency phrase said without a negation in front of it, or None."""
    low = text.lower()
    for phrase in config.EMERGENCY:
        for m in re.finditer(re.escape(phrase), low):
            if not _negated(low[:m.start()]):
                return phrase
    return None
