"""MUD-872 Phase 3 Slice 3: the measurement script.

Each check builds a scratch store by driving the real hooks at chosen times, in
a real git repo with two linked worktrees, and writes made-up transcripts into a
temporary projects folder. Nothing here reads the live store.
"""

import json
import os
import sqlite3
import subprocess
import sys

import pytest

from swarm_memory import observe, store

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(__file__)), "experiments", "measure"))

import measure  # noqa: E402

T = 1_800_000_000.0
MIN = 60.0
HOUR = 3600.0
LATER = T + 6 * HOUR  # a run time at which no notice of these scenarios is pending
GIT_ENV = {**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t", "GIT_COMMITTER_NAME": "t",
           "GIT_COMMITTER_EMAIL": "t@t", "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_CONFIG_SYSTEM": "/dev/null"}


def git(*args):
    subprocess.run(["git", *args], check=True, capture_output=True, env=GIT_ENV)


@pytest.fixture
def repo(tmp_path):
    """``proj`` on main, with worktrees ``alpha`` (agent/abc-101-alpha) and ``beta`` (agent/abc-102-beta)."""
    main = tmp_path / "proj"
    git("init", "-q", "-b", "main", str(main))
    (main / "src").mkdir()
    for name in ("app.py", "util.py"):
        (main / "src" / name).write_text("x = 1\n")
    (main / "README.md").write_text("hello\n")
    git("-C", str(main), "add", ".")
    git("-C", str(main), "commit", "-q", "-m", "init")
    for name, branch in (("alpha", "agent/abc-101-alpha"), ("beta", "agent/abc-102-beta")):
        git("-C", str(main), "worktree", "add", "-q", "-b", branch, str(main / ".worktrees" / name))
    return main


@pytest.fixture
def alpha(repo):
    return repo / ".worktrees" / "alpha"


@pytest.fixture
def beta(repo):
    return repo / ".worktrees" / "beta"


@pytest.fixture
def db(tmp_path):
    state = tmp_path / "state"
    state.mkdir()
    (state / "config.json").write_text('{"ticket_keys": ["ABC"]}')
    return str(state / "observe.sqlite3")


@pytest.fixture
def projects(tmp_path):
    path = tmp_path / "projects"
    path.mkdir()
    return path


def hook(db, event, sid, cwd, ts, confirm=True, **fields):
    """One hook call as hook.py makes it: the call, then the confirm step for a
    notice it offers, unless ``confirm`` is False (a write that failed)."""
    payload = {"hook_event_name": event, "session_id": sid, "cwd": str(cwd), "transcript_path": "/dev/null", **fields}
    delivery = observe.run(json.dumps(payload), db_arg=db, ts=ts)
    if delivery is not None and confirm:
        observe.confirm(delivery)


def start(db, sid, cwd, ts, **kw):
    hook(db, "SessionStart", sid, cwd, ts, source="startup", **kw)


def prompt(db, sid, cwd, ts, text, **kw):
    hook(db, "UserPromptSubmit", sid, cwd, ts, prompt=text, **kw)


def tool(db, sid, cwd, ts, name, tool_input, tuid, **kw):
    hook(db, "PostToolUse", sid, cwd, ts, tool_name=name, tool_input=tool_input, tool_use_id=tuid,
         tool_response={}, **kw)


def edit(db, sid, cwd, ts, path, tuid, **kw):
    tool(db, sid, cwd, ts, "Edit", {"file_path": str(path), "old_string": "x", "new_string": "y"}, tuid, **kw)


def read(db, sid, cwd, ts, path, tuid, **kw):
    tool(db, sid, cwd, ts, "Read", {"file_path": str(path)}, tuid, **kw)


def end(db, sid, cwd, ts):
    hook(db, "SessionEnd", sid, cwd, ts, reason="other")


def switch_on(db, *names):
    with open(os.path.join(os.path.dirname(db), "config.json"), "w") as fh:
        json.dump({"ticket_keys": ["ABC"], "deliver": {n: True for n in names}}, fh)


def q(db, sql, args=()):
    con = sqlite3.connect(db)
    try:
        return con.execute(sql, args).fetchall()
    finally:
        con.close()


def write(db, sql, args=()):
    con = sqlite3.connect(db)
    try:
        con.execute(sql, args)
        con.commit()
    finally:
        con.close()


def old_row(db, ts, sid, moment, records, detail):
    """A would_deliver row in a shape the hooks logged before the as-built rules."""
    con = store.connect(db)
    try:
        store.log_event(con, "would_deliver", ts, session_id=sid, moment=moment, records=records, detail=detail)
    finally:
        con.close()


def rid(db, sid):
    return q(db, "SELECT id FROM record WHERE kind = 'session' AND session_id = ?", (sid,))[0][0]


def run(db, projects, now=LATER):
    return measure.measure(db, str(projects), now=now)


def pick(res, **want):
    return [n for n in res.notices if all(getattr(n, k) == v for k, v in want.items())]


NAMES_ALPHA = {"worktree": {"alpha"}, "branch": {"agent/abc-101-alpha"}, "ticket": {"ABC-101"}, "file": {"src/app.py"}}


class TestNoticesFromTheStore:
    def test_a_delivered_same_file_notice_is_one_after_notice_with_its_names(self, db, alpha, beta, projects):
        switch_on(db, "same_file")
        edit(db, "s1", alpha, T, alpha / "src" / "app.py", "t1")
        read(db, "s2", beta, T + 2 * MIN, beta / "src" / "app.py", "t2")
        (n,) = pick(run(db, projects), kind="same_file")
        assert (n.period, n.source, n.session, n.ts) == ("after", "delivered", "s2", T + 2 * MIN)
        assert n.names == NAMES_ALPHA

    def test_a_same_file_notice_delivered_at_a_later_read_takes_its_names_from_the_logged_row(
            self, db, alpha, beta, projects):
        """The retry rebuilt the text with the branch s1 moved to, but the
        names come from the row that logged the pair."""
        edit(db, "s1", alpha, T, alpha / "src" / "app.py", "t1")
        read(db, "s2", beta, T + 2 * MIN, beta / "src" / "app.py", "t2")
        git("-C", str(alpha), "checkout", "-q", "-b", "agent/abc-103-gamma")
        tool(db, "s1", alpha, T + 2.5 * MIN, "Bash", {"command": "ls"}, "t3")
        switch_on(db, "same_file")
        read(db, "s2", beta, T + 3 * MIN, beta / "src" / "app.py", "t4")
        (n,) = pick(run(db, projects), kind="same_file", period="after")
        assert (n.source, n.ts) == ("delivered", T + 3 * MIN)
        assert n.names["branch"] == {"agent/abc-101-alpha"} and n.names["ticket"] == {"ABC-101"}

    def test_with_every_switch_off_the_as_built_rows_are_before_logged_notices(self, db, alpha, beta, projects):
        edit(db, "s1", alpha, T, alpha / "src" / "app.py", "t1")
        start(db, "s2", beta, T + MIN)
        prompt(db, "s2", beta, T + 2 * MIN, "Pick up ABC-101 in src/app.py")
        read(db, "s2", beta, T + 3 * MIN, beta / "src" / "app.py", "t2")
        got = sorted((n.kind, n.period, n.source, n.ts) for n in run(db, projects).notices)
        assert got == [("holders", "before", "logged", T + 2 * MIN), ("roster", "before", "logged", T + MIN),
                       ("same_file", "before", "logged", T + 3 * MIN)]

    def test_a_row_at_or_after_the_switch_on_time_that_was_not_delivered_is_in_neither_period(
            self, db, alpha, beta, projects):
        switch_on(db, "roster")
        start(db, "s1", alpha, T)
        start(db, "s2", beta, T + MIN)
        start(db, "s3", beta, T + 2 * MIN, confirm=False)
        assert [(n.session, n.period, n.source) for n in pick(run(db, projects), kind="roster")] == [
            ("s2", "after", "delivered")]

    def test_one_kind_switched_on_leaves_the_other_kinds_rows_in_before(self, db, alpha, beta, projects):
        switch_on(db, "roster")
        edit(db, "s1", alpha, T, alpha / "src" / "app.py", "t1")
        start(db, "s2", beta, T + MIN)
        prompt(db, "s2", beta, T + 2 * MIN, "Fix ABC-101")
        assert {(n.kind, n.period, n.source) for n in run(db, projects).notices} == {
            ("roster", "after", "delivered"), ("holders", "before", "logged")}

    def test_an_old_shape_row_is_never_counted_as_it_is(self, db, alpha, beta, projects):
        start(db, "s1", alpha, T)
        edit(db, "s1", alpha, T + MIN, alpha / "src" / "app.py", "t1")
        start(db, "s2", beta, T + 2 * MIN)
        prompt(db, "s2", beta, T + 3 * MIN, "Fix ABC-101")
        write(db, "DELETE FROM event WHERE kind = 'would_deliver'")
        s1 = rid(db, "s1")
        edit_id = q(db, "SELECT id FROM record WHERE tool_use_id = 't1'")[0][0]
        old_row(db, T + 2 * MIN, "s2", "session_start", [s1], {"repo": "proj", "source": "startup"})
        old_row(db, T + 3 * MIN, "s2", "first_prompt", [s1], {"tickets": ["ABC-101"], "files": []})
        old_row(db, T + 4 * MIN, "s2", "same_file_edit", [edit_id], {"repo": "proj", "file": "src/app.py"})
        assert [n for n in run(db, projects).notices if n.source == "logged"] == []
