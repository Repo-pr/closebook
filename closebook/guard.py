"""The number guard: no figure reaches a draft unless code made it.

A drafted message -- from a model or from a template -- may state a figure only
as a marker, {{F1}}, naming a fact in this exception's ledger. Code renders the
markers later. Everything else in the draft is the drafter's own words, and its
own words may not contain a number.

    1. normalise   undo HTML entities, fold look-alike characters (NFKC), drop
                   zero-width and soft-hyphen characters, so nothing hides
    2. markers     every marker must name a fact in the ledger; markers are then
                   cut out (draft.py does this, then calls scan)
    3. allowed     identifiers the books hold (invoice numbers, payment ids),
                   whole tokens only, and the GST and FEMA citations listed below
    4. scan        what is left may contain no digit in any script, no number
                   word, no ratio word and no advice

draft.py adds Closebook's further checks (other numeral systems, more number
words, dates in words, links) on top of this scan.

What this cannot catch: a real fact under the wrong label. Every rendered figure
comes from a named fact, and a person approves every message.
"""

from __future__ import annotations

import html
import re
import unicodedata
from dataclasses import dataclass
from typing import Iterable, Mapping

MARKER = re.compile(r"\{\{\s*([^{}]*?)\s*\}\}")
LEFTOVER_BRACES = re.compile(r"\{\{|\}\}")

# Characters that render as nothing, used to split a number so a scan misses it.
INVISIBLE = re.compile("[­͏؜᠎​-‏‪-‮"
                       "⁠-⁤⁦-⁩﻿]")

DIGIT = re.compile("\\d[\\d.,:/\\-\u00a0 ]*\\d|\\d")  # \d is every script's digits

# "nil" sits beside "zero": in Indian tax language it is the figure, not a shrug.
_UNITS = ("zero nil two three four five six seven eight nine ten eleven twelve "
          "thirteen fourteen fifteen sixteen seventeen eighteen nineteen").split()
_TENS = "twenty thirty forty fifty sixty seventy eighty ninety".split()
_SCALES = ("hundreds? thousands? lakhs? lacs? crores? millions? billions? "
           "trillions? dozens?").split()
_ORDINALS = ("second third fourth fifth sixth seventh eighth ninth tenth eleventh "
             "twelfth thirteenth fourteenth fifteenth sixteenth seventeenth eighteenth "
             "nineteenth twentieth thirtieth fortieth fiftieth sixtieth seventieth "
             "eightieth ninetieth hundredth thousandth").split()
# Romanised Hindi, in the spellings people use. Three are left out because they
# are everyday words too: "do" (two; English "do"), "sath" (with; "saath" is sixty
# and is caught) and "arab" (a hundred crore; "United Arab Emirates"). "do lakh"
# still fails, on "lakh".
_HINDI = ("ek teen char chaar paanch panch chhe chhah chheh saat aath nau das gyarah "
          "gyaarah barah baarah terah chaudah pandrah solah satrah atharah athaarah "
          "unnis unnees bees ikkis baais teis chaubis pachchis pachees chhabbis "
          "sattais atthais untees tees chalis chalees chaalis pachas pachaas saath "
          "sattar assi nabbe sau hazaar hazar hajar hajaar laakh karod karor kharab "
          "doosra dusra doosri dusri teesra tisra teesri chautha chauthi paanchva "
          "panchva").split()
_HINDI_RATIOS = ("aadha adha aadhi adhi dedh derh dhai dhaai adhai sava paune pauna "
                 "dugna dugni doguna tigna tiguna pratishat fisadi").split()
# "one", "a single" and "first" are allowed: they are articles as often as counts.
NUMBER_WORD = re.compile(r"\b(?:" + "|".join(_UNITS + _TENS + _SCALES + _ORDINALS + _HINDI)
                         + r")\b", re.IGNORECASE)
RATIO_WORD = re.compile(r"\b(?:half|halves|halved|twice|double|doubled|triple|tripled|"
                        r"quadruple|percent|per\s+cent|percentage|"
                        + "|".join(_HINDI_RATIOS) + r")\b|%|‰", re.IGNORECASE)
ADVICE = re.compile(r"\b(?:you\s+should|you\s+must|you\s+need\s+to|you\s+ought\s+to|"
                    r"I\s+(?:would\s+)?recommend|I'd\s+recommend|we\s+recommend|"
                    r"I\s+(?:would\s+)?suggest|I'd\s+suggest|we\s+suggest|"
                    r"I\s+advise|we\s+advise|my\s+advice|it\s+is\s+advisable|"
                    r"it's\s+advisable)\b", re.IGNORECASE)

# The law a draft may name. A citation the guard does not know reads as an
# unverifiable figure -- "regulation 9(1)" is digits and brackets -- and the whole
# draft is refused, so every rule or notification Closebook prints must be here.
CITATIONS = (
    "Rule 96A", "Rule 96A(1)", "Rule 89(4)", "rule 89", "RFD-01", "Statement 3", "Statement 3A",
    "section 2(6)", "GSTR-1", "Table 6A", "Notification 10/2017",
    "FEMA", "FEMA 23(R)", "FEMA 23(R)/2015-RB", "FEMA 23(R)/2026-RB", "FEMA 23(R)/(7)/2025-RB",
    "FEMA 23(R)/(8)/2026-RB", "FEMA 23(R)/(1)/2026-RB", "FEMA 23(R)/(2)/2026-RB",
    "regulation 5(1)", "regulation 5(1)(a)", "regulation 9(1)", "regulation 13", "regulation 20",
    # "second" is a number word on its own, so the proviso is named as the phrase it is.
    "first proviso", "second proviso", "2015 regulations", "2026 regulations", "2015 rules", "2026 rules",
)


def _citation_patterns() -> list[str]:
    out = []
    for name in CITATIONS:
        out.append(r"\s+".join(re.escape(w) for w in name.split())
                   + (r"(?:-Integrated\s+Tax)?" if name.startswith("Notification") else ""))
        last = name.split()[-1]
        if len(name.split()) > 1 and re.search(r"[A-Za-z]", last) and re.search(r"\d", last):
            out.append(re.escape(last))  # "96A", "6A", "3A": a letter makes it a name
    return sorted(out, key=len, reverse=True)


CITATION = re.compile(r"(?<!\w)(?:" + "|".join(_citation_patterns()) + r")(?!\w)", re.IGNORECASE)

KINDS = {
    "empty": "a message with nothing in it",
    "unknown_fact": "a marker that names no fact in this item's ledger",
    "malformed_marker": "a marker that is not of the form {{F..}}",
    "digit": "a number typed in the draft's own words",
    "number_word": "a number written as a word",
    "ratio_word": "a ratio or percentage the code did not compute",
    "advice": "advice, which Closebook does not give",
}


@dataclass(frozen=True)
class Violation:
    kind: str
    text: str
    offset: int

    def describe(self) -> str:
        return f"“{self.text}”: {KINDS[self.kind]}"


def normalise(text: str) -> str:
    """The text as a reader sees it, with nothing hidden in its encoding."""
    for _ in range(3):  # &amp;#56; is &#56; is 8
        unescaped = html.unescape(text)
        if unescaped == text:
            break
        text = unescaped
    text = unicodedata.normalize("NFKC", text)
    return INVISIBLE.sub("", text)


def _blank_all(text: str, pattern: re.Pattern) -> str:
    """Blank every match with spaces, so offsets still point into the original."""
    for m in reversed(list(pattern.finditer(text))):
        text = text[:m.start()] + " " * (m.end() - m.start()) + text[m.end():]
    return text


def _identifier_pattern(identifiers: Iterable[str]) -> re.Pattern | None:
    names = sorted({i for i in identifiers if i}, key=len, reverse=True)
    if not names:
        return None
    return re.compile(r"(?<![\w])(?:" + "|".join(re.escape(n) for n in names) + r")(?![\w])")


def _labelled_pattern(labelled: Mapping[str, Iterable[str]]) -> re.Pattern | None:
    """An all-digit identifier, allowed only straight after its own label."""
    parts = []
    for value, labels in labelled.items():
        words = "|".join(re.escape(w).replace(r"\ ", r"\s+") for w in sorted(labels, key=len, reverse=True))
        parts.append(rf"\b(?:{words})\s*(?:no\.?|number|code)?\s*[:#]?\s*{re.escape(value)}(?![\w]|[.,]\d)")
    return re.compile("|".join(parts), re.IGNORECASE) if parts else None


def scan(text: str, identifiers: Iterable[str] = (),
         labelled: Mapping[str, Iterable[str]] | None = None) -> list[Violation]:
    """What in this text states a number, a ratio or advice, once the identifiers
    and citations it may name are set aside."""
    for pattern in (_labelled_pattern(labelled or {}), _identifier_pattern(identifiers), CITATION):
        if pattern is not None:
            text = _blank_all(text, pattern)
    found = []
    for kind, pattern in (("digit", DIGIT), ("number_word", NUMBER_WORD),
                          ("ratio_word", RATIO_WORD), ("advice", ADVICE)):
        found += [Violation(kind, m.group().strip(), m.start()) for m in pattern.finditer(text)]
    return sorted(found, key=lambda v: v.offset)
