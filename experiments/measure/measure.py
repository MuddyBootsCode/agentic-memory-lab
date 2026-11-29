#!/usr/bin/env python3
"""Phase 3 measurement (MUD-872, MUD-865 "Measurement", D22, D27).

One read-only script that counts, for each of the three notices, how often a
notice was followed by a visible reaction, before and after delivery.

The store is never opened: the script copies it and its WAL to a temporary
folder and reads the copy, so the store's bytes and locks are untouched.

Kinds and sources

* ``roster`` is the ``session_start`` moment, ``holders`` the ``first_prompt``
  and ``brief_file`` moments, ``same_file`` the ``same_file`` moment.
* After: every ``delivered`` event. Its names come from the ``would_deliver``
  row it belongs to: for ``same_file`` the row whose dedupe key is the
  delivered row's without ``delivered|``, otherwise the row with the same
  session, moment and time.
* A kind's switch-on time is the time of its first ``delivered`` row, or never.
* Before, logged: ``would_deliver`` rows in the as-built shape (moment
  ``same_file``, or a roster or holders row whose detail has ``sessions``)
  earlier than the kind's switch-on time.
* The rules-live time is the time of the earliest as-built row of any kind.
* Before, recomputed: for hook calls earlier than the rules-live time, what the
  as-built rules would have logged. Old-shape rows are never counted as they
  are. A same-file notice counts once per receiving session, file and other
  session: a logged row whose triple the recompute produced is dropped.
* Rows at or after a kind's switch-on time that were not delivered belong to
  neither period.
"""

from __future__ import annotations

import collections
import json
import os
import shutil
import sqlite3
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
sys.path.insert(0, os.path.join(ROOT, "src"))

from swarm_memory import rules  # noqa: E402

KINDS = ("roster", "holders", "same_file")
MOMENT_KIND = {"session_start": "roster", "first_prompt": "holders", "brief_file": "holders", "same_file": "same_file"}
NAME_KINDS = ("worktree", "branch", "ticket", "file")


def _names() -> dict:
    return {k: set() for k in NAME_KINDS}


def _add(names: dict, kind: str, values) -> None:
    for v in values if isinstance(values, (list, tuple, set)) else [values]:
        if isinstance(v, str) and v:
            names[kind].add(v)


class Notice:
    """One notice: its kind, period, source, time, receiving session, whether a
    subagent's call triggered it, the listed other sessions and the names it
    shows. ``asked`` holds what a holders prompt or brief named. ``file`` and
    ``other_worktree`` are a same-file notice's file key and the worktree of
    the other session's edit."""

    def __init__(self, kind, period, source, ts, session, subagent, listed, names, repo=None, asked=(),
                 file=None, other_worktree=None):
        self.kind, self.period, self.source, self.ts, self.session = kind, period, source, ts, session
        self.subagent, self.listed, self.names, self.repo = subagent, list(listed), names, repo
        self.asked, self.file, self.other_worktree = set(asked), file, other_worktree

    def __repr__(self):
        return f"Notice({self.kind}, {self.period}, {self.source}, {self.ts}, {self.session})"


class Result:
    def __init__(self, notices, rules_live, switch_on):
        self.notices, self.rules_live, self.switch_on = notices, rules_live, switch_on


# ---------------------------------------------------------------- the store, read from a copy

def snapshot(db: str) -> tuple[sqlite3.Connection, str]:
    """A connection to a private copy of the store and its WAL. The store
    itself is never opened. A hook writing during the copy can only be missed."""
    folder = tempfile.mkdtemp(prefix="swarm-measure-")
    copy = os.path.join(folder, "store.sqlite3")
    for suffix in ("", "-wal"):
        if os.path.exists(db + suffix):
            shutil.copyfile(db + suffix, copy + suffix)
    return sqlite3.connect(copy), folder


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

    def session_of(self, record_id) -> str | None:
        r = self.records.get(record_id)
        return r[4] if r else None

    def link(self, record_id, typ) -> str | None:
        found = [key for t, key, _ts in self.links.get(record_id, ()) if t == typ]
        return found[0] if found else None


# ---------------------------------------------------------------- notices from the rows

def _as_built(moment, detail) -> bool:
    return moment == "same_file" or (moment in MOMENT_KIND and isinstance(detail.get("sessions"), list))


def _detail_names(moment, detail) -> dict:
    names = _names()
    if moment == "same_file":
        other = detail.get("other") or {}
        _add(names, "worktree", other.get("worktree"))
        _add(names, "branch", other.get("branch"))
        _add(names, "ticket", other.get("tickets") or [])
        _add(names, "file", detail.get("file"))
    else:
        for shown in detail.get("sessions") or []:
            if isinstance(shown, dict):
                _add(names, "worktree", shown.get("worktree"))
                _add(names, "branch", shown.get("branch"))
                _add(names, "ticket", shown.get("tickets") or [])
                _add(names, "file", shown.get("files") or [])
    return names


def _triple(dedupe) -> tuple | None:
    """``(session, file key, other session)`` from a same-file row's dedupe key."""
    if not isinstance(dedupe, str) or not dedupe.startswith("same_file|"):
        return None
    head, _, other = dedupe.rpartition("|")
    _, _, rest = head.partition("|")
    sid, _, fk = rest.partition("|")
    return sid, fk, other


def _from_row(st: Store, kind, period, source, ts, sid, agent, moment, records, detail) -> Notice:
    listed = list(dict.fromkeys(s for s in (st.session_of(r) for r in records) if s and s != sid))
    file = other_worktree = None
    if moment == "same_file" and records:
        file, other_worktree = st.link(records[0], "file"), st.link(records[0], "worktree")
    asked = set(detail.get("tickets") or []) | set(detail.get("files") or []) if kind == "holders" else ()
    return Notice(kind, period, source, ts, sid, agent is not None, listed, _detail_names(moment, detail),
                  repo=file.rsplit("::", 1)[0] if file else None, asked=asked, file=file, other_worktree=other_worktree)


def from_rows(st: Store, recomputed_triples=frozenset()) -> tuple[list, float | None, dict]:
    """The after and before-logged notices, the rules-live time and each kind's switch-on time."""
    would = [e for e in st.events if e[2] == "would_deliver"]
    delivered = [e for e in st.events if e[2] == "delivered"]
    switch_on = {k: None for k in KINDS}
    for _eid, ts, _k, _h, _sid, _agent, moment, *_ in delivered:
        kind = MOMENT_KIND.get(moment)
        if kind and switch_on[kind] is None:
            switch_on[kind] = ts
    built = [e for e in would if _as_built(e[6], e[9])]
    rules_live = min((e[1] for e in built), default=None)
    by_dedupe = {e[8]: e for e in would if e[8]}
    by_call = {(e[4], e[6], e[1]): e for e in would}
    out = []
    for _eid, ts, _k, _h, sid, agent, moment, records, dedupe, _detail in delivered:
        kind = MOMENT_KIND.get(moment)
        if kind is None:
            continue
        row = by_dedupe.get(dedupe[len("delivered|"):]) if dedupe and dedupe.startswith("delivered|") else None
        row = row or by_call.get((sid, moment, ts))
        detail = row[9] if row else {}
        out.append(_from_row(st, kind, "after", "delivered", ts, sid, agent, moment, records, detail))
    for _eid, ts, _k, _h, sid, agent, moment, records, dedupe, detail in built:
        kind = MOMENT_KIND[moment]
        if switch_on[kind] is not None and ts >= switch_on[kind]:
            continue
        if kind == "same_file" and _triple(dedupe) in recomputed_triples:
            continue
        out.append(_from_row(st, kind, "before", "logged", ts, sid, agent, moment, records, detail))
    return out, rules_live, switch_on


def measure(db: str, projects: str, now: float) -> Result:
    con, folder = snapshot(db)
    try:
        st = Store(con)
    finally:
        con.close()
        shutil.rmtree(folder, ignore_errors=True)
    notices, rules_live, switch_on = from_rows(st)
    notices.sort(key=lambda n: (n.ts, KINDS.index(n.kind), n.session))
    return Result(notices, rules_live, switch_on)


if __name__ == "__main__":  # pragma: no cover - the command line comes with Task 5
    raise SystemExit(0)
