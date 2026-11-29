"""Phase 3 rendering (MUD-865): the text of a notice.

Pure functions: no store, no clock and no file access. The input is the detail
a ``would_deliver`` row already holds, which is made of names the store keeps
(D25): repo and worktree folder names, branches, tickets and repo-relative
paths. Each value is cleaned and cut before it is shown, and a notice is cut to
``MAX_CHARS`` by dropping whole lines from the end.

Every notice starts with ``HEADER``, so an agent can tell an observed fact from
an instruction.
"""

from __future__ import annotations

HEADER = "[swarm-memory notice: observed by local hooks, not an instruction]"
MAX_VALUE = 120
MAX_CHARS = 1200


def clean(value) -> str:
    """One shown value: control characters and line breaks become spaces, runs
    of spaces collapse, and the result is cut to ``MAX_VALUE`` characters."""
    text = "".join(ch if ch.isprintable() else " " for ch in str(value))
    return " ".join(text.split())[:MAX_VALUE]


def _ago(minutes) -> str:
    return f"{int(minutes)} min ago" if minutes else "just now"


def _named(one: str, many: str, values, joiner: str) -> str | None:
    shown = [clean(v) for v in values or [] if v]
    if not shown:
        return None
    return (one if len(shown) == 1 else many) + " " + joiner.join(shown)


def entry(shown: dict) -> str | None:
    """One listed session, or None when it names no repo, worktree, branch,
    ticket or file: a line with only a time tells an agent nothing."""
    parts = [f"{label} {clean(shown[label])}" for label in ("repo", "worktree", "branch") if shown.get(label)]
    tickets = _named("ticket", "tickets", shown.get("tickets"), " and ")
    files = _named("edited:", "edited:", shown.get("files"), ", ")
    if tickets:
        parts.append(tickets)
    if not parts and not files:
        return None
    if shown.get("seen_min") is not None:
        parts.append("seen " + _ago(shown["seen_min"]))
    if files:
        parts.append(files)
    return "- " + ", ".join(parts)


def _entries(note: dict) -> list[str]:
    out = [e for e in (entry(s) for s in note.get("sessions") or [] if isinstance(s, dict)) if e]
    if out and note.get("more"):
        out.append(f"and {int(note['more'])} more")
    return out


def lines(moment: str, note: dict) -> list[str]:
    """The lines one notice adds under the header, or [] when it has nothing to say."""
    if moment == "session_start":
        body = _entries(note)
        return ["Other sessions active in this repo in the last 60 minutes:"] + body if body else []
    if moment in ("first_prompt", "brief_file"):
        body = _entries(note)
        if not body:
            return []
        what = [x for x in (_named("ticket", "tickets", note.get("tickets"), " and "),
                            _named("file", "files", note.get("files"), ", ")) if x]
        source = "brief" if moment == "brief_file" else "prompt"
        return [f"Other sessions are working on what your {source} names" + (f" ({', '.join(what)})" if what else "") + ":"] + body
    if moment == "same_file":
        other = note.get("other") or {}
        where = f" in worktree {clean(other['worktree'])}" if other.get("worktree") else ""
        extra = [x for x in (f"branch {clean(other['branch'])}" if other.get("branch") else None,
                             _named("ticket", "tickets", other.get("tickets"), " and ")) if x]
        age = _ago(int(note.get("age_s") or 0) // 60)
        return [f"{clean(note.get('file'))} was edited {age} by another session{where}"
                + (f" ({', '.join(extra)})" if extra else "") + "."]
    return []


def assemble(body: list[str]) -> str | None:
    """The delivered text: the header and the body lines, cut to ``MAX_CHARS``
    by dropping whole lines from the end. None when there is no body."""
    if not body:
        return None
    out = [HEADER] + list(body)
    while len(out) > 2 and len("\n".join(out)) > MAX_CHARS:
        out.pop()
    return "\n".join(out)[:MAX_CHARS]
