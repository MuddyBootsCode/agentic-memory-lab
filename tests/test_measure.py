"""MUD-872 Phase 3 Slice 3: the measurement script.

Each check builds a scratch store by driving the real hooks at chosen times, in
a real git repo with two linked worktrees, and writes made-up transcripts into a
temporary projects folder. Nothing here reads the live store.
"""

import builtins
import json
import os
import re
import sqlite3
import subprocess
import sys
from datetime import datetime, timezone

import pytest

from swarm_memory import notice, observe, store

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

    def test_a_same_file_notice_delivered_at_a_later_read_takes_the_names_its_text_showed(
            self, db, alpha, beta, projects):
        """The retry rebuilt the text with the branch s1 moved to. The names are
        that text's, from the delivered row, so the branch as logged, which s2
        was never shown, is not found as a mention."""
        edit(db, "s1", alpha, T, alpha / "src" / "app.py", "t1")
        read(db, "s2", beta, T + 2 * MIN, beta / "src" / "app.py", "t2")
        git("-C", str(alpha), "checkout", "-q", "-b", "agent/abc-103-gamma")
        tool(db, "s1", alpha, T + 2.5 * MIN, "Bash", {"command": "ls"}, "t3")
        switch_on(db, "same_file")
        read(db, "s2", beta, T + 3 * MIN, beta / "src" / "app.py", "t4")
        transcript(projects, "s2", agent("s2", T + 3 * MIN + 5, said("agent/abc-101-alpha is still open")))
        (n,) = pick(run(db, projects), kind="same_file", period="after")
        assert (n.source, n.ts) == ("delivered", T + 3 * MIN)
        assert n.names["branch"] == {"agent/abc-103-gamma"} and n.mention == n.mention_first == set()
        write(db, "UPDATE event SET detail = json_remove(detail, '$.shown') WHERE kind = 'delivered'")
        (n,) = pick(run(db, projects), kind="same_file", period="after")
        assert n.names["branch"] == {"agent/abc-101-alpha"}, "a row without shown falls back to the logged row"

    def test_a_same_file_notice_logged_then_delivered_is_one_after_notice(self, db, alpha, beta, projects):
        """MUD-872 Codex run 5: logged with the switch off at a read, delivered
        at the next read a minute later, then one answer. Its notice is the
        delivered one, so the logged row is not a before notice as well."""
        edit(db, "s1", alpha, T, alpha / "src" / "app.py", "t1")
        read(db, "s2", beta, T + 2 * MIN, beta / "src" / "app.py", "t2")
        switch_on(db, "same_file")
        read(db, "s2", beta, T + 3 * MIN, beta / "src" / "app.py", "t3")
        answered(projects, "s2", T + 3 * MIN)
        assert [(n.period, n.source) for n in pick(run(db, projects), kind="same_file")] == [("after", "delivered")]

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


def logged_rows(db, moment):
    return q(db, "SELECT session_id, ts, records, dedupe, detail FROM event WHERE kind = 'would_deliver'"
                 " AND moment = ? ORDER BY id", (moment,))


def forget(db):
    """The old period: the hooks logged nothing under the as-built rules."""
    write(db, "DELETE FROM event WHERE kind = 'would_deliver'")


def rebuilt_and_built(db, projects, sid="s2"):
    """The text of the roster rebuilt for ``sid`` once its as-built row is
    turned into an old-shape row, the text of that as-built row, and the run."""
    ((_sid, ts, records, _k, detail),) = [r for r in logged_rows(db, "session_start") if r[0] == sid]
    forget(db)
    old_row(db, ts, sid, "session_start", json.loads(records), {"repo": "proj", "source": "startup"})
    res = run(db, projects)
    (n,) = pick(res, kind="roster", session=sid)
    return notice.lines("session_start", n.detail), notice.lines("session_start", json.loads(detail)), res


def six_holders(db, alpha):
    """Six sessions on alpha's branch, so each holds ABC-101. k0 starts first and
    is the only one that edits a file. k1 to k5 start a minute apart after it, so
    k0 is the one seen least recently."""
    start(db, "k0", alpha, T)
    edit(db, "k0", alpha, T + MIN / 2, alpha / "src" / "app.py", "t0")
    for k in range(1, 6):
        start(db, f"k{k}", alpha, T + k * MIN)


class TestRecompute:
    def test_the_recompute_gives_the_triples_and_times_the_hooks_logged(self, db, alpha, beta, projects):
        """A read and an edit as the first touch."""
        edit(db, "s1", alpha, T, alpha / "src" / "app.py", "t1")
        read(db, "s2", beta, T + 2 * MIN, beta / "src" / "app.py", "t2")
        edit(db, "s1", alpha, T + 3 * MIN, alpha / "src" / "util.py", "t3")
        edit(db, "s3", beta, T + 4 * MIN, beta / "src" / "util.py", "t4")
        logged = sorted((measure._triple(dedupe), ts) for _s, ts, _r, dedupe, _d in logged_rows(db, "same_file"))
        assert len(logged) == 2
        forget(db)
        got = sorted(((n.session, n.file, n.listed[0]), n.ts) for n in pick(run(db, projects), kind="same_file"))
        assert got == logged and all(n.source == "recomputed" for n in pick(run(db, projects), kind="same_file"))

    def test_the_same_worktree_is_judged_by_the_five_minute_rule_and_an_ended_session_by_its_end(
            self, db, alpha, projects):
        edit(db, "q1", alpha, T, alpha / "src" / "app.py", "t1")
        read(db, "r1", alpha, T + 6 * MIN, alpha / "src" / "app.py", "t2")
        edit(db, "a2", alpha, T + 10 * MIN, alpha / "src" / "util.py", "t3")
        read(db, "r2", alpha, T + 14 * MIN, alpha / "src" / "util.py", "t4")
        edit(db, "e3", alpha, T + 20 * MIN, alpha / "README.md", "t5")
        end(db, "e3", alpha, T + 21 * MIN)
        read(db, "r3", alpha, T + 22 * MIN, alpha / "README.md", "t6")
        forget(db)
        assert [(n.session, n.listed) for n in pick(run(db, projects), kind="same_file")] == [("r2", ["a2"])]

    def test_a_brief_gives_nothing_and_a_triple_can_count_at_a_later_touch(self, db, alpha, beta, projects):
        for w in (alpha, beta):
            (w / "SWARM_BRIEF.md").write_text("x\n")
        edit(db, "s1", alpha, T, alpha / "SWARM_BRIEF.md", "t1")
        read(db, "s2", beta, T + MIN, beta / "SWARM_BRIEF.md", "t2")
        edit(db, "s1", alpha, T + 2 * MIN, alpha / "src" / "app.py", "t3")
        read(db, "s3", alpha, T + 8 * MIN, alpha / "src" / "app.py", "t4")
        tool(db, "s1", alpha, T + 9 * MIN, "Bash", {"command": "ls"}, "t5")
        read(db, "s3", alpha, T + 10 * MIN, alpha / "src" / "app.py", "t6")
        forget(db)
        assert [(n.session, n.listed, n.ts) for n in pick(run(db, projects), kind="same_file")] == [
            ("s3", ["s1"], T + 10 * MIN)]

    def test_an_old_roster_row_is_judged_again_and_shows_five_of_what_it_keeps(self, db, alpha, beta, projects):
        """The old row names the candidates. A quiet session in the same worktree
        is dropped, one in another worktree is kept, and of six kept five are shown."""
        for k in range(6):
            (beta / f"k{k}.txt").write_text("k\n")
        start(db, "quiet", alpha, T)
        start(db, "far", beta, T + 5 * MIN)
        start(db, "s2", alpha, T + 13 * MIN)
        for k in range(6):
            start(db, f"k{k}", beta, T + 20 * MIN + k)
            edit(db, f"k{k}", beta, T + 20 * MIN + k + 0.5, beta / f"k{k}.txt", f"e{k}")
        start(db, "s3", alpha, T + 27 * MIN)
        forget(db)
        old_row(db, T + 13 * MIN, "s2", "session_start", [rid(db, "quiet"), rid(db, "far")],
                {"repo": "proj", "source": "startup"})
        old_row(db, T + 27 * MIN, "s3", "session_start", [rid(db, f"k{k}") for k in range(6)],
                {"repo": "proj", "source": "startup"})
        res = run(db, projects)
        assert [n.listed for n in pick(res, kind="roster", session="s2")] == [["far"]]
        (n,) = pick(res, kind="roster", session="s3")
        assert (n.listed, n.kept) == ([f"k{k}" for k in (5, 4, 3, 2, 1)], 6)
        assert n.names["file"] == {f"k{k}.txt" for k in (5, 4, 3, 2, 1)}

    def test_an_old_roster_row_with_only_a_quiet_or_ended_candidate_gives_nothing(self, db, alpha, beta, projects):
        start(db, "quiet", alpha, T)
        start(db, "gone", beta, T + MIN)
        end(db, "gone", beta, T + 2 * MIN)
        start(db, "s2", alpha, T + 13 * MIN)
        start(db, "s3", alpha, T + 14 * MIN)
        start(db, "s4", beta, T + 15 * MIN)
        forget(db)
        old_row(db, T + 13 * MIN, "s2", "session_start", [rid(db, "quiet")], {"repo": "proj", "source": "startup"})
        old_row(db, T + 14 * MIN, "s3", "session_start", [rid(db, "gone")], {"repo": "proj", "source": "startup"})
        old_row(db, T + 15 * MIN, "s4", "session_start", [rid(db, "s3")], {"repo": "proj", "source": "startup"})
        assert [(n.session, n.listed) for n in pick(run(db, projects), kind="roster")] == [("s4", ["s3"])]

    def test_an_old_holders_row_is_judged_again(self, db, alpha, beta, projects):
        """The prompt is not stored, so the old row's holders are judged under D24."""
        start(db, "s1", alpha, T)
        start(db, "s2", alpha, T + 13 * MIN)
        start(db, "s3", beta, T + 14 * MIN)
        forget(db)
        old_row(db, T + 14 * MIN, "s2", "first_prompt", [rid(db, "s1")], {"tickets": ["ABC-101"], "files": []})
        old_row(db, T + 15 * MIN, "s3", "first_prompt", [rid(db, "s1")], {"tickets": ["ABC-101"], "files": []})
        got = [(n.session, n.listed, n.asked, n.names["ticket"]) for n in pick(run(db, projects), kind="holders")]
        assert got == [("s3", ["s1"], {"ABC-101"}, {"ABC-101"})]

    def test_a_rebuilt_holder_shows_what_observe_shown_shows(self, db, alpha, beta, projects, tmp_path):
        """MUD-872 Codex run 4: the prompt names a ticket s3 holds in a second
        repo and a file s1 edited in another worktree of this repo.
        observe._shown shows s1's tickets for this repo whatever matched, and
        for s3 the ticket that matched with s3's one repo and its branch. The
        rebuilt notice renders the hook's text, and naming s1's ticket is a
        mention."""
        other = tmp_path / "other"
        git("init", "-q", "-b", "agent/abc-105-elsewhere", str(other))
        (other / "x.py").write_text("x = 1\n")
        git("-C", str(other), "add", ".")
        git("-C", str(other), "commit", "-q", "-m", "init")
        start(db, "s3", other, T)
        start(db, "s1", alpha, T)
        edit(db, "s1", alpha, T + MIN, alpha / "src" / "app.py", "t1")
        prompt(db, "s2", beta, T + 2 * MIN, "Look at src/app.py for ABC-105")
        ((_sid, ts, records, _k, detail),) = logged_rows(db, "first_prompt")
        as_built = json.loads(detail)
        text = notice.lines("first_prompt", as_built)
        assert "- repo other, worktree other, branch agent/abc-105-elsewhere, ticket ABC-105, seen" in "\n".join(text)
        assert "ticket ABC-101" in "\n".join(text)
        forget(db)
        old_row(db, ts, "s2", "first_prompt", json.loads(records),
                {"tickets": as_built["tickets"], "files": as_built["files"]})
        transcript(projects, "s2", agent("s2", ts + 5, said("ABC-101 is open")))
        (n,) = pick(run(db, projects), kind="holders")
        assert n.source == "recomputed" and notice.lines("first_prompt", n.detail) == text
        assert (n.mention, n.mention_first) == ({"ticket"}, {"ticket"})

    def test_a_rebuilt_roster_shows_the_branch_the_other_session_was_on_by_its_transcript(self, db, alpha, beta,
                                                                                           projects):
        """MUD-872 Codex run 6: s1 switches branch in its worktree before the
        notice. The hook shows the branch of the checkout s1's cwd was in at
        that call, and s1's transcript records it, so the rebuilt text is the
        hook's."""
        start(db, "s1", alpha, T)
        edit(db, "s1", alpha, T + MIN, alpha / "src" / "app.py", "t1")
        git("-C", str(alpha), "checkout", "-q", "-b", "agent/abc-103-gamma")
        tool(db, "s1", alpha, T + 2 * MIN, "Bash", {"command": "ls"}, "t2")
        start(db, "s2", beta, S2)
        transcript(projects, "s1",
                   agent("s1", T + MIN + 1, said("editing"), cwd=str(alpha), gitBranch="agent/abc-101-alpha"),
                   agent("s1", T + 2 * MIN + 1, said("switched"), cwd=str(alpha), gitBranch="agent/abc-103-gamma"))
        rebuilt, built, _res = rebuilt_and_built(db, projects)
        assert "branch agent/abc-103-gamma" in built[1] and rebuilt == built

    def test_a_rebuilt_roster_shows_the_branch_of_a_session_that_started_outside_a_repo(self, db, alpha, beta,
                                                                                          projects, tmp_path):
        """s1 started at a desk outside any repo, so it has no info.branch, and
        then worked in alpha. The hook shows alpha's branch."""
        desk = tmp_path / "desk"
        desk.mkdir()
        start(db, "s1", desk, T)
        edit(db, "s1", alpha, T + MIN, alpha / "src" / "app.py", "t1")
        start(db, "s2", beta, S2)
        transcript(projects, "s1", agent("s1", T + 1, said("here"), cwd=str(desk)),
                   agent("s1", T + MIN + 1, said("editing"), cwd=str(alpha), gitBranch="agent/abc-101-alpha"))
        rebuilt, built, _res = rebuilt_and_built(db, projects)
        assert "branch agent/abc-101-alpha" in built[1] and rebuilt == built

    def test_a_rebuilt_roster_shows_no_branch_when_the_session_edits_outside_its_cwd_checkout(self, db, alpha, beta,
                                                                                                projects):
        """s1's cwd is alpha while it edits a file in beta. The hook shows beta,
        the checkout of the edit, and no branch, since that is not where s1's
        cwd is."""
        start(db, "s1", alpha, T)
        edit(db, "s1", alpha, T + MIN, beta / "src" / "app.py", "t1")
        start(db, "s2", beta, S2)
        transcript(projects, "s1",
                   agent("s1", T + MIN + 1, said("editing"), cwd=str(alpha), gitBranch="agent/abc-101-alpha"))
        rebuilt, built, _res = rebuilt_and_built(db, projects)
        assert "worktree beta" in built[1] and "branch" not in built[1] and rebuilt == built

    def test_a_session_with_no_transcript_is_placed_by_info_branch_and_counted(self, db, alpha, beta, projects):
        roster_for_s2(db, alpha, beta)
        rebuilt, built, res = rebuilt_and_built(db, projects)
        assert rebuilt == built and res.placed == (1, 1)
        assert "Sessions placed without a transcript: 1 of 1." in measure.render(res, LATER)

    def test_a_recomputed_roster_renders_the_text_of_the_as_built_detail(self, db, alpha, beta, projects):
        """For a session that stayed in one checkout, the detail the recompute
        builds renders to the text the hook's own detail renders to."""
        start(db, "s1", alpha, T)
        edit(db, "s1", alpha, T + MIN, alpha / "src" / "app.py", "t1")
        start(db, "s2", beta, T + 4 * MIN)
        ((_sid, ts, records, _k, detail),) = logged_rows(db, "session_start")
        forget(db)
        old_row(db, ts, "s2", "session_start", json.loads(records), {"repo": "proj", "source": "startup"})
        (n,) = pick(run(db, projects), kind="roster", session="s2")
        assert n.source == "recomputed" and n.names == NAMES_ALPHA
        assert notice.lines("session_start", n.detail) == notice.lines("session_start", json.loads(detail))

    def test_the_recompute_check_counts_logged_recomputed_and_both(self, db, alpha, beta, projects):
        """Same file by triple. Roster one-sided: of each as-built row's listed
        sessions, how many also count. A session that went back to a checkout it
        had left is placed by the link it added last, so the recompute does not
        count it."""
        edit(db, "s1", alpha, T, alpha / "src" / "app.py", "t1")
        read(db, "s2", beta, T + 2 * MIN, beta / "src" / "app.py", "t2")
        read(db, "s3", beta, T + 3 * MIN, beta / "src" / "app.py", "t3")
        start(db, "s4", beta, T + 4 * MIN)
        for n, cwd in enumerate((alpha, beta, alpha)):
            tool(db, "mover", cwd, T + (5 + n) * MIN, "Bash", {"command": "ls"}, f"m{n}")
        start(db, "r", beta, T + 15 * MIN)
        assert [json.loads(rec) for sid, _t, rec, _k, _d in logged_rows(db, "session_start") if sid == "r"] == [
            [rid(db, "mover"), rid(db, "s1")]]
        assert run(db, projects).check == {"same_file": (2, 2, 2), "roster": (4, 5)}
        write(db, "DELETE FROM event WHERE kind = 'would_deliver' AND session_id = 's3'")
        assert run(db, projects).check == {"same_file": (1, 2, 1), "roster": (4, 5)}

    def test_a_logged_same_file_row_whose_triple_the_recompute_produced_is_dropped(self, db, alpha, beta, projects):
        edit(db, "s1", alpha, T, alpha / "src" / "app.py", "t1")
        read(db, "s2", beta, T + 2 * MIN, beta / "src" / "app.py", "t2")
        forget(db)
        read(db, "s2", beta, T + 3 * MIN, beta / "src" / "app.py", "t3")
        assert [(n.source, n.ts) for n in pick(run(db, projects), kind="same_file")] == [("recomputed", T + 2 * MIN)]


def iso(ts):
    return datetime.fromtimestamp(ts, timezone.utc).isoformat().replace("+00:00", "Z")


def transcript(projects, sid, *records):
    folder = projects / "-scratch-proj"
    folder.mkdir(exist_ok=True)
    with open(folder / f"{sid}.jsonl", "w") as fh:
        for r in records:
            fh.write(json.dumps(r) + "\n")


def human(sid, ts, words, uuid=None, **extra):
    return {"type": "user", "sessionId": sid, "uuid": uuid or f"h{ts}", "timestamp": iso(ts),
            "message": {"role": "user", "content": words}, **extra}


def agent(sid, ts, *blocks, uuid=None, **extra):
    return {"type": "assistant", "sessionId": sid, "uuid": uuid or f"a{ts}", "timestamp": iso(ts),
            "message": {"role": "assistant", "content": list(blocks)}, **extra}


def said(words):
    return {"type": "text", "text": words}


def roster_for_s2(db, alpha, beta):
    """s1 edits app.py in alpha; s2 starts in beta at T+4 min and gets a roster."""
    start(db, "s1", alpha, T)
    edit(db, "s1", alpha, T + MIN, alpha / "src" / "app.py", "t1")
    start(db, "s2", beta, T + 4 * MIN)


S2 = T + 4 * MIN  # the time of s2's roster


class TestWindowAndMention:
    def test_a_roster_at_startup_is_read_from_the_first_answer_to_the_second_prompt(self, db, alpha, beta, projects):
        roster_for_s2(db, alpha, beta)
        transcript(projects, "s2", human("s2", S2 + 5, "first"), agent("s2", S2 + 10, said("I see alpha is busy.")),
                   human("s2", S2 + MIN, "second"), agent("s2", S2 + MIN + 5, said("Working on ABC-101 now.")))
        (n,) = pick(run(db, projects), kind="roster")
        assert (n.window, n.mention_first) == ("read", {"worktree"})

    def test_a_same_file_notice_in_a_turn_is_read_to_the_next_prompt(self, db, alpha, beta, projects):
        edit(db, "s1", alpha, T, alpha / "src" / "app.py", "t1")
        read(db, "s2", beta, T + 2 * MIN, beta / "src" / "app.py", "t2")
        transcript(projects, "s2", human("s2", T + MIN, "go"),
                   agent("s2", T + 1.5 * MIN, {"type": "tool_use", "id": "x", "name": "Read", "input": {}}),
                   agent("s2", T + 2 * MIN + 5, said("agent/abc-101-alpha has it")),
                   human("s2", T + 3 * MIN, "next"), agent("s2", T + 3 * MIN + 5, said("alpha again")))
        (n,) = pick(run(db, projects), kind="same_file")
        assert n.mention_first == {"branch"}

    def test_a_summary_a_tool_result_and_a_non_human_record_do_not_end_the_window(self, db, alpha, beta, projects):
        roster_for_s2(db, alpha, beta)
        transcript(projects, "s2", human("s2", S2 + 5, "first"), agent("s2", S2 + 10, said("ok")),
                   human("s2", S2 + 15, "a summary", isCompactSummary=True),
                   {**human("s2", S2 + 20, "x"), "message": {"role": "user", "content": [
                       {"type": "tool_result", "tool_use_id": "x", "content": "out"}]}},
                   human("s2", S2 + 25, "<system-reminder>r</system-reminder>", isMeta=True),
                   agent("s2", S2 + 30, said("ABC-101 is held")), human("s2", S2 + MIN, "second"))
        (n,) = pick(run(db, projects), kind="roster")
        assert n.mention_first == {"ticket"}

    def test_another_sessions_record_a_sidechain_and_a_repeated_uuid_are_not_read(self, db, alpha, beta, projects):
        roster_for_s2(db, alpha, beta)
        transcript(projects, "s2", agent("s2", S2 - 30, said("nothing"), uuid="dup"),
                   human("s2", S2 + 5, "first"), agent("s2", S2 + 10, said("ok")),
                   agent("zz", S2 + 15, said("alpha")), agent("s2", S2 + 20, said("alpha"), isSidechain=True),
                   agent("s2", S2 + 25, said("alpha"), uuid="dup"), human("s2", S2 + MIN, "second"))
        (n,) = pick(run(db, projects), kind="roster")
        assert (n.window, n.mention_first) == ("read", set())

    def test_no_file_is_no_transcript_and_no_answer_after_the_notice_is_no_turn(self, db, alpha, beta, projects):
        roster_for_s2(db, alpha, beta)
        assert [n.window for n in pick(run(db, projects), kind="roster")] == ["no transcript"]
        transcript(projects, "s2", human("s2", S2 - 30, "before"), agent("s2", S2 - 20, said("alpha")))
        assert [n.window for n in pick(run(db, projects), kind="roster")] == ["no turn"]

    def test_a_name_is_found_only_as_a_whole_name(self):
        for text in ("see src/app.py now", "`src/app.py`", "'src/app.py'", '"src/app.py"', "/x/src/app.py/"):
            assert measure.found("src/app.py", text), text
        assert not measure.found("ABC-1", "ticket ABC-10 is done")
        assert not measure.found("app.py", "the app.pyc file")
        assert not measure.found("ab", "ab is two letters")

    def test_d28_leaves_out_names_the_session_has_from_its_own_work(self):
        names = {"worktree": {"ab"}, "branch": {"agent/abc-101-alpha", "agent/abc-102-beta", "main"},
                 "ticket": {"ABC-101", "ABC-103"}, "file": set()}
        n = measure.Notice("holders", "before", "logged", T, "s2", False, ["s1"], names, asked={"ABC-103"})
        own = {"worktree": {"beta"}, "branch": {"agent/abc-102-beta"}, "ticket": {"ABC-102"}}
        words = "agent/abc-102-beta on main, ab, ABC-103, and agent/abc-101-alpha"
        assert measure.mention(n, words, own, "proj") == ({"branch"}, {"branch", "ticket"})
        opened = measure.Notice("same_file", "before", "logged", T, "s2", False, ["s1"],
                                {"worktree": set(), "branch": set(), "ticket": set(), "file": {"src/app.py"}},
                                file="k::src/app.py")
        assert measure.mention(opened, "editing src/app.py", own, "proj") == (set(), {"file"})

    def test_thinking_and_tool_inputs_are_not_read(self, db, alpha, beta, projects):
        roster_for_s2(db, alpha, beta)
        transcript(projects, "s2", human("s2", S2 + 5, "first"),
                   agent("s2", S2 + 10, {"type": "thinking", "thinking": "alpha has ABC-101"},
                         {"type": "tool_use", "id": "x", "name": "Read", "input": {"file_path": "src/app.py"}}),
                   human("s2", S2 + MIN, "second"))
        (n,) = pick(run(db, projects), kind="roster")
        assert (n.window, n.mention_first) == ("read", set())

    def test_a_worktree_the_session_moves_into_after_the_notice_still_counts_under_d28(self, db, alpha, beta,
                                                                                        projects):
        """MUD-872 Codex run 3: s2 names alpha and its branch, then works from
        alpha. What s2 gained after the notice is not its own for that notice,
        so a later run counts the same."""
        roster_for_s2(db, alpha, beta)
        transcript(projects, "s2", agent("s2", S2 + 5, said("alpha is on agent/abc-101-alpha")))
        tool(db, "s2", alpha, S2 + 6 * MIN, "Bash", {"command": "ls"}, "t9")
        (n,) = pick(run(db, projects), kind="roster")
        assert (n.mention, n.mention_first) == ({"worktree", "branch"}, {"worktree", "branch"})

    def test_a_ticket_the_session_gains_after_the_notice_still_counts_under_d28(self, db, alpha, beta, projects):
        roster_for_s2(db, alpha, beta)
        transcript(projects, "s2", agent("s2", S2 + 5, said("ABC-101 is taken")))
        tool(db, "s2", alpha, S2 + 6 * MIN, "Bash", {"command": "ls"}, "t9")
        (n,) = pick(run(db, projects), kind="roster")
        assert (n.mention, n.mention_first) == ({"ticket"}, {"ticket"})

    def test_a_branch_the_session_switches_to_in_its_checkout_after_the_notice_still_counts(self, db, alpha, beta,
                                                                                             projects):
        """MUD-872 Codex run 4: info.at.since stays when a session switches
        branch in its checkout, so where it is now says nothing of its branch
        at the notice. Its own transcript records do."""
        roster_for_s2(db, alpha, beta)
        git("-C", str(alpha), "checkout", "-q", "-b", "agent/abc-103-gamma")
        git("-C", str(beta), "checkout", "-q", "agent/abc-101-alpha")
        tool(db, "s2", beta, S2 + 6 * MIN, "Bash", {"command": "ls"}, "t9")
        transcript(projects, "s2", human("s2", S2 + 1, "go", gitBranch="agent/abc-102-beta"),
                   agent("s2", S2 + 5, said("agent/abc-101-alpha is the one"), gitBranch="agent/abc-102-beta"))
        (n,) = pick(run(db, projects), kind="roster")
        assert (n.mention, n.mention_first) == ({"branch"}, {"branch"})

    def test_the_branch_the_session_was_on_at_the_notice_stays_its_own_after_it_moves_on(self, db, alpha, beta,
                                                                                           repo, projects):
        """s2 started in alpha, got the notice in beta on beta's branch, named
        that branch and later moved to a third worktree. beta's branch was its
        own at the notice, so it is left out under D28."""
        gamma = repo / ".worktrees" / "gamma"
        git("-C", str(repo), "worktree", "add", "-q", "-b", "agent/abc-104-gamma", str(gamma))
        start(db, "s1", beta, T)
        edit(db, "s1", beta, T + MIN, beta / "src" / "app.py", "t1")
        start(db, "s2", alpha, T + 2 * MIN)
        hook(db, "SessionStart", "s2", beta, S2, source="compact")
        tool(db, "s2", gamma, S2 + 6 * MIN, "Bash", {"command": "ls"}, "t9")
        transcript(projects, "s2", human("s2", S2 + 1, "go", gitBranch="agent/abc-102-beta"),
                   agent("s2", S2 + 5, said("agent/abc-102-beta is busy"), gitBranch="agent/abc-102-beta"))
        (n,) = pick(run(db, projects), kind="roster", ts=S2)
        assert (n.mention, n.mention_first) == (set(), {"branch"})

    def test_a_name_the_session_had_before_the_notice_is_still_left_out(self, db, alpha, beta, projects):
        """s2 worked from alpha before it resumed in beta, so alpha, its branch
        and its ticket are s2's own for the roster at the resume."""
        start(db, "s1", alpha, T)
        edit(db, "s1", alpha, T + MIN, alpha / "src" / "app.py", "t1")
        tool(db, "s2", alpha, T + 3 * MIN, "Bash", {"command": "ls"}, "t0")
        hook(db, "SessionStart", "s2", beta, S2, source="resume")
        transcript(projects, "s2", agent("s2", S2 + 5, said("alpha is on agent/abc-101-alpha for ABC-101")))
        (n,) = pick(run(db, projects), kind="roster")
        assert (n.mention, n.mention_first) == (set(), {"worktree", "branch", "ticket"})

    def test_a_ticket_the_text_does_not_show_is_no_mention(self, db, alpha, beta, projects):
        """MUD-872 Codex run 2: the fourth ticket is "and 1 more" in the text."""
        n = crafted_roster(db, alpha, beta, projects, "ABC-104 is open")
        assert (n.mention, n.mention_first) == (set(), set())
        assert said_again(db, projects, "ABC-103 is open").mention_first == {"ticket"}

    def test_a_branch_shown_cut_is_found_by_its_tail_or_its_full_name(self, db, alpha, beta, projects):
        """MUD-872 Codex run 2: an agent that repeats a shown name repeats the
        cut form. A branch with another ending is not the one shown."""
        tail = shown_tail()
        assert crafted_roster(db, alpha, beta, projects, f"on {tail} now").mention_first == {"branch"}
        assert said_again(db, projects, f"on {LONG} now").mention_first == {"branch"}
        assert said_again(db, projects, f"on {LONG}-v2 now").mention_first == set()

    def test_the_sessions_own_branch_shown_cut_is_left_out_under_d28(self, db, alpha, beta, projects):
        git("-C", str(beta), "checkout", "-q", "-b", LONG)
        n = crafted_roster(db, alpha, beta, projects, f"on {shown_tail()} now")
        assert (n.mention, n.mention_first) == (set(), {"branch"})


LONG = "agent/abc-101-measure-the-notices-shown"
CROWDED = {"worktree": "alpha", "branch": LONG, "tickets": ["ABC-101", "ABC-102", "ABC-103", "ABC-104"],
           "seen_min": 4, "files": [f"src/measure/module_{n}_notices.py" for n in range(3)]}


def shown_tail():
    """The tail of the branch as a roster line with CROWDED shows it, cut."""
    line = notice.lines("session_start", {"sessions": [CROWDED]})[1]
    value = re.search(r"branch (\S+),", line).group(1)
    assert value.startswith(notice.CUT) and LONG.endswith(value[len(notice.CUT):])
    return value[len(notice.CUT):]


def crafted_roster(db, alpha, beta, projects, words):
    """An as-built roster row for s2 at T+1 min that lists s1 as CROWDED, and
    an answer of s2 that says ``words``."""
    start(db, "s1", alpha, T)
    start(db, "s2", beta, T + MIN)
    forget(db)
    old_row(db, T + MIN, "s2", "session_start", [rid(db, "s1")],
            {"source": "startup", "repo": "proj", "sessions": [CROWDED]})
    return said_again(db, projects, words)


def said_again(db, projects, words):
    """The roster notice of ``crafted_roster``, with s2's answer now ``words``."""
    transcript(projects, "s2", agent("s2", T + MIN + 5, said(words)))
    (n,) = pick(run(db, projects), kind="roster")
    return n


def answered(projects, sid, ts, words="ok"):
    """A transcript in which the session answers right after ``ts``."""
    transcript(projects, sid, human(sid, ts + 1, "go"), agent(sid, ts + 5, said(words)))


class TestActionsAndReaction:
    def test_same_file_no_edit_in_30_minutes_is_an_action_and_an_edit_after_10_is_none(self, db, alpha, beta, projects):
        edit(db, "s1", alpha, T, alpha / "src" / "app.py", "t1")
        read(db, "s2", beta, T + 2 * MIN, beta / "src" / "app.py", "t2")
        read(db, "s3", beta, T + 3 * MIN, beta / "src" / "app.py", "t3")
        edit(db, "s3", beta, T + 13 * MIN, beta / "src" / "app.py", "t4")
        got = {n.session: (n.possible, n.action, n.action_first) for n in pick(run(db, projects), kind="same_file")}
        assert got == {"s2": (True, True, True), "s3": (True, False, False)}

    def test_same_file_a_read_of_the_other_copy_before_the_next_edit_is_an_action(self, db, alpha, beta, projects):
        edit(db, "s1", alpha, T, alpha / "src" / "app.py", "t1")
        read(db, "s2", beta, T + 2 * MIN, beta / "src" / "app.py", "t2")
        read(db, "s2", beta, T + 5 * MIN, alpha / "src" / "app.py", "t3")
        edit(db, "s2", beta, T + 14 * MIN, beta / "src" / "app.py", "t4")
        read(db, "s3", beta, T + 3 * MIN, beta / "src" / "app.py", "t5")
        edit(db, "s3", beta, T + 15 * MIN, beta / "src" / "app.py", "t6")
        read(db, "s3", beta, T + 16 * MIN, alpha / "src" / "app.py", "t7")
        got = {n.session: n.action for n in pick(run(db, projects), kind="same_file") if n.listed == ["s1"]}
        assert got == {"s2": True, "s3": False}

    def test_roster_editing_a_listed_sessions_file_within_60_minutes_is_no_action(self, db, alpha, beta, projects):
        start(db, "s1", alpha, T)
        edit(db, "s1", alpha, T + MIN, alpha / "src" / "app.py", "t1")
        start(db, "s2", beta, T + 4 * MIN)
        start(db, "s3", beta, T + 5 * MIN)
        edit(db, "s2", beta, T + 30 * MIN, beta / "src" / "app.py", "t2")
        edit(db, "s3", beta, T + 66 * MIN, beta / "src" / "app.py", "t3")
        got = {n.session: n.action for n in pick(run(db, projects), kind="roster")}
        assert got == {"s2": False, "s3": True}

    def test_roster_with_nothing_to_avoid_is_not_possible_under_d29(self, db, alpha, beta, projects):
        start(db, "s1", alpha, T)
        start(db, "s2", beta, T + MIN)
        (n,) = pick(run(db, projects), kind="roster")
        assert (n.possible, n.action, n.action_first) == (False, None, True)

    def test_six_kept_where_only_the_sixth_edited_a_file_is_not_possible(self, db, alpha, beta, projects):
        """A recomputed roster or holders notice lists the five it shows, as a
        delivered one does, so the sixth's file is not one to avoid. Holders
        are shown in the hook's order, most recently seen first."""
        six_holders(db, alpha)
        start(db, "s2", beta, T + 10 * MIN)
        prompt(db, "s2", beta, T + 11 * MIN, "Fix ABC-101")
        six = [rid(db, f"k{k}") for k in range(6)]
        forget(db)
        old_row(db, T + 10 * MIN, "s2", "session_start", six, {"repo": "proj", "source": "startup"})
        old_row(db, T + 11 * MIN, "s2", "first_prompt", six, {"tickets": ["ABC-101"], "files": []})
        five = [f"k{k}" for k in (5, 4, 3, 2, 1)]
        got = [(n.kind, n.source, n.listed, n.kept, n.possible, n.action) for n in pick(run(db, projects), session="s2")]
        assert got == [("roster", "recomputed", five, 6, False, None), ("holders", "recomputed", five, 6, False, None)]

    def test_a_logged_holders_row_lists_the_five_the_hook_showed(self, db, alpha, beta, projects):
        """The hook names every holder's records in the row, but shows five."""
        six_holders(db, alpha)
        prompt(db, "s2", beta, T + 11 * MIN, "Fix ABC-101")
        (row,) = logged_rows(db, "first_prompt")
        assert len(json.loads(row[2])) == 6 and json.loads(row[4])["more"] == 1
        (n,) = pick(run(db, projects), kind="holders")
        assert (n.kind, n.source, n.listed, n.possible, n.action) == (
            "holders", "logged", [f"k{k}" for k in (5, 4, 3, 2, 1)], False, None)

    def test_a_notice_less_than_60_minutes_old_is_pending_and_in_no_rate(self, db, alpha, beta, projects):
        roster_for_s2(db, alpha, beta)
        answered(projects, "s2", S2, "alpha")
        res = run(db, projects, now=S2 + 30 * MIN)
        (n,) = pick(res, kind="roster")
        assert n.status == "pending"
        c = measure.count([n])
        assert (c["pending"], c["measured"], c["mention"], c["reaction"], c["reaction_first"]) == (1, 0, 0, 0, 0)

    def test_a_subagent_notice_has_its_own_column_and_is_in_no_rate(self, db, alpha, beta, projects):
        edit(db, "s1", alpha, T, alpha / "src" / "app.py", "t1")
        read(db, "s2", beta, T + 2 * MIN, beta / "src" / "app.py", "t2", agent_id="sub1")
        answered(projects, "s2", T + 2 * MIN, "alpha")
        (n,) = pick(run(db, projects), kind="same_file")
        c = measure.count([n])
        assert (n.subagent, n.status, c["subagent"], c["measured"], c["reaction"]) == (True, "subagent", 1, 0, 0)

    def test_a_before_notice_whose_session_is_delivered_one_in_its_turn_is_overlap(self, db, alpha, beta, projects):
        """MUD-872 Codex run 5: a roster logged with the switch off, then a
        same-file notice delivered to s2 ten minutes later in the same turn.
        What s2 did then may answer the delivered notice, so the roster is
        overlap and in no rate."""
        roster_for_s2(db, alpha, beta)
        switch_on(db, "same_file")
        read(db, "s2", beta, S2 + 10 * MIN, beta / "src" / "app.py", "t2")
        transcript(projects, "s2", human("s2", S2 + 1, "go"), agent("s2", S2 + 5, said("alpha is here")),
                   agent("s2", S2 + 10 * MIN + 5, said("done")))
        res = run(db, projects)
        (n,) = pick(res, kind="roster")
        assert n.status == "overlap" and [(m.period, m.source) for m in pick(res, kind="same_file")] == [
            ("after", "delivered")]
        c = measure.count([n])
        assert (c["overlap"], c["measured"], c["mention"], c["reaction"], c["reaction_first"]) == (1, 0, 0, 0, 0)

    def test_a_before_notice_after_its_session_was_shown_a_notice_is_overlap(self, db, alpha, beta, projects):
        """MUD-872 Codex run 6: roster on, holders off. s2 is delivered a roster
        at its start and logs a holders notice at its first prompt. Its answer
        was written after it saw the roster, so the holders notice gives no
        baseline."""
        switch_on(db, "roster")
        start(db, "s1", alpha, T)
        edit(db, "s1", alpha, T + MIN, alpha / "src" / "app.py", "t1")
        start(db, "s2", beta, S2)
        prompt(db, "s2", beta, S2 + MIN, "Fix ABC-101")
        transcript(projects, "s2", human("s2", S2 + MIN, "Fix ABC-101"), agent("s2", S2 + MIN + 5, said("ok")))
        res = run(db, projects)
        assert [n.period for n in pick(res, kind="roster")] == ["after"]
        (n,) = pick(res, kind="holders")
        assert (n.period, n.status) == ("before", "overlap")

    def test_a_before_notice_whose_session_is_delivered_one_after_its_hour_and_turn_is_measured(self, db, alpha,
                                                                                                beta, projects):
        roster_for_s2(db, alpha, beta)
        transcript(projects, "s2", human("s2", S2 + 1, "go"), agent("s2", S2 + 5, said("ok")),
                   human("s2", S2 + 30 * MIN, "next"))
        edit(db, "s1", alpha, S2 + 2 * HOUR - MIN, alpha / "src" / "app.py", "t5")
        switch_on(db, "same_file")
        read(db, "s2", beta, S2 + 2 * HOUR, beta / "src" / "app.py", "t6")
        res = run(db, projects)
        (n,) = pick(res, kind="roster")
        assert n.status == "measured" and len(pick(res, kind="same_file", period="after")) == 1

    def test_a_reaction_is_a_mention_alone_or_an_action_alone(self, db, alpha, beta, projects):
        roster_for_s2(db, alpha, beta)
        start(db, "s3", beta, T + 5 * MIN)
        answered(projects, "s2", S2, "alpha is on it")
        answered(projects, "s3", T + 5 * MIN, "ok")
        edit(db, "s2", beta, T + 10 * MIN, beta / "src" / "app.py", "t2")
        got = {n.session: (bool(n.mention), n.action, n.reaction, n.reaction_first, n.status)
               for n in pick(run(db, projects), kind="roster")}
        assert got == {"s2": (True, False, True, True, "measured"), "s3": (False, True, True, True, "measured")}


SENTINEL = "SENTINEL-QX7V-NOT-TO-BE-SEEN"


def three_notices(db, alpha, beta, projects, prompt_words="Fix ABC-101"):
    """A roster at T+1 min that s2 mentions, a holders notice at T+2 min and a
    same-file notice at T+3 min that it does neither for: it edits the file at T+5 min."""
    edit(db, "s1", alpha, T, alpha / "src" / "app.py", "t1")
    start(db, "s2", beta, T + MIN)
    prompt(db, "s2", beta, T + 2 * MIN, prompt_words)
    read(db, "s2", beta, T + 3 * MIN, beta / "src" / "app.py", "t2")
    edit(db, "s2", beta, T + 5 * MIN, beta / "src" / "app.py", "t3")
    transcript(projects, "s2", human("s2", T + MIN + 1, "go"), agent("s2", T + MIN + 5, said("alpha is here")),
               human("s2", T + 2 * MIN, prompt_words), agent("s2", T + 2 * MIN + 5, said(f"ok {SENTINEL}")),
               agent("s2", T + 3 * MIN + 5, said("done")))


def cli(capsys, *argv, now=LATER):
    code = measure.main(list(argv), now=now)
    return code, capsys.readouterr().out


class TestTableAndCommandLine:
    def test_the_table_has_four_rows_per_kind_and_exact_counts(self, db, alpha, beta, projects, tmp_path, capsys):
        three_notices(db, alpha, beta, projects)
        code, out = cli(capsys, "--db", db, "--projects", str(projects), "--out", str(tmp_path / "out"))
        rows = [line for line in out.splitlines() if line.startswith("| ") and not line.startswith("| Notice")]
        assert code == 0 and [r.split(" | ")[:2] for r in rows] == [
            [f"| {kind}", period] for kind in ("roster", "holders", "same_file")
            for period in ("before, recomputed", "before, logged", "before, all", "after")]
        table = {tuple(r.strip("| ").split(" | ")[:2]): r.strip("| ").split(" | ")[2:] for r in rows}
        header = next(line for line in out.splitlines() if line.startswith("| Notice"))
        assert header.strip("| ").split(" | ")[2:9] == ["Notices", "Subagent", "No transcript", "No turn", "Pending",
                                                        "Overlap", "Measured"]
        assert table[("roster", "before, logged")] == "1 0 0 0 0 0 1 1 1 0 1 1".split()
        assert table[("holders", "before, logged")] == "1 0 0 0 0 0 1 0 1 0 0 0".split()
        assert table[("same_file", "before, logged")] == "1 0 0 0 0 0 1 0 1 0 0 0".split()
        assert table[("roster", "before, all")] == table[("roster", "before, logged")]
        assert table[("same_file", "after")] == ["0"] * 12

    def test_no_transcript_or_prompt_text_and_no_name_reaches_the_output(self, db, alpha, beta, projects, tmp_path,
                                                                        capsys):
        three_notices(db, alpha, beta, projects, prompt_words=f"Fix ABC-101 {SENTINEL}")
        code, out = cli(capsys, "--db", db, "--projects", str(projects), "--out", str(tmp_path / "out"))
        (results,) = (tmp_path / "out").glob("measure-*.json")
        saved = results.read_text()
        assert code == 0 and SENTINEL not in out and SENTINEL not in saved
        assert len(json.loads(saved)["notices"]) == 3
        for name in ("alpha", "beta", "proj", "agent/abc-101-alpha", "ABC-101", "src/app.py", str(tmp_path)):
            assert name not in saved, name

    def test_the_store_is_not_changed_and_a_held_write_lock_does_not_stop_a_run(self, db, alpha, beta, projects,
                                                                               tmp_path, capsys):
        three_notices(db, alpha, beta, projects)
        holder = sqlite3.connect(db, isolation_level=None)
        holder.execute("BEGIN IMMEDIATE")
        try:
            before = {s: open(db + s, "rb").read() for s in ("", "-wal") if os.path.exists(db + s)}
            code, out = cli(capsys, "--db", db, "--projects", str(projects), "--out", str(tmp_path / "out"))
            after = {s: open(db + s, "rb").read() for s in ("", "-wal") if os.path.exists(db + s)}
        finally:
            holder.execute("ROLLBACK")
            holder.close()
        assert code == 0 and "| roster | before, logged | 1 |" in out
        assert after == before

    def test_a_checkpoint_while_the_store_is_read_loses_no_row(self, db, alpha, beta, projects, monkeypatch):
        """A connection that stays open keeps the last rows in the WAL, as a
        running hook does. The moment the WAL is opened as a file, another
        connection checkpoints it into the main file. A copy of the two files
        would pair the main file from before the checkpoint with the WAL from
        after it, and lose the rows. Read through SQLite, it loses none."""
        store.connect(db).close()
        keeper = sqlite3.connect(db)
        keeper.execute("SELECT count(*) FROM event").fetchall()
        try:
            three_notices(db, alpha, beta, projects)
            before = [(n.kind, n.source, n.session, n.ts) for n in run(db, projects).notices]
            real_open = builtins.open

            def open_after_a_checkpoint(file, *args, **kwargs):
                if isinstance(file, (str, os.PathLike)) and os.fspath(file) == db + "-wal":
                    other = sqlite3.connect(db)
                    try:
                        other.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchall()
                    finally:
                        other.close()
                return real_open(file, *args, **kwargs)

            monkeypatch.setattr(builtins, "open", open_after_a_checkpoint)
            after = [(n.kind, n.source, n.session, n.ts) for n in run(db, projects).notices]
        finally:
            keeper.close()
        assert len(before) == 3 and after == before

    @pytest.mark.skipif(os.geteuid() == 0, reason="root can write a folder whatever its mode")
    def test_a_store_in_a_folder_that_cannot_be_written_exits_2_with_one_line(self, db, alpha, beta, projects,
                                                                              tmp_path, capsys):
        """SQLite creates a WAL store's -wal and -shm files for every reader.
        With neither left and a folder it cannot write, the read fails."""
        three_notices(db, alpha, beta, projects)
        assert not os.path.exists(db + "-wal") and not os.path.exists(db + "-shm")
        folder = os.path.dirname(db)
        os.chmod(folder, 0o500)
        try:
            code = measure.main(["--db", db, "--projects", str(projects), "--out", str(tmp_path / "out")], now=LATER)
        finally:
            os.chmod(folder, 0o700)
        out, err = capsys.readouterr()
        assert code == 2 and out == "" and len(err.splitlines()) == 1 and "folder must be writable" in err
        assert not (tmp_path / "out").exists()

    def test_a_store_with_no_rows_prints_zeros_and_exits_0(self, db, projects, tmp_path, capsys):
        store.connect(db).close()
        code, out = cli(capsys, "--db", db, "--projects", str(projects), "--out", str(tmp_path / "out"))
        rows = [line for line in out.splitlines() if line.startswith("| ") and not line.startswith("| Notice")]
        assert code == 0 and len(rows) == 12 and all(r.strip("| ").split(" | ")[2:] == ["0"] * 12 for r in rows)

    def test_the_paths_are_honoured_and_the_default_out_is_the_ignored_results_folder(self, db, alpha, beta,
                                                                                     projects, tmp_path, capsys):
        three_notices(db, alpha, beta, projects)
        code, out = cli(capsys, "--db", db, "--projects", str(projects), "--out", str(tmp_path / "elsewhere"))
        saved = json.loads(next((tmp_path / "elsewhere").glob("measure-*.json")).read_text())
        assert code == 0 and {n["window"] for n in saved["notices"]} == {"read"}
        assert measure.parse_args([]).out == os.path.join(os.path.dirname(os.path.dirname(__file__)), "experiments",
                                                          "measure", "results")

    def test_nothing_written_to_the_out_folder_is_tracked_wherever_it_is(self, db, alpha, beta, projects, repo,
                                                                        capsys):
        """An out folder inside a repo gets a .gitignore holding ``*``. One that
        has its own .gitignore keeps it."""
        three_notices(db, alpha, beta, projects)
        out = repo / "anywhere"
        code, _out = cli(capsys, "--db", db, "--projects", str(projects), "--out", str(out))
        status = subprocess.run(["git", "-C", str(repo), "status", "--porcelain", "--untracked-files=all", "--",
                                 "anywhere"], capture_output=True, text=True, env=GIT_ENV, check=True).stdout
        assert code == 0 and list(out.glob("measure-*.json")) and status == ""
        assert (out / ".gitignore").read_text() == "*\n"
        own = repo / "own"
        own.mkdir()
        (own / ".gitignore").write_text("*.json\n")
        cli(capsys, "--db", db, "--projects", str(projects), "--out", str(own))
        assert (own / ".gitignore").read_text() == "*.json\n"


DAY = 24 * HOUR


def delivered_rosters(db, alpha, beta, at, count, prefix="r"):
    """``count`` sessions start in beta from ``at`` on, one a minute, each
    getting a delivered roster that names an anchor session in alpha."""
    switch_on(db, "roster")
    start(db, f"{prefix}-anchor", alpha, at - MIN)
    for n in range(count):
        start(db, f"{prefix}{n:02d}", beta, at + n * MIN)


def sampled(path):
    return re.findall(r"session (\S+)\n", path.read_text())


def no_git_config(monkeypatch):
    """The script's own git calls read no user or system config."""
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", "/dev/null")
    monkeypatch.setenv("GIT_CONFIG_SYSTEM", "/dev/null")


class TestSample:
    def test_a_sample_git_would_not_ignore_is_not_written(self, db, alpha, beta, projects, repo, capsys, monkeypatch):
        """MUD-872 Codex run 1: the out folder's own .gitignore covers the
        results file but not the sample, so a plain git add would stage
        transcript text. No sample is written, one line says why, and the run
        exits 2 after the table and the results file. With *.md ignored too,
        the sample is written."""
        no_git_config(monkeypatch)
        delivered_rosters(db, alpha, beta, T, 2)
        own = repo / "own"
        own.mkdir()
        (own / ".gitignore").write_text("*.json\n")
        argv = ["--db", db, "--projects", str(projects), "--out", str(own), "--sample", "1"]
        code = measure.main(argv, now=T + 2 * HOUR)
        out, err = capsys.readouterr()
        assert code == 2 and "| roster | after | 2 |" in out and list(own.glob("measure-*.json"))
        assert not list(own.glob("sample-*.md")) and len(err.splitlines()) == 1 and str(own / "sample-") in err
        (own / ".gitignore").write_text("*.json\n*.md\n")
        assert measure.main(argv, now=T + 2 * HOUR) == 0 and len(list(own.glob("sample-*.md"))) == 1

    def test_a_relative_out_is_judged_by_git_at_the_samples_own_path(self, db, alpha, beta, projects, repo, capsys,
                                                                      monkeypatch):
        """MUD-872 Codex run 2: from inside a repo, a relative --out whose
        folder ignores everything but already tracks today's sample. Asked
        about its own path, git says tracked, so the sample is not written."""
        no_git_config(monkeypatch)
        delivered_rosters(db, alpha, beta, T, 2)
        now = T + 2 * HOUR
        results = repo / "results"
        results.mkdir()
        (results / ".gitignore").write_text("*\n")
        name = f"sample-{measure._utc(now, '%Y-%m-%d')}.md"
        (results / name).write_text("tracked\n")
        git("-C", str(repo), "add", "-f", f"results/{name}")
        git("-C", str(repo), "commit", "-q", "-m", "a tracked sample")
        monkeypatch.chdir(repo)
        code = measure.main(["--db", db, "--projects", str(projects), "--out", "results", "--sample", "1"], now=now)
        _out, err = capsys.readouterr()
        assert code == 2 and len(err.splitlines()) == 1 and str(results / name) in err
        assert (results / name).read_text() == "tracked\n"

    def test_a_sample_git_cannot_answer_for_inside_a_repo_is_not_written(self, db, alpha, beta, projects, repo,
                                                                         capsys, monkeypatch):
        """MUD-872 Codex run 3: git exits 128 on its own failures too, so inside
        a work tree only an answer of "ignored" lets the sample be written."""
        no_git_config(monkeypatch)
        delivered_rosters(db, alpha, beta, T, 2)
        own = repo / "own"
        own.mkdir()
        (own / ".gitignore").write_text("*.json\n")
        (repo / ".git" / "config").write_text("[core\n")
        code = measure.main(["--db", db, "--projects", str(projects), "--out", str(own), "--sample", "1"],
                            now=T + 2 * HOUR)
        _out, err = capsys.readouterr()
        assert code == 2 and not list(own.glob("sample-*.md")) and len(err.splitlines()) == 1
        assert str(own / "sample-") in err and "exited 128" in err

    def test_a_sample_inside_a_repo_with_no_git_is_not_written(self, db, alpha, beta, projects, repo, tmp_path,
                                                              capsys, monkeypatch):
        """Even a folder that ignores everything: with no git to ask, no sample."""
        no_git_config(monkeypatch)
        delivered_rosters(db, alpha, beta, T, 2)
        own = repo / "own"
        own.mkdir()
        (own / ".gitignore").write_text("*\n")
        empty = tmp_path / "empty-bin"
        empty.mkdir()
        monkeypatch.setenv("PATH", str(empty))
        code = measure.main(["--db", db, "--projects", str(projects), "--out", str(own), "--sample", "1"],
                            now=T + 2 * HOUR)
        _out, err = capsys.readouterr()
        assert code == 2 and not list(own.glob("sample-*.md")) and len(err.splitlines()) == 1
        assert "git was not found" in err

    def test_an_out_folder_given_through_a_symlink_is_judged_where_it_is(self, db, alpha, beta, projects, repo,
                                                                         tmp_path, capsys, monkeypatch):
        """MUD-872 Codex run 4: --out is a symlink outside the repo to a folder
        in it that ignores only *.json. At its real path the sample is in a work
        tree that does not ignore it."""
        no_git_config(monkeypatch)
        delivered_rosters(db, alpha, beta, T, 2)
        own = repo / "own"
        own.mkdir()
        (own / ".gitignore").write_text("*.json\n")
        link = tmp_path / "link"
        link.symlink_to(own)
        code = measure.main(["--db", db, "--projects", str(projects), "--out", str(link), "--sample", "1"],
                            now=T + 2 * HOUR)
        _out, err = capsys.readouterr()
        assert code == 2 and not list(own.glob("sample-*.md")) and len(err.splitlines()) == 1

    def test_a_sample_path_that_is_a_symlink_is_not_written_through(self, db, alpha, beta, projects, tmp_path,
                                                                    capsys, monkeypatch):
        no_git_config(monkeypatch)
        delivered_rosters(db, alpha, beta, T, 2)
        now = T + 2 * HOUR
        out = tmp_path / "out"
        out.mkdir()
        target = tmp_path / "elsewhere.md"
        target.write_text("keep\n")
        (out / f"sample-{measure._utc(now, '%Y-%m-%d')}.md").symlink_to(target)
        code = measure.main(["--db", db, "--projects", str(projects), "--out", str(out), "--sample", "1"], now=now)
        _out, err = capsys.readouterr()
        assert code == 2 and len(err.splitlines()) == 1 and "symbolic link" in err and target.read_text() == "keep\n"

    def test_a_sample_outside_any_repo_is_written_with_or_without_git(self, db, alpha, beta, projects, tmp_path,
                                                                     capsys, monkeypatch):
        no_git_config(monkeypatch)
        delivered_rosters(db, alpha, beta, T, 2)
        empty = tmp_path / "empty-bin"
        empty.mkdir()
        for folder, path in (("out", os.environ["PATH"]), ("no-git", str(empty))):
            monkeypatch.setenv("PATH", path)
            code, _out = cli(capsys, "--db", db, "--projects", str(projects), "--out", str(tmp_path / folder),
                             "--sample", "1", now=T + 2 * HOUR)
            assert code == 0 and len(list((tmp_path / folder).glob("sample-*.md"))) == 1, folder

    def test_ten_of_twelve_are_sampled_and_a_second_run_samples_the_same_ten(self, db, alpha, beta, projects,
                                                                            tmp_path, capsys):
        delivered_rosters(db, alpha, beta, T, 12)
        out = tmp_path / "out"
        cli(capsys, "--db", db, "--projects", str(projects), "--out", str(out), "--sample", "10", now=T + 2 * HOUR)
        (first,) = out.glob("sample-*.md")
        chosen = sampled(first)
        first.unlink()
        cli(capsys, "--db", db, "--projects", str(projects), "--out", str(out), "--sample", "10", now=T + 3 * HOUR)
        (second,) = out.glob("sample-*.md")
        assert len(chosen) == 10 == len(set(chosen)) and set(chosen) <= {f"r{n:02d}" for n in range(12)}
        assert sampled(second) == chosen

    def test_a_notice_delivered_8_days_ago_is_not_sampled(self, db, alpha, beta, projects, tmp_path, capsys):
        delivered_rosters(db, alpha, beta, T, 1, prefix="old")
        delivered_rosters(db, alpha, beta, T + 8 * DAY - HOUR, 1, prefix="new")
        out = tmp_path / "out"
        cli(capsys, "--db", db, "--projects", str(projects), "--out", str(out), "--sample", "10", now=T + 8 * DAY)
        (path,) = out.glob("sample-*.md")
        assert sampled(path) == ["new00"]

    def test_with_no_delivered_notice_no_sample_is_written_and_one_line_says_so(self, db, alpha, beta, projects,
                                                                               tmp_path, capsys):
        roster_for_s2(db, alpha, beta)
        out = tmp_path / "out"
        code, printed = cli(capsys, "--db", db, "--projects", str(projects), "--out", str(out), "--sample", "10")
        assert code == 0 and list(out.glob("sample-*.md")) == []
        assert printed.splitlines()[-1] == "No delivered notice in the last 7 days, so no sample was written."

    def test_the_sample_holds_the_window_in_order_cut_and_tool_calls_by_name(self, db, alpha, beta, projects,
                                                                            tmp_path, capsys):
        delivered_rosters(db, alpha, beta, T, 1)
        transcript(projects, "r00", human("r00", T + 1, "p" * 5000),
                   agent("r00", T + 5, said("t" * 5000),
                         {"type": "tool_use", "id": "x", "name": "Read", "input": {"file_path": "/hidden/input.py"}}),
                   agent("r00", T + 6, said("second answer")), human("r00", T + MIN, "next prompt"))
        out = tmp_path / "out"
        cli(capsys, "--db", db, "--projects", str(projects), "--out", str(out), "--sample", "5", now=T + 2 * HOUR)
        (path,) = out.glob("sample-*.md")
        text = path.read_text()
        body = text[text.index("session r00"):]
        assert body.index("p" * 4000) < body.index("t" * 4000) < body.index("tool: Read") < body.index("second answer")
        assert "p" * 4001 not in body and "t" * 4001 not in body
        assert "/hidden/input.py" not in text and "next prompt" not in text
