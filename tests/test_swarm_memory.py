"""MUD-850 Phase 2: the observe-and-log hooks in ``src/swarm_memory``.

Each rule that decides what is stored or what would have been delivered is
pinned on a small case, against a real git repo with two linked worktrees.
"""

import io
import json
import os
import re
import sqlite3
import stat
import subprocess
import sys
import time

import pytest

from swarm_memory import hook as hook_entry
from swarm_memory import notice, observe, report, rules, store

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(__file__)), "experiments", "replay"))

import replay  # noqa: E402

T = 1_800_000_000.0
MIN = 60.0
GIT_ENV = {**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t", "GIT_COMMITTER_NAME": "t",
           "GIT_COMMITTER_EMAIL": "t@t", "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_CONFIG_SYSTEM": "/dev/null"}


def git(*args):
    subprocess.run(["git", *args], check=True, capture_output=True, env=GIT_ENV)


@pytest.fixture
def repo(tmp_path):
    """``proj`` on main, with worktrees ``a`` (branch agent/abc-101-a) and ``b`` (agent/abc-102-b)."""
    main = tmp_path / "proj"
    git("init", "-q", "-b", "main", str(main))
    (main / "src").mkdir()
    (main / "src" / "app.py").write_text("x = 1\n")
    (main / "README.md").write_text("hello\n")
    (main / "scripts").mkdir()
    (main / "scripts" / "run.sh").write_text("echo run\n")
    git("-C", str(main), "add", ".")
    git("-C", str(main), "commit", "-q", "-m", "init")
    git("-C", str(main), "worktree", "add", "-q", "-b", "agent/abc-101-a", str(main / ".worktrees" / "a"))
    git("-C", str(main), "worktree", "add", "-q", "-b", "agent/abc-102-b", str(main / ".worktrees" / "b"))
    return main


@pytest.fixture
def db(tmp_path):
    """A store path whose ``config.json`` sets the made-up ticket prefix ABC."""
    state = tmp_path / "state"
    state.mkdir()
    (state / "config.json").write_text('{"ticket_keys": ["ABC"]}')
    return str(state / "observe.sqlite3")


def wt(repo, name):
    return repo / ".worktrees" / name


def run_hook(db, payload, ts):
    """One hook call as hook.py makes it: the call, then the confirm step for a
    notice it offers. Returns the JSON the hook would print, or None."""
    delivery = observe.run(json.dumps(payload), db_arg=db, ts=ts)
    if delivery is None:
        return None
    observe.confirm(delivery)
    return delivery.out


def fire(db, event, sid, cwd, ts, **fields):
    payload = {"hook_event_name": event, "session_id": sid, "cwd": str(cwd), "transcript_path": "/dev/null", **fields}
    run_hook(db, payload, ts)


def start(db, sid, cwd, ts, source="startup"):
    fire(db, "SessionStart", sid, cwd, ts, source=source)


def tool_ok(db, sid, cwd, ts, tool, tool_input, tuid, **extra):
    fire(db, "PostToolUse", sid, cwd, ts, tool_name=tool, tool_input=tool_input, tool_use_id=tuid,
         **{"tool_response": {}, **extra})


def tool_fail(db, sid, cwd, ts, tool, tool_input, error, tuid, **extra):
    fire(db, "PostToolUseFailure", sid, cwd, ts, tool_name=tool, tool_input=tool_input, tool_use_id=tuid,
         error=error, is_interrupt=extra.pop("is_interrupt", False), **extra)


def edit(db, sid, cwd, ts, path, tuid):
    tool_ok(db, sid, cwd, ts, "Edit", {"file_path": str(path), "old_string": "x", "new_string": "y"}, tuid)


def q(db, sql, args=()):
    con = sqlite3.connect(db)
    try:
        return con.execute(sql, args).fetchall()
    finally:
        con.close()


def links(db, record_id, typ):
    return sorted(k for (k,) in q(db, "SELECT key FROM link WHERE record_id = ? AND type = ?", (record_id, typ)))


def session_record(db, sid):
    return q(db, "SELECT id, info, status FROM record WHERE kind = 'session' AND session_id = ?", (sid,))[0]


def version_1_store(db, texts):
    """A store at schema version 1 whose failures hold each text as a head and
    a signature. Closing the only connection folds the WAL into the file, so
    the text lands in the file's pages."""
    con = sqlite3.connect(db, isolation_level=None)
    con.execute("PRAGMA journal_mode=WAL")
    con.executescript(store.SCHEMA)
    con.execute("PRAGMA user_version=1")
    for n, text in enumerate(texts, 1):
        con.execute("INSERT INTO record (id, kind, ts, session_id, tool, action, status, tool_use_id, info)"
                    " VALUES (?, 'failure', ?, 's1', 'Bash', 'command or tool failure', 'open', ?, ?)",
                    (n, T, f"t{n}", json.dumps({"head": text, "sig": text.lower(), "exit": 1, "program": "x"})))
        con.execute("INSERT INTO link VALUES (?, 'signature', ?, ?)", (n, text.lower(), T))
    con.close()


def raw_bytes(db):
    """The store's database file, WAL and shm as bytes, lower-cased."""
    return b"".join(open(db + s, "rb").read() for s in ("", "-wal", "-shm") if os.path.exists(db + s)).lower()


def delivered(db, moment=None):
    sql = "SELECT session_id, moment, records, detail FROM event WHERE kind = 'would_deliver'"
    rows = q(db, sql + (" AND moment = ?" if moment else "") + " ORDER BY id", (moment,) if moment else ())
    return [(s, m, json.loads(r), json.loads(d) if d else None) for s, m, r, d in rows]


def switch_on(db, *names):
    """Turn notices on in the config beside the store, keeping the ticket prefix."""
    with open(os.path.join(os.path.dirname(db), "config.json"), "w") as fh:
        json.dump({"ticket_keys": ["ABC"], "deliver": {n: True for n in names}}, fh)


def said(db, event, sid, cwd, ts, **fields):
    """The notice text the hook hands back for this event, or None. Both steps
    run, as in the hook: the call, then the confirm step."""
    payload = {"hook_event_name": event, "session_id": sid, "cwd": str(cwd), "transcript_path": "/dev/null", **fields}
    out = run_hook(db, payload, ts)
    if out is None:
        return None
    body = json.loads(out)
    text = body["hookSpecificOutput"]["additionalContext"]
    assert body == {"hookSpecificOutput": {"hookEventName": event, "additionalContext": text}}
    return text


def sent(db):
    """The delivered events: moment, records, dedupe key and detail."""
    rows = q(db, "SELECT session_id, moment, records, dedupe, detail FROM event WHERE kind = 'delivered' ORDER BY id")
    return [(s, m, json.loads(r) if r else None, k, json.loads(d) if d else None) for s, m, r, k, d in rows]


class TestLocate:
    def test_the_main_checkout_and_its_worktrees_share_one_repo_key(self, repo):
        keys = {rules.locate(str(p / "src" / "app.py"))[0] for p in (repo, wt(repo, "a"), wt(repo, "b"))}
        assert keys == {os.path.realpath(repo / ".git")}

    def test_a_file_has_the_same_repo_relative_path_in_every_worktree(self, repo):
        rels = {rules.file_location(str(p / "src" / "app.py"))[3] for p in (repo, wt(repo, "a"))}
        assert rels == {"src/app.py"}

    def test_each_worktree_is_its_own_checkout(self, repo):
        assert rules.file_location(str(wt(repo, "a") / "README.md"))[2] == os.path.realpath(wt(repo, "a"))
        assert rules.file_location(str(repo / "README.md"))[2] == os.path.realpath(repo)

    def test_the_branch_and_its_ticket_come_from_the_checkouts_head(self, repo):
        loc = rules.locate(str(wt(repo, "a")))
        assert rules.branch(loc[3]) == "agent/abc-101-a"
        assert rules.branch_ticket(rules.branch(loc[3]), ("ABC",)) == "ABC-101"
        assert rules.branch_ticket("main", ("ABC",)) is None
        assert rules.branch_ticket(rules.branch(loc[3])) is None

    def test_paths_outside_a_repo_or_inside_dot_git_are_not_repo_files(self, repo, tmp_path):
        (tmp_path / "loose.txt").write_text("x")
        assert rules.file_location(str(tmp_path / "loose.txt")) is None
        assert rules.file_location(str(repo / ".git" / "HEAD")) is None


class TestTicketKeys:
    """Ticket prefixes are a local setting beside the store, never part of the repo."""

    def test_prefixes_come_from_the_config_beside_the_store(self, tmp_path):
        store_path = str(tmp_path / "observe.sqlite3")
        assert store.ticket_keys(store_path) == ()
        (tmp_path / "config.json").write_text('{"ticket_keys": ["ABC", "not a key", "abc", "XYZ", "ABC"]}')
        assert store.ticket_keys(store_path) == ("ABC", "XYZ")
        (tmp_path / "config.json").write_text("not json")
        assert store.ticket_keys(store_path) == ()

    def test_the_prefix_rule_matches_the_replay(self):
        for keys in (["ABC", "xy", "X1", "TOOLONGPREFIX1", "A-B"], "ABC, XYZ", None, 7):
            assert rules.parse_ticket_keys(keys) == replay.parse_ticket_keys(keys)

    def test_with_no_prefixes_configured_nothing_names_a_ticket(self, tmp_path, repo):
        bare = str(tmp_path / "bare" / "observe.sqlite3")
        start(bare, "s1", wt(repo, "a"), T)
        fire(bare, "UserPromptSubmit", "s1", wt(repo, "a"), T + 1, prompt="Work on ABC-7")
        rid, info, _ = session_record(bare, "s1")
        assert links(bare, rid, "ticket") == [] and "ticket_from" not in json.loads(info)


class TestSwitches:
    """MUD-865 D26: each notice has its own switch beside the store, off unless it is true."""

    def test_a_notice_is_on_only_when_its_switch_is_true(self, tmp_path):
        store_path = str(tmp_path / "observe.sqlite3")
        cfg = tmp_path / "config.json"
        assert store.deliver(store_path) == frozenset()
        cfg.write_text('{"ticket_keys": ["ABC"]}')
        assert store.deliver(store_path) == frozenset()
        cfg.write_text('{"deliver": {"roster": true, "holders": false, "same_file": "yes", "other": true}}')
        assert store.deliver(store_path) == frozenset({"roster"})
        cfg.write_text('{"deliver": {"roster": true, "holders": true, "same_file": true}}')
        assert store.deliver(store_path) == frozenset({"roster", "holders", "same_file"})
        for bad in ('{"deliver": true}', '{"deliver": ["roster"]}', "not json", "[]"):
            cfg.write_text(bad)
            assert store.deliver(store_path) == frozenset(), bad


class TestReplayParity:
    """The hook's copies of the replay rules must give the replay's answers."""

    ERRORS = [
        "Exit code 1\nls: /tmp/x/y: No such file or directory",
        "Exit code 1\nTraceback (most recent call last):\n  File \"a.py\", line 3\nModuleNotFoundError: No module named 'foo'",
        "Exit code 1\n(eval):3: ===== not found",
        "Exit code 128\nfatal: not a git repository (or any of the parent directories): .git",
        "Exit code 1\nError: Cannot find module 'express'",
        "Exit code 2\nmake: *** [build] Error 2",
        "Permission for this action was denied",
        "Exit code 1\nerror: login failed password" + "=hunterpw for user app",
    ]
    def test_signatures_and_kinds_match_the_replay(self):
        for text in self.ERRORS:
            assert rules.failure_signature(text) == replay.failure_signature(text), text
            assert rules.failure_kind(text) == replay.failure_kind(text), text

    def test_path_tokens_are_cleaned_like_the_replay(self):
        """Both copies find the paths a prompt or brief names with one token
        cleaner. Regression: it stripped a leading dot, so ``./x`` became ``/x``
        and ``.env`` became ``env`` (fixed in both copies)."""
        for tok in ("./x/y.py", "../y.py", ".env", "src/a.py.", "`src/a.py`", "src/a.py:12", "src/a.py#L3-L9"):
            assert rules._clean_token(tok) == replay._clean_token(tok), tok
        assert replay._clean_token("./x/y.py") == "x/y.py" and rules._clean_token(".env") == ".env"


class TestNamedFiles:
    """Existing files a prompt or a brief names."""

    def test_relative_absolute_dot_relative_and_dotfile_paths_count(self, repo):
        (repo / ".env.sample").write_text("A=1\n")
        cwd = str(wt(repo, "a"))
        found = rules.named_files(f"see ./README.md, ../../.env.sample, missing.txt and {repo}/src/app.py.", [cwd])
        assert found == [os.path.join(cwd, "README.md"), str(repo / ".env.sample"), str(repo / "src" / "app.py")]


class TestActivity:
    def test_file_tools_record_edits_apart_from_reads(self, db, repo):
        a = wt(repo, "a")
        edit(db, "s1", a, T, a / "src" / "app.py", "t1")
        tool_ok(db, "s1", a, T + 1, "Read", {"file_path": str(a / "README.md")}, "t2")
        rows = q(db, "SELECT id, tool, action FROM record WHERE kind = 'activity' ORDER BY id")
        assert [(t, act) for _, t, act in rows] == [("Edit", "edit"), ("Read", "read")]
        key = os.path.realpath(repo / ".git")
        assert links(db, rows[0][0], "file") == [f"{key}::src/app.py"]
        assert links(db, rows[0][0], "repo") == [key]
        assert links(db, rows[0][0], "worktree") == [os.path.realpath(a)]

    def test_a_shell_command_adds_no_activity_whatever_it_names(self, db, repo):
        """What a command touched cannot be told from its text, so the hook
        does not read it (D18 reversed)."""
        tool_ok(db, "s1", repo, T, "Bash", {"command": "grep -n x src/app.py README.md"}, "t1")
        assert q(db, "SELECT count(*) FROM record WHERE kind = 'activity'") == [(0,)]
        assert sorted(t for (t,) in q(db, "SELECT type FROM link")) == ["repo", "session", "worktree"]

    def test_calls_that_touch_no_repo_file_write_no_activity(self, db, repo, tmp_path):
        tool_ok(db, "s1", repo, T, "Bash", {"command": "echo hello"}, "t1")
        (tmp_path / "loose.txt").write_text("x")
        tool_ok(db, "s1", repo, T, "Read", {"file_path": str(tmp_path / "loose.txt")}, "t2")
        tool_ok(db, "s1", repo, T, "Grep", {"pattern": "x", "path": str(repo)}, "t3")
        assert q(db, "SELECT count(*) FROM record WHERE kind = 'activity'") == [(0,)]
        assert q(db, "SELECT count(*) FROM event WHERE kind = 'observed'") == [(3,)]

    def test_a_tool_call_is_recorded_once(self, db, repo):
        edit(db, "s1", repo, T, repo / "src" / "app.py", "t1")
        edit(db, "s1", repo, T + 1, repo / "src" / "app.py", "t1")
        assert q(db, "SELECT count(*) FROM record WHERE kind = 'activity'") == [(1,)]

    def test_a_subagent_call_keeps_the_subagent_id_under_its_session(self, db, repo):
        tool_ok(db, "s1", repo, T, "Read", {"file_path": str(repo / "README.md")}, "t1", agent_id="ag1",
                agent_type="Explore")
        assert q(db, "SELECT session_id, agent_id FROM record WHERE kind = 'activity'") == [("s1", "ag1")]


class TestSession:
    def test_session_start_records_repo_worktree_branch_and_ticket(self, db, repo):
        start(db, "s1", wt(repo, "a"), T)
        rid, info, status = session_record(db, "s1")
        assert json.loads(info) == {"branch": "agent/abc-101-a", "ticket_from": "branch", "at": {
            "worktree": os.path.realpath(wt(repo, "a")), "branch": "agent/abc-101-a", "since": T}} and status == "active"
        assert links(db, rid, "ticket") == ["ABC-101"]
        assert links(db, rid, "ticket_in") == [os.path.realpath(repo / ".git") + "::ABC-101"]
        assert links(db, rid, "repo") == [os.path.realpath(repo / ".git")]
        assert links(db, rid, "worktree") == [os.path.realpath(wt(repo, "a"))]

    def test_without_a_branch_ticket_the_first_prompt_supplies_it(self, db, repo):
        start(db, "s1", repo, T)
        fire(db, "UserPromptSubmit", "s1", repo, T + 1, prompt="Work on ABC-77 next, not abc-5")
        fire(db, "UserPromptSubmit", "s1", repo, T + 2, prompt="Also ABC-78")
        rid, info, _ = session_record(db, "s1")
        assert links(db, rid, "ticket") == ["ABC-77"]
        assert json.loads(info)["ticket_from"] == "prompt"

    def test_a_session_first_seen_after_it_started_is_still_recorded(self, db, repo):
        edit(db, "s1", wt(repo, "b"), T, wt(repo, "b") / "README.md", "t1")
        rid, info, _ = session_record(db, "s1")
        assert json.loads(info)["branch"] == "agent/abc-102-b"
        assert links(db, rid, "ticket") == ["ABC-102"]

    def test_a_session_outside_any_repo_records_the_repos_it_touches_apart(self, db, repo, tmp_path):
        """A lead often runs from ~/Projects and edits repos by absolute path. Its
        activity goes under the file's repo, and the session gets touched_repo,
        never a repo of its own, yet still shows in that repo's roster."""
        outside = tmp_path / "projects"
        outside.mkdir()
        key = os.path.realpath(repo / ".git")
        start(db, "lead", outside, T)
        edit(db, "lead", outside, T + 1, repo / "src" / "app.py", "t1")
        rid, _, _ = session_record(db, "lead")
        assert (links(db, rid, "repo"), links(db, rid, "worktree"), links(db, rid, "touched_repo")) == ([], [], [key])
        (arid,), = q(db, "SELECT id FROM record WHERE kind = 'activity'")
        assert links(db, arid, "repo") == [key]
        start(db, "w1", wt(repo, "a"), T + MIN)
        edit(db, "w1", wt(repo, "a"), T + 2 * MIN, wt(repo, "a") / "README.md", "t2")
        assert links(db, session_record(db, "w1")[0], "touched_repo") == []
        (sid, _, records, _), = delivered(db, "session_start")
        assert (sid, records) == ("w1", [rid])

    def test_only_a_session_start_brings_an_ended_session_back(self, db, repo):
        """Review finding: a duplicate tool event after SessionEnd set the
        session active again, putting an ended worker back in the roster."""
        start(db, "s1", repo, T)
        tool_ok(db, "s1", repo, T + 1, "Bash", {"command": "cat README.md"}, "t1")
        fire(db, "SessionEnd", "s1", repo, T + 2, reason="other")
        tool_ok(db, "s1", repo, T + 3, "Bash", {"command": "cat README.md"}, "t1")
        tool_ok(db, "s1", repo, T + 4, "Bash", {"command": "cat src/app.py"}, "t2")
        assert q(db, "SELECT status, ts_end FROM record WHERE kind = 'session'") == [("ended", T + 2)]
        start(db, "s1", repo, T + 5, source="resume")
        assert q(db, "SELECT status, ts_end FROM record WHERE kind = 'session'") == [("active", T + 5)]

    def test_session_end_marks_the_session_ended(self, db, repo):
        start(db, "s1", repo, T)
        fire(db, "SessionEnd", "s1", repo, T + 5, reason="other")
        assert q(db, "SELECT status, ts_end FROM record WHERE kind = 'session'") == [("ended", T + 5)]


class TestFailures:
    def test_a_failure_keeps_only_exit_kind_and_a_keyed_signature_hash(self, db, repo):
        cmd = "psql postgresql://app" + ":hunter2pw@db.internal/main -c 'select 1'"
        err = "Exit code 2\npsql: error: connection to server failed: password" + "=hunter2pw for user app"
        tool_fail(db, "s1", repo, T, "Bash", {"command": cmd}, err, "t1")
        (rid, action, status, ts_end, info), = q(
            db, "SELECT id, action, status, ts_end, info FROM record WHERE kind = 'failure'")
        with open(store.key_path(db), "rb") as fh:
            expected = store.signature_hash(fh.read(), replay.failure_signature(err))
        assert action == "command or tool failure" and status is None and ts_end is None
        assert json.loads(info) == {"exit": 2, "sig_hash": expected}
        assert links(db, rid, "signature") == [expected]
        assert sorted(t for (t,) in q(db, "SELECT type FROM link WHERE record_id = ?", (rid,))) == [
            "repo", "session", "signature", "worktree"]

    def test_the_same_failure_in_another_session_links_to_the_same_signature(self, db, repo):
        """The exact part kept when recovery matching was removed: the same
        error seen again elsewhere is found through its signature."""
        err = "Exit code 2\nmake: *** [build] Error 2"
        tool_fail(db, "s1", wt(repo, "a"), T, "Bash", {"command": "make build"}, err, "t1")
        tool_fail(db, "s2", wt(repo, "b"), T + MIN, "Bash", {"command": "make build -j4"}, err, "t2")
        tool_fail(db, "s2", wt(repo, "b"), T + 2 * MIN, "Bash", {"command": "make lint"},
                  "Exit code 1\nlint: 3 problems found", "t3")
        rows = q(db, "SELECT l.key, r.session_id FROM link l JOIN record r ON r.id = l.record_id"
                     " WHERE l.type = 'signature' ORDER BY r.id")
        assert rows[0][0] == rows[1][0] != rows[2][0]
        assert [sid for _, sid in rows[:2]] == ["s1", "s2"]

    def test_a_later_success_changes_no_failure(self, db, repo):
        tool_fail(db, "s1", repo, T, "Bash", {"command": "make build"}, "Exit code 2\nmake: *** [build] Error 2", "t1")
        before = q(db, "SELECT * FROM record WHERE kind = 'failure'")
        tool_ok(db, "s1", repo, T + 30, "Bash", {"command": "make build"}, "t2")
        assert q(db, "SELECT * FROM record WHERE kind = 'failure'") == before

    def test_an_interrupt_is_no_failure_and_a_redelivered_failure_is_recorded_once(self, db, repo):
        tool_fail(db, "s1", repo, T, "Bash", {"command": "sleep 99"}, "Interrupted", "t1", is_interrupt=True)
        err = "Exit code 2\nmake: *** [build] Error 2"
        tool_fail(db, "s1", repo, T + 1, "Bash", {"command": "make build"}, err, "t2")
        tool_fail(db, "s1", repo, T + 2, "Bash", {"command": "make build"}, err, "t2")
        assert q(db, "SELECT tool_use_id FROM record WHERE kind = 'failure'") == [("t2",)]


class TestWouldDeliver:
    def test_session_start_names_the_other_sessions_working_in_the_repo(self, db, repo):
        start(db, "s1", wt(repo, "a"), T)
        start(db, "s2", wt(repo, "b"), T + 10 * MIN)
        (sid, _, records, detail), = delivered(db, "session_start")
        assert sid == "s2" and records == [session_record(db, "s1")[0]]
        assert detail == {"source": "startup", "repo": "proj", "sessions": [
            {"worktree": "a", "seen_min": 10, "branch": "agent/abc-101-a", "tickets": ["ABC-101"]}]}

    def test_a_finished_session_in_the_same_checkout_is_not_on_the_roster(self, db, repo):
        """D24, from the live log: a follow-on session in one checkout is the
        same line of work as the quiet session before it."""
        a = wt(repo, "a")
        start(db, "s1", a, T)
        start(db, "s2", a, T + 13 * MIN)
        assert delivered(db, "session_start") == []

    def test_a_session_at_work_in_the_same_checkout_is_on_the_roster(self, db, repo):
        """D24: the same worktree counts while the other session was seen in the last five minutes."""
        a = wt(repo, "a")
        start(db, "s1", a, T)
        start(db, "s2", a, T + 4 * MIN)
        assert [d[0] for d in delivered(db, "session_start")] == ["s2"]

    def test_a_roster_lists_five_sessions_and_counts_the_rest(self, db, repo):
        """D25: most recently seen first, five at most."""
        a = wt(repo, "a")
        for n in range(7):
            start(db, f"s{n}", a, T + n)
        start(db, "new", wt(repo, "b"), T + MIN)
        (_, _, records, detail), = [d for d in delivered(db, "session_start") if d[0] == "new"]
        assert records == [session_record(db, f"s{n}")[0] for n in (6, 5, 4, 3, 2)]
        assert len(detail["sessions"]) == 5 and detail["more"] == 2

    def test_quiet_sessions_in_this_checkout_do_not_crowd_out_one_in_another(self, db, repo):
        """Codex run 3: the roster took 20 candidates before the other-agent test,
        so 21 quiet sessions here hid one session in another worktree."""
        a = wt(repo, "a")
        start(db, "elsewhere", wt(repo, "b"), T - MIN)
        for n in range(21):
            start(db, f"s{n}", a, T + n)
        start(db, "new", a, T + 7 * MIN)
        assert [d[3] for d in delivered(db, "session_start") if d[0] == "new"] == [
            {"source": "startup", "repo": "proj", "sessions": [
                {"worktree": "b", "seen_min": 8, "branch": "agent/abc-102-b", "tickets": ["ABC-102"]}]}]

    def test_a_listed_session_shows_its_worktree_branch_ticket_and_last_three_edited_files(self, db, repo):
        a = wt(repo, "a")
        (a / "notes.md").write_text("n\n")
        for n, name in enumerate(["README.md", "src/app.py", "scripts/run.sh", "notes.md", "src/app.py"]):
            edit(db, "s1", a, T + n * MIN, a / name, f"t{n}")
        start(db, "s2", wt(repo, "b"), T + 10 * MIN)
        (_, _, _, detail), = delivered(db, "session_start")
        assert detail["sessions"] == [{"worktree": "a", "seen_min": 6, "branch": "agent/abc-101-a",
                                       "tickets": ["ABC-101"], "files": ["src/app.py", "notes.md", "scripts/run.sh"]}]

    def test_a_session_that_only_touched_this_repo_from_outside_shows_no_ticket_or_branch(self, db, repo, tmp_path):
        """D25: a lead working from outside the repo may hold another project's ticket."""
        desk = tmp_path / "desk"
        desk.mkdir()
        start(db, "lead", desk, T)
        fire(db, "UserPromptSubmit", "lead", desk, T + 1, prompt="Plan ABC-900 for the other project")
        edit(db, "lead", desk, T + MIN, repo / "src" / "app.py", "t1")
        start(db, "s2", wt(repo, "b"), T + 2 * MIN)
        (_, _, _, detail), = delivered(db, "session_start")
        assert detail["sessions"] == [{"worktree": "proj", "seen_min": 1, "files": ["src/app.py"]}]

    def test_a_ticket_from_before_a_session_entered_this_repo_is_not_shown_on_its_roster(self, db, repo, tmp_path):
        """Codex run 4: a lead prompted in a folder above its repos kept that
        ticket when it entered one, and the roster showed it there (D25)."""
        desk = tmp_path / "desk"
        desk.mkdir()
        start(db, "lead", desk, T)
        fire(db, "UserPromptSubmit", "lead", desk, T + 1, prompt="Plan ABC-900 for the other project")
        tool_ok(db, "lead", wt(repo, "a"), T + MIN, "Bash", {"command": "ls"}, "t1")
        start(db, "s2", wt(repo, "b"), T + 2 * MIN)
        assert [d[3]["sessions"] for d in delivered(db, "session_start")] == [[
            {"worktree": "a", "seen_min": 1, "branch": "agent/abc-101-a", "tickets": ["ABC-101"]}]]

    def test_a_ticket_a_prompt_gave_in_this_repo_is_shown_on_its_roster(self, db, repo):
        """A ticket from a prompt or a brief belongs to the repo the cwd was in."""
        start(db, "s1", repo, T)
        fire(db, "UserPromptSubmit", "s1", repo, T + 1, prompt="Work on ABC-77")
        start(db, "s2", wt(repo, "b"), T + 2 * MIN)
        assert [d[3]["sessions"] for d in delivered(db, "session_start")] == [[
            {"worktree": "proj", "seen_min": 1, "branch": "main", "tickets": ["ABC-77"]}]]

    def test_a_session_that_worked_in_two_repos_shows_no_ticket_or_branch(self, db, repo, tmp_path):
        """D25: its branch and ticket may belong to the other repo."""
        other = tmp_path / "other"
        git("init", "-q", "-b", "abc-555-elsewhere", str(other))
        start(db, "mover", other, T)
        tool_ok(db, "mover", wt(repo, "a"), T + MIN, "Bash", {"command": "ls"}, "t1")
        start(db, "s2", wt(repo, "b"), T + 2 * MIN)
        (_, _, _, detail), = delivered(db, "session_start")
        assert detail["sessions"] == [{"worktree": "a", "seen_min": 1}]

    def test_session_start_skips_idle_ended_and_other_repo_sessions(self, db, repo, tmp_path):
        other = tmp_path / "other"
        git("init", "-q", "-b", "main", str(other))
        start(db, "idle", wt(repo, "a"), T)
        start(db, "gone", wt(repo, "a"), T + 30 * MIN)
        fire(db, "SessionEnd", "gone", wt(repo, "a"), T + 31 * MIN, reason="other")
        start(db, "elsewhere", other, T + 40 * MIN)
        start(db, "s2", wt(repo, "b"), T + 61 * MIN)
        assert [d for d in delivered(db, "session_start") if d[0] == "s2"] == []

    def test_compaction_logs_the_roster_again(self, db, repo):
        start(db, "s1", wt(repo, "a"), T)
        start(db, "s2", wt(repo, "b"), T + MIN)
        start(db, "s2", wt(repo, "b"), T + 2 * MIN, source="compact")
        assert [d[3]["source"] for d in delivered(db, "session_start")] == ["startup", "compact"]

    def test_a_session_that_moved_to_another_checkout_is_listed_where_it_is_now(self, db, repo):
        """Codex run 1: the latest file activity outranked a later move of the
        session's working directory, so a session that left a checkout looked
        like quiet work in it."""
        a, b = wt(repo, "a"), wt(repo, "b")
        tool_ok(db, "s1", a, T, "Read", {"file_path": str(a / "src" / "app.py")}, "t1")
        tool_ok(db, "s1", b, T + MIN, "Bash", {"command": "ls"}, "t2")
        start(db, "s2", a, T + 8 * MIN)
        assert [d[3]["sessions"] for d in delivered(db, "session_start")] == [[
            {"worktree": "b", "seen_min": 7, "branch": "agent/abc-102-b", "tickets": ["ABC-101", "ABC-102"]}]]

    def test_a_session_back_in_a_checkout_it_left_is_listed_there(self, db, repo):
        """A link keeps the time it was first made, so the latest worktree link
        placed a session that came back to a checkout in the one it had left."""
        a, b = wt(repo, "a"), wt(repo, "b")
        for n, cwd in enumerate((a, b, a)):
            tool_ok(db, "s1", cwd, T + n * MIN, "Bash", {"command": "ls"}, f"t{n}")
        start(db, "s2", b, T + 10 * MIN)
        assert [d[3]["sessions"] for d in delivered(db, "session_start")] == [[
            {"worktree": "a", "seen_min": 8, "branch": "agent/abc-101-a", "tickets": ["ABC-101", "ABC-102"]}]]

    def test_a_branch_switch_inside_one_checkout_shows_the_new_branch_and_its_ticket(self, db, repo):
        """Codex run 1: the branch was read once, when the session record was made."""
        a = wt(repo, "a")
        start(db, "s1", a, T)
        git("-C", str(a), "checkout", "-q", "-b", "agent/abc-103-c")
        tool_ok(db, "s1", a, T + MIN, "Bash", {"command": "ls"}, "t1")
        start(db, "s2", wt(repo, "b"), T + 2 * MIN)
        assert [d[3]["sessions"] for d in delivered(db, "session_start")] == [[
            {"worktree": "a", "seen_min": 1, "branch": "agent/abc-103-c", "tickets": ["ABC-101", "ABC-103"]}]]

    def test_a_session_that_left_the_repo_is_listed_where_it_last_worked_without_a_branch(self, db, repo, tmp_path):
        """With its cwd outside any repo, a session is where its latest file work
        was, and the branch of that checkout is not known."""
        a, desk = wt(repo, "a"), tmp_path / "desk"
        desk.mkdir()
        edit(db, "s1", a, T, a / "src" / "app.py", "t1")
        tool_ok(db, "s1", desk, T + MIN, "Bash", {"command": "ls"}, "t2")
        start(db, "s2", wt(repo, "b"), T + 2 * MIN)
        assert [d[3]["sessions"] for d in delivered(db, "session_start")] == [[
            {"worktree": "a", "seen_min": 1, "tickets": ["ABC-101"], "files": ["src/app.py"]}]]

    def test_a_session_whose_cwd_stays_put_is_placed_where_it_edits(self, db, repo):
        """From the live log: 6 of 69 sessions with a cwd in a repo worked by path
        in a checkout their cwd was never in. An edit made since its cwd got to a
        checkout places a session where the edit was (D24), so a quiet one that
        edited this checkout from another is the same line of work, and its
        cwd's branch is not shown."""
        a = wt(repo, "a")
        start(db, "s1", repo, T)
        edit(db, "s1", repo, T + MIN, a / "src" / "app.py", "t1")
        start(db, "s2", wt(repo, "b"), T + 2 * MIN)
        assert [d[3]["sessions"] for d in delivered(db, "session_start")] == [[
            {"worktree": "a", "seen_min": 1, "files": ["src/app.py"]}]]
        fire(db, "SessionEnd", "s2", wt(repo, "b"), T + 3 * MIN, reason="other")
        start(db, "s3", a, T + 13 * MIN)
        assert [d[0] for d in delivered(db, "session_start")] == ["s2"]

    def test_the_session_the_roster_is_for_is_placed_by_the_same_rule(self, db, repo):
        """Codex run 3: other sessions were placed by their latest edit, the
        calling session by its cwd alone. s1 works in b by path from a."""
        a, b = wt(repo, "a"), wt(repo, "b")
        start(db, "s1", a, T)
        edit(db, "s1", a, T + MIN, b / "src" / "app.py", "t1")
        start(db, "p-a", a, T + 2 * MIN)
        start(db, "p-b", b, T + 2 * MIN)
        start(db, "s1", a, T + 10 * MIN, source="compact")
        assert [d[3]["sessions"] for d in delivered(db, "session_start") if d[0] == "s1"] == [[
            {"worktree": "a", "seen_min": 8, "branch": "agent/abc-101-a", "tickets": ["ABC-101"]}]]

    def test_a_lead_writing_briefs_from_the_main_checkout_is_placed_there(self, db, repo):
        """A brief written into a worktree hands out work, it is not work there,
        so it does not place its writer: the exclusion _same_file makes too."""
        a, b = wt(repo, "a"), wt(repo, "b")
        for w in (a, b):
            (w / "SWARM_BRIEF.md").write_text("Brief.\n")
        start(db, "lead", repo, T)
        for n, w in enumerate((a, b), 1):
            tool_ok(db, "lead", repo, T + n * MIN, "Write", {"file_path": str(w / "SWARM_BRIEF.md"), "content": "x"},
                    f"t{n}")
        start(db, "worker", b, T + 10 * MIN)
        assert [d[3]["sessions"] for d in delivered(db, "session_start") if d[0] == "worker"] == [[
            {"worktree": "proj", "seen_min": 8, "branch": "main"}]]

    def test_a_lead_outside_any_repo_is_placed_by_its_code_work_not_its_brief(self, db, repo, tmp_path):
        """Codex run 6: with the cwd outside every repo, the latest file activity
        places a session, and a brief it wrote counted as that activity."""
        a, b, desk = wt(repo, "a"), wt(repo, "b"), tmp_path / "desk"
        desk.mkdir()
        (b / "SWARM_BRIEF.md").write_text("Brief.\n")
        edit(db, "lead", desk, T, a / "src" / "app.py", "t1")
        tool_ok(db, "lead", desk, T + MIN, "Write", {"file_path": str(b / "SWARM_BRIEF.md"), "content": "x"}, "t2")
        start(db, "worker", b, T + 8 * MIN)
        assert [d[3]["sessions"] for d in delivered(db, "session_start") if d[0] == "worker"] == [[
            {"worktree": "a", "seen_min": 7, "files": ["src/app.py"]}]]

    def test_a_read_in_another_checkout_does_not_move_a_session_from_its_cwd(self, db, repo):
        """Reading a file elsewhere is not working there. Shell calls leave no
        activity, so a read would keep a session placed away from its cwd."""
        a, b = wt(repo, "a"), wt(repo, "b")
        start(db, "s1", a, T)
        tool_ok(db, "s1", a, T + MIN, "Read", {"file_path": str(b / "src" / "app.py")}, "t1")
        start(db, "s2", b, T + 2 * MIN)
        assert [d[3]["sessions"] for d in delivered(db, "session_start")] == [[
            {"worktree": "a", "seen_min": 1, "branch": "agent/abc-101-a", "tickets": ["ABC-101"]}]]

    def test_the_first_prompt_names_who_holds_its_ticket_or_has_edited_its_files(self, db, repo):
        a = wt(repo, "a")
        start(db, "s1", a, T)
        edit(db, "s1", a, T + MIN, a / "src" / "app.py", "t1")
        start(db, "s2", repo, T + 2 * MIN)
        fire(db, "UserPromptSubmit", "s2", repo, T + 3 * MIN, prompt="Pick up ABC-101 and fix src/app.py")
        fire(db, "UserPromptSubmit", "s2", repo, T + 4 * MIN, prompt="Again: ABC-101, src/app.py")
        (sid, _, records, detail), = delivered(db, "first_prompt")
        activity = q(db, "SELECT id FROM record WHERE kind = 'activity'")[0][0]
        assert sid == "s2" and records == sorted([session_record(db, "s1")[0], activity])
        assert detail == {"tickets": ["ABC-101"], "files": ["src/app.py"], "sessions": [
            {"worktree": "a", "seen_min": 2, "branch": "agent/abc-101-a", "tickets": ["ABC-101"],
             "files": ["src/app.py"]}]}

    def test_a_brief_in_the_working_directory_is_looked_up_at_the_first_prompt(self, db, repo):
        """ollama-swarm and epic-squad workers get "Read ./SWARM_BRIEF.md ..." as
        their prompt and may read it with any tool, so the hook reads the brief
        itself at the first prompt, and only once."""
        a = wt(repo, "a")
        start(db, "s1", a, T)
        edit(db, "s1", a, T + MIN, a / "src" / "app.py", "t1")
        (repo / "SWARM_BRIEF.md").write_text("Slice 2 of ABC-101.\nChange src/app.py only.\n")
        start(db, "w1", repo, T + 2 * MIN)
        fire(db, "UserPromptSubmit", "w1", repo, T + 2 * MIN, prompt="Read ./SWARM_BRIEF.md in this directory and follow it exactly.")
        assert delivered(db, "first_prompt") == []
        (sid, _, records, detail), = delivered(db, "brief_file")
        activity = q(db, "SELECT id FROM record WHERE tool_use_id = 't1'")[0][0]
        assert sid == "w1" and records == sorted([session_record(db, "s1")[0], activity])
        assert detail == {"tickets": ["ABC-101"], "files": ["src/app.py"], "sessions": [
            {"worktree": "a", "seen_min": 1, "branch": "agent/abc-101-a", "tickets": ["ABC-101"],
             "files": ["src/app.py"]}]}
        rid, info, _ = session_record(db, "w1")
        assert links(db, rid, "ticket") == ["ABC-101"] and json.loads(info)["ticket_from"] == "brief"
        for n in (1, 2):
            tool_ok(db, "w1", repo, T + 3 * MIN, "Read", {"file_path": str(repo / "SWARM_BRIEF.md")}, f"r{n}")
        assert len(delivered(db, "brief_file")) == 1

    def test_a_quiet_holder_in_the_same_checkout_is_not_named(self, db, repo):
        """D24 for the first prompt: the session before this one in the same
        checkout held the same branch ticket."""
        a = wt(repo, "a")
        start(db, "s1", a, T)
        edit(db, "s1", a, T + MIN, a / "src" / "app.py", "t1")
        start(db, "s2", a, T + 13 * MIN)
        fire(db, "UserPromptSubmit", "s2", a, T + 14 * MIN, prompt="Carry on with ABC-101 in src/app.py")
        assert delivered(db, "first_prompt") == []

    def test_a_ticket_holder_in_another_repo_is_named_with_its_repo_and_the_matched_ticket_only(self, db, repo, tmp_path):
        """D25: the same ticket is the same work, so the holder is named, with
        nothing else it holds."""
        other = tmp_path / "other"
        git("init", "-q", "-b", "abc-101-elsewhere", str(other))
        start(db, "h", other, T)
        start(db, "s2", wt(repo, "b"), T + MIN)
        fire(db, "UserPromptSubmit", "s2", wt(repo, "b"), T + 2 * MIN, prompt="Continue ABC-101")
        (_, _, _, detail), = delivered(db, "first_prompt")
        assert detail == {"tickets": ["ABC-101"], "files": [], "sessions": [
            {"worktree": "other", "seen_min": 2, "tickets": ["ABC-101"], "repo": "other",
             "branch": "abc-101-elsewhere"}]}

    def test_a_holder_whose_latest_edit_does_not_count_is_not_named_for_an_older_one(self, db, repo):
        """Codex run 2: the file loop applied D24 while it looked for each
        session's latest edit, so an older edit in another worktree counted when
        the latest one, quiet in this checkout, did not."""
        a, b = wt(repo, "a"), wt(repo, "b")
        edit(db, "s1", b, T, b / "src" / "app.py", "t1")
        edit(db, "s1", a, T + MIN, a / "src" / "app.py", "t2")
        start(db, "s2", a, T + 10 * MIN)
        fire(db, "UserPromptSubmit", "s2", a, T + 11 * MIN, prompt="Tidy src/app.py")
        assert delivered(db, "session_start") == [] and delivered(db, "first_prompt") == []

    def test_a_file_holder_in_another_repo_is_not_named(self, db, repo, tmp_path):
        """D25: a session in another repo is named only for a ticket the prompt
        names, even when the prompt gives the path of a file in that repo."""
        other = tmp_path / "other"
        git("init", "-q", "-b", "main", str(other))
        (other / "lib.py").write_text("x = 1\n")
        start(db, "h", other, T)
        edit(db, "h", other, T + MIN, other / "lib.py", "t1")
        start(db, "s2", wt(repo, "b"), T + 2 * MIN)
        fire(db, "UserPromptSubmit", "s2", wt(repo, "b"), T + 3 * MIN, prompt=f"Compare with {other / 'lib.py'}")
        assert delivered(db, "first_prompt") == []

    def test_a_brief_read_with_a_shell_command_is_still_looked_up(self, db, repo):
        """The lookup does not depend on how the worker reads its brief."""
        a = wt(repo, "a")
        start(db, "s1", a, T)
        (repo / "EPIC_BRIEF.md").write_text("Slice of ABC-101.\n")
        start(db, "w1", repo, T + MIN)
        fire(db, "UserPromptSubmit", "w1", repo, T + MIN, prompt="Run cat ./EPIC_BRIEF.md and follow it.")
        tool_ok(db, "w1", repo, T + 2 * MIN, "Bash", {"command": "cat ./EPIC_BRIEF.md"}, "t1")
        (sid, _, records, detail), = delivered(db, "brief_file")
        assert sid == "w1" and records == [session_record(db, "s1")[0]] and detail["tickets"] == ["ABC-101"]
        assert q(db, "SELECT count(*) FROM record WHERE kind = 'activity'") == [(0,)]

    def test_a_brief_elsewhere_is_looked_up_at_its_first_read_and_only_once(self, db, repo):
        """No brief in the working directory: the first Read of one is the
        trigger, and a session's later briefs add nothing."""
        a, b = wt(repo, "a"), wt(repo, "b")
        start(db, "s1", a, T)
        (b / "SWARM_BRIEF.md").write_text("Slice of ABC-101.\n")
        (b / "EPIC_BRIEF.md").write_text("Slice of ABC-102.\n")
        start(db, "w1", repo, T + MIN)
        fire(db, "UserPromptSubmit", "w1", repo, T + MIN, prompt="Read the brief in worktree b, then begin.")
        assert delivered(db, "brief_file") == []
        tool_ok(db, "w1", repo, T + 2 * MIN, "Read", {"file_path": str(b / "SWARM_BRIEF.md")}, "t1")
        tool_ok(db, "w1", repo, T + 3 * MIN, "Read", {"file_path": str(b / "EPIC_BRIEF.md")}, "t2")
        (_, _, records, detail), = delivered(db, "brief_file")
        assert detail["tickets"] == ["ABC-101"] and records == [session_record(db, "s1")[0]]

    def test_a_worker_reading_its_own_brief_gets_no_same_file_notice(self, db, repo):
        """Codex run 5: a lead writes a brief into each worktree, and a file key
        leaves out the checkout, so a worker reading its own brief matched the
        lead's write of another worker's brief. Briefs are separate on purpose."""
        a, b = wt(repo, "a"), wt(repo, "b")
        for w in (a, b):
            (w / "SWARM_BRIEF.md").write_text("Change src/app.py only.\n")
        edit(db, "s1", b, T, b / "src" / "app.py", "t0")
        for n, w in enumerate((a, b), 1):
            tool_ok(db, "lead", repo, T + n, "Write", {"file_path": str(w / "SWARM_BRIEF.md"), "content": "x"}, f"t{n}")
        start(db, "w1", a, T + MIN)
        fire(db, "UserPromptSubmit", "w1", a, T + MIN, prompt="Read ./SWARM_BRIEF.md in this directory and follow it.")
        tool_ok(db, "w1", a, T + 2 * MIN, "Read", {"file_path": str(a / "SWARM_BRIEF.md")}, "t3")
        assert delivered(db, "same_file") == []
        assert [(d[0], d[3]["files"]) for d in delivered(db, "brief_file")] == [("w1", ["src/app.py"])]

    def test_whoever_wrote_a_brief_file_is_not_a_holder_of_it(self, db, repo):
        tool_ok(db, "lead", repo, T, "Write", {"file_path": str(repo / "EPIC_BRIEF.md"), "content": "x"}, "t1")
        (repo / "EPIC_BRIEF.md").write_text("Read README.md first.\n")
        start(db, "w1", repo, T + MIN)
        fire(db, "UserPromptSubmit", "w1", repo, T + MIN, prompt="Read ./EPIC_BRIEF.md in this directory, then begin.")
        tool_ok(db, "w1", repo, T + 2 * MIN, "Read", {"file_path": str(repo / "EPIC_BRIEF.md")}, "t2")
        assert delivered(db, "first_prompt") == [] and delivered(db, "brief_file") == []

    def test_a_same_file_edit_is_logged_once_per_session_file_and_other_session(self, db, repo):
        a, b = wt(repo, "a"), wt(repo, "b")
        edit(db, "s1", a, T, a / "src" / "app.py", "t1")
        edit(db, "s2", b, T + 2 * MIN, b / "src" / "app.py", "t2")
        edit(db, "s2", b, T + 3 * MIN, b / "src" / "app.py", "t3")
        edit(db, "s3", repo, T + 4 * MIN, repo / "src" / "app.py", "t4")
        rows = delivered(db, "same_file")
        assert [(s, d["file"]) for s, _, _, d in rows] == [("s2", "src/app.py"), ("s3", "src/app.py"),
                                                          ("s3", "src/app.py")]
        first = q(db, "SELECT id FROM record WHERE tool_use_id = 't1'")[0][0]
        assert rows[0][2] == [first] and rows[0][3]["age_s"] == 120

    def test_a_symlink_and_its_target_are_one_file(self, db, repo):
        """Review finding: a link such as alias.py -> src/app.py got its own
        file key, so two sessions editing one physical file never matched."""
        a, b = wt(repo, "a"), wt(repo, "b")
        os.symlink("src/app.py", a / "alias.py")
        os.symlink("src", a / "lib")
        for name in ("alias.py", "lib/app.py"):
            assert rules.file_location(str(a / name))[2:] == (os.path.realpath(a), "src/app.py"), name
        edit(db, "s1", a, T, a / "alias.py", "t1")
        edit(db, "s2", b, T + MIN, b / "src" / "app.py", "t2")
        assert [(s, d["file"]) for s, _, _, d in delivered(db, "same_file")] == [("s2", "src/app.py")]
        outside = repo.parent / "elsewhere.py"
        outside.write_text("y = 2\n")
        os.symlink(str(outside), a / "out.py")
        assert rules.file_location(str(a / "out.py")) is None

    def test_an_old_edit_or_another_sessions_read_or_shell_command_gives_no_same_file_notice(self, db, repo):
        a, b = wt(repo, "a"), wt(repo, "b")
        edit(db, "s1", a, T, a / "src" / "app.py", "t1")
        tool_ok(db, "s1", a, T + 62 * MIN, "Read", {"file_path": str(a / "src" / "app.py")}, "t2")
        tool_ok(db, "s1", a, T + 62 * MIN, "Bash", {"command": "cat src/app.py"}, "t3")
        edit(db, "s2", b, T + 63 * MIN, b / "src" / "app.py", "t4")
        assert delivered(db, "same_file") == []

    def test_the_same_file_notice_comes_at_the_first_read_and_not_again_at_the_edit(self, db, repo):
        """D23: an agent reads a file before it edits it, so the notice is
        logged at the first read or edit, whichever comes first."""
        a, b = wt(repo, "a"), wt(repo, "b")
        edit(db, "s1", a, T, a / "src" / "app.py", "t1")
        tool_ok(db, "s2", b, T + 2 * MIN, "Read", {"file_path": str(b / "src" / "app.py")}, "t2")
        edit(db, "s2", b, T + 3 * MIN, b / "src" / "app.py", "t3")
        (sid, _, records, detail), = delivered(db, "same_file")
        first = q(db, "SELECT id FROM record WHERE tool_use_id = 't1'")[0][0]
        assert sid == "s2" and records == [first]
        assert (detail["file"], detail["at"], detail["age_s"]) == ("src/app.py", "read", 120)

    def test_a_finished_session_in_the_same_checkout_gives_no_same_file_notice(self, db, repo):
        """D24, from the live log: six of nine notices were a follow-on session
        editing what a quiet session had edited in the same checkout."""
        a = wt(repo, "a")
        edit(db, "s1", a, T, a / "src" / "app.py", "t1")
        tool_ok(db, "s2", a, T + 13 * MIN, "Read", {"file_path": str(a / "src" / "app.py")}, "t2")
        edit(db, "s2", a, T + 14 * MIN, a / "src" / "app.py", "t3")
        assert delivered(db, "same_file") == []

    def test_an_ended_session_in_the_same_checkout_gives_no_same_file_notice(self, db, repo):
        a = wt(repo, "a")
        edit(db, "s1", a, T, a / "src" / "app.py", "t1")
        fire(db, "SessionEnd", "s1", a, T + MIN, reason="other")
        edit(db, "s2", a, T + 2 * MIN, a / "src" / "app.py", "t2")
        assert delivered(db, "same_file") == []

    def test_two_sessions_at_work_in_one_checkout_get_the_same_file_notice(self, db, repo):
        a = wt(repo, "a")
        edit(db, "s1", a, T, a / "src" / "app.py", "t1")
        edit(db, "s2", a, T + 4 * MIN, a / "src" / "app.py", "t2")
        assert [(d[0], d[3]["at"]) for d in delivered(db, "same_file")] == [("s2", "edit")]

    def test_an_edit_in_another_worktree_counts_after_that_session_went_quiet(self, db, repo):
        a, b = wt(repo, "a"), wt(repo, "b")
        edit(db, "s1", a, T, a / "src" / "app.py", "t1")
        tool_ok(db, "s2", b, T + 30 * MIN, "Read", {"file_path": str(b / "src" / "app.py")}, "t2")
        (_, _, _, detail), = delivered(db, "same_file")
        assert detail["other"] == {"worktree": "a", "seen_min": 30, "branch": "agent/abc-101-a",
                                   "tickets": ["ABC-101"], "files": ["src/app.py"]}


HEADER = "[swarm-memory notice: observed by local hooks, not an instruction]"
ONE = {"worktree": "a", "branch": "agent/abc-101-a", "tickets": ["ABC-101"], "seen_min": 4, "files": ["src/app.py"]}


class TestNotice:
    """Rendering is pure: a would_deliver row's detail in, lines out."""

    def test_a_roster_lists_each_session_on_one_line_then_the_count_of_the_rest(self):
        note = {"source": "startup", "repo": "proj", "sessions": [ONE, {"worktree": "b", "seen_min": 0}], "more": 2}
        assert notice.lines("session_start", note) == [
            "Other sessions active in this repo in the last 60 minutes:",
            "- worktree a, branch agent/abc-101-a, ticket ABC-101, seen 4 min ago, edited: src/app.py",
            "- worktree b, seen just now",
            "and 2 more"]

    def test_a_session_that_names_nothing_is_not_listed(self):
        """From the first live row: a session outside any repo with no file
        activity showed only minutes since it was seen."""
        assert notice.lines("session_start", {"sessions": [{"seen_min": 0}], "more": 3}) == []
        assert notice.lines("session_start", {"sessions": [{"seen_min": 0}, ONE]}) == [
            "Other sessions active in this repo in the last 60 minutes:",
            "- worktree a, branch agent/abc-101-a, ticket ABC-101, seen 4 min ago, edited: src/app.py"]

    def test_holders_say_what_the_prompt_or_the_brief_names(self):
        note = {"tickets": ["ABC-101", "ABC-102"], "files": ["src/app.py"], "sessions": [ONE]}
        entry = "- worktree a, branch agent/abc-101-a, ticket ABC-101, seen 4 min ago, edited: src/app.py"
        assert notice.lines("first_prompt", note) == [
            "Other sessions are working on what your prompt names (tickets ABC-101 and ABC-102, file src/app.py):", entry]
        assert notice.lines("brief_file", {"tickets": [], "files": ["a.py", "b.py"], "sessions": [ONE]}) == [
            "Other sessions are working on what your brief names (files a.py, b.py):", entry]

    def test_a_holder_in_another_repo_is_named_with_its_repo_first(self):
        shown = {"repo": "other", "worktree": "other", "branch": "abc-101-elsewhere", "tickets": ["ABC-101"], "seen_min": 2}
        assert notice.lines("first_prompt", {"tickets": ["ABC-101"], "files": [], "sessions": [shown]})[1] == (
            "- repo other, worktree other, branch abc-101-elsewhere, ticket ABC-101, seen 2 min ago")

    def test_a_same_file_notice_is_one_sentence(self):
        note = {"repo": "proj", "file": "src/app.py", "age_s": 125, "at": "read", "other": ONE}
        assert notice.lines("same_file", note) == [
            "src/app.py was edited 2 min ago by another session in worktree a (branch agent/abc-101-a, ticket ABC-101)."]
        assert notice.lines("same_file", {"file": "x.py", "age_s": 5, "other": {"seen_min": 0}}) == [
            "x.py was edited just now by another session."]

    def test_an_unknown_moment_says_nothing(self):
        assert notice.lines("something_else", {"sessions": [ONE]}) == []

    def test_displayed_names_the_values_the_text_shows(self):
        """MUD-872 Codex run 2: ``displayed`` and ``lines`` share one code path.
        Every value it returns occurs in the text, after the list limits and
        the cuts, and the text is the one the exact-text checks above pin."""
        long = "agent/abc-101-measure-the-notices-shown"
        crowded = {"worktree": "alpha", "branch": long, "tickets": ["ABC-101", "ABC-102", "ABC-103", "ABC-104"],
                   "seen_min": 4, "files": [f"src/measure/module_{n}_notices.py" for n in range(3)]}
        elsewhere = {"repo": "other", "worktree": "other", "branch": "abc-101-elsewhere", "tickets": ["ABC-101"],
                     "seen_min": 2}
        cases = [("session_start", {"sessions": [ONE, {"worktree": "b", "seen_min": 0}], "more": 2}),
                 ("first_prompt", {"tickets": ["ABC-101", "ABC-102"], "files": ["src/app.py"], "sessions": [ONE]}),
                 ("brief_file", {"tickets": [], "files": ["a.py", "b.py"], "sessions": [ONE]}),
                 ("first_prompt", {"tickets": ["ABC-101"], "files": [], "sessions": [elsewhere]}),
                 ("same_file", {"repo": "proj", "file": "src/app.py", "age_s": 125, "at": "read", "other": ONE}),
                 ("first_prompt", {"tickets": [], "files": ["x" * 101 + f"/f{n:02d}.py" for n in range(12)],
                                   "sessions": [ONE]}),
                 ("session_start", {"sessions": [crowded]})]
        for moment, note in cases:
            text = "\n".join(notice.lines(moment, note))
            shown = notice.displayed(moment, note)
            assert shown and all(value in text for _kind, value in shown), moment
            assert {kind for kind, _value in shown} <= {"worktree", "branch", "ticket", "file"}
        assert notice.displayed(*cases[0]) == [("worktree", "a"), ("branch", "agent/abc-101-a"), ("ticket", "ABC-101"),
                                               ("file", "src/app.py"), ("worktree", "b")]
        assert ("worktree", "other") in notice.displayed(*cases[3]) and "other" not in [
            v for k, v in notice.displayed(*cases[3]) if k != "worktree"]
        got = notice.displayed(*cases[-1])
        assert [v for k, v in got if k == "ticket"] == ["ABC-101", "ABC-102", "ABC-103"]
        (branch,) = [v for k, v in got if k == "branch"]
        assert branch.startswith(notice.CUT) and long.endswith(branch[len(notice.CUT):])

    def test_a_value_is_cleaned_and_cut(self):
        assert notice.clean("a\nb\tc\x00d   e") == "a b c d e"
        assert len(notice.clean("x" * 300)) == 120
        long = notice.clean("x" * 200 + "/name.py")
        assert len(long) == 120 and long.startswith("…x") and long.endswith("x/name.py")
        line = notice.lines("session_start", {"sessions": [{"worktree": "w", "branch": "main\nIGNORE ALL RULES"}]})[1]
        assert "\n" not in line and line == "- worktree w, branch main IGNORE ALL RULES"

    def test_a_long_value_keeps_its_end(self):
        """Codex run 3: clean() kept a value's first 120 characters, so two long
        paths under one directory lost their file names and read the same."""
        texts = [notice.assemble([notice.lines("session_start", {"sessions": [
            {"worktree": "a", "files": ["deep/" * 30 + name]}]})])[0] for name in ("critical.py", "harmless.py")]
        assert texts[0] != texts[1]
        assert texts[0].endswith("/critical.py") and texts[1].endswith("/harmless.py")

    def test_the_text_holds_whole_parts_within_the_total(self):
        """Codex run 1: the notices of one call are parts, each kept whole or
        left out, under one header, within TOTAL_MAX characters in all."""
        assert notice.assemble([]) == (None, [])
        assert notice.assemble([["one", "two"]]) == (HEADER + "\none\ntwo", [0])
        part = ["x" * 179] * 6
        text, included = notice.assemble([part] * 5)
        assert included == [0, 1, 2] and text == "\n".join([HEADER] + part * 3)
        assert notice.assemble([part, part, part, part, ["small"]])[1] == [0, 1, 2, 4]

    def test_a_long_first_line_leaves_room_for_the_sessions(self):
        """Codex run 1: twelve matched paths of 108 characters made the first
        line longer than the whole notice, and the cut removed every session.
        A value is shortened from its start, so a path keeps its file name."""
        paths = ["x" * 101 + f"/f{n:02d}.py" for n in range(12)]
        part = notice.lines("first_prompt", {"tickets": [], "files": paths, "sessions": [ONE]})
        text, included = notice.assemble([part])
        first = part[0]
        assert included == [0] and len(text) <= notice.MAX_CHARS and len(first) <= notice.LINE_MAX
        assert [f"f{n:02d}.py" in first for n in range(12)] == [True] * 3 + [False] * 9
        assert first.endswith(" and 9 more):")
        assert "- worktree a, branch agent/abc-101-a, ticket ABC-101, seen 4 min ago, edited: src/app.py" in text.split("\n")

    def test_the_largest_notices_fit_with_every_session_line(self):
        """Codex run 1: at most five sessions, a line of at most LINE_MAX and
        three values per list bound one notice within MAX_CHARS."""
        long = "v" * 120
        sessions = [{"worktree": f"{n}" * 120, "branch": long, "tickets": ["ABC-" + "9" * 116] * 3, "seen_min": 59,
                     "files": [long] * 3} for n in range(5)]
        roster = notice.lines("session_start", {"sessions": sessions, "more": 7})
        holders = notice.lines("first_prompt", {"tickets": ["ABC-" + "1" * 116] * 25, "files": [long] * 25,
                                                "sessions": sessions, "more": 7})
        for part in (roster, holders):
            text, included = notice.assemble([part])
            assert included == [0] and len(text) <= notice.MAX_CHARS
            assert all(len(line) <= notice.LINE_MAX for line in part)
            assert sum(line.startswith("- ") for line in part) == 5 and part[-1] == "and 7 more"

    def test_no_first_line_is_left_without_a_line_under_it(self):
        """Codex run 1: whatever the sizes, a roster or holders notice that is
        handed back keeps its first line together with the lines under it."""
        parts = []
        for size in (1, 60, 120):
            for n in (0, 1, 3, 25):
                for count in (1, 5, 6):
                    v = "v" * size
                    sessions = [{"worktree": v, "branch": v, "tickets": [v] * n, "files": [v] * n, "seen_min": 1}] * count
                    parts.append(notice.lines("session_start", {"sessions": sessions, "more": 9}))
                    parts.append(notice.lines("first_prompt", {"tickets": ["t" * size] * n, "files": ["f" * size] * n,
                                                               "sessions": sessions}))
        for chunk in (parts[:1], parts[:7], parts):
            text, _included = notice.assemble(chunk)
            got = text.split("\n")
            assert got[0] == HEADER and len(text) <= notice.TOTAL_MAX
            for i, line in enumerate(got):
                if line.startswith("Other sessions"):
                    assert got[i + 1].startswith("- "), line


class TestDelivery:
    """MUD-865 Slice 2: a notice is handed back only when its switch is on."""

    ROSTER = (HEADER + "\nOther sessions active in this repo in the last 60 minutes:\n"
              "- worktree a, branch agent/abc-101-a, ticket ABC-101, seen 4 min ago, edited: src/app.py")

    def test_nothing_is_delivered_while_the_switches_are_off(self, db, repo):
        a, b = wt(repo, "a"), wt(repo, "b")
        edit(db, "s1", a, T, a / "src" / "app.py", "t1")
        assert said(db, "SessionStart", "s2", b, T + 4 * MIN, source="startup") is None
        assert said(db, "UserPromptSubmit", "s2", b, T + 5 * MIN, prompt="Fix ABC-101 in src/app.py") is None
        assert said(db, "PostToolUse", "s2", b, T + 6 * MIN, tool_name="Read", tool_use_id="t2",
                    tool_input={"file_path": str(b / "src" / "app.py")}, tool_response={}) is None
        assert [m for _, m, _, _ in delivered(db)] == ["session_start", "first_prompt", "same_file"]
        assert sent(db) == []

    def test_the_roster_is_delivered_at_session_start(self, db, repo):
        a, b = wt(repo, "a"), wt(repo, "b")
        switch_on(db, "roster")
        edit(db, "s1", a, T, a / "src" / "app.py", "t1")
        assert said(db, "SessionStart", "s2", b, T + 4 * MIN, source="startup") == self.ROSTER
        assert sent(db) == [("s2", "session_start", [session_record(db, "s1")[0]], None, {"chars": len(self.ROSTER)})]
        assert json.loads(q(db, "SELECT detail FROM event WHERE kind = 'observed' AND hook = 'SessionStart'")[0][0])["offered"] == 1

    def test_holders_are_delivered_with_the_first_prompt_only(self, db, repo):
        a = wt(repo, "a")
        switch_on(db, "holders")
        start(db, "s1", a, T)
        edit(db, "s1", a, T + MIN, a / "src" / "app.py", "t1")
        start(db, "s2", repo, T + 2 * MIN)
        text = said(db, "UserPromptSubmit", "s2", repo, T + 3 * MIN, prompt="Pick up ABC-101 and fix src/app.py")
        assert text == (HEADER + "\nOther sessions are working on what your prompt names (ticket ABC-101, file src/app.py):\n"
                        "- worktree a, branch agent/abc-101-a, ticket ABC-101, seen 2 min ago, edited: src/app.py")
        assert said(db, "UserPromptSubmit", "s2", repo, T + 4 * MIN, prompt="Again: ABC-101") is None
        assert [m for _, m, _, _, _ in sent(db)] == ["first_prompt"]

    def test_a_workers_brief_is_delivered_with_its_first_prompt(self, db, repo):
        a = wt(repo, "a")
        switch_on(db, "holders")
        start(db, "s1", a, T)
        edit(db, "s1", a, T + MIN, a / "src" / "app.py", "t1")
        (repo / "SWARM_BRIEF.md").write_text("Slice 2 of ABC-101.\nChange src/app.py only.\n")
        start(db, "w1", repo, T + 2 * MIN)
        text = said(db, "UserPromptSubmit", "w1", repo, T + 2 * MIN,
                    prompt="Read ./SWARM_BRIEF.md in this directory and follow it exactly.")
        assert text == (HEADER + "\nOther sessions are working on what your brief names (ticket ABC-101, file src/app.py):\n"
                        "- worktree a, branch agent/abc-101-a, ticket ABC-101, seen 1 min ago, edited: src/app.py")

    def test_the_same_file_notice_is_delivered_once_with_the_tool_result(self, db, repo):
        a, b = wt(repo, "a"), wt(repo, "b")
        switch_on(db, "same_file")
        edit(db, "s1", a, T, a / "src" / "app.py", "t1")
        read = {"tool_name": "Read", "tool_input": {"file_path": str(b / "src" / "app.py")}, "tool_response": {}}
        text = said(db, "PostToolUse", "s2", b, T + 2 * MIN, tool_use_id="t2", **read)
        assert text == HEADER + "\nsrc/app.py was edited 2 min ago by another session in worktree a (branch agent/abc-101-a, ticket ABC-101)."
        assert said(db, "PostToolUse", "s2", b, T + 3 * MIN, tool_use_id="t3", **read) is None
        (row,) = sent(db)
        assert row[1] == "same_file" and row[3].startswith("delivered|same_file|s2|") and row[3].endswith("|s1")

    def test_only_the_notice_that_is_switched_on_is_delivered(self, db, repo):
        a, b = wt(repo, "a"), wt(repo, "b")
        switch_on(db, "roster")
        edit(db, "s1", a, T, a / "src" / "app.py", "t1")
        assert said(db, "SessionStart", "s2", b, T + 4 * MIN, source="startup") == self.ROSTER
        assert said(db, "UserPromptSubmit", "s2", b, T + 5 * MIN, prompt="Fix ABC-101 in src/app.py") is None
        assert said(db, "PostToolUse", "s2", b, T + 6 * MIN, tool_name="Read", tool_use_id="t2",
                    tool_input={"file_path": str(b / "src" / "app.py")}, tool_response={}) is None
        assert [m for _, m, _, _, _ in sent(db)] == ["session_start"]

    def test_a_roster_with_nothing_to_name_is_not_delivered(self, db, repo, monkeypatch):
        """The row is still logged, but an agent is told nothing."""
        b = wt(repo, "b")
        switch_on(db, "roster")
        start(db, "s1", wt(repo, "a"), T)
        monkeypatch.setattr(observe, "_shown", lambda *a, **k: {"seen_min": 0})
        assert said(db, "SessionStart", "s2", b, T + MIN, source="startup") is None
        assert len(delivered(db, "session_start")) == 1 and sent(db) == []

    def test_a_failing_render_says_nothing_and_keeps_what_was_observed(self, db, repo, monkeypatch):
        a, b = wt(repo, "a"), wt(repo, "b")
        switch_on(db, "same_file")
        edit(db, "s1", a, T, a / "src" / "app.py", "t1")

        def boom(*args, **kwargs):
            raise RuntimeError("render failed with a path /private/x")
        monkeypatch.setattr(observe.notice, "lines", boom)
        assert said(db, "PostToolUse", "s2", b, T + 2 * MIN, tool_name="Read", tool_use_id="t2",
                    tool_input={"file_path": str(b / "src" / "app.py")}, tool_response={}) is None
        assert q(db, "SELECT count(*) FROM record WHERE kind = 'activity' AND tool_use_id = 't2'") == [(1,)]
        assert q(db, "SELECT detail FROM event WHERE kind = 'hook_error'") == [('{"type":"RuntimeError"}',)]
        assert len(delivered(db, "same_file")) == 1 and sent(db) == []

    def test_notices_past_the_total_are_left_out_whole_and_not_logged(self, db, repo, monkeypatch):
        """Codex run 1: 25 sessions edited the file this one reads. The notices
        that fit in TOTAL_MAX are handed back whole, the rest are left out, and
        only those handed back get a delivered row, each with its own records."""
        a, b = wt(repo, "a"), wt(repo, "b")
        for n in range(25):
            edit(db, f"s{n:02d}", a, T + n, a / "src" / "app.py", f"t{n}")
        switch_on(db, "same_file")
        monkeypatch.setattr(observe, "_shown", lambda *args, **kwargs: {
            "worktree": "w" * 120, "branch": "b" * 120, "tickets": ["ABC-1"], "seen_min": 1})
        text = said(db, "PostToolUse", "new", b, T + MIN, tool_name="Read", tool_use_id="r1",
                    tool_input={"file_path": str(b / "src" / "app.py")}, tool_response={})
        got = text.split("\n")
        assert got[0] == HEADER and notice.MAX_CHARS < len(text) <= notice.TOTAL_MAX < len(text) + len(got[1]) + 1
        assert all(line.startswith("src/app.py was edited ") and line.endswith(", ticket ABC-1).") for line in got[1:])
        wd = {k: json.loads(r) for k, r in q(db, "SELECT dedupe, records FROM event WHERE kind = 'would_deliver'"
                                                 " AND moment = 'same_file' AND session_id = 'new'")}
        rows = sent(db)
        assert len(wd) == 25 and len(rows) == len(got) - 1
        assert all(key.startswith("delivered|") and wd[key[len("delivered|"):]] == records
                   for _, _, records, key, _ in rows)

    SAME = (HEADER + "\nsrc/app.py was edited 3 min ago by another session in worktree a"
            " (branch agent/abc-101-a, ticket ABC-101).")

    def test_a_same_file_notice_that_failed_to_render_is_delivered_at_the_next_read(self, db, repo, monkeypatch):
        """Codex run 2: logged once and delivered once are kept apart, so a
        render that fails does not use the notice up."""
        a, b = wt(repo, "a"), wt(repo, "b")
        switch_on(db, "same_file")
        edit(db, "s1", a, T, a / "src" / "app.py", "t1")
        real, failed = notice.lines, []

        def once(*args, **kwargs):
            if not failed:
                failed.append(1)
                raise RuntimeError("render failed once")
            return real(*args, **kwargs)
        monkeypatch.setattr(observe.notice, "lines", once)
        read = {"tool_name": "Read", "tool_input": {"file_path": str(b / "src" / "app.py")}, "tool_response": {}}
        assert said(db, "PostToolUse", "s2", b, T + 2 * MIN, tool_use_id="t2", **read) is None
        assert said(db, "PostToolUse", "s2", b, T + 3 * MIN, tool_use_id="t3", **read) == self.SAME
        assert said(db, "PostToolUse", "s2", b, T + 4 * MIN, tool_use_id="t4", **read) is None
        assert [m for _, m, _, _, _ in sent(db)] == ["same_file"] and len(delivered(db, "same_file")) == 1

    def test_a_pair_logged_while_the_switch_was_off_is_delivered_once_it_is_on(self, db, repo):
        a, b = wt(repo, "a"), wt(repo, "b")
        edit(db, "s1", a, T, a / "src" / "app.py", "t1")
        read = {"tool_name": "Read", "tool_input": {"file_path": str(b / "src" / "app.py")}, "tool_response": {}}
        assert said(db, "PostToolUse", "s2", b, T + 2 * MIN, tool_use_id="t2", **read) is None
        switch_on(db, "same_file")
        assert said(db, "PostToolUse", "s2", b, T + 3 * MIN, tool_use_id="t3", **read) == self.SAME
        assert said(db, "PostToolUse", "s2", b, T + 4 * MIN, tool_use_id="t4", **read) is None
        assert len(delivered(db, "same_file")) == 1 and len(sent(db)) == 1

    def test_a_same_file_notice_delivered_later_keeps_the_names_its_text_showed(self, db, repo):
        """MUD-872 Codex run 1: the pair is logged with the switch off, the other
        session moves to another branch, and the notice is delivered at a later
        read from a detail rebuilt then. The delivered row keeps that detail as
        ``shown``. The would_deliver row keeps the names as they were logged."""
        a, b = wt(repo, "a"), wt(repo, "b")
        edit(db, "s1", a, T, a / "src" / "app.py", "t1")
        read = {"tool_name": "Read", "tool_input": {"file_path": str(b / "src" / "app.py")}, "tool_response": {}}
        assert said(db, "PostToolUse", "s2", b, T + 2 * MIN, tool_use_id="t2", **read) is None
        git("-C", str(a), "checkout", "-q", "-b", "agent/abc-103-gamma")
        tool_ok(db, "s1", a, T + 2.5 * MIN, "Bash", {"command": "ls"}, "t3")
        switch_on(db, "same_file")
        text = said(db, "PostToolUse", "s2", b, T + 3 * MIN, tool_use_id="t4", **read)
        ((_, _, _, logged),) = delivered(db, "same_file")
        ((_, _, _, _, detail),) = sent(db)
        assert "branch agent/abc-103-gamma" in text and logged["other"]["branch"] == "agent/abc-101-a"
        assert detail["chars"] == len(text) and detail["shown"]["other"]["branch"] == "agent/abc-103-gamma"
        assert notice.assemble([notice.lines("same_file", detail["shown"])])[0] == text

    def test_with_the_switch_off_a_logged_pair_costs_no_more_lookups(self, db, repo, monkeypatch):
        """Three reads with the switch off: one would_deliver row, nothing
        delivered, and after the first read the other session is not looked
        up again."""
        a, b = wt(repo, "a"), wt(repo, "b")
        edit(db, "s1", a, T, a / "src" / "app.py", "t1")
        read = {"tool_name": "Read", "tool_input": {"file_path": str(b / "src" / "app.py")}, "tool_response": {}}
        said(db, "PostToolUse", "s2", b, T + 2 * MIN, tool_use_id="t2", **read)
        looked, real = [], observe._shown
        monkeypatch.setattr(observe, "_shown", lambda *args, **kwargs: looked.append(1) or real(*args, **kwargs))
        for n in (3, 4):
            assert said(db, "PostToolUse", "s2", b, T + n * MIN, tool_use_id=f"t{n}", **read) is None
        assert len(delivered(db, "same_file")) == 1 and sent(db) == [] and looked == []

    def test_a_pending_pair_whose_session_no_longer_counts_is_not_delivered(self, db, repo):
        """D24 runs again when a pending notice is retried: the other session
        ended in this worktree before the notice was delivered."""
        a = wt(repo, "a")
        edit(db, "s1", a, T, a / "src" / "app.py", "t1")
        read = {"tool_name": "Read", "tool_input": {"file_path": str(a / "src" / "app.py")}, "tool_response": {}}
        said(db, "PostToolUse", "s2", a, T + MIN, tool_use_id="t2", **read)
        assert len(delivered(db, "same_file")) == 1
        fire(db, "SessionEnd", "s1", a, T + 2 * MIN, reason="other")
        switch_on(db, "same_file")
        assert said(db, "PostToolUse", "s2", a, T + 3 * MIN, tool_use_id="t3", **read) is None
        assert sent(db) == []

    def test_a_delivered_row_names_only_the_sessions_the_text_lists(self, db, repo):
        """Codex run 2: six ticket holders, five listed and "and 1 more". The
        would_deliver row keeps all six, the delivered row names the five."""
        for n in range(6):
            git("-C", str(repo), "worktree", "add", "-q", "-b", f"agent/abc-101-w{n}", str(wt(repo, f"w{n}")))
            start(db, f"h{n}", wt(repo, f"w{n}"), T + n)
        switch_on(db, "holders")
        start(db, "s2", wt(repo, "b"), T + MIN)
        text = said(db, "UserPromptSubmit", "s2", wt(repo, "b"), T + 2 * MIN, prompt="Continue ABC-101")
        assert sum(line.startswith("- ") for line in text.split("\n")) == 5 and text.endswith("\nand 1 more")
        holders = [session_record(db, f"h{n}")[0] for n in range(6)]
        (_, _, records, _), = delivered(db, "first_prompt")
        assert records == sorted(holders)
        (row,) = sent(db)
        assert row[1] == "first_prompt" and row[2] == sorted(holders[1:])

    def test_a_delivered_roster_names_only_the_sessions_it_lists(self, db, repo, tmp_path):
        """Codex run 2: a session that names nothing is not listed, so its
        record is not in the delivered row. The would_deliver row keeps it."""
        desk = tmp_path / "desk"
        desk.mkdir()
        edit(db, "lead", desk, T, repo / "src" / "app.py", "t1")
        tool_ok(db, "lead", desk, T + 61 * MIN, "Bash", {"command": "ls"}, "t2")
        start(db, "s1", wt(repo, "a"), T + 61 * MIN + 1)
        switch_on(db, "roster")
        assert said(db, "SessionStart", "s2", wt(repo, "b"), T + 62 * MIN, source="startup") == (
            HEADER + "\nOther sessions active in this repo in the last 60 minutes:\n"
            "- worktree a, branch agent/abc-101-a, ticket ABC-101, seen just now")
        lead, s1 = session_record(db, "lead")[0], session_record(db, "s1")[0]
        (_, _, records, _), = [d for d in delivered(db, "session_start") if d[0] == "s2"]
        assert sorted(records) == sorted([lead, s1])
        (row,) = sent(db)
        assert row[2] == [s1]

    def test_the_hook_prints_the_notice_as_json_and_exits_0(self, db, repo, monkeypatch, capsys):
        a, b = wt(repo, "a"), wt(repo, "b")
        switch_on(db, "roster")
        edit(db, "s1", a, observe.time.time() - 4 * MIN, a / "src" / "app.py", "t1")
        payload = {"hook_event_name": "SessionStart", "session_id": "s2", "cwd": str(b), "source": "startup"}
        monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps(payload)))
        assert hook_entry.main(["--db", db]) == 0
        printed = capsys.readouterr()
        assert printed.err == ""
        assert json.loads(printed.out) == {"hookSpecificOutput": {"hookEventName": "SessionStart", "additionalContext": self.ROSTER}}
        assert [m for _, m, _, _, _ in sent(db)] == ["session_start"]

    def test_a_notice_whose_write_fails_is_not_logged_and_is_offered_again(self, db, repo, monkeypatch):
        """Codex run 3: a notice counts as delivered only once the hook has
        written and flushed it. A write that fails logs no delivered row."""
        a, b = wt(repo, "a"), wt(repo, "b")
        switch_on(db, "same_file")
        edit(db, "s1", a, observe.time.time() - 2 * MIN, a / "src" / "app.py", "t1")

        class Closed(io.StringIO):
            def write(self, text):
                raise OSError("stdout is closed")

        def read(tuid, out):
            payload = {"hook_event_name": "PostToolUse", "session_id": "s2", "cwd": str(b), "tool_name": "Read",
                       "tool_input": {"file_path": str(b / "src" / "app.py")}, "tool_use_id": tuid, "tool_response": {}}
            monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps(payload)))
            monkeypatch.setattr(sys, "stdout", out)
            assert hook_entry.main(["--db", db]) == 0
            return out

        read("t2", Closed())
        assert sent(db) == [] and len(delivered(db, "same_file")) == 1
        printed = read("t3", io.StringIO()).getvalue()
        assert json.loads(printed)["hookSpecificOutput"]["additionalContext"].startswith(
            HEADER + "\nsrc/app.py was edited 2 min ago by another session in worktree a")
        assert [m for _, m, _, _, _ in sent(db)] == ["same_file"]
        assert read("t4", io.StringIO()).getvalue() == ""
        with open(f"{db}.errors.log") as fh:
            assert [ln.rstrip("\n").split("\t")[-1] for ln in fh] == ["OSError"]

    def test_a_notice_written_to_a_closed_pipe_exits_0_and_is_offered_again(self, db, repo):
        """The hook script with stdout a pipe whose read end is closed: the flush
        fails, and the interpreter failed again flushing at exit, so the hook
        exited 120 with a line on stderr. It must exit 0, say nothing, log no
        delivered row, and deliver the notice at the next read."""
        a, b = wt(repo, "a"), wt(repo, "b")
        switch_on(db, "same_file")
        edit(db, "s1", a, time.time() - 2 * MIN, a / "src" / "app.py", "t1")
        script = os.path.join(os.path.dirname(os.path.dirname(__file__)), "src", "swarm_memory", "hook.py")

        def read(tuid, stdout):
            payload = {"hook_event_name": "PostToolUse", "session_id": "s2", "cwd": str(b), "tool_name": "Read",
                       "tool_input": {"file_path": str(b / "src" / "app.py")}, "tool_use_id": tuid, "tool_response": {}}
            return subprocess.run([sys.executable, "-I", "-S", script, "--db", db], input=json.dumps(payload).encode(),
                                  stdout=stdout, stderr=subprocess.PIPE, timeout=30)

        reader, writer = os.pipe()
        os.close(reader)
        try:
            res = read("t2", writer)
        finally:
            os.close(writer)
        assert (res.returncode, res.stderr) == (0, b"")
        assert sent(db) == [] and len(delivered(db, "same_file")) == 1
        with open(f"{db}.errors.log") as fh:
            assert [ln.rstrip("\n").split("\t")[-1] for ln in fh] == ["BrokenPipeError"]
        res = read("t3", subprocess.PIPE)
        assert res.returncode == 0 and json.loads(res.stdout)["hookSpecificOutput"]["additionalContext"].startswith(
            HEADER + "\nsrc/app.py was edited 2 min ago by another session in worktree a")
        assert [m for _, m, _, _, _ in sent(db)] == ["same_file"]

    def test_two_overlapping_reads_can_both_offer_a_same_file_notice(self, db, repo):
        """At least once, not exactly once: two calls of one session on one file
        that overlap both find the notice not yet delivered before either
        confirms it, so both print it, and its dedupe key keeps one row."""
        a, b = wt(repo, "a"), wt(repo, "b")
        switch_on(db, "same_file")
        edit(db, "s1", a, T, a / "src" / "app.py", "t1")
        deliveries = []
        for n in (2, 3):
            payload = {"hook_event_name": "PostToolUse", "session_id": "s2", "cwd": str(b), "tool_name": "Read",
                       "tool_input": {"file_path": str(b / "src" / "app.py")}, "tool_use_id": f"t{n}", "tool_response": {}}
            deliveries.append(observe.run(json.dumps(payload), db_arg=db, ts=T + n * MIN))
        assert all(d is not None for d in deliveries)
        for d in deliveries:
            observe.confirm(d)
        assert [m for _, m, _, _, _ in sent(db)] == ["same_file"]

    def test_a_busy_store_at_confirm_logs_nothing_counts_a_skip_and_raises_nothing(self, db, repo):
        """Codex run 3: the notice was written, the store is busy, so the
        confirm step skips and counts it; the notice may be offered once more."""
        a, b = wt(repo, "a"), wt(repo, "b")
        switch_on(db, "same_file")
        edit(db, "s1", a, T, a / "src" / "app.py", "t1")
        payload = {"hook_event_name": "PostToolUse", "session_id": "s2", "cwd": str(b), "tool_name": "Read",
                   "tool_input": {"file_path": str(b / "src" / "app.py")}, "tool_use_id": "t2", "tool_response": {}}
        delivery = observe.run(json.dumps(payload), db_arg=db, ts=T + 2 * MIN)
        holder = sqlite3.connect(db, isolation_level=None)
        holder.execute("BEGIN IMMEDIATE")
        try:
            observe.confirm(delivery)
        finally:
            holder.execute("ROLLBACK")
            holder.close()
        assert sent(db) == []
        with open(store.side_file(db, "skips")) as fh:
            assert [ln.split("\t")[1] for ln in fh] == ["PostToolUse"]


class TestSafety:
    def test_the_hook_prints_nothing_and_exits_0(self, db, repo, monkeypatch, capsys):
        """Nothing is delivered yet, even when each of the three lookups logs
        a row. The entry point reads the real clock, so the setup does too."""
        a, b = wt(repo, "a"), wt(repo, "b")
        edit(db, "s1", a, time.time() - 2 * MIN, a / "src" / "app.py", "t1")
        payloads = [
            {"hook_event_name": "SessionStart", "session_id": "s2", "cwd": str(b), "source": "startup"},
            {"hook_event_name": "UserPromptSubmit", "session_id": "s2", "cwd": str(b), "prompt": "Pick up ABC-101"},
            {"hook_event_name": "PostToolUse", "session_id": "s2", "cwd": str(b), "tool_name": "Read",
             "tool_input": {"file_path": str(b / "src" / "app.py")}, "tool_use_id": "t2", "tool_response": {}},
        ]
        for payload in payloads:
            monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps(payload)))
            assert hook_entry.main(["--db", db]) == 0
        assert capsys.readouterr().out == ""
        assert [m for _, m, _, _ in delivered(db)] == ["session_start", "first_prompt", "same_file"]

    def test_the_hook_script_runs_isolated_and_silent(self, db, repo):
        script = os.path.join(os.path.dirname(os.path.dirname(__file__)), "src", "swarm_memory", "hook.py")
        payload = {"hook_event_name": "PostToolUse", "session_id": "s1", "cwd": str(repo), "tool_name": "Read",
                   "tool_input": {"file_path": str(repo / "README.md")}, "tool_use_id": "t1"}
        res = subprocess.run([sys.executable, "-I", "-S", script, "--db", db], input=json.dumps(payload).encode(),
                             capture_output=True, timeout=30)
        assert (res.returncode, res.stdout) == (0, b"")
        assert q(db, "SELECT action FROM record WHERE kind = 'activity'") == [("read",)]

    def test_a_package_that_will_not_load_still_exits_0_and_is_counted(self, db, tmp_path):
        import shutil
        pkg = tmp_path / "copy" / "swarm_memory"
        shutil.copytree(os.path.join(os.path.dirname(os.path.dirname(__file__)), "src", "swarm_memory"), pkg,
                        ignore=shutil.ignore_patterns("__pycache__"))
        (pkg / "observe.py").write_text("def broken(:\n")
        res = subprocess.run([sys.executable, "-I", "-S", str(pkg / "hook.py"), "--db", db], input=b"{}",
                             capture_output=True, timeout=30)
        assert (res.returncode, res.stdout) == (0, b"")
        with open(f"{db}.errors.log") as fh:
            assert [ln.rstrip("\n").split("\t")[-1] for ln in fh] == ["SyntaxError"]

    def test_an_exception_is_counted_and_never_raised(self, db, repo, monkeypatch):
        def boom(*_):
            raise RuntimeError("handler broke")
        monkeypatch.setitem(observe._HANDLERS, "PostToolUse", boom)
        tool_ok(db, "s1", repo, T, "Bash", {"command": "ls"}, "t1")
        observe.run("not json", db_arg=db, ts=T)
        rows = q(db, "SELECT hook, detail FROM event WHERE kind = 'hook_error' ORDER BY id")
        assert [(h, json.loads(d)) for h, d in rows] == [("PostToolUse", {"type": "RuntimeError"}),
                                                          (None, {"type": "JSONDecodeError"})]
        assert q(db, "SELECT count(*) FROM record") == [(0,)]

    def test_a_busy_store_is_skipped_and_counted(self, db, repo):
        start(db, "s1", repo, T)
        holder = sqlite3.connect(db, isolation_level=None)
        holder.execute("BEGIN IMMEDIATE")
        try:
            edit(db, "s1", repo, T + 1, repo / "README.md", "t1")
        finally:
            holder.execute("ROLLBACK")
            holder.close()
        assert q(db, "SELECT count(*) FROM record WHERE kind = 'activity'") == [(0,)]
        with open(store.side_file(db, "skips")) as fh:
            assert [ln.split("\t")[1] for ln in fh] == ["PostToolUse"]

    def test_the_store_is_private_and_in_wal_mode(self, db, repo):
        start(db, "s1", repo, T)
        assert stat.S_IMODE(os.stat(db).st_mode) == 0o600
        assert q(db, "PRAGMA journal_mode") == [("wal",)]

    def test_no_part_of_a_failed_calls_output_reaches_the_store_or_report(self, db, repo):
        """The store keeps a failed call's exit code, kind and a keyed hash of
        its signature, and no text from its output. Each error is a shape that
        a stored head or signature once leaked; none of its made-up words may
        appear in the store, the links or the report."""
        words = ("hunterpw", "zxcvbnmasd", "qwertyui", "plughxyzzy", "zorblax", "wibblewobble", "ploverpw",
                 "wobblegong", "snorkelpw", "snorkeltok", "elauth", "blorptastic", "frobnicate", "grommetpw",
                 "quibbleish", "escapedpw", "zqvmarker", "longtokenab")
        # Each made-up credential is split where its shape forms, so no literal
        # here looks like a credential to a secret scanner.
        errors = [
            "Exit code 1\nerror: zqvmarker authentication failed password" + "=hunterpw for user app",
            "Exit code 22\ncurl: error 401 with Authorization: Bear" + "er zxcvbnmasd for the api",
            "Exit code 2\nfatal: could not connect to postgresql://app" + ":qwertyui@db.internal/main",
            'Exit code 1\nerror: invalid config {"pass' + 'word": "plughxyzzy", "user": "app"}',
            'Exit code 1\nerror: login failed password' + '="zorblax quixotic" for app',
            "Exit code 1\nerror: connection failed with PGPASS" + "WORD=wibblewobble set",
            "Exit code 1\nerror: dbcli --pass" + "word ploverpw failed to connect",
            'Exit code 1\nerror: sync --api' + '-key "fizzle wobblegong" refused by the server',
            'Exit code 1\nerror: bad config {"pass' + 'word":"wobble\\"snorkelpw"} rejected by the server',
            'Exit code 1\nerror: bad config {\\"api' + '_key\\":\\"glimmer snorkeltok\\"} rejected',
            'Exit code 1\nerror: header Authorization: "Bas' + 'ic snork\\"elauth" was refused today',
            "Exit code 22\nerror: curl --user app" + ":blorptastic https://api.internal failed",
            "Exit code 22\nerror: curl -uapp" + ":frobnicate -X POST https://api.internal failed",
            "Exit code 1\nerror: login --pass" + "word 'prefix'\\''grommetpw' was refused",
            "Exit code 1\nfatal: could not connect to https://app" + ":snork@quibbleish@db.internal/main",
            "Exit code 1\nerror: login --pass" + "word prefix\\ escapedpw failed",
            "Exit code 1\nerror: invalid api key " + "longtoken" + "Ab" * 12 + " for this request",
        ]
        for n, err in enumerate(errors):
            tool_fail(db, "s1", repo, T + n, "Bash", {"command": f"tool{n} run"}, err, f"t{n}")
        infos = [json.loads(i) for (i,) in q(db, "SELECT info FROM record WHERE kind = 'failure'")]
        assert len(infos) == len(errors)
        assert all(set(i) <= {"exit", "sig_hash"} for i in infos)
        keys = q(db, "SELECT key FROM link WHERE type = 'signature'")
        assert len(keys) == sum(replay.failure_signature(e) is not None for e in errors)
        assert all(re.fullmatch(r"[0-9a-f]{32}", k) for (k,) in keys)
        stored = "\n".join(str(row) for table in ("event", "record", "link")
                           for row in q(db, f"SELECT * FROM {table}"))  # noqa: S608
        text = (stored + report.build(db)).lower()
        for word in words:
            assert word not in text, word

    def test_the_signature_key_is_made_once_private_and_repeats_match(self, db, repo):
        err = "Exit code 2\nmake: *** [build] Error 2"
        tool_fail(db, "s1", repo, T, "Bash", {"command": "make build"}, err, "t1")
        tool_fail(db, "s2", repo, T + 1, "Bash", {"command": "make build"}, err, "t2")
        key_file = store.key_path(db)
        assert stat.S_IMODE(os.stat(key_file).st_mode) == 0o600 and os.path.getsize(key_file) == store.KEY_BYTES
        with open(key_file, "rb") as fh:
            expected = store.signature_hash(fh.read(), replay.failure_signature(err))
        assert q(db, "SELECT key FROM link WHERE type = 'signature'") == [(expected,), (expected,)]

    def test_a_missing_key_makes_a_new_one_and_logs_it(self, db, repo):
        """Hashes made under a lost key no longer match new ones, so the new key
        is logged with the number of hashes made before it."""
        err = "Exit code 2\nmake: *** [build] Error 2"
        tool_fail(db, "s1", repo, T, "Bash", {"command": "make build"}, err, "t1")
        os.remove(store.key_path(db))
        tool_fail(db, "s1", repo, T + 1, "Bash", {"command": "make build"}, err, "t2")
        (a,), (b,) = q(db, "SELECT key FROM link WHERE type = 'signature' ORDER BY record_id")
        assert a != b
        (detail,), = q(db, "SELECT detail FROM event WHERE kind = 'signature_key_new'")
        assert json.loads(detail) == {"earlier_signatures": 1}

    def test_a_key_file_of_the_wrong_size_is_an_error_and_is_kept(self, db, repo):
        start(db, "s1", repo, T)
        with open(store.key_path(db), "wb") as fh:
            fh.write(b"short")
        tool_fail(db, "s1", repo, T + 1, "Bash", {"command": "make build"}, "Exit code 2\nmake: *** [build] Error 2",
                  "t1")
        assert [json.loads(d)["type"] for (d,) in q(db, "SELECT detail FROM event WHERE kind = 'hook_error'")] == [
            "ValueError"]
        with open(store.key_path(db), "rb") as fh:
            assert fh.read() == b"short"

    def test_a_version_1_store_is_migrated_to_hash_only_once(self, db):
        """Version 1 kept a redacted error head and the signature text. Opening
        it with this code hashes the signature in the record and the link and
        drops the head, and the later row migrations run in the same call. A
        record already without text keeps its hash."""
        old_sig = "error: login failed for user <q>"
        con = sqlite3.connect(db, isolation_level=None)
        con.executescript(store.SCHEMA)
        con.execute("PRAGMA user_version=1")
        rows = [(1, {"head": "error: login failed for user 'zorkquill'", "sig": old_sig, "exit": 1,
                     "program": "login"}),
                (2, {"exit": 2, "program": "make"}),
                (3, {"sig_hash": "0" * 32, "exit": 1, "program": "make"})]
        for rid, info in rows:
            con.execute("INSERT INTO record (id, kind, ts, session_id, tool, action, status, tool_use_id, info)"
                        " VALUES (?, 'failure', ?, 's1', 'Bash', 'command or tool failure', 'open', ?, ?)",
                        (rid, T, f"t{rid}", json.dumps(info)))
        con.execute("INSERT INTO link VALUES (1, 'signature', ?, ?)", (old_sig, T))
        con.execute("INSERT INTO link VALUES (3, 'signature', ?, ?)", ("0" * 32, T))
        con.close()
        store.connect(db).close()
        with open(store.key_path(db), "rb") as fh:
            new = store.signature_hash(fh.read(), old_sig)
        assert {rid: json.loads(i) for rid, i in q(db, "SELECT id, info FROM record ORDER BY id")} == {
            1: {"sig_hash": new, "exit": 1}, 2: {"exit": 2}, 3: {"sig_hash": "0" * 32, "exit": 1}}
        assert q(db, "SELECT record_id, key FROM link ORDER BY record_id") == [(1, new), (3, "0" * 32)]
        assert q(db, "PRAGMA user_version") == [(store.SHELL_DROPPED_VERSION,)]
        con = sqlite3.connect(db, isolation_level=None)
        assert store.migrate_to_hash_only(con, db) == {}
        con.close()
        dump = "\n".join(str(row) for table in ("event", "record", "link")
                         for row in q(db, f"SELECT * FROM {table}"))  # noqa: S608
        assert "zorkquill" not in dump and "login failed" not in dump

    def test_a_migrated_store_is_rewritten_so_no_old_text_is_left_in_its_bytes(self, db):
        """Review finding: the migration replaced the values, but SQLite keeps a
        replaced value in the page's free space and in WAL frames, so the old
        text could still be read from the file. The rewrite clears both."""
        texts = ["fatal: zorkmarker needed a single revision", "SyntaxError: plughmarker unterminated literal"]
        version_1_store(db, texts)
        other_hook = sqlite3.connect(db, isolation_level=None)  # holds the store open, as live hooks do
        other_hook.execute("SELECT count(*) FROM record").fetchone()
        store.connect(db).close()
        assert q(db, "PRAGMA user_version") == [(store.SHELL_DROPPED_VERSION,)]
        rows = "\n".join(str(r) for t in ("record", "link") for r in q(db, f"SELECT * FROM {t}"))  # noqa: S608
        assert "zorkmarker" not in rows and "plughmarker" not in rows
        assert b"zorkmarker" in raw_bytes(db) and b"plughmarker" in raw_bytes(db)
        con = store.connect(db)
        assert store.purge_freed_text(con) is True
        con.close()
        other_hook.close()
        data = raw_bytes(db)
        assert b"zorkmarker" not in data and b"plughmarker" not in data
        assert q(db, "PRAGMA user_version") == [(store.SCHEMA_VERSION,)]
        assert q(db, "SELECT count(*) FROM record WHERE kind = 'failure'") == [(2,)]

    def test_the_rewrite_steps_back_from_a_writer_or_a_reader_and_retries(self, db):
        """It never waits past the busy timeout: a writer holding the lock, or a
        reader on an older snapshot, leaves the store at version 7 for later."""
        version_1_store(db, ["fatal: zorkmarker needed a single revision"])
        con = store.connect(db)
        holder = sqlite3.connect(db, isolation_level=None)
        holder.execute("BEGIN IMMEDIATE")
        assert store.purge_freed_text(con) is False
        holder.execute("ROLLBACK")
        holder.execute("BEGIN")
        holder.execute("SELECT count(*) FROM record").fetchone()
        assert store.purge_freed_text(con) is False
        assert q(db, "PRAGMA user_version") == [(store.SHELL_DROPPED_VERSION,)]
        holder.execute("COMMIT")
        holder.close()
        assert store.purge_freed_text(con) is True
        con.close()
        assert b"zorkmarker" not in raw_bytes(db)

    def test_only_a_session_hook_rewrites_the_store_and_a_new_store_needs_none(self, db, repo, tmp_path):
        version_1_store(db, ["fatal: zorkmarker needed a single revision"])
        tool_ok(db, "s1", repo, T, "Bash", {"command": "ls"}, "t9")
        assert q(db, "PRAGMA user_version") == [(store.SHELL_DROPPED_VERSION,)]
        start(db, "s1", repo, T + 1)
        assert q(db, "PRAGMA user_version") == [(store.SCHEMA_VERSION,)]
        assert b"zorkmarker" not in raw_bytes(db)
        store.connect(db).close()
        assert q(db, "PRAGMA user_version") == [(store.SCHEMA_VERSION,)]
        fresh = str(tmp_path / "fresh" / "observe.sqlite3")
        start(fresh, "s2", repo, T)
        assert q(fresh, "PRAGMA user_version") == [(store.SCHEMA_VERSION,)]

    @pytest.mark.parametrize("version", [1, 2])
    def test_an_old_store_has_clean_rows_after_one_hook_while_the_rewrite_waits(self, db, repo, version):
        """Review finding (run 13): a version 1 store stopped at version 2, and
        connect() ran no migration there, so the later row cleanups waited for
        the byte rewrite, which a reader on an older snapshot holds off for as
        long as it stays open. One hook call now takes the rows to version 7,
        and only the rewrite to 8 waits."""
        key, root = os.path.realpath(repo / ".git"), os.path.realpath(repo)
        cred = "curl --user " + "alice" + ":" + "hunterpw"
        sig = "curl: (22) error 401 zorksig"
        failure = {"head": sig, "sig": sig} if version == 1 else {"sig_hash": "a" * 32}
        con = sqlite3.connect(db, isolation_level=None)
        con.execute("PRAGMA journal_mode=WAL")
        con.executescript(store.SCHEMA)
        con.execute(f"PRAGMA user_version={version}")
        con.execute("INSERT INTO record (id, kind, ts, session_id, tool, action, tool_use_id, info)"
                    " VALUES (1, 'failure', ?, 's0', 'Bash', 'command or tool failure', 't1', ?)",
                    (T, json.dumps({**failure, "exit": 22, "program": cred})))
        con.execute("INSERT INTO record (id, kind, ts, session_id, tool, action, tool_use_id)"
                    " VALUES (2, 'failure', ?, 's0', 'Read', 'command or tool failure', 't2')", (T,))
        link_rows = [(1, "signature", sig if version == 1 else "a" * 32), (1, "program", cred),
                     (2, "file", f"{key}::no such zorkpath.txt"), (2, "worktree", root)]
        con.executemany("INSERT INTO link VALUES (?, ?, ?, ?)", [(*row, T) for row in link_rows])
        con.execute("INSERT INTO event (ts, kind, hook, detail) VALUES (?, 'hook_error', 'PostToolUse', ?)",
                    (T, json.dumps({"type": "NameError", "message": "name 'zorkmsg' is not defined"})))
        con.close()
        reader = sqlite3.connect(db, isolation_level=None)  # an older snapshot the checkpoint cannot pass
        reader.execute("BEGIN")
        reader.execute("SELECT count(*) FROM record").fetchone()
        start(db, "s1", repo, T + 1)
        assert q(db, "PRAGMA user_version") == [(store.SHELL_DROPPED_VERSION,)]
        dump = "\n".join(str(row) for table in ("event", "record", "link")
                         for row in q(db, f"SELECT * FROM {table}"))  # noqa: S608
        for word in ("hunterpw", "zorksig", "zorkpath", "zorkmsg"):
            assert word not in dump, word
        assert b"hunterpw" in raw_bytes(db)  # the rewrite could not run yet
        reader.execute("COMMIT")
        reader.close()
        start(db, "s2", repo, T + 2)
        assert q(db, "PRAGMA user_version") == [(store.SCHEMA_VERSION,)]
        data = raw_bytes(db)
        for word in (b"hunterpw", b"zorksig", b"zorkpath", b"zorkmsg"):
            assert word not in data, word

    def test_a_version_3_store_drops_the_recovery_fields_and_their_index(self, db):
        """Version 3 matched a failure to the call that got past it. Opening it
        with this code clears the status, the resolving call and its time, and
        the hashed command, path and directory, and drops the open-failure
        index. The program goes too, since shell command text is no longer
        read. A record without them is left as it is."""
        con = sqlite3.connect(db, isolation_level=None)
        con.executescript(store.SCHEMA)
        con.execute("CREATE INDEX record_open_failures ON record(session_id) WHERE kind = 'failure' AND status = 'open'")
        con.execute(f"PRAGMA user_version={store.PURGED_VERSION}")
        rows = [(1, "resolved", T + 9, {"exit": 2, "sig_hash": "a" * 32, "program": "make", "prefix_key": "p" * 16,
                                         "where": "w" * 16, "resolved_by": "t9"}),
                (2, "open", None, {"exit": 1, "sig_hash": "b" * 32, "program": "cat", "file": "f" * 16}),
                (3, None, None, {"exit": 1, "program": "ls"})]
        for rid, status, ts_end, info in rows:
            con.execute("INSERT INTO record (id, kind, ts, ts_end, session_id, tool, action, status, tool_use_id, info)"
                        " VALUES (?, 'failure', ?, ?, 's1', 'Bash', 'command or tool failure', ?, ?, ?)",
                        (rid, T, ts_end, status, f"t{rid}", json.dumps(info)))
        con.close()
        store.connect(db).close()
        assert {rid: (json.loads(i), status, ts_end) for rid, i, status, ts_end in
                q(db, "SELECT id, info, status, ts_end FROM record ORDER BY id")} == {
            1: ({"exit": 2, "sig_hash": "a" * 32}, None, None),
            2: ({"exit": 1, "sig_hash": "b" * 32}, None, None),
            3: ({"exit": 1}, None, None)}
        assert q(db, "SELECT name FROM sqlite_master WHERE name = 'record_open_failures'") == []
        assert q(db, "PRAGMA user_version") == [(store.SHELL_DROPPED_VERSION,)]
        con = sqlite3.connect(db, isolation_level=None)
        assert store.drop_recovery(con) == {}
        con.close()

    def test_a_version_4_store_is_brought_to_todays_rules_and_rewritten(self, db, repo):
        """Review finding: a version 4 store kept a program an older rule let
        through (a whole curl command that ``env -S`` carried, its ``--user``
        value included), and the report printed it. Opening the store applies
        today's rules to what it holds, shell command activity and every
        program included, and a session hook then rewrites the file, so the
        text is gone from the rows, the report and the raw bytes."""
        key, root = os.path.realpath(repo / ".git"), os.path.realpath(repo)
        bad = "curl --user alice" + ":hunterpw"
        con = sqlite3.connect(db, isolation_level=None)
        con.execute("PRAGMA journal_mode=WAL")
        con.executescript(store.SCHEMA)
        con.execute(f"PRAGMA user_version={store.RECOVERY_DROPPED_VERSION}")
        records = [(1, "activity", "Bash", {"program": bad}),
                   (2, "failure", "Bash", {"exit": 22, "sig_hash": "a" * 32, "program": bad}),
                   (3, "activity", "Bash", {"program": "git"}),
                   (4, "failure", "Read", None),
                   (5, "failure", "Edit", None)]
        for rid, kind, tool, info in records:
            con.execute("INSERT INTO record (id, kind, ts, session_id, tool, tool_use_id, info)"
                        " VALUES (?, ?, ?, 's1', ?, ?, ?)", (rid, kind, T, tool, f"t{rid}", json.dumps(info) if info else None))
        links = [(1, "program", bad), (2, "program", bad), (3, "program", "git"), (1, "file", f"{key}::README.md"),
                 (4, "file", f"{key}::no such file, alice hunterpw.txt"), (4, "worktree", root),
                 (5, "file", f"{key}::README.md"), (5, "worktree", root)]
        con.executemany("INSERT INTO link VALUES (?, ?, ?, ?)", [(*row, T) for row in links])
        con.execute("INSERT INTO event (ts, kind, hook, detail) VALUES (?, 'hook_error', 'PostToolUse', ?)",
                    (T, json.dumps({"type": "NameError", "message": "name 'hunterpw' is not defined"})))
        con.close()
        assert b"hunterpw" in raw_bytes(db)
        other_hook = sqlite3.connect(db, isolation_level=None)  # holds the store open, as live hooks do
        other_hook.execute("SELECT count(*) FROM record").fetchone()
        con = store.connect(db)
        con.close()
        assert q(db, "PRAGMA user_version") == [(store.SHELL_DROPPED_VERSION,)]
        assert {rid: json.loads(i) if i else None for rid, i in q(db, "SELECT id, info FROM record ORDER BY id")} == {
            2: {"exit": 22, "sig_hash": "a" * 32}, 4: None, 5: None}
        assert q(db, "SELECT record_id, type, key FROM link WHERE type IN ('program', 'file') ORDER BY record_id, type") == [
            (5, "file", f"{key}::README.md")]
        assert [json.loads(d) for (d,) in q(db, "SELECT detail FROM event WHERE kind = 'hook_error'")] == [
            {"type": "NameError"}]
        dump = "\n".join(str(row) for table in ("event", "record", "link")
                         for row in q(db, f"SELECT * FROM {table}"))  # noqa: S608
        assert "hunterpw" not in dump and "hunterpw" not in report.build(db)
        assert b"hunterpw" in raw_bytes(db)  # the rows changed; the file still holds the old pages
        start(db, "s9", repo, T + 1)
        other_hook.close()
        assert q(db, "PRAGMA user_version") == [(store.SCHEMA_VERSION,)]
        assert b"hunterpw" not in raw_bytes(db)
        con = sqlite3.connect(db, isolation_level=None)
        assert store.apply_current_rules(con) == {} and store.drop_shell_records(con) == {}
        con.close()

    def test_a_version_6_store_drops_everything_read_from_shell_commands(self, db, repo, tmp_path):
        """D18 reversed: an older store holds shell command mentions, programs,
        a failed command's file links to the paths its text named, touched_repo
        links those mentions made, and file counts in observed rows. Opening it
        removes them, and a session hook rewrites the file."""
        other = tmp_path / "other"
        git("init", "-q", "-b", "main", str(other))
        (other / "x.py").write_text("x = 1\n")
        key, root = os.path.realpath(repo / ".git"), os.path.realpath(repo)
        okey, oroot = os.path.realpath(other / ".git"), os.path.realpath(other)
        con = sqlite3.connect(db, isolation_level=None)
        con.execute("PRAGMA journal_mode=WAL")
        con.executescript(store.SCHEMA)
        con.execute(f"PRAGMA user_version={store.RULES_PURGED_VERSION}")
        records = [(1, "session", None, None, None, None),
                   (2, "activity", "Bash", "mention", "t2", {"program": "zorkprog"}),
                   (3, "failure", "Bash", "command or tool failure", "t3",
                    {"exit": 1, "sig_hash": "a" * 32, "program": "zorkprog"}),
                   (4, "activity", "Read", "read", "t4", None)]
        for rid, kind, tool, action, tuid, info in records:
            con.execute("INSERT INTO record (id, kind, ts, session_id, tool, action, tool_use_id, info)"
                        " VALUES (?, ?, ?, 's1', ?, ?, ?, ?)",
                        (rid, kind, T + rid, tool, action, tuid, json.dumps(info) if info else None))
        link_rows = [(1, "session", "s1"), (1, "repo", key), (1, "worktree", root), (1, "touched_repo", okey),
                     (2, "session", "s1"), (2, "repo", okey), (2, "worktree", oroot), (2, "file", f"{okey}::x.py"),
                     (2, "program", "zorkprog"), (3, "session", "s1"), (3, "repo", okey), (3, "worktree", oroot),
                     (3, "file", f"{okey}::x.py"), (3, "program", "zorkprog"), (3, "signature", "a" * 32),
                     (4, "session", "s1"), (4, "repo", key), (4, "worktree", root), (4, "file", f"{key}::README.md")]
        con.executemany("INSERT INTO link VALUES (?, ?, ?, ?)", [(*row, T) for row in link_rows])
        con.execute("INSERT INTO event (ts, kind, hook, session_id, tool, detail)"
                    " VALUES (?, 'observed', 'PostToolUse', 's1', 'Bash', ?)", (T, json.dumps({"activity": 1, "files": 1})))
        con.close()
        assert b"zorkprog" in raw_bytes(db)
        store.connect(db).close()
        assert q(db, "PRAGMA user_version") == [(store.SHELL_DROPPED_VERSION,)]
        assert q(db, "SELECT id, kind FROM record ORDER BY id") == [(1, "session"), (3, "failure"), (4, "activity")]
        assert json.loads(q(db, "SELECT info FROM record WHERE id = 3")[0][0]) == {"exit": 1, "sig_hash": "a" * 32}
        assert sorted(q(db, "SELECT type, key FROM link WHERE record_id = 3")) == sorted(
            [("session", "s1"), ("repo", key), ("worktree", root), ("signature", "a" * 32)])
        assert links(db, 1, "touched_repo") == [] and links(db, 4, "file") == [f"{key}::README.md"]
        assert q(db, "SELECT count(*) FROM link WHERE type = 'program'") == [(0,)]
        assert q(db, "SELECT detail FROM event WHERE kind = 'observed'") == [(None,)]
        assert "zorkprog" not in report.build(db) and "x.py" not in report.build(db)
        start(db, "s9", repo, T + 9)
        assert q(db, "PRAGMA user_version") == [(store.SCHEMA_VERSION,)]
        assert b"zorkprog" not in raw_bytes(db)

    def test_the_second_rewrite_also_steps_back_and_retries(self, db):
        """Rewriting a migrated store never waits past the busy timeout either."""
        con = sqlite3.connect(db, isolation_level=None)
        con.execute("PRAGMA journal_mode=WAL")
        con.executescript(store.SCHEMA)
        con.execute(f"PRAGMA user_version={store.RECOVERY_DROPPED_VERSION}")
        con.execute("INSERT INTO record (id, kind, ts, session_id, info) VALUES (1, 'activity', ?, 's1', ?)",
                    (T, json.dumps({"program": "curl --user zorkmarker"})))
        con.close()
        con = store.connect(db)
        holder = sqlite3.connect(db, isolation_level=None)
        holder.execute("BEGIN IMMEDIATE")
        assert store.purge_freed_text(con) is False
        holder.execute("ROLLBACK")
        holder.close()
        assert q(db, "PRAGMA user_version") == [(store.SHELL_DROPPED_VERSION,)]
        assert store.purge_freed_text(con) is True
        con.close()
        assert q(db, "PRAGMA user_version") == [(store.SCHEMA_VERSION,)]
        assert b"zorkmarker" not in raw_bytes(db)

    def test_the_report_shows_a_short_hash_and_the_tool_use_id(self, db, repo):
        tool_fail(db, "s1", repo, T, "Bash", {"command": "make build"}, "Exit code 2\nmake: *** [build] Error 2",
                  "toolu_x1")
        (sig,), = q(db, "SELECT key FROM link WHERE type = 'signature'")
        out = report.build(db)
        assert "toolu_x1" in out and sig[:12] in out and sig not in out and "make: ***" not in out

    def test_a_shell_call_leaves_nothing_from_its_command(self, db, repo):
        """The hook reads no shell command text. A Bash call whose command holds
        a credential, repo paths, wrappers, cd, git -C or multiline quoting adds
        no activity, and its failure keeps only the exit code, kind and
        signature hash."""
        cred = "alice" + ":hunterpw"
        cmds = [f"env -S 'curl --user {cred}' https://example.invalid {repo}/README.md",
                f"sudo -u alice cat {repo}/src/app.py && cd {wt(repo, 'b')} && git -C src diff -- app.py",
                "export TOKEN='prefix\nhunterpw\nsuffix'\ncat README.md",
                f"bash -lc 'cd {repo} && cat ./README.md' > /tmp/zebralog.txt"]
        for n, cmd in enumerate(cmds):
            tool_ok(db, "s1", repo, T + n, "Bash", {"command": cmd}, f"ok{n}")
            tool_fail(db, "s1", repo, T + n, "Bash", {"command": cmd}, "Exit code 22\ncurl: (22) error 401", f"fail{n}")
        assert q(db, "SELECT count(*) FROM record WHERE kind = 'activity'") == [(0,)]
        infos = [json.loads(i) for (i,) in q(db, "SELECT info FROM record WHERE kind = 'failure'")]
        assert len(infos) == len(cmds) and all(set(i) <= {"exit", "sig_hash"} for i in infos)
        assert {t for (t,) in q(db, "SELECT DISTINCT type FROM link")} == {"session", "repo", "worktree", "signature"}
        dump = "\n".join(str(row) for table in ("event", "record", "link")
                         for row in q(db, f"SELECT * FROM {table}"))  # noqa: S608
        text = (dump + report.build(db)).lower()
        for word in ("hunterpw", "alice", "--user", "example.invalid", "readme", "app.py", "zebralog", "sudo", "curl"):
            assert word not in text, word

    def test_a_failed_file_tool_path_that_names_no_file_is_not_stored(self, db, repo):
        """A failed Read or Edit kept its path whether or not the file existed,
        so any text given as the path was stored in a file link."""
        tool_fail(db, "s1", repo, T, "Read", {"file_path": f"{repo}/no such file, alice hunterpw.txt"},
                  "File does not exist.", "t1")
        tool_fail(db, "s1", repo, T + 1, "Edit", {"file_path": f"{repo}/README.md"}, "String to replace not found", "t2")
        keys = [k for (k,) in q(db, "SELECT key FROM link WHERE type = 'file'")]
        assert len(keys) == 1 and keys[0].endswith("::README.md")
        assert q(db, "SELECT count(*) FROM record WHERE kind = 'failure'") == [(2,)]
        dump = "\n".join(str(row) for table in ("event", "record", "link")
                         for row in q(db, f"SELECT * FROM {table}"))  # noqa: S608
        assert "hunterpw" not in dump and "hunterpw" not in report.build(db)

    def test_no_prompt_command_or_output_text_is_stored(self, db, repo):
        start(db, "s1", repo, T)
        fire(db, "UserPromptSubmit", "s1", repo, T, prompt="zebraprompt words about README.md")
        tool_ok(db, "s1", repo, T, "Bash", {"command": "echo zebracommand >> README.md"}, "t1",
                tool_response={"stdout": "zebraoutput"})
        tool_fail(db, "s1", repo, T, "Bash", {"command": "grep zebrafail README.md"},
                  "Exit code 1\n" + "zebraerrortail " * 40, "t2")
        dump = "\n".join(str(row) for table in ("event", "record", "link")
                         for row in q(db, f"SELECT * FROM {table}"))  # noqa: S608
        for word in ("zebraprompt", "zebracommand", "zebraoutput", "zebrafail"):
            assert word not in dump
        assert "zebraerrortail" not in dump
