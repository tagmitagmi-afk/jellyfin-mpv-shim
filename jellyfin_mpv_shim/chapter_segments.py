"""Skippable segments worked out from chapter names.

The server only has media segments if a plugin made them. Plenty of files,
anime above all, already carry chapters called "OP" and "ED", so those stand
in for whichever segment types the server has nothing for.

Deliberately timid, because with a type set to "always" a wrong answer skips
part of the episode with nobody asked: a chapter's WHOLE name has to match,
its length has to be plausible, and only episodes are considered (a film's
"Opening" is usually its first scene).
"""

import re

TICKS = 10000000

# An optional number/version, then an optional song title: "OP2", "ED 1a",
# "Opening - Some Song".
_TAIL = r"\s*(?:\d{1,2}[a-z]?)?(?:\s*[-:\u2013\u2014]\s+.*)?$"


def _names(alternatives):
    return re.compile(r"^(?:%s)%s" % (alternatives, _TAIL), re.IGNORECASE)


#: ``type: (names, fallback names, min seconds, max seconds)``. The fallback
#: names count only when no chapter has one of the first set: beside an "OP",
#: a chapter called "Intro" is the cold open, and beside an "ED", "Outro" is
#: the epilogue. Neither is something to skip.
_RULES = {
    "Intro": (
        _names(r"(?:nc\s*)?op|opening(?: (?:theme|song|credits|titles?))?"
               r"|theme song|title sequence|(?:main|opening) titles?"),
        _names(r"intro(?:duction)?"), 10, 180),
    "Outro": (
        _names(r"(?:nc\s*)?ed|ending(?: (?:theme|song|credits))?"
               r"|(?:end|closing) (?:credits|titles?|theme)|credits"),
        _names(r"outro"), 10, 300),
    "Preview": (
        _names(r"(?:next )?(?:episode )?preview|next (?:episode|time)"),
        None, 5, 120),
    "Recap": (
        _names(r"recap|previously(?: on\b.*)?"), None, 5, 300),
}


def from_chapters(item, runtime_ticks, wanted):
    """``(type, start, end)`` in seconds for each chapter of ``item`` that
    names a segment type in ``wanted``. A chapter ends where the next one
    starts, and the last one at ``runtime_ticks``."""
    if (item or {}).get("Type") != "Episode":
        return []
    chapters = []
    for chapter in item.get("Chapters") or ():
        start = chapter.get("StartPositionTicks")
        if start is not None:
            chapters.append((start, (chapter.get("Name") or "").strip()))
    chapters.sort(key=lambda c: c[0])

    ends = [start for start, _name in chapters[1:]] + [runtime_ticks or 0]
    found = []
    for kind in wanted:
        if kind not in _RULES:
            continue
        strong, weak, shortest, longest = _RULES[kind]
        for names in (strong, weak):
            if names is None:
                continue
            named = [(start / TICKS, end / TICKS)
                     for (start, name), end in zip(chapters, ends)
                     if names.match(name)]
            if named:
                found.extend((kind, start, end) for start, end in named
                             if shortest <= end - start <= longest)
                break
    return sorted(found, key=lambda s: s[1])
