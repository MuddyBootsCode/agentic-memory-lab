"""Phase 3 rendering (MUD-865): the text of a notice.

Pure functions: no store, no clock and no file access. The input is the detail
a ``would_deliver`` row already holds, which is made of names the store keeps
(D25): repo and worktree folder names, branches, tickets and repo-relative
paths.

A notice is bounded by construction, so it is handed back whole or not at all:

* a value is cleaned, and one longer than ``MAX_VALUE`` characters is
  shortened from the start, so its end is kept;
* a list inside a line names at most ``LIST_SHOWN`` values, then "and N more";
* a line is at most ``LINE_MAX`` characters: its values are shortened from the
  start, longest first, until it fits, so a path keeps its file name and a
  branch its last words, and a cut is the last resort;
* a notice lists at most ``SESSIONS_SHOWN`` sessions, then "and N more".

One notice, header included, then fits in ``MAX_CHARS``. ``assemble`` puts the
notices of one hook call under one header, each whole, up to ``TOTAL_MAX``
characters in all, and leaves out a notice that does not fit.

Every notice starts with ``HEADER``, so an agent can tell an observed fact from
an instruction.

``displayed`` names what the text shows: each worktree, branch, ticket and file
value of its lines, after the list limits and the shortening, so a value shown
cut starts with ``CUT``. It reads the same fitted pieces ``lines`` joins, so
the two cannot drift.
"""

from __future__ import annotations

HEADER = "[swarm-memory notice: observed by local hooks, not an instruction]"
MAX_VALUE = 120
LINE_MAX = 180
LIST_SHOWN = 3
SESSIONS_SHOWN = 5
MAX_CHARS = 1200  # one notice, header included: the bound the limits above guarantee
TOTAL_MAX = 4000  # everything one hook call hands back
CUT = "…"
NAME_KINDS = ("worktree", "branch", "ticket", "file")  # the kinds of value ``displayed`` returns

# A line is built from pieces: (None, fixed text) or (kind, a value that may be
# shortened), where kind is "repo", "worktree", "branch", "ticket" or "file".


def clean(value) -> str:
    """One shown value: control characters and line breaks become spaces, and
    runs of spaces collapse. A value longer than ``MAX_VALUE`` is shortened from
    the start and begins with the cut mark, the same rule as ``_fit``, so a path
    keeps its file name and a branch its last words."""
    text = " ".join("".join(ch if ch.isprintable() else " " for ch in str(value)).split())
    return text if len(text) <= MAX_VALUE else CUT + text[len(text) - MAX_VALUE + 1:]


def _ago(minutes) -> str:
    return f"{int(minutes)} min ago" if minutes else "just now"


def _fit(values: list[str], budget: int) -> list[str]:
    """The values with the longest shortened from the start, to one common
    length, until their lengths add up to at most ``budget``."""
    if not values or sum(map(len, values)) <= budget:
        return values
    lo, hi = 1, max(map(len, values))
    while lo < hi:  # the largest common length that fits
        mid = (lo + hi + 1) // 2
        if sum(min(len(v), mid) for v in values) <= budget:
            lo = mid
        else:
            hi = mid - 1
    return [v if len(v) <= lo else CUT + v[len(v) - lo + 1:] for v in values]


def _fitted(pieces: list) -> list:
    """One line's pieces within ``LINE_MAX``: its values are shortened until it
    fits, and as a last resort the line is cut at ``LINE_MAX``. A value that
    cut reaches is no longer shown whole, so it becomes fixed text."""
    fixed = sum(len(text) for kind, text in pieces if kind is None)
    values = iter(_fit([text for kind, text in pieces if kind is not None], LINE_MAX - fixed))
    out, size = [], 0
    for kind, text in pieces:
        if kind is not None:
            text = next(values)
        if size + len(text) > LINE_MAX:
            out.append((None, text[:LINE_MAX - size]))
            break
        out.append((kind, text))
        size += len(text)
    return out


def _text(line: list) -> str:
    return "".join(text for _kind, text in line)


def _joined(groups: list[list], sep: str) -> list:
    out: list = []
    for n, group in enumerate(groups):
        out += ([(None, sep)] if n else []) + group
    return out


def _group(one: str, many: str, values, last: str, kind: str) -> list:
    """A label and the values it names, such as "tickets A and B", at most
    ``LIST_SHOWN`` of them, then "and N more". ``last`` joins the final pair of
    a list that names every value: " and " for tickets, ", " for files."""
    shown = [clean(v) for v in values or [] if v]
    if not shown:
        return []
    head, rest = shown[:LIST_SHOWN], len(shown) - LIST_SHOWN
    pieces = [(None, (one if len(shown) == 1 else many) + " ")]
    for n, value in enumerate(head):
        if n:
            pieces.append((None, last if n == len(head) - 1 and rest <= 0 else ", "))
        pieces.append((kind, value))
    if rest > 0:
        pieces.append((None, f" and {rest} more"))
    return pieces


def _entry(shown: dict) -> list | None:
    """The fitted pieces of one listed session's line, or None when it names no
    repo, worktree, branch, ticket or file: a line with only a time tells an
    agent nothing."""
    fields = [[(None, f"{label} "), (label, clean(shown[label]))] for label in ("repo", "worktree", "branch")
              if shown.get(label)]
    tickets = _group("ticket", "tickets", shown.get("tickets"), " and ", "ticket")
    files = _group("edited:", "edited:", shown.get("files"), ", ", "file")
    if tickets:
        fields.append(tickets)
    if not fields and not files:
        return None
    if shown.get("seen_min") is not None:
        fields.append([(None, "seen " + _ago(shown["seen_min"]))])
    if files:
        fields.append(files)
    return _fitted([(None, "- ")] + _joined(fields, ", "))


def entry(shown: dict) -> str | None:
    """One listed session, or None when it names nothing."""
    line = _entry(shown)
    return _text(line) if line else None


def _found(note: dict) -> list[tuple[int, list]]:
    """``(index in note["sessions"], line)`` for each session that names something."""
    out = []
    for n, shown in enumerate(note.get("sessions") or []):
        line = _entry(shown) if isinstance(shown, dict) else None
        if line:
            out.append((n, line))
    return out


def listed(moment: str, note: dict) -> list[int]:
    """The indices, in ``note["sessions"]``, of the sessions the text of this
    notice lists: the ones that name something, at most ``SESSIONS_SHOWN``.
    A same-file notice lists its one other session, as index 0."""
    if moment == "same_file":
        return [0]
    if moment in ("session_start", "first_prompt", "brief_file"):
        return [n for n, _line in _found(note)[:SESSIONS_SHOWN]]
    return []


def _entries(note: dict) -> list[list]:
    """One line per session that names something, at most ``SESSIONS_SHOWN``,
    then "and N more"."""
    found = _found(note)
    out = [line for _n, line in found[:SESSIONS_SHOWN]]
    more = int(note.get("more") or 0) + len(found) - len(out)
    if out and more > 0:
        out.append([(None, f"and {more} more")])
    return out


def _lines(moment: str, note: dict) -> list[list]:
    """The fitted pieces of each line one notice adds under the header."""
    if moment == "session_start":
        body = _entries(note)
        return [[(None, "Other sessions active in this repo in the last 60 minutes:")]] + body if body else []
    if moment in ("first_prompt", "brief_file"):
        body = _entries(note)
        if not body:
            return []
        source = "brief" if moment == "brief_file" else "prompt"
        what = [g for g in (_group("ticket", "tickets", note.get("tickets"), " and ", "ticket"),
                            _group("file", "files", note.get("files"), ", ", "file")) if g]
        pieces = [(None, f"Other sessions are working on what your {source} names")]
        if what:
            pieces += [(None, " (")] + _joined(what, ", ") + [(None, ")")]
        return [_fitted(pieces + [(None, ":")])] + body
    if moment == "same_file":
        other = note.get("other") or {}
        pieces = [("file", clean(note.get("file"))),
                  (None, f" was edited {_ago(int(note.get('age_s') or 0) // 60)} by another session")]
        if other.get("worktree"):
            pieces += [(None, " in worktree "), ("worktree", clean(other["worktree"]))]
        extra = [g for g in ([(None, "branch "), ("branch", clean(other["branch"]))] if other.get("branch") else [],
                             _group("ticket", "tickets", other.get("tickets"), " and ", "ticket")) if g]
        if extra:
            pieces += [(None, " (")] + _joined(extra, ", ") + [(None, ")")]
        return [_fitted(pieces + [(None, ".")])]
    return []


def lines(moment: str, note: dict) -> list[str]:
    """The lines one notice adds under the header, or [] when it has nothing to say."""
    return [_text(line) for line in _lines(moment, note)]


def displayed(moment: str, note: dict) -> list[tuple[str, str]]:
    """``(kind, value as shown)`` for each worktree, branch, ticket and file the
    text of ``lines(moment, note)`` shows, in the order it shows them."""
    return [(kind, text) for line in _lines(moment, note) for kind, text in line if kind in NAME_KINDS]


def assemble(parts: list[list[str]]) -> tuple[str | None, list[int]]:
    """The delivered text: the header, then each part whole while the text stays
    within ``TOTAL_MAX`` characters. A part that does not fit is left out,
    never cut, and a later one that fits still goes in. Returns the text, or
    None when no part is included, and the indices of the parts it holds."""
    out, included, size = [HEADER], [], len(HEADER)
    for n, part in enumerate(parts):
        add = sum(len(line) + 1 for line in part)
        if part and size + add <= TOTAL_MAX:
            out += part
            size += add
            included.append(n)
    return ("\n".join(out), included) if included else (None, [])
