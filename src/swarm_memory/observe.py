"""Phase 2 and 3 handlers (MUD-850, MUD-865): write what a hook observed, log
what a notice would show (D14), and deliver that notice when its switch is on.

Records

* ``session``: one per session, made by the first hook the session fires
  (SessionStart, or any other event when the hooks were registered mid-session).
  Links: session, repo, worktree, and the ticket in the name of each branch it
  has been on or, failing that, one from the brief file or the first prompt.
  A ticket gained while the cwd is in a repo is also linked as ``ticket_in``,
  keyed by that repo and the ticket, so a notice in one repo never shows a
  ticket the session gained elsewhere.
  ``repo`` and ``worktree`` come from the session's cwd only, so a session
  started outside any git repo has none. A repo whose files it touches with
  file tools from elsewhere is linked as ``touched_repo``: a lead running from
  ~/Projects still appears in that repo's roster without the repo becoming its
  own. ``info.branch`` holds the branch it started on. ``info.at`` holds where
  its latest hook call found it: the checkout its cwd is in, that checkout's
  branch, and since when its cwd has been in it, or null when the cwd is
  outside any repo. ``ts_end`` is the last time any hook saw the session.
* ``activity``: one per successful file tool call on an existing repo file:
  ``edit`` (Edit, Write, MultiEdit, NotebookEdit) or ``read`` (Read). Links:
  session, repo, worktree and the file. A shell command adds no activity: what
  it touched cannot be told from its text, so the hook does not read it.
* ``failure``: one per failed tool call, with the exit code, the kind, and the
  F4 signature only as a keyed hash, so the same failure seen again in another
  session links to the same signature. A failed shell command is one too, from
  its error text alone. Whether an agent got past a failure is not tracked.
  Interrupts are not failures.

Would deliver (one ``event`` row each, naming the records it would have shown)

Only another agent is named (MUD-865 D24): a session working in another
worktree, or one in the same worktree that is not ended and was seen in the
last 5 minutes. A session that finished earlier in the same checkout is the
same line of work. A session is working in the checkout its cwd is in
(``info.at``), unless it has edited a file in the last 60 minutes since its
cwd got there: then it is working where its latest edit was. A read elsewhere
does not move it. With its cwd outside any repo it is working where its
latest file activity or failure in the last 60 minutes was. A brief file
never places a session: a brief hands out work, it is not work in the
worktree it was written to. With neither it has no known worktree, so it
counts only while seen in the last 5 minutes. The
same rule places the session a roster or a ticket lookup is for. For a file,
the worktree the file was found in is compared with the one the other
session's edit was made in. Each row's detail lists at most five sessions,
then a count of the rest, with every session in the window judged first, and
shows of each (D25) the folder of the worktree it is working in, minutes
since it was last seen, and up to three files it edited in this repo in the
last 60 minutes. The tickets it gained in this repo, and the branch recorded
with its location, are shown only when it has worked in this repo and no
other, and the branch only when the worktree shown is that location. A session in another repo is named
only for a ticket the text names, and shows only that ticket, plus its repo
and branch when it has worked in one repo.

* ``session_start``: other agents seen in the last 60 minutes that run in this
  repo or touched its files. Logged again after resume and compaction, when
  the context is new.
* ``first_prompt``: at a session's first prompt, other agents seen in the last
  60 minutes that hold a ticket the prompt names, or have edited a file it names.
* ``brief_file``: the same lookup over a swarm brief file (``SWARM_BRIEF.md``,
  ``EPIC_BRIEF.md``), because a swarm worker's prompt only tells it to read
  that file. It runs once per session: at the first prompt when the session's
  working directory holds a brief, however the worker then reads it, or else
  at the first Read of a brief elsewhere.
* ``same_file``: at a session's first read or edit of a file (D23), another
  agent's edit of it within 60 minutes, logged once per session, file and other
  session, and delivered once (see Delivered). A brief file never gives one:
  each worker has its own.

A row's detail holds only names the store already keeps: worktree and repo
folder names, branches, tickets and repo-relative paths.

Delivered (MUD-865 D26)

Each notice has a switch in the ``config.json`` beside the store: ``roster``
(``session_start``), ``holders`` (``first_prompt`` and ``brief_file``) and
``same_file``. A switch is on only when it is the JSON value true, and the file
is read on every hook call that logged a ``would_deliver`` row, so a change
applies at once. For the rows a call logged whose switch is on, ``notice``
renders the text from the row's detail, and the hook returns it as additional
context at SessionStart, UserPromptSubmit or PostToolUse. A session that names
no repo, worktree, branch, ticket or file is not listed, and a notice with no
one to list is not delivered. A same-file notice that was logged and not
delivered (its render failed, it did not fit, or its switch was off) is
offered again at the next read or edit of the file, once D24 still holds,
until it is delivered once. The roster and holders notices keep their moments
and are not offered again. A notice is bounded by construction (``notice``)
and is handed back whole or not at all: one hook call hands back at most 4,000
characters, and a notice that does not fit is left out.

A notice counts as delivered only once the hook has written and flushed it.
``run`` returns a ``Delivery``: the JSON to print and what to log. The hook
prints and flushes it, then ``confirm`` logs one ``delivered`` event per notice
in a second short transaction. A write that fails logs nothing, so a same-file
notice is offered again. A busy store at confirm is a skip counted in the side
file: the notice was written but not logged, so a same-file notice may be
offered once more. Two hook calls of one session on the same file that overlap
(parallel tool calls, or the main agent and a subagent) can both find a
same-file notice not yet delivered and both print it, so it is delivered at
least once, not exactly once; its dedupe key keeps one ``delivered`` row. The
``observed`` row counts what the call ``offered``, not
what was delivered. A ``delivered`` event holds the moment, the dedupe key
(same-file notices only), the length of the text, and the records of exactly
the sessions its text lists: a session's own record when it is on a roster or
holds a named ticket, its edits of the named files when it matched a file, and
the other session's edit for a same-file notice. A session the text leaves
out, past five or naming nothing, is not in it; the ``would_deliver`` row
keeps every match. A same-file notice can be delivered at a later read or edit
than the one that logged it, from a detail rebuilt then, so its ``delivered``
row also holds that detail as ``shown``: the names the text showed, which the
store already keeps. A roster or holders notice is delivered in the call that
logged it, so its ``would_deliver`` row holds what it showed. The text itself
is not stored. A render that fails offers
nothing, logs a ``hook_error`` with the exception's type, and keeps everything
the call observed.

Never stored: anything from shell command text, prompt text or tool output.
The store keeps the repo-relative paths of files that exist, tickets with a
configured prefix, and a failed call's exit code, kind and keyed signature hash.
"""

from __future__ import annotations

import json
import os
import time

from swarm_memory import notice, rules, store

WINDOW_S = 60 * 60
ACTIVE_S = 5 * 60  # D24: a session in the same worktree counts while it was seen this recently
SHOWN_LIMIT = 5  # D25: sessions one notice lists
FILES_SHOWN = 3  # D25: edited files shown per listed session
BRIEF_FILES = ("SWARM_BRIEF.md", "EPIC_BRIEF.md")
BRIEF_MAX_BYTES = 64 * 1024
HOOKS = ("SessionStart", "UserPromptSubmit", "PostToolUse", "PostToolUseFailure", "SessionEnd")
TOOL_HOOKS = ("PostToolUse", "PostToolUseFailure")
# A store whose rows a migration rewrote is rewritten on a session hook, so the
# rewrite never delays a tool call; when the store is busy a later one retries.
PURGE_HOOKS = ("SessionStart", "SessionEnd")
# The hooks whose output Claude Code reads as additional context (MUD-477 probe).
DELIVER_HOOKS = ("SessionStart", "UserPromptSubmit", "PostToolUse")
# The switch that turns each would-deliver moment into a delivered notice (MUD-865 D26).
SWITCH = {"session_start": "roster", "first_prompt": "holders", "brief_file": "holders", "same_file": "same_file"}


def run(raw: str, db_arg: str | None = None, t0: float | None = None, ts: float | None = None) -> Delivery | None:
    """The hook body. Never raises. A busy store is a skip, counted in a side
    file. Any other exception is a ``hook_error`` event, or a line in a side file
    when the store itself is what failed. ``ts`` overrides the clock in tests.
    Returns the notice to print and confirm, or None."""
    t0 = time.perf_counter() if t0 is None else t0
    path = store.db_path(db_arg)
    ts = time.time() if ts is None else ts
    hook = session_id = None
    try:
        payload = json.loads(raw)
        if not isinstance(payload, dict):
            raise ValueError("payload is not a JSON object")
        hook = payload.get("hook_event_name")
        session_id = payload.get("session_id")
        con = store.connect(path)
        try:
            delivery = handle(con, payload, ts, t0, store.ticket_keys(path), db=path)
            if hook in PURGE_HOOKS:
                store.purge_freed_text(con)
        finally:
            con.close()
        return delivery
    except store.Busy:
        _side(path, "skips", ts, hook, session_id, "busy")
    except Exception as exc:
        _record_error(path, ts, hook, session_id, exc)
    return None


def _side(path, name, ts, hook, session_id, what) -> None:
    try:
        store.append_line(store.side_file(path, name), [f"{ts:.3f}", hook, (session_id or "")[:8], what])
    except Exception:
        pass


def _record_error(path, ts, hook, session_id, exc) -> None:
    # The exception's type only: its message can quote a path or a command.
    detail = {"type": rules.bare_name(type(exc).__name__)}
    try:
        con = store.connect(path)
        try:
            store.begin(con)
            store.log_event(con, "hook_error", ts, hook=hook, session_id=session_id if isinstance(session_id, str) else None,
                            detail=detail)
            con.execute("COMMIT")
        finally:
            con.close()
    except Exception:
        _side(path, "errors", ts, hook, session_id if isinstance(session_id, str) else None, detail["type"])


def _render(call: Call) -> tuple[str | None, list]:
    """The text of the notices this call logged whose switch is on, and the
    notices that text holds. Each is whole: one that did not fit in the total
    is left out, and was not delivered. Pure apart from reading the switches."""
    on = call.switches()
    parts, notices = [], []
    for moment, detail, per_session, key in call.notices:
        if SWITCH.get(moment) not in on:
            continue
        part = notice.lines(moment, detail)
        if part:
            parts.append(part)
            # The records of the sessions the text lists, and no others.
            records = sorted({r for n in notice.listed(moment, detail) if n < len(per_session) for r in per_session[n]})
            # A same-file notice can be delivered at a later call than the one that
            # logged it, from a detail rebuilt then, so it keeps the detail it was
            # rendered from. A roster or holders notice is delivered in the call
            # that logged it, and its would_deliver row holds that detail.
            notices.append((moment, records, key, detail if moment == "same_file" else None))
    text, included = notice.assemble(parts)
    return text, [notices[n] for n in included]


def output(hook, text) -> str | None:
    """What the hook prints: the JSON that hands Claude Code a notice as additional context."""
    if not text or hook not in DELIVER_HOOKS:
        return None
    return json.dumps({"hookSpecificOutput": {"hookEventName": hook, "additionalContext": text}})


class Delivery:
    """The notices one hook call offers: ``out``, the JSON the hook prints, and
    what ``confirm`` logs once the hook has written and flushed it. ``kept``
    holds (moment, records, dedupe key, shown) per notice, where ``shown`` is
    the detail a same-file notice was rendered from, else None."""

    def __init__(self, call: Call, ts: float, out: str, chars: int, kept: list):
        self.out = out
        self.db, self.ts, self.chars, self.kept = call.db, ts, chars, kept
        self.hook, self.session_id, self.agent_id, self.tool = call.hook, call.sid, call.agent_id, call.tool


def confirm(delivery: Delivery) -> None:
    """Log the ``delivered`` rows of a notice the hook has written and flushed,
    in a second short transaction. Never raises. A busy store is a skip counted
    in the side file: the notice was written but is not logged as delivered, so
    a same-file notice may be offered once more at a later read or edit."""
    try:
        con = store.connect(delivery.db)
        try:
            store.begin(con)
            try:
                for moment, records, key, shown in delivery.kept:
                    # The text itself is not stored: its length, which records it named,
                    # and for a same-file notice the names it showed.
                    detail = {"chars": delivery.chars, "shown": shown} if shown else {"chars": delivery.chars}
                    store.log_event(con, "delivered", delivery.ts, hook=delivery.hook, session_id=delivery.session_id,
                                    agent_id=delivery.agent_id, tool=delivery.tool, moment=moment, records=records,
                                    dedupe=f"delivered|{key}" if key else None, detail=detail)
                con.execute("COMMIT")
            except BaseException:
                con.execute("ROLLBACK")
                raise
        finally:
            con.close()
    except store.Busy:
        _side(delivery.db, "skips", delivery.ts, delivery.hook, delivery.session_id, "busy")
    except Exception as exc:
        _record_error(delivery.db, delivery.ts, delivery.hook, delivery.session_id, exc)


class Call:
    """The parts of a hook payload the handlers read."""

    def __init__(self, payload: dict, keys=(), db: str = ""):
        self.payload = payload
        self.keys = tuple(keys)
        self.db = db
        self.hook = payload.get("hook_event_name")
        self.sid = payload.get("session_id")
        cwd = payload.get("cwd")
        self.cwd = cwd if isinstance(cwd, str) and os.path.isabs(cwd) else ""
        agent = payload.get("agent_id")
        self.agent_id = agent if isinstance(agent, str) and agent else None
        tool = payload.get("tool_name")
        self.tool = tool if isinstance(tool, str) else None
        ti = payload.get("tool_input")
        self.tool_input = ti if isinstance(ti, dict) else {}
        tuid = payload.get("tool_use_id")
        self.tool_use_id = tuid if isinstance(tuid, str) and tuid else None
        self.dedupe = None
        # (moment, detail, records per listed session in the detail's order, dedupe key) of each notice this call logged
        self.notices: list = []
        self._switches: frozenset | None = None

    def switches(self) -> frozenset:
        """The notice switches (MUD-865 D26), read once per call and only when needed."""
        if self._switches is None:
            self._switches = store.deliver(self.db) if self.db else frozenset()
        return self._switches


def handle(con, payload: dict, ts: float, t0: float, keys=(), db: str = "") -> Delivery | None:
    call = Call(payload, keys, db)
    if call.hook not in HOOKS or not isinstance(call.sid, str) or not call.sid:
        return None
    store.begin(con)
    try:
        call_key = f"call|{call.sid}|{call.tool_use_id}" if call.tool_use_id and call.hook in TOOL_HOOKS else None
        if call_key and con.execute("SELECT 1 FROM event WHERE dedupe = ?", (call_key,)).fetchone():
            # The same tool call delivered again: it changes nothing, the session included.
            detail = {"duplicate": True}
        else:
            call.dedupe = call.dedupe or call_key
            session = _ensure_session(con, call, ts)
            detail = _HANDLERS[call.hook](con, call, session, ts)
        text, kept = None, []
        if call.notices:
            try:
                text, kept = _render(call)
            except Exception as exc:
                # A notice must never cost the observation: say nothing, count the error, keep the records.
                store.log_event(con, "hook_error", ts, hook=call.hook, session_id=call.sid,
                                detail={"type": rules.bare_name(type(exc).__name__)})
        out = output(call.hook, text) if kept else None
        if out:
            # Offered, not yet delivered: confirm() logs the delivery once the hook has written it.
            detail["offered"] = len(kept)
        store.log_event(con, "observed", ts, hook=call.hook, session_id=call.sid, agent_id=call.agent_id,
                        tool=call.tool, dedupe=call.dedupe, ms=(time.perf_counter() - t0) * 1000,
                        detail={k: v for k, v in detail.items() if v} or None)
        con.execute("COMMIT")
        return Delivery(call, ts, out, len(text), kept) if out else None
    except BaseException:
        con.execute("ROLLBACK")
        raise


def _ensure_session(con, call: Call, ts: float):
    loc = rules.locate(call.cwd) if call.cwd else None
    br = rules.branch(loc[3]) if loc else None
    here = os.path.realpath(loc[2]) if loc else None
    row = con.execute("SELECT id, info FROM record WHERE kind = 'session' AND session_id = ?", (call.sid,)).fetchone()
    was = (json.loads(row[1]) if row and row[1] else {}).get("at") or {}
    # Where this call finds the session: the checkout its cwd is in, that
    # checkout's branch, and since when its cwd has been in that checkout.
    # None when the cwd is outside any repo.
    at = {"worktree": here, "branch": br,
          "since": was.get("since", ts) if was.get("worktree") == here else ts} if loc else None
    ticket = rules.branch_ticket(br, call.keys)
    if row is None:
        info = {"branch": br, "ticket_from": "branch" if ticket else None}
        agent_type = call.payload.get("agent_type") if call.hook == "SessionStart" else None
        if isinstance(agent_type, str) and agent_type:
            info["agent_type"] = agent_type
        rid = store.add_record(con, "session", ts, call.sid, ts_end=ts, action="started", status="active",
                               info={**{k: v for k, v in info.items() if v}, "at": at})
        store.add_links(con, rid, ts, [("session", call.sid)])
    else:
        rid = row[0]
        # Only a SessionStart (resume, clear, compact, fork) brings an ended
        # session back. A late event for an ended session leaves it ended.
        con.execute("UPDATE record SET ts_end = ?, status = 'active',"
                    " info = json_set(coalesce(info, '{}'), '$.at', json(?)) WHERE id = ? AND (status != 'ended' OR ?)",
                    (ts, json.dumps(at) if at else None, rid, call.hook == "SessionStart"))
    if loc:
        # The ticket of the branch it is on now: a session that moves to another
        # branch holds that ticket too, and the ticket belongs to this repo (D25).
        store.add_links(con, rid, ts, [("repo", loc[0]), ("worktree", at["worktree"]), ("ticket", ticket),
                                       ("ticket_in", _ticket_in(loc[0], ticket))])
    return rid, loc


def _ticket_in(repo_key: str | None, ticket: str | None) -> str | None:
    """The key of a ``ticket_in`` link: a ticket gained while the cwd was in this repo."""
    return f"{repo_key}::{ticket}" if repo_key and ticket else None


# ---------------------------------------------------------------- who counts, and what a notice shows

def _session_facts(con, sid: str):
    """``(record id, last seen, status, info)`` of a session, or None."""
    row = con.execute("SELECT id, ts_end, status, info FROM record WHERE kind = 'session' AND session_id = ?",
                      (sid,)).fetchone()
    if row is None:
        return None
    return row[0], row[1], row[2], json.loads(row[3]) if row[3] else {}


def _is_brief(file_key: str | None) -> bool:
    """Whether a ``file`` link names a brief file. A brief hands out work: it is
    not work in the worktree it was written to."""
    return file_key is not None and os.path.basename(file_key.split("::", 1)[-1]) in BRIEF_FILES


def _worktree_now(con, sid: str, session_rid: int, info: dict, since: float) -> str | None:
    """Where a session is working: the checkout its cwd was in at its latest
    hook call (``info.at``), unless it has edited a file since its cwd got
    there, which places it where its latest edit was (D24). A read elsewhere
    does not move it. With its cwd outside any repo, the worktree of its latest
    file activity or failure since ``since``, and with neither, no known
    worktree. A brief file never places a session. Only a record last seen
    before ``info.at`` was kept falls back to its latest worktree link."""
    at = info.get("at")
    if at:
        for worktree, file_key in con.execute(
                "SELECT w.key, f.key FROM link s"
                " JOIN record r ON r.id = s.record_id AND r.kind = 'activity' AND r.action = 'edit'"
                " JOIN link w ON w.record_id = r.id AND w.type = 'worktree'"
                " JOIN link f ON f.record_id = r.id AND f.type = 'file'"
                " WHERE s.type = 'session' AND s.key = ? AND s.ts >= ? ORDER BY s.ts DESC, r.id DESC",
                (sid, max(since, at.get("since", float("inf"))))):
            if not _is_brief(file_key):
                return worktree
        return at.get("worktree")
    # A failed shell command has no file link, so the file link is optional.
    row = next(((worktree,) for worktree, file_key in con.execute(
        "SELECT w.key, f.key FROM link s JOIN record r ON r.id = s.record_id AND r.kind IN ('activity', 'failure')"
        " JOIN link w ON w.record_id = r.id AND w.type = 'worktree'"
        " LEFT JOIN link f ON f.record_id = r.id AND f.type = 'file'"
        " WHERE s.type = 'session' AND s.key = ? AND s.ts >= ? ORDER BY s.ts DESC, r.id DESC",
        (sid, since)) if not _is_brief(file_key)), None)
    if row is None and "at" not in info:
        row = con.execute("SELECT key FROM link WHERE record_id = ? AND type = 'worktree' ORDER BY ts DESC LIMIT 1",
                          (session_rid,)).fetchone()
    return row[0] if row else None


def _caller_worktree(con, call: Call, rid: int, loc, ts: float) -> str | None:
    """Where the calling session is working, by the rule that places every
    other session (``_ensure_session`` has just written its ``info.at``), else
    the checkout its cwd is in."""
    row = con.execute("SELECT info FROM record WHERE id = ?", (rid,)).fetchone()
    info = json.loads(row[0]) if row and row[0] else {}
    return _worktree_now(con, call.sid, rid, info, ts - WINDOW_S) or (os.path.realpath(loc[2]) if loc else None)


def _counts_as_other(my_worktree, other_worktree, other_seen, other_status, ts: float) -> bool:
    """D24: another agent is a session whose work is in another worktree, or
    one in the same worktree that was seen in the last five minutes. A session
    that finished earlier in this checkout is the same line of work."""
    if other_worktree and other_worktree != my_worktree:
        return True
    return other_status != "ended" and other_seen is not None and other_seen >= ts - ACTIVE_S


def _edited_files(con, sid: str, repo_key: str, since: float) -> list[str]:
    """Up to three repo-relative paths the session edited in this repo since
    ``since``, most recent first. A brief file is never listed."""
    prefix = repo_key + "::"
    out: list[str] = []
    rows = con.execute(
        "SELECT f.key FROM link s JOIN record r ON r.id = s.record_id AND r.kind = 'activity' AND r.action = 'edit'"
        " JOIN link f ON f.record_id = r.id AND f.type = 'file'"
        " WHERE s.type = 'session' AND s.key = ? AND s.ts >= ? ORDER BY s.ts DESC, r.id DESC", (sid, since))
    for (key,) in rows:
        rel = key[len(prefix):] if key.startswith(prefix) else None
        if rel and rel not in out and os.path.basename(rel) not in BRIEF_FILES:
            out.append(rel)
            if len(out) == FILES_SHOWN:
                break
    return out


def _shown(con, sid: str, repo_key: str | None, ts: float, matched=()) -> dict | None:
    """D25: what a notice shows about another session, as names from the store.
    Its branch, and the tickets it gained in this repo, are shown only when it
    has worked in this repo and no other, so a ticket never crosses repos. A
    holder elsewhere is shown with only the tickets that matched, and with its
    repo and branch when it has worked in one repo."""
    facts = _session_facts(con, sid)
    if facts is None:
        return None
    rid, seen, _status, info = facts
    repos = [k for (k,) in con.execute("SELECT key FROM link WHERE record_id = ? AND type = 'repo'", (rid,))]
    now = _worktree_now(con, sid, rid, info, ts - WINDOW_S)
    at = info.get("at") or {}
    # The branch recorded with the session's location, and only when the worktree shown is that location.
    branch = at.get("branch") if now and now == at.get("worktree") else None
    out = {"worktree": os.path.basename(now) if now else None,
           "seen_min": max(0, int((ts - seen) // 60)) if seen is not None else None}
    if repo_key and repos == [repo_key]:
        out["branch"] = branch
        # Only the tickets it gained in this repo: one from a prompt above its
        # repos stays out of this repo's notices (D25).
        prefix = repo_key + "::"
        out["tickets"] = sorted(k[len(prefix):] for (k,) in con.execute(
            "SELECT key FROM link WHERE record_id = ? AND type = 'ticket_in'", (rid,)) if k.startswith(prefix))
    elif matched:
        out["tickets"] = sorted(matched)
        if len(repos) == 1:
            out["repo"] = rules.repo_name(repos[0])
            out["branch"] = branch
    if repo_key:
        out["files"] = _edited_files(con, sid, repo_key, ts - WINDOW_S)
    return {k: v for k, v in out.items() if v not in (None, [], "")}


# ---------------------------------------------------------------- SessionStart

def _on_session_start(con, call: Call, session, ts: float) -> dict:
    rid, loc = session
    source = call.payload.get("source")
    detail = {"source": source}
    if loc is None:
        return detail
    mine = _caller_worktree(con, call, rid, loc, ts)
    # Every session in the window is judged before five are shown, so quiet
    # sessions in this checkout cannot crowd out one elsewhere or the count.
    rows = con.execute(
        "SELECT r.id, r.session_id, r.ts_end, r.status, r.info FROM record r WHERE r.kind = 'session'"
        " AND r.ts_end >= ? AND r.session_id != ? AND r.status != 'ended'"
        " AND EXISTS (SELECT 1 FROM link l WHERE l.record_id = r.id AND l.type IN ('repo', 'touched_repo')"
        " AND l.key = ?)"
        " ORDER BY r.ts_end DESC",
        (ts - WINDOW_S, call.sid, loc[0])).fetchall()
    others = [(orid, osid) for orid, osid, seen, status, oinfo in rows
              if _counts_as_other(mine, _worktree_now(con, osid, orid, json.loads(oinfo) if oinfo else {},
                                                      ts - WINDOW_S), seen, status, ts)]
    if others:
        shown = others[:SHOWN_LIMIT]
        note = {"source": source, "repo": loc[1], "sessions": [_shown(con, osid, loc[0], ts) for _orid, osid in shown]}
        if len(others) > len(shown):
            note["more"] = len(others) - len(shown)
        store.log_event(con, "would_deliver", ts, hook=call.hook, session_id=call.sid, moment="session_start",
                        records=[orid for orid, _osid in shown], detail=note)
        call.notices.append(("session_start", note, [[orid] for orid, _osid in shown], None))
    detail["roster"] = len(others)
    return detail


# ---------------------------------------------------------------- UserPromptSubmit

def _on_prompt(con, call: Call, session, ts: float) -> dict:
    rid, loc = session
    key = f"first_prompt|{call.sid}"
    if con.execute("SELECT 1 FROM event WHERE dedupe = ?", (key,)).fetchone():
        return {}
    call.dedupe = key
    prompt = call.payload.get("prompt")
    prompt = prompt if isinstance(prompt, str) else ""
    bases = [b for b in (call.cwd, loc[2] if loc else None) if b]
    mine = _caller_worktree(con, call, rid, loc, ts)
    repo_key = loc[0] if loc else None
    detail = {"first": True, **_holders(con, call, rid, prompt, bases, ts, "first_prompt", "prompt", mine, repo_key)}
    here = next((p for p in (os.path.join(call.cwd, n) for n in BRIEF_FILES) if call.cwd and os.path.isfile(p)), None)
    return {**detail, **_brief(con, call, rid, here, ts, mine, repo_key)}


def _holders(con, call: Call, rid: int, text: str, bases: list, ts: float, moment: str, source: str,
             mine: str | None, repo_key: str | None) -> dict:
    """Moment 2 (D14): other agents seen in the last 60 minutes that hold a
    ticket the text names, or have edited a repo file it names. Who counts as
    another agent is D24, and what is shown about each is D25. A brief file
    is never a held file: each worker has its own. The text also supplies the
    session's ticket when it has none yet."""
    tickets = rules.prompt_tickets(text, call.keys)
    files = [fl for fl in (rules.file_location(p) for p in rules.named_files(text, bases))
             if fl and os.path.basename(fl[3]) not in BRIEF_FILES]
    if tickets and not con.execute("SELECT 1 FROM link WHERE record_id = ? AND type = 'ticket'", (rid,)).fetchone():
        store.add_links(con, rid, ts, [("ticket", tickets[0]), ("ticket_in", _ticket_in(repo_key, tickets[0]))])
        con.execute("UPDATE record SET info = json_set(coalesce(info, '{}'), '$.ticket_from', ?) WHERE id = ?",
                    (source, rid))
    shown: list[int] = []
    hit_tickets: list[str] = []
    hit_files: list[str] = []
    who: dict[str, set] = {}  # other session -> the tickets that matched it
    held: dict[str, list] = {}  # other session -> its session record for a ticket, its edits of the files
    for t in tickets:
        rows = con.execute(
            "SELECT r.id, r.session_id, r.ts_end, r.status, r.info FROM link l JOIN record r ON r.id = l.record_id"
            " WHERE l.type = 'ticket' AND l.key = ? AND r.kind = 'session' AND r.session_id != ?"
            " AND r.ts_end >= ? AND r.status != 'ended' ORDER BY r.ts_end DESC",
            (t, call.sid, ts - WINDOW_S)).fetchall()
        rows = [r for r in rows if _counts_as_other(
            mine, _worktree_now(con, r[1], r[0], json.loads(r[4]) if r[4] else {}, ts - WINDOW_S), r[2], r[3], ts)]
        if rows:
            hit_tickets.append(t)
            shown += [r[0] for r in rows]
            for r in rows:
                who.setdefault(r[1], set()).add(t)
                held.setdefault(r[1], []).append(r[0])
    for repo_k, _name, named_in, rel in files:
        # D25: a session in another repo is named only for a ticket, so a file
        # holder must work in this repo or have touched its files, as the roster
        # counts it. A session outside any repo has no other repo to keep apart.
        rows = con.execute(
            "SELECT a.id, a.session_id, s.ts_end, s.status,"
            " (SELECT w.key FROM link w WHERE w.record_id = a.id AND w.type = 'worktree')"
            " FROM link l JOIN record a ON a.id = l.record_id"
            " JOIN record s ON s.kind = 'session' AND s.session_id = a.session_id"
            " WHERE l.type = 'file' AND l.key = ? AND a.kind = 'activity' AND a.action = 'edit'"
            " AND a.session_id != ? AND s.ts_end >= ? AND s.status != 'ended'"
            " AND (? IS NULL OR EXISTS (SELECT 1 FROM link x WHERE x.record_id = s.id"
            " AND x.type IN ('repo', 'touched_repo') AND x.key = ?))"
            " ORDER BY a.ts DESC, a.id DESC",
            (rules.file_key(repo_k, rel), call.sid, ts - WINDOW_S, repo_key, repo_key)).fetchall()
        latest: dict = {}
        for aid, other, seen, status, theirs in rows:
            latest.setdefault(other, (aid, seen, status, theirs))
        # D24 on each session's latest edit of the file only, as in _same_file. It
        # compares the worktree the named file was found in with that edit's.
        editors = {other: aid for other, (aid, seen, status, theirs) in latest.items()
                   if _counts_as_other(named_in, theirs, seen, status, ts)}
        if editors:
            hit_files.append(rel)
            shown += list(editors.values())
            for other, aid in editors.items():
                who.setdefault(other, set())
                held.setdefault(other, []).append(aid)
    if shown:
        people = list(who)[:SHOWN_LIMIT]
        note = {"tickets": hit_tickets, "files": hit_files,
                "sessions": [_shown(con, osid, repo_key, ts, matched=who[osid]) for osid in people]}
        if len(who) > len(people):
            note["more"] = len(who) - len(people)
        store.log_event(con, "would_deliver", ts, hook=call.hook, session_id=call.sid, agent_id=call.agent_id,
                        tool=call.tool, moment=moment, records=sorted(set(shown)), detail=note)
        call.notices.append((moment, note, [sorted(set(held[osid])) for osid in people], None))
    return {"tickets": len(tickets), "files": len(files), "held": len(set(shown))}


def _brief(con, call: Call, rid: int, path: str | None, ts: float, mine: str | None, repo_key: str | None) -> dict:
    """A swarm worker's prompt only says to read its brief file (ollama-swarm
    SWARM_BRIEF.md, epic-squad EPIC_BRIEF.md), so the hook reads the brief
    itself and runs the Moment 2 lookup over it, once per session."""
    key = f"brief_file|{call.sid}"
    if path is None or con.execute("SELECT 1 FROM event WHERE dedupe = ?", (key,)).fetchone():
        return {}
    try:
        with open(path, "rb") as fh:
            text = fh.read(BRIEF_MAX_BYTES).decode("utf-8", "replace")
    except OSError:
        return {}
    store.log_event(con, "mark", ts, hook=call.hook, session_id=call.sid, dedupe=key)
    root = rules.locate(path)
    bases = [os.path.dirname(path)] + ([root[2]] if root else [])
    return {"brief": _holders(con, call, rid, text, bases, ts, "brief_file", "brief", mine, repo_key)}


# ---------------------------------------------------------------- tool calls

def _describe(call: Call) -> dict:
    """Files and action of a file tool call. Any other call has neither."""
    tool = call.tool or ""
    ti = call.tool_input
    if tool in rules.FILE_TOOLS:
        path = ti.get("file_path") or ti.get("notebook_path")
        path = path if isinstance(path, str) and path else None
        if path and not os.path.isabs(path) and call.cwd:
            path = os.path.join(call.cwd, path)
        # Only a file that exists: a failed call can name any text as its path.
        fl = rules.file_location(path) if path and os.path.isfile(path) else None
        return {"files": [fl] if fl else [], "action": "edit" if tool in rules.EDIT_TOOLS else "read"}
    return {"files": [], "action": None}


def _links(call: Call, desc: dict) -> list:
    pairs = [("session", call.sid)]
    for repo_key, _name, worktree, rel in desc["files"]:
        pairs += [("repo", repo_key), ("worktree", worktree), ("file", rules.file_key(repo_key, rel))]
    return pairs


def _on_tool_success(con, call: Call, session, ts: float) -> dict:
    rid, loc = session
    desc = _describe(call)
    made = 0
    if desc["files"]:
        arid = store.add_record(con, "activity", ts, call.sid, agent_id=call.agent_id, tool=call.tool,
                                action=desc["action"], tool_use_id=call.tool_use_id)
        if arid:
            made = 1
            store.add_links(con, arid, ts, _links(call, desc))
            here = loc[0] if loc else None
            store.add_links(con, rid, ts, [("touched_repo", f[0]) for f in desc["files"] if f[0] != here])
            _same_file(con, call, desc, ts)
    read = next((os.path.join(wt, rel) for _k, _n, wt, rel in desc["files"]
                 if desc["action"] == "read" and os.path.basename(rel) in BRIEF_FILES), None)
    # Placing the caller costs a query, so only a brief read pays for it.
    brief = _brief(con, call, rid, read, ts, _caller_worktree(con, call, rid, loc, ts),
                   loc[0] if loc else None) if read else {}
    return {"activity": made, "files": len(desc["files"]), **brief}


def _same_file(con, call: Call, desc: dict, ts: float) -> None:
    """Moment 3 (D23): at a session's first read or edit of a file, another
    agent's edit of it in the last 60 minutes, logged once per session, file and
    other session. Who counts as another agent is D24. A brief file never gives
    one: each worker has its own, and a file key leaves out the checkout.

    Logged once and delivered once are apart. A logged pair stays pending until
    a ``delivered`` row with its key exists, so at a later read or edit of the
    file a pending pair whose switch is on is checked against D24 again, rebuilt
    and offered again. While the switch is off a logged pair is skipped before
    any further lookup."""
    for repo_key, name, mine, rel in desc["files"]:
        if os.path.basename(rel) in BRIEF_FILES:
            continue
        fk = rules.file_key(repo_key, rel)
        rows = con.execute(
            "SELECT r.id, r.session_id, r.ts, (SELECT w.key FROM link w WHERE w.record_id = r.id AND w.type = 'worktree')"
            " FROM link l JOIN record r ON r.id = l.record_id"
            " WHERE l.type = 'file' AND l.key = ? AND l.ts >= ? AND r.kind = 'activity' AND r.action = 'edit'"
            " AND r.session_id != ? ORDER BY r.ts DESC, r.id DESC",
            (fk, ts - WINDOW_S, call.sid)).fetchall()
        latest: dict = {}
        for aid, other, ats, theirs in rows:
            latest.setdefault(other, (aid, ats, theirs))
        for other, (aid, ats, theirs) in latest.items():
            key = f"same_file|{call.sid}|{fk}|{other}"
            logged = con.execute("SELECT 1 FROM event WHERE dedupe = ?", (key,)).fetchone()
            # Logged once and delivered once are apart: a logged pair is pending
            # until it was delivered. While its switch is off it costs nothing more.
            if logged and ("same_file" not in call.switches()
                           or con.execute("SELECT 1 FROM event WHERE dedupe = ?", (f"delivered|{key}",)).fetchone()):
                continue
            # D24 again on a retry: the other session may no longer count.
            facts = _session_facts(con, other)
            seen, status = (facts[1], facts[2]) if facts else (None, None)
            if not _counts_as_other(mine, theirs, seen, status, ts):
                continue
            detail = {"repo": name, "file": rel, "age_s": round(ts - ats), "at": desc["action"],
                      "other": _shown(con, other, repo_key, ts)}
            if not logged:
                store.log_event(con, "would_deliver", ts, hook=call.hook, session_id=call.sid, agent_id=call.agent_id,
                                tool=call.tool, moment="same_file", records=[aid], dedupe=key, detail=detail)
            call.notices.append(("same_file", detail, [[aid]], key))


def _on_tool_failure(con, call: Call, session, ts: float) -> dict:
    _rid, loc = session
    if call.payload.get("is_interrupt"):
        return {"interrupt": True}
    err = call.payload.get("error")
    err = err if isinstance(err, str) else ""
    desc = _describe(call)
    sig = rules.failure_signature(err)
    sig_hash = None
    if sig and call.db:
        key, made = store.signature_key(call.db)
        sig_hash = store.signature_hash(key, sig)
        earlier = con.execute("SELECT count(*) FROM link WHERE type = 'signature' AND length(key) = 32"
                              " AND key NOT GLOB '*[^0-9a-f]*'").fetchone()[0] if made else 0
        if earlier:
            # The key file was gone while the store held hashes made with it:
            # those hashes no longer match new ones.
            store.log_event(con, "signature_key_new", ts, hook=call.hook, session_id=call.sid,
                            detail={"earlier_signatures": earlier})
    # No text from the output is kept: the exit code, the kind, and the
    # signature only as a keyed hash.
    info = {"exit": rules.exit_code(err), "sig_hash": sig_hash}
    frid = store.add_record(con, "failure", ts, call.sid, agent_id=call.agent_id, tool=call.tool,
                            action=rules.failure_kind(err), tool_use_id=call.tool_use_id,
                            info={k: v for k, v in info.items() if v is not None})
    if frid:
        pairs = _links(call, desc) + [("signature", sig_hash)]
        if not desc["files"] and loc:
            pairs += [("repo", loc[0]), ("worktree", os.path.realpath(loc[2]))]
        store.add_links(con, frid, ts, pairs)
    return {"failure": 1 if frid else 0, "signature": bool(sig_hash)}


# ---------------------------------------------------------------- SessionEnd

def _on_session_end(con, call: Call, session, ts: float) -> dict:
    rid, _loc = session
    con.execute("UPDATE record SET status = 'ended', action = 'ended', ts_end = ? WHERE id = ?", (ts, rid))
    return {"reason": call.payload.get("reason")}


_HANDLERS = {
    "SessionStart": _on_session_start,
    "UserPromptSubmit": _on_prompt,
    "PostToolUse": _on_tool_success,
    "PostToolUseFailure": _on_tool_failure,
    "SessionEnd": _on_session_end,
}
