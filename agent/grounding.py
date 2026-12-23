"""Checks that a `done` answer is backed by text the agent actually saw.

This is deliberately deterministic: it proves the quote exists in observed text and
that the quote contains the answer's numbers (or most of its words). It cannot prove
the quote is about the right thing; that limit is documented in the README.
"""
from __future__ import annotations

import re
import unicodedata

MIN_QUOTE_CHARS = 8
_DASHES = str.maketrans({"\u2013": "-", "\u2014": "-", "\u2010": "-", "\u2011": "-", "\u2012": "-",
                         "\u2019": "'", "\u2018": "'", "\u201c": '"', "\u201d": '"'})
_ZERO_WIDTH = re.compile("[\u200b\u200c\u200d\u2060\ufeff]")
_NUMBER = re.compile(r"\d+(?:[.,:]\d+)*")
_WORD = re.compile(r"[a-z0-9]+")


def norm(text: str) -> str:
    text = unicodedata.normalize("NFKC", text)
    text = _ZERO_WIDTH.sub("", text).translate(_DASHES).lower()
    return " ".join(text.split())


def check_done(answer: str, evidence: str, observed_corpus: str, typed: list[str]) -> str | None:
    """Return None if the done is grounded, else a reason the model should see."""
    ans, ev = norm(answer), norm(evidence)
    if not ans:
        return "the answer is empty"
    typed_norm = [norm(t) for t in typed if norm(t)]
    if ans in typed_norm:
        return "the answer only repeats text you typed into the page"
    # Evidence that is just your own typed input does not count.
    residue = ev
    for t in sorted(typed_norm, key=len, reverse=True):
        residue = residue.replace(t, " ")
    if len(residue.strip()) < MIN_QUOTE_CHARS:
        return f"the evidence quote is too short or only repeats what you typed (min {MIN_QUOTE_CHARS} characters)"
    if ev not in norm(observed_corpus):
        return "the evidence quote does not appear verbatim in any page text you observed"
    numbers = _NUMBER.findall(ans)
    if numbers:
        missing = [n for n in numbers if n not in ev]
        if missing:
            return f"the evidence quote does not contain the answer's number(s): {', '.join(missing)}"
        return None
    words = {w for w in _WORD.findall(ans) if len(w) >= 3}
    if not words:
        return None if ans in ev else "the evidence quote does not contain the answer"
    ev_words = set(_WORD.findall(ev))
    covered = len(words & ev_words) / len(words)
    if covered < 0.8:
        return "the evidence quote does not support the answer (too few of its words appear in the quote)"
    return None
