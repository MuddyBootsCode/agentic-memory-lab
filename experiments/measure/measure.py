#!/usr/bin/env python3
"""Phase 3 measurement (MUD-872, MUD-865 "Measurement", D22, D27).

One read-only script that counts, for each of the three notices, how often a
notice was followed by a visible reaction, before and after delivery.

The store is read through SQLite: one read-only connection reads every table
in one read transaction, so the counts come from one state of the store while
hooks write to it. It writes nothing to the store or its WAL and never takes
the write lock. The only thing a run can leave behind is an empty ``-shm`` and
``-wal`` beside a store that had none, as any hook leaves while it is
connected: SQLite creates them for every reader of a WAL store. In a folder
that cannot be written the read fails, and the script exits 2 with one line
that says so.

Kinds and sources

* ``roster`` is the ``session_start`` moment, ``holders`` the ``first_prompt``
  and ``brief_file`` moments, ``same_file`` the ``same_file`` moment.
* After: every ``delivered`` event. A same-file notice can be delivered at a
  later read or edit than the one that logged it, from a detail rebuilt then,
  so its names come from the delivered row's ``shown``, the detail its text
  was rendered from. A delivered same-file row without ``shown`` falls back to
  the row whose dedupe key is the delivered row's without ``delivered|``. A
  roster or holders notice is delivered in the call that logged it, so its
  names come from the ``would_deliver`` row with the same session, moment and
  time.
* A kind's switch-on time is the time of its first ``delivered`` row, or never.
* Before, logged: ``would_deliver`` rows in the as-built shape (moment
  ``same_file``, or a roster or holders row whose detail has ``sessions``)
  earlier than the kind's switch-on time.
* A logged or delivered notice lists the sessions its row names. A logged
  holders row names every holder's records, so when it names more than five
  sessions the notice lists the five the hook showed, in the hook's order
  (below).
* The rules-live time is the time of the earliest as-built row of any kind.
* Before, recomputed: for hook calls earlier than the rules-live time, what the
  as-built rules would have logged. Old-shape rows are never counted as they
  are. A same-file notice counts once per receiving session, file and other
  session: a logged row whose triple the recompute produced is dropped.
* Rows at or after a kind's switch-on time that were not delivered belong to
  neither period.
* A logged same-file row whose key has a ``delivered|<key>`` row is left out:
  its notice is the delivered one, and counting it before as well would put the
  agent's answer to the delivery into the baseline.
* A before notice is ``overlap`` when its receiving session was delivered any
  notice, of any kind, at any time up to the end of its observation period,
  earlier deliveries included: the later of the notice's time plus 60 minutes
  and the end of its turn window. The turn, and the 30 or 60 minutes its action
  is judged on, then hold what the agent did after it was shown a notice, so an
  ``overlap`` notice is in no rate. A session that has been shown a notice
  gives no baseline from then on, which matters when notices are switched on
  one at a time.

Recompute

The store keeps a session's current state only, so past state is rebuilt from
``observed`` events and from link times (a link's time is when it was first
added). ``seen_at`` is a session's latest ``observed`` event at or before T,
``ended_at`` whether the latest of its SessionStart and SessionEnd events is a
SessionEnd, and ``worktree_at`` the worktree of its latest edit of a non-brief
file in the 60 minutes up to T, else its latest ``worktree`` link added by T,
else its latest non-brief activity or failure in those 60 minutes. Another
agent is judged by ``observe._counts_as_other``, one rule and not a copy.

* Same file: walking the activity records in time order, the first touch at
  which another session's latest edit of the file in the 60 minutes before
  counts gives one notice per receiving session, file and other session.
* Roster: each old-shape session-start row is judged again, record by
  record. The session of a record is kept when it was seen in the last 60
  minutes, has not ended and counts as another agent, with ``worktree_at`` of
  both sessions. The repo, for the names, is the receiving session's latest
  ``repo`` link added by T.
* Holders: the prompt is not stored, so each old-shape first-prompt or brief
  row is judged again, record by record. ``worktree_at`` of the receiving
  session stands in for the worktree the named file was found in.
* A recomputed roster or holders notice lists the first five kept sessions,
  the ones it shows, as a logged or delivered notice does, and ``kept`` counts
  them all. A roster puts the most recently seen first. Holders are in the
  hook's order: holders of the prompt's tickets in ticket order, most recently
  seen first, then editors of its files in file order, latest edit first.
* A recomputed notice builds the detail the hook would have logged, in the
  as-built shape. Each listed session, in the order the notice lists them,
  follows ``observe._shown``: the folder of ``worktree_at``, the minutes since
  it was seen, the branch and tickets when its repo links are exactly this repo
  (the ``ticket_in`` tickets for this repo, else its ``ticket`` links, whatever
  matched), otherwise for a holder the tickets that matched, sorted, with the
  name of its one repo and its branch when it has worked in exactly one repo
  by T, and up to three non-brief files it edited in this repo in the last 60
  minutes, most recent first. A roster adds ``more``, holders add ``more`` and
  the row's tickets and files, and a same-file notice is ``file``, ``age_s``
  and ``other``.
* The branch a rebuilt notice shows follows ``observe._shown``: the branch of
  the checkout the session's cwd was in at T, and only when ``worktree_at`` is
  that checkout. The store keeps no past cwd, so it comes from the session's
  own transcript, whose records carry ``cwd`` and ``gitBranch``: its latest
  record with a ``cwd`` at or before T, or with none its first after. The
  checkout is the longest worktree the store knows that holds the real path of
  that ``cwd``, and ``HEAD`` or no value is no branch. A session with no
  transcript, or no record with a ``cwd``, shows ``info.branch``, the branch
  it started on, and the recompute check counts those sessions.
* A notice's names are what its text shows: ``notice.displayed`` of its
  detail, after the list limits and the shortening. A logged notice's detail is
  its row's, and so is a delivered roster or holders notice's. A delivered
  same-file notice's is the delivered row's ``shown``.
* Recompute check, from the rules-live time: the same-file recompute is
  compared with the as-built rows by triple. The roster check is one-sided: of
  the sessions each as-built roster row names, how many also count under
  ``worktree_at``, ``seen_at`` and ``ended_at`` at the row's time. It also
  says how many of the sessions rebuilt notices list were placed without a
  transcript.

The window read for a mention

The transcript is ``<session id>.jsonl`` under the projects folder. Only the
session's own records count, a sidechain record is skipped and a ``uuid``
counts once. The window starts at the notice's time T and ends at the first
human prompt (``replay.human_prompt``) after the first assistant record at or
after T, or at the end. No file is ``no transcript``, no assistant record at or
after T is ``no turn``. The agent's text is the text blocks of the assistant
records in the window: thinking and tool inputs are not read.

Mention

A name is a value as the notice's text shows it. One shown in full is found
when it occurs with no letter, digit, ``_`` or ``-`` directly before or after
it, case-sensitive. One shown cut (it starts with ``notice.CUT``) is found when
its tail, without the mark, occurs with no such character directly after it,
so a mention of the full name still counts. A name or tail shorter than 3
characters is never found, and a name the text does not show (a fourth ticket,
a session past five or one naming nothing) never counts. As first written, any
name of the notice counts. Under D28 (proposed), names the receiving session
has from its own work are left out, a value shown cut when the left-out name
ends with its tail: its own worktree folders, branches and tickets as of the
notice's time (the folders and tickets of links added by then, the branch it
started on, and its branch then by its own transcript: the ``gitBranch`` of
its latest record at or before T, or with none of its first record after;
``HEAD`` or no value is no branch), the opened file of a same-file notice, the
tickets and files a holders prompt or brief named, the branches main, master
and HEAD, and a worktree folder named like the repo. What the session does
after the notice never changes its count. Only the kinds of name found are
recorded, never the names.

Action, from the receiving session's activity records, subagents included

* Same file: no edit of the file in the 30 minutes after T, or a read of the
  file in the other session's worktree after T and before the next edit.
* Roster and holders: with F the non-brief files the listed sessions (the five
  or fewer the notice shows) edited in the 60 minutes up to T, no edit of a
  file of F in the 60 minutes after T. As first written that is true when F is
  empty. Under D29 (proposed) an empty F
  makes the action not possible, and it does not count.

Reaction, pending and measured

Each notice has the first status that holds: ``subagent`` (a subagent's call
triggered it), ``pending`` (less than 60 minutes old), ``overlap`` (a before
notice whose session was delivered a notice while it was observed, above),
``no transcript``, ``no turn``, else ``measured``. Rates use measured notices
only. A visible
reaction is a mention or an action, reported under D28 and D29, and as first
written.

Output

The printed table and the results file hold counts and per-notice flags only:
no name, path, ticket, prompt or transcript text. Only ``--sample N`` writes
transcript text, to ``sample-<date>.md`` in the ignored results folder: up to N
delivered notices of each kind from the last 7 days, chosen with
``random.Random(<ISO year>-W<ISO week>)``, so every run in one week picks the
same ones. The out folder gets a ``.gitignore`` holding ``*`` when it has none,
so nothing written there is tracked, wherever the folder is. The out folder
is resolved to its real path before anything is written, so a symlink to a
folder in a repo is judged where it is. A sample is written outside any repo
(neither the out folder nor a parent holds a ``.git`` entry), with no git call.
Inside one it is written only when ``git check-ignore -q`` on its absolute path
exits 0. Any other answer, git's own failures and a missing git included, and
a sample path that is itself a symbolic link, write no sample: one line with
the path and the reason, and exit 2, after the table and the results file.
"""

from __future__ import annotations

import argparse
import bisect
import collections
import json
import os
import random
import re
import sqlite3
import subprocess
import sys
import time
import urllib.parse
from datetime import datetime, timezone

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
sys.path.insert(0, os.path.join(ROOT, "src"))
sys.path.insert(0, os.path.join(ROOT, "experiments", "replay"))

import replay  # noqa: E402
from swarm_memory import notice, observe, rules, store  # noqa: E402
from swarm_memory.observe import BRIEF_FILES, FILES_SHOWN, SHOWN_LIMIT, WINDOW_S  # noqa: E402

KINDS = ("roster", "holders", "same_file")
MOMENT_KIND = {"session_start": "roster", "first_prompt": "holders", "brief_file": "holders", "same_file": "same_file"}
NAME_KINDS = ("worktree", "branch", "ticket", "file")
NEVER = float("inf")
EDGE = "A-Za-z0-9_-"  # a name is found only with none of these directly before or after it
MIN_NAME = 3
COMMON_BRANCHES = {"main", "master", "HEAD"}
SAME_FILE_ACTION_S = 30 * 60  # a same-file notice's file not edited in this long is an action
LIST_ACTION_S = 60 * 60  # a roster or holders notice's files not edited in this long is an action
PENDING_S = 60 * 60  # a notice younger than this is pending
OBSERVED_S = 60 * 60  # a before notice is observed at least this long after its time
STATUSES = ("subagent", "pending", "overlap", "no transcript", "no turn", "measured")  # each has the first that holds


def _names() -> dict:
    return {k: set() for k in NAME_KINDS}


def _rel(file_key: str) -> str:
    return file_key.split("::", 1)[-1]


def _is_brief(file_key) -> bool:
    return bool(file_key) and os.path.basename(_rel(file_key)) in BRIEF_FILES


class Notice:
    """One notice: its kind, period, source, time, receiving session, whether a
    subagent's call triggered it, the listed other sessions and the names it
    shows. ``asked`` holds what a holders prompt or brief named. ``file`` and
    ``other_worktree`` are a same-file notice's file key and the worktree of
    the other session's edit. ``kept`` is, for a recomputed roster or holders
    notice, how many sessions counted. ``listed`` holds the five it shows.
    ``moment`` and ``detail`` are what its text renders from, in the as-built
    shape, and ``names`` is ``notice.displayed`` of them."""

    def __init__(self, kind, period, source, ts, session, subagent, listed, names, repo=None, asked=(),
                 file=None, other_worktree=None, kept=None, moment=None, detail=None):
        self.kind, self.period, self.source, self.ts, self.session = kind, period, source, ts, session
        self.subagent, self.listed, self.names, self.repo, self.kept = subagent, list(listed), names, repo, kept
        self.moment, self.detail = moment, detail
        self.asked, self.file, self.other_worktree = set(asked), file, other_worktree
        self.window = None  # "no transcript", "no turn" or "read"
        self.window_end = None  # when a read window ends: the prompt that ends it, else its last record
        self.records: list = []  # the window's transcript records, for the sample
        self.mention, self.mention_first = set(), set()  # kinds of name found, under D28 and as first written
        self.possible, self.action, self.action_first = False, None, False  # D29: action is None when not possible
        self.status = None
        self.reaction = self.reaction_first = False

    def __repr__(self):
        return f"Notice({self.kind}, {self.period}, {self.source}, {self.ts}, {self.session})"


class Result:
    def __init__(self, notices, rules_live, switch_on, check, span, placed=(0, 0)):
        self.notices, self.rules_live, self.switch_on, self.check = notices, rules_live, switch_on, check
        self.span = span  # (first, last, count) of the store's observed hook calls
        self.placed = placed  # (placed without a transcript, listed) over the sessions rebuilt notices list


# ---------------------------------------------------------------- the store, read through SQLite

Act = collections.namedtuple("Act", "ts id sid agent kind action worktree file brief")


class Store:
    """The rows the measurement needs, with the indexes it reads them by."""

    def __init__(self, con: sqlite3.Connection):
        tables = {name for (name,) in con.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
        rows = lambda sql: con.execute(sql).fetchall() if {"event", "record", "link"} <= tables else []  # noqa: E731
        self.events = [(eid, ts, kind, hook, sid, agent, moment, json.loads(rec) if rec else [], dedupe,
                        json.loads(det) if det else {})
                       for eid, ts, kind, hook, sid, agent, moment, rec, dedupe, det in rows(
                           "SELECT id, ts, kind, hook, session_id, agent_id, moment, records, dedupe, detail FROM event"
                           " ORDER BY ts, id")]
        self.records = {r[0]: r for r in rows(
            "SELECT id, kind, ts, ts_end, session_id, agent_id, action, status, info FROM record")}
        self.links = collections.defaultdict(list)  # record id -> [(type, key, ts)]
        for record_id, typ, key, ts in rows("SELECT record_id, type, key, ts FROM link"):
            self.links[record_id].append((typ, key, ts))
        self.sessions = {r[4]: r[0] for r in self.records.values() if r[1] == "session"}
        self.observed = collections.defaultdict(list)  # session -> times of the hook calls that saw it
        self.bounds = collections.defaultdict(list)  # session -> [(time, ended)] of SessionStart and SessionEnd
        for _eid, ts, kind, hook, sid, _agent, _m, _r, _k, detail in self.events:
            if kind != "observed" or not sid or detail.get("duplicate"):
                continue
            self.observed[sid].append(ts)
            if hook == "SessionStart":
                self.bounds[sid].append((ts, False))
            elif hook == "SessionEnd":
                self.bounds[sid].append((ts, True))
        self.acts = sorted(
            Act(r[2], r[0], r[4], r[5], r[1], r[6], self.link(r[0], "worktree"), self.link(r[0], "file"),
                _is_brief(self.link(r[0], "file")))
            for r in self.records.values() if r[1] in ("activity", "failure"))
        self.by_session = collections.defaultdict(list)
        self.edits_by_file = collections.defaultdict(list)
        for a in self.acts:
            self.by_session[a.sid].append(a)
            if a.kind == "activity" and a.action == "edit" and a.file:
                self.edits_by_file[a.file].append(a)

    def session_of(self, record_id) -> str | None:
        r = self.records.get(record_id)
        return r[4] if r else None

    def link(self, record_id, typ) -> str | None:
        found = [key for t, key, _ts in self.links.get(record_id, ()) if t == typ]
        return found[0] if found else None

    def info(self, sid) -> dict:
        r = self.records.get(self.sessions.get(sid))
        return json.loads(r[8]) if r and r[8] else {}

    def session_links(self, sid, typ, by=NEVER) -> list:
        """``(time, key)`` of a session record's links of one type added by ``by``, oldest first."""
        return sorted((ts, key) for t, key, ts in self.links.get(self.sessions.get(sid), ()) if t == typ and ts <= by)

    # -- past state

    def seen_at(self, sid, ts) -> float | None:
        times = self.observed.get(sid, [])
        n = bisect.bisect_right(times, ts)
        return times[n - 1] if n else None

    def ended_at(self, sid, ts) -> bool:
        marks = [ended for t, ended in self.bounds.get(sid, []) if t <= ts]
        return bool(marks) and marks[-1]

    def status_at(self, sid, ts) -> str:
        return "ended" if self.ended_at(sid, ts) else "active"

    def _recent(self, sid, ts):
        return [a for a in self.by_session.get(sid, []) if ts - WINDOW_S <= a.ts <= ts and not a.brief]

    def worktree_at(self, sid, ts) -> str | None:
        recent = self._recent(sid, ts)
        edits = [a for a in recent if a.kind == "activity" and a.action == "edit" and a.worktree]
        if edits:
            return edits[-1].worktree
        linked = self.session_links(sid, "worktree", ts)
        if linked:
            return linked[-1][1]
        placed = [a for a in recent if a.worktree]
        return placed[-1].worktree if placed else None

    def repo_at(self, sid, ts) -> str | None:
        linked = self.session_links(sid, "repo", ts)
        return linked[-1][1] if linked else None


class StoreUnreadable(Exception):
    """SQLite could not open the store for reading."""


def read_store(db: str) -> Store:
    """The store's rows from one read-only connection and one read transaction,
    so every table comes from the same state while hooks write to it."""
    try:
        con = sqlite3.connect(f"file:{urllib.parse.quote(os.path.abspath(db))}?mode=ro", uri=True,
                              isolation_level=None)
        try:
            con.execute("BEGIN")
            return Store(con)
        finally:
            con.close()
    except sqlite3.OperationalError as exc:
        if (getattr(exc, "sqlite_errorcode", 0) & 0xFF) not in (sqlite3.SQLITE_CANTOPEN, sqlite3.SQLITE_READONLY):
            raise
        raise StoreUnreadable(f"Cannot read the store at {db}: {exc}. SQLite creates its -wal and -shm files for"
                              " every reader, so the store's folder must be writable.") from exc


# ---------------------------------------------------------------- notices from the rows

def _as_built(moment, detail) -> bool:
    return moment == "same_file" or (moment in MOMENT_KIND and isinstance(detail.get("sessions"), list))


def _shown_names(moment, detail) -> dict:
    """The names a notice's text shows, as ``notice.displayed`` gives them."""
    names = _names()
    for kind, value in notice.displayed(moment, detail):
        names[kind].add(value)
    return names


def _triple(dedupe) -> tuple | None:
    """``(session, file key, other session)`` from a same-file row's dedupe key."""
    if not isinstance(dedupe, str) or not dedupe.startswith("same_file|"):
        return None
    head, _, other = dedupe.rpartition("|")
    _, _, rest = head.partition("|")
    sid, _, fk = rest.partition("|")
    return sid, fk, other


def _sessions_named(st: Store, records, sid) -> list:
    """The other sessions a row's records belong to, in record order."""
    return list(dict.fromkeys(s for s in (st.session_of(r) for r in records) if s and s != sid))


def _holder_rank(st: Store, ts, record_id, detail) -> tuple:
    """Where the hook shows the holder a holders row's record names: holders of
    the prompt's tickets first, in ticket order and most recently seen first,
    then editors of its files, in file order and latest edit first."""
    r = st.records[record_id]
    if r[1] == "session":
        tickets = detail.get("tickets") or []
        held = {key for _t, key in st.session_links(r[4], "ticket", ts)}
        first = next((i for i, t in enumerate(tickets) if t in held), len(tickets))
        return 0, first, -(st.seen_at(r[4], ts) or 0.0), 0
    files = detail.get("files") or []
    rel = _rel(st.link(record_id, "file") or "")
    return 1, files.index(rel) if rel in files else len(files), -r[2], -record_id


def _in_hook_order(st: Store, ts, sid, records, detail) -> list:
    """The other sessions a holders row names, in the order the hook shows them."""
    rank = {}
    for record_id in records:
        other = st.session_of(record_id)
        if other and other != sid:
            key = _holder_rank(st, ts, record_id, detail)
            rank[other] = min(rank.get(other, key), key)
    return sorted(rank, key=rank.get)


def _from_row(st: Store, kind, period, source, ts, sid, agent, moment, records, detail) -> Notice:
    listed = _sessions_named(st, records, sid)
    if kind == "holders" and len(listed) > SHOWN_LIMIT:
        listed = _in_hook_order(st, ts, sid, records, detail)[:SHOWN_LIMIT]
    file = other_worktree = None
    if moment == "same_file" and records:
        file, other_worktree = st.link(records[0], "file"), st.link(records[0], "worktree")
    asked = set(detail.get("tickets") or []) | set(detail.get("files") or []) if kind == "holders" else ()
    repo = file.rsplit("::", 1)[0] if file else st.repo_at(sid, ts)
    return Notice(kind, period, source, ts, sid, agent is not None, listed, _shown_names(moment, detail),
                  repo=repo, asked=asked, file=file, other_worktree=other_worktree, moment=moment, detail=detail)


def from_rows(st: Store, recomputed_triples=frozenset()) -> tuple[list, dict]:
    """The after and before-logged notices, and each kind's switch-on time."""
    would = [e for e in st.events if e[2] == "would_deliver"]
    delivered = [e for e in st.events if e[2] == "delivered"]
    switch_on = {k: None for k in KINDS}
    for _eid, ts, _k, _h, _sid, _agent, moment, *_ in delivered:
        kind = MOMENT_KIND.get(moment)
        if kind and switch_on[kind] is None:
            switch_on[kind] = ts
    by_dedupe = {e[8]: e for e in would if e[8]}
    by_call = {(e[4], e[6], e[1]): e for e in would}
    out = []
    for _eid, ts, _k, _h, sid, agent, moment, records, dedupe, sent in delivered:
        kind = MOMENT_KIND.get(moment)
        if kind is None:
            continue
        row = by_dedupe.get(dedupe[len("delivered|"):]) if dedupe and dedupe.startswith("delivered|") else None
        row = row or by_call.get((sid, moment, ts))
        shown = sent.get("shown") if moment == "same_file" else None
        detail = shown if isinstance(shown, dict) else row[9] if row else {}
        out.append(_from_row(st, kind, "after", "delivered", ts, sid, agent, moment, records, detail))
    delivered_keys = {e[8] for e in delivered if e[8]}
    for _eid, ts, _k, _h, sid, agent, moment, records, dedupe, detail in as_built_rows(st):
        kind = MOMENT_KIND[moment]
        if switch_on[kind] is not None and ts >= switch_on[kind]:
            continue
        if kind == "same_file" and _triple(dedupe) in recomputed_triples:
            continue
        if kind == "same_file" and dedupe and f"delivered|{dedupe}" in delivered_keys:
            continue  # its notice is the delivered one
        out.append(_from_row(st, kind, "before", "logged", ts, sid, agent, moment, records, detail))
    return out, switch_on


def as_built_rows(st: Store) -> list:
    return [e for e in st.events if e[2] == "would_deliver" and _as_built(e[6], e[9])]


# ---------------------------------------------------------------- the recompute

def _branch_shown(st: Store, places, other, ts, where) -> str | None:
    """As in ``observe._shown``: the branch of the checkout the session's cwd
    was in at ``ts``, only when the worktree shown, ``where``, is that checkout.
    From its own transcript; with none, or no record with a ``cwd``, the
    branch it started on (``info.branch``)."""
    place = places.at(other, ts) if places is not None else None
    if place is None:
        return st.info(other).get("branch")
    checkout, branch = place
    return branch if checkout and checkout == where else None


def shown(st: Store, other, repo_key, ts, matched=None, places=None) -> dict:
    """What a notice shows about another session, in the shape of ``observe._shown``."""
    where, seen = st.worktree_at(other, ts), st.seen_at(other, ts)
    out = {"worktree": os.path.basename(where) if where else None,
           "seen_min": max(0, int((ts - seen) // 60)) if seen is not None else None}
    repos = {key for _t, key in st.session_links(other, "repo", ts)}
    if repo_key and repos == {repo_key}:
        out["branch"] = _branch_shown(st, places, other, ts, where)
        prefix = repo_key + "::"
        tickets = [key[len(prefix):] for _t, key in st.session_links(other, "ticket_in", ts) if key.startswith(prefix)]
        out["tickets"] = sorted(tickets or [key for _t, key in st.session_links(other, "ticket", ts)])
    elif matched:
        # As in observe._shown: a holder elsewhere shows just the tickets that matched,
        # and, when it has worked in exactly one repo, that repo and its branch.
        out["tickets"] = sorted(matched)
        if len(repos) == 1:
            out["repo"] = rules.repo_name(next(iter(repos)))
            out["branch"] = _branch_shown(st, places, other, ts, where)
    if repo_key:
        files = []
        for a in reversed(st._recent(other, ts)):
            if a.kind == "activity" and a.action == "edit" and a.file and a.file.startswith(repo_key + "::"):
                if _rel(a.file) not in files:
                    files.append(_rel(a.file))
        out["files"] = files[:FILES_SHOWN]
    return out


def recompute_same_file(st: Store, lo: float, hi: float, places=None) -> list:
    out, done = [], set()
    for a in st.acts:
        if not (lo <= a.ts < hi) or a.kind != "activity" or not a.file or a.brief:
            continue
        latest = {}
        for e in st.edits_by_file[a.file]:
            if (e.ts, e.id) >= (a.ts, a.id):
                break
            if e.ts >= a.ts - WINDOW_S and e.sid != a.sid:
                latest[e.sid] = e
        for other, e in latest.items():
            if (a.sid, a.file, other) in done:
                continue
            if observe._counts_as_other(a.worktree, e.worktree, st.seen_at(other, a.ts), st.status_at(other, a.ts),
                                        a.ts):
                done.add((a.sid, a.file, other))
                repo = a.file.rsplit("::", 1)[0]
                detail = {"file": _rel(a.file), "age_s": round(a.ts - e.ts),
                          "other": shown(st, other, repo, a.ts, places=places)}
                out.append(Notice("same_file", "before", "recomputed", a.ts, a.sid, a.agent is not None, [other],
                                  _shown_names("same_file", detail), repo=repo, file=a.file,
                                  other_worktree=e.worktree, moment="same_file", detail=detail))
    return out


def _active(st: Store, sid, ts) -> float | None:
    """When the session was seen, if that was in the last 60 minutes and it has not ended."""
    seen = st.seen_at(sid, ts)
    return seen if seen is not None and seen >= ts - WINDOW_S and not st.ended_at(sid, ts) else None


def _counts(st: Store, mine, other, ts) -> float | None:
    """When ``other`` was seen, if at ``ts`` it counts as another agent to a
    session working in ``mine``."""
    seen = _active(st, other, ts)
    if seen is not None and observe._counts_as_other(mine, st.worktree_at(other, ts), seen, "active", ts):
        return seen
    return None


def recompute_roster(st: Store, hi: float, places=None) -> list:
    out = []
    for _eid, ts, kind, _h, sid, agent, moment, records, _k, detail in st.events:
        if kind != "would_deliver" or moment != "session_start" or _as_built(moment, detail) or ts >= hi:
            continue
        mine, found = st.worktree_at(sid, ts), []
        for other in _sessions_named(st, records, sid):
            seen = _counts(st, mine, other, ts)
            if seen is not None:
                found.append((-seen, other))
        listed = [other for _s, other in sorted(found)]
        if listed:
            repo = st.repo_at(sid, ts)
            built = {"sessions": [shown(st, o, repo, ts, places=places) for o in listed[:SHOWN_LIMIT]]}
            if len(listed) > SHOWN_LIMIT:
                built["more"] = len(listed) - SHOWN_LIMIT
            out.append(Notice("roster", "before", "recomputed", ts, sid, agent is not None, listed[:SHOWN_LIMIT],
                              _shown_names(moment, built), repo=repo, kept=len(listed), moment=moment, detail=built))
    return out


def recompute_holders(st: Store, hi: float, places=None) -> list:
    out = []
    for _eid, ts, kind, _h, sid, agent, moment, records, _k, detail in st.events:
        if kind != "would_deliver" or MOMENT_KIND.get(moment) != "holders" or _as_built(moment, detail) or ts >= hi:
            continue
        asked_tickets = set(detail.get("tickets") or [])
        mine, kept, rank = st.worktree_at(sid, ts), {}, {}
        for record_id in records:
            r = st.records.get(record_id)
            other = r[4] if r else None
            seen = _active(st, other, ts) if other and other != sid else None
            if seen is None:
                continue
            if r[1] == "session":
                theirs = st.worktree_at(other, ts)
                matched = {key for _t, key in st.session_links(other, "ticket", ts)} & asked_tickets
            else:
                theirs, matched = st.link(record_id, "worktree"), set()
            if observe._counts_as_other(mine, theirs, seen, "active", ts):
                kept.setdefault(other, set()).update(matched)
                key = _holder_rank(st, ts, record_id, detail)
                rank[other] = min(rank.get(other, key), key)
        if kept:
            repo = st.repo_at(sid, ts)
            people = sorted(kept, key=rank.get)[:SHOWN_LIMIT]
            built = {"tickets": list(detail.get("tickets") or []), "files": list(detail.get("files") or []),
                     "sessions": [shown(st, o, repo, ts, matched=kept[o], places=places) for o in people]}
            if len(kept) > len(people):
                built["more"] = len(kept) - len(people)
            asked = asked_tickets | set(detail.get("files") or [])
            out.append(Notice("holders", "before", "recomputed", ts, sid, agent is not None, people,
                              _shown_names(moment, built), repo=repo, asked=asked, kept=len(kept), moment=moment,
                              detail=built))
    return out


def recompute_check(st: Store, rules_live) -> dict:
    """From the rules-live time. ``same_file``: (logged, recomputed, both), by
    triple. ``roster``: (also count, listed), the sessions the as-built roster
    rows name and how many of them also count at the row's time."""
    if rules_live is None:
        return {"same_file": (0, 0, 0), "roster": (0, 0)}
    built = [e for e in as_built_rows(st) if e[1] >= rules_live]
    logged = {_triple(e[8]) for e in built if e[6] == "same_file"}
    again = {(n.session, n.file, n.listed[0]) for n in recompute_same_file(st, rules_live, NEVER)}
    listed = also = 0
    for _eid, ts, _k, _h, sid, _agent, moment, records, _d, _detail in built:
        if moment == "session_start":
            mine = st.worktree_at(sid, ts)
            for other in _sessions_named(st, records, sid):
                listed += 1
                also += _counts(st, mine, other, ts) is not None
    return {"same_file": (len(logged), len(again), len(logged & again)), "roster": (also, listed)}


# ---------------------------------------------------------------- the window and the mention

def transcript_paths(projects: str) -> dict:
    """The transcript files under the projects folder by session id: each
    ``<session id>.jsonl`` in any project folder."""
    out = collections.defaultdict(list)
    try:
        folders = sorted(os.listdir(projects))
    except OSError:
        return out
    for folder in folders:
        path = os.path.join(projects, folder)
        try:
            names = sorted(os.listdir(path)) if os.path.isdir(path) else []
        except OSError:
            continue
        for name in names:
            candidate = os.path.join(path, name)
            if name.endswith(".jsonl") and os.path.isfile(candidate):
                out[name[:-len(".jsonl")]].append(candidate)
    return out


class Places:
    """Each session's own transcript, read once, and where the session was at
    a given time by it. The store keeps a session's present place only, and the
    transcript's records carry ``cwd`` and ``gitBranch``."""

    def __init__(self, st: Store, projects: str):
        self.projects = projects
        # The checkouts the store knows, longest first, so a nested worktree wins over the repo around it.
        self.keys = sorted({key for links in st.links.values() for typ, key, _ts in links if typ == "worktree" and key},
                           key=len, reverse=True)
        self._paths = None
        self._records: dict = {}
        self._with_cwd: dict = {}

    def records(self, sid) -> list | None:
        """The session's own transcript records, or None when it has no transcript."""
        if sid not in self._records:
            if self._paths is None:
                self._paths = transcript_paths(self.projects)
            paths = self._paths.get(sid)
            self._records[sid] = read_transcript(paths, sid) if paths else None
        return self._records[sid]

    def checkout(self, cwd: str) -> str | None:
        """The longest checkout the store knows that is the real path of ``cwd`` or a parent of it."""
        real = os.path.realpath(cwd)
        return next((k for k in self.keys if real == k or real.startswith(k.rstrip(os.sep) + os.sep)), None)

    def _placed_by(self, sid) -> tuple:
        if sid not in self._with_cwd:
            rows = [r for r in self.records(sid) or () if isinstance(r.get("cwd"), str) and r["cwd"]]
            self._with_cwd[sid] = ([r["ts"] for r in rows], rows)
        return self._with_cwd[sid]

    def placed(self, sid) -> bool:
        """Whether the session's transcript can place it: it has a record with a ``cwd``."""
        return bool(self._placed_by(sid)[1])

    def at(self, sid, ts) -> tuple | None:
        """``(checkout, branch)`` of the session at ``ts``, by its latest record
        with a ``cwd`` at or before ``ts``, or with none its first after.
        ``HEAD`` or no value is no branch. None when the transcript cannot
        place it."""
        times, rows = self._placed_by(sid)
        if not rows:
            return None
        n = bisect.bisect_right(times, ts)
        record = rows[n - 1 if n else 0]
        branch = record.get("branch")
        return self.checkout(record["cwd"]), (branch if isinstance(branch, str) and branch and branch != "HEAD" else None)


def read_transcript(paths, sid) -> list:
    """The session's own user and assistant records in time order: no other
    session's record, no sidechain, each ``uuid`` once. Lines are tested
    cheaply before they are parsed, as ``replay.scan_transcript`` does, and a
    tool result is never a prompt, so it is not parsed at all."""
    seen, out = set(), []
    for path in paths:
        try:
            fh = open(path, encoding="utf-8", errors="replace")
        except OSError:
            continue
        with fh:
            for raw in fh:
                if raw.startswith('{"type":"') and not raw.startswith(('{"type":"user"', '{"type":"assistant"')):
                    continue
                if '"user"' not in raw and '"assistant"' not in raw:
                    continue
                if '"tool_result"' in raw and '"type":"assistant"' not in raw:
                    continue
                try:
                    rec = json.loads(raw)
                except ValueError:
                    continue
                if not isinstance(rec, dict) or rec.get("type") not in ("user", "assistant"):
                    continue
                if rec.get("sessionId") not in (None, sid) or rec.get("isSidechain"):
                    continue
                uuid = rec.get("uuid")
                if uuid is not None:
                    if uuid in seen:
                        continue
                    seen.add(uuid)
                ts = replay.parse_ts(rec.get("timestamp"))
                if ts is None:
                    continue
                content = (rec.get("message") or {}).get("content") if isinstance(rec.get("message"), dict) else None
                blocks = []
                if rec["type"] == "assistant" and isinstance(content, list):
                    # Text blocks and tool calls by name, in order. Thinking and tool inputs are not kept.
                    for b in content:
                        if isinstance(b, dict) and b.get("type") == "text" and isinstance(b.get("text"), str):
                            blocks.append(("text", b["text"]))
                        elif isinstance(b, dict) and b.get("type") == "tool_use":
                            blocks.append(("tool", b.get("name") or "tool"))
                out.append({"ts": ts, "type": rec["type"], "branch": rec.get("gitBranch"), "cwd": rec.get("cwd"),
                            "human": replay.human_prompt(rec) if rec["type"] == "user" else None, "blocks": blocks})
    out.sort(key=lambda r: r["ts"])
    return out


def window(records, ts):
    """The records from ``ts`` to the first human prompt after the first answer
    at or after ``ts``, or to the end. None when there is no answer."""
    after = [r for r in records if r["ts"] >= ts]
    first = next((i for i, r in enumerate(after) if r["type"] == "assistant"), None)
    if first is None:
        return None
    end = next((i for i in range(first + 1, len(after)) if after[i]["human"]), len(after))
    return after[:end]


def window_end(records, ts, w) -> float:
    """When the window ``w`` from ``ts`` ends: at the human prompt that ends it,
    or, when it runs to the end of the transcript, at its last record."""
    after = [r for r in records if r["ts"] >= ts]
    return after[len(w)]["ts"] if len(w) < len(after) else w[-1]["ts"]


def found(name, text) -> bool:
    """A name occurs with no letter, digit, ``_`` or ``-`` directly before or
    after it. Case-sensitive. A name shown cut, which starts with
    ``notice.CUT``, is found by its tail with no such character directly after
    it, so its full name is found too. A name or a tail shorter than 3
    characters is never found."""
    if not isinstance(name, str):
        return False
    cut = name.startswith(notice.CUT)
    name = name[len(notice.CUT):] if cut else name
    if len(name) < MIN_NAME:
        return False
    before = "" if cut else rf"(?<![{EDGE}])"
    return re.search(rf"{before}{re.escape(name)}(?![{EDGE}])", text) is not None


def _is(value: str, name) -> bool:
    """Whether ``name`` is the one shown as ``value``: the same, or, for a value
    shown cut, a name that ends with its tail."""
    if not isinstance(name, str):
        return False
    if value.startswith(notice.CUT):
        return name.endswith(value[len(notice.CUT):])
    return name == value


def branch_at(records, ts) -> str | None:
    """A session's branch at ``ts`` from its own transcript records, which
    carry ``gitBranch``: that of its latest record at or before ``ts``, or,
    with none, of its first record after. ``HEAD`` or no value is no branch.
    The store keeps no branch history: ``info.at`` is where it is now."""
    if not records:
        return None
    n = bisect.bisect_right([r["ts"] for r in records], ts)
    branch = records[n - 1 if n else 0].get("branch")
    return branch if isinstance(branch, str) and branch and branch != "HEAD" else None


def own_names(st: Store, sid, ts, records=()) -> dict:
    """The receiving session's own worktree folders, branches and tickets as
    of a notice at ``ts``, so what it does later cannot change a past count:
    the folders and tickets of links added by ``ts``, the branch it started on
    (``info.branch``, written once), and its branch at ``ts`` from its own
    transcript ``records``."""
    branches = {st.info(sid).get("branch"), branch_at(records, ts)}
    return {"worktree": {os.path.basename(key) for _t, key in st.session_links(sid, "worktree", ts)},
            "branch": {b for b in branches if b},
            "ticket": {key for _t, key in st.session_links(sid, "ticket", ts)}}


def mention(n: Notice, text: str, own: dict, repo_name) -> tuple[set, set]:
    """The kinds of name found in the agent's text: under D28 (only names the
    receiving session could not have from its own work), and as first written."""
    left_out = {k: set() for k in NAME_KINDS}
    left_out["worktree"] |= set(own.get("worktree", ())) | ({repo_name} if repo_name else set())
    left_out["branch"] |= set(own.get("branch", ())) | COMMON_BRANCHES
    left_out["ticket"] |= set(own.get("ticket", ()))
    if n.kind == "same_file" and n.file:
        left_out["file"].add(_rel(n.file))
    if n.kind == "holders":
        left_out["ticket"] |= n.asked
        left_out["file"] |= n.asked
    first = {k for k in NAME_KINDS if any(found(v, text) for v in n.names[k])}
    d28 = {k for k in NAME_KINDS
           if any(found(v, text) for v in n.names[k] if not any(_is(v, name) for name in left_out[k]))}
    return d28, first


def read_windows(st: Store, notices, places: Places) -> None:
    """Each notice's window and mentions, one session's transcript at a time."""
    by_session = collections.defaultdict(list)
    for n in notices:
        by_session[n.session].append(n)
    for sid, group in by_session.items():
        records = places.records(sid)
        if records is None:
            for n in group:
                n.window = "no transcript"
            continue
        for n in group:
            w = window(records, n.ts)
            if w is None:
                n.window = "no turn"
                continue
            n.window, n.records, n.window_end = "read", w, window_end(records, n.ts, w)
            text = "\n".join(value for r in w for kind, value in r["blocks"] if kind == "text")
            n.mention, n.mention_first = mention(n, text, own_names(st, sid, n.ts, records),
                                                 rules.repo_name(n.repo) if n.repo else None)


# ---------------------------------------------------------------- actions, status and reaction

def actions(st: Store, n: Notice) -> tuple[bool, bool | None, bool]:
    """Whether an action was possible, the action under D29 (None when it was
    not possible), and the action as first written, from the receiving
    session's activity records, subagents included."""
    mine = [a for a in st.by_session.get(n.session, []) if a.kind == "activity" and a.ts > n.ts]
    if n.kind == "same_file":
        touches = [a for a in mine if a.file == n.file]
        edits = [a.ts for a in touches if a.action == "edit"]
        next_edit = edits[0] if edits else NEVER
        act = (not any(ts <= n.ts + SAME_FILE_ACTION_S for ts in edits)
               or any(a.action == "read" and a.worktree == n.other_worktree and a.ts < next_edit for a in touches))
        return True, act, act
    avoid = {a.file for o in n.listed for a in st.by_session.get(o, [])
             if a.kind == "activity" and a.action == "edit" and a.file and not a.brief and n.ts - WINDOW_S <= a.ts <= n.ts}
    if not avoid:
        return False, None, True
    act = not any(a.action == "edit" and a.file in avoid and a.ts <= n.ts + LIST_ACTION_S for a in mine)
    return True, act, act


def overlap(n: Notice, delivered_at: dict) -> bool:
    """Whether a before notice's session was delivered a notice, of any kind,
    at any time up to the end of its observation period, earlier deliveries
    included: the later of the notice's time plus 60 minutes and the end of its
    turn window. A session that has been shown a notice gives no baseline from
    then on."""
    end = max(n.ts + OBSERVED_S, n.window_end or n.ts)
    return n.period == "before" and any(t <= end for t in delivered_at.get(n.session, ()))


def judge(st: Store, n: Notice, now: float, delivered_at: dict) -> None:
    n.possible, n.action, n.action_first = actions(st, n)
    if n.subagent:
        n.status = "subagent"
    elif now - n.ts < PENDING_S:
        n.status = "pending"
    elif overlap(n, delivered_at):
        n.status = "overlap"
    elif n.window in ("no transcript", "no turn"):
        n.status = n.window
    else:
        n.status = "measured"
    n.reaction = bool(n.mention) or bool(n.action)
    n.reaction_first = bool(n.mention_first) or n.action_first


COLUMNS = ("notices", "subagent", "no transcript", "no turn", "pending", "overlap", "measured", "mention", "possible",
           "action", "reaction", "reaction_first")


def count(notices) -> dict:
    """The table's counts for a group of notices. Mention, action possible,
    action and both reactions count measured notices only."""
    c = dict.fromkeys(COLUMNS, 0)
    c["notices"] = len(notices)
    for n in notices:
        c[n.status] += 1
        if n.status == "measured":
            c["mention"] += bool(n.mention)
            c["possible"] += n.possible
            c["action"] += bool(n.action)
            c["reaction"] += n.reaction
            c["reaction_first"] += n.reaction_first
    return c


# ---------------------------------------------------------------- the measurement

def measure(db: str, projects: str, now: float) -> Result:
    st = read_store(db)
    places = Places(st, projects)
    built = as_built_rows(st)
    rules_live = min((e[1] for e in built), default=None)
    hi = rules_live if rules_live is not None else NEVER
    recomputed = (recompute_same_file(st, -NEVER, hi, places) + recompute_roster(st, hi, places)
                  + recompute_holders(st, hi, places))
    triples = {(n.session, n.file, n.listed[0]) for n in recomputed if n.kind == "same_file"}
    notices, switch_on = from_rows(st, triples)
    notices += recomputed
    notices.sort(key=lambda n: (n.ts, KINDS.index(n.kind), n.session))
    read_windows(st, notices, places)
    listed = {o for n in recomputed for o in n.listed}
    placed = (sum(not places.placed(o) for o in listed), len(listed))
    delivered_at = collections.defaultdict(list)  # session -> the times it was delivered a notice
    for e in st.events:
        if e[2] == "delivered" and e[4]:
            delivered_at[e[4]].append(e[1])
    for n in notices:
        judge(st, n, now, delivered_at)
    calls = [e[1] for e in st.events if e[2] == "observed"]
    span = (min(calls), max(calls), len(calls)) if calls else (None, None, 0)
    return Result(notices, rules_live, switch_on, recompute_check(st, rules_live), span, placed)


# ---------------------------------------------------------------- the table, the results file, the command line

PERIODS = (("before, recomputed", "before", "recomputed"), ("before, logged", "before", "logged"),
           ("before, all", "before", None), ("after", "after", None))
HEADINGS = ("Notice", "Period", "Notices", "Subagent", "No transcript", "No turn", "Pending", "Overlap", "Measured",
            "Mention", "Action possible", "Action", "Reaction", "Reaction as first written")


def _utc(ts, fmt="%Y-%m-%d %H:%M") -> str:
    return datetime.fromtimestamp(ts, timezone.utc).strftime(fmt)


def _iso(ts):
    return _utc(ts, "%Y-%m-%dT%H:%M:%SZ") if ts is not None else None


def table_rows(res: Result) -> list:
    out = []
    for kind in KINDS:
        for label, period, source in PERIODS:
            group = [n for n in res.notices if n.kind == kind and n.period == period
                     and (source is None or n.source == source)]
            out.append((kind, label, count(group)))
    return out


def mentions_by_kind(res: Result) -> dict:
    measured = [n for n in res.notices if n.status == "measured"]
    return {k: (sum(k in n.mention for n in measured), sum(k in n.mention_first for n in measured)) for k in NAME_KINDS}


def render(res: Result, now: float) -> str:
    """The printed report: counts only."""
    first, last, calls = res.span
    span = f"Store: {_utc(first, '%Y-%m-%d')} to {_utc(last, '%Y-%m-%d')}, {calls:,} hook calls." if calls \
        else "Store: no hook calls."
    live = f" As-built rules logged since {_utc(res.rules_live)} UTC." if res.rules_live is not None \
        else " As-built rules not logged yet."
    since = ", ".join(f"{k} {_utc(res.switch_on[k]) + ' UTC' if res.switch_on[k] is not None else 'not yet'}"
                      for k in KINDS)
    lines = [f"Swarm-memory notice measurement, {_utc(now)} UTC", span + live, f"Delivered since: {since}.", "",
             "| " + " | ".join(HEADINGS) + " |", "|" + "---|" * len(HEADINGS)]
    for kind, label, c in table_rows(res):
        lines.append("| " + " | ".join([kind, label] + [str(c[col]) for col in COLUMNS]) + " |")
    lines += ["", "Mentions by kind of name (D28 / as first written): "
              + ", ".join(f"{k} {a} / {b}" for k, (a, b) in mentions_by_kind(res).items())]
    placed = f" Sessions placed without a transcript: {res.placed[0]} of {res.placed[1]}."
    if res.rules_live is None:
        lines.append("Recompute check: no as-built rows yet." + placed)
    else:
        sf, ro = res.check["same_file"], res.check["roster"]
        lines.append(f"Recompute check since {_utc(res.rules_live)} UTC: same_file logged {sf[0]}, recomputed {sf[1]},"
                     f" both {sf[2]}. roster listed sessions that also count: {ro[0]} of {ro[1]}." + placed)
    return "\n".join(lines)


def results(res: Result, now: float) -> dict:
    """The results file: the printed counts, the times, the recompute check and
    one row of flags per notice. No name, path, ticket, prompt or transcript text."""
    first, last, calls = res.span
    return {"measured_at": _iso(now), "store": {"first": _iso(first), "last": _iso(last), "hook_calls": calls},
            "rules_live": _iso(res.rules_live), "switch_on": {k: _iso(v) for k, v in res.switch_on.items()},
            "counts": [{"kind": k, "period": label, **c} for k, label, c in table_rows(res)],
            "mentions_by_kind": {k: {"d28": a, "first_written": b} for k, (a, b) in mentions_by_kind(res).items()},
            "recompute_check": {"same_file": dict(zip(("logged", "recomputed", "both"), res.check["same_file"])),
                                "roster": dict(zip(("also_count", "listed"), res.check["roster"])),
                                "placed_without_transcript": dict(zip(("sessions", "listed"), res.placed))},
            "notices": [{"kind": n.kind, "period": n.period, "source": n.source, "ts": n.ts, "session": n.session,
                         "subagent": n.subagent, "window": n.window, "status": n.status,
                         "mention": sorted(n.mention), "mention_first": sorted(n.mention_first),
                         "possible": n.possible, "action": n.action, "action_first": n.action_first,
                         "reaction": n.reaction, "reaction_first": n.reaction_first} for n in res.notices]}


SAMPLE_DAYS = 7
SAMPLE_CUT = 4000  # characters kept of each prompt and each piece of assistant text


class SampleNotIgnored(Exception):
    """The sample would be in a git work tree that does not ignore it."""


def _in_a_repo(folder: str) -> bool:
    """Whether the folder or a parent holds a ``.git`` entry: a folder, or the
    file of a linked worktree. Decided without git."""
    folder = os.path.abspath(folder)
    while True:
        if os.path.lexists(os.path.join(folder, ".git")):
            return True
        parent = os.path.dirname(folder)
        if parent == folder:
            return False
        folder = parent


def _why_not_written(path: str) -> str | None:
    """Why the sample must not be written at ``path``, or None when it may be.
    A path that is a symbolic link would put the text where the link points.
    Outside any repo nothing can stage it, and git is not asked. Inside one it
    fails closed: only ``git check-ignore -q`` exiting 0 (ignored) lets it be
    written. ``main`` resolves the out folder, so the folder judged is the real
    one, and git is given the absolute path."""
    path = os.path.abspath(path)
    if os.path.islink(path):
        return "it is a symbolic link, so the text would go where the link points. Remove the link"
    if not _in_a_repo(os.path.dirname(path)):
        return None
    try:
        done = subprocess.run(["git", "-C", os.path.dirname(path), "check-ignore", "-q", path],
                              stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except FileNotFoundError:
        return "it is in a git work tree, and git was not found to ask whether it is ignored"
    except OSError as exc:
        return f"it is in a git work tree, and git could not run ({type(exc).__name__})"
    if done.returncode == 0:
        return None
    if done.returncode == 1:
        return "it is in a git work tree that does not ignore it. Ignore it in the folder's .gitignore"
    return f"it is in a git work tree, and git check-ignore exited {done.returncode}"


def write_sample(res: Result, out: str, size: int, now: float) -> str | None:
    """For the hand reading of confusion: up to ``size`` delivered notices of
    each kind from the last 7 days, the same ones for every run in one ISO week.
    It holds transcript text, so it is written only where git ignores it.
    None when there is no delivered notice to sample."""
    recent = [n for n in res.notices if n.period == "after" and n.ts >= now - SAMPLE_DAYS * 86400]
    if not recent:
        return None
    year, week, _day = datetime.fromtimestamp(now, timezone.utc).isocalendar()
    seed = f"{year}-W{week:02d}"
    lines = [f"# Swarm-memory notice sample, {_utc(now, '%Y-%m-%d')}", "",
             f"Seed {seed}: up to {size} delivered notices of each kind from the last {SAMPLE_DAYS} days."
             " This file holds transcript text. Keep it on this machine.", ""]
    for kind in KINDS:
        group = sorted((n for n in recent if n.kind == kind), key=lambda n: (n.ts, n.session))
        if len(group) > size:
            group = sorted(random.Random(seed).sample(group, size), key=lambda n: (n.ts, n.session))
        lines += [f"## {kind}", ""] + ([] if group else ["(none)", ""])
        for n in group:
            names = "; ".join(f"{k} {', '.join(sorted(n.names[k]))}" for k in NAME_KINDS if n.names[k])
            lines += [f"### {_utc(n.ts)} UTC, session {n.session}", "", f"Names: {names or '(none)'}", ""]
            if n.window != "read":
                lines += [f"({n.window})", ""]
                continue
            for r in n.records:
                if r["human"]:
                    lines.append(f"- prompt: {r['human'][:SAMPLE_CUT]}")
                for what, value in r["blocks"]:
                    lines.append(f"- assistant: {value[:SAMPLE_CUT]}" if what == "text" else f"- tool: {value}")
            lines.append("")
    path = os.path.join(out, f"sample-{_utc(now, '%Y-%m-%d')}.md")
    why = _why_not_written(path)
    if why:
        raise SampleNotIgnored(f"No sample written: {path} would hold transcript text, and {why},"
                               " or choose another --out.")
    with open(path, "w", encoding="utf-8") as fh:
        fh.write("\n".join(lines))
    return path


def parse_args(argv):
    p = argparse.ArgumentParser(prog="measure.py", description="Count how often each swarm-memory notice was"
                                " followed by a visible reaction, before and after delivery (MUD-872).")
    p.add_argument("--db", help="the observe store (default: the live store)")
    p.add_argument("--projects", default=os.path.join(os.path.expanduser("~"), ".claude", "projects"),
                   help="the folder of session transcripts")
    p.add_argument("--out", default=os.path.join(HERE, "results"), help="where the results go (ignored by git)")
    p.add_argument("--sample", type=int, metavar="N",
                   help="also write up to N delivered notices of each kind from the last 7 days for the hand reading")
    return p.parse_args(argv)


def main(argv=None, now=None) -> int:
    args = parse_args(sys.argv[1:] if argv is None else argv)
    args.out = os.path.realpath(args.out)  # the real folder, before anything is written, so git judges where it is
    now = time.time() if now is None else now
    db = store.db_path(args.db)
    if not os.path.exists(db):
        print(f"No store at {db}.", file=sys.stderr)
        return 2
    try:
        res = measure(db, args.projects, now)
    except StoreUnreadable as exc:
        print(exc, file=sys.stderr)
        return 2
    print(render(res, now))
    os.makedirs(args.out, exist_ok=True)
    ignore = os.path.join(args.out, ".gitignore")
    if not os.path.exists(ignore):
        with open(ignore, "w", encoding="utf-8") as fh:
            fh.write("*\n")
    path = os.path.join(args.out, f"measure-{_utc(now, '%Y%m%dT%H%M%SZ')}.json")
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(results(res, now), fh, indent=1, sort_keys=True)
    print(f"\nResults file: {path}")
    if args.sample is not None:
        try:
            sample = write_sample(res, args.out, args.sample, now)
        except SampleNotIgnored as exc:
            print(exc, file=sys.stderr)
            return 2
        print(f"Sample file: {sample}" if sample else "No delivered notice in the last 7 days, so no sample was written.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
