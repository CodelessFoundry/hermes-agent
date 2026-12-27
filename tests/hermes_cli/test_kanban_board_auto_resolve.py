"""Cross-board task-id auto-resolution for `hermes kanban <verb> <id>`.

Bug: ``~/.hermes/kanban/current`` can point at a board the CLI caller never
chose (e.g. it was left on `finance` after an unrelated `boards switch`). Any
task-id verb invoked with no explicit ``--board`` then silently operated on
the wrong (current) board and failed with a flat "cannot <verb> <id>", even
though the id was perfectly valid on a DIFFERENT board — this is exactly
what broke `/kanban unblock <id>` from Signal for every approval whose card
lived on a board other than whatever was last `switch`ed to.

Fix (see `hermes_cli/kanban.py::_resolve_board_for_task`): when no --board is
given and the id isn't on the current board, search every other board. Act
on it if exactly one other board has it (and say so); refuse if more than
one does; otherwise fall through unchanged (preserves the old "no such task"
behavior for a genuinely bogus id).
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

_WORKTREE = Path(__file__).resolve().parents[2]
if str(_WORKTREE) not in sys.path:
    sys.path.insert(0, str(_WORKTREE))

from hermes_cli import kanban_db as kb
from hermes_cli import kanban_db_connect as kbc


@pytest.fixture
def fresh_home(tmp_path, monkeypatch):
    """Isolated HERMES_HOME, mirroring test_kanban_boards.py's fixture."""
    home = tmp_path / "hermes_home"
    home.mkdir()
    monkeypatch.setenv("HERMES_HOME", str(home))
    for var in ("HERMES_KANBAN_DB", "HERMES_KANBAN_WORKSPACES_ROOT",
               "HERMES_KANBAN_HOME", "HERMES_KANBAN_BOARD"):
        monkeypatch.delenv(var, raising=False)
    try:
        import hermes_constants
        hermes_constants._cached_default_hermes_root = None  # type: ignore[attr-defined]
    except Exception:
        pass
    kb._INITIALIZED_PATHS.clear()
    return home


def _cli(args: list[str], home: Path) -> subprocess.CompletedProcess:
    env = dict(os.environ)
    env["PYTHONPATH"] = str(_WORKTREE)
    env["HERMES_HOME"] = str(home)
    for var in ("HERMES_KANBAN_DB", "HERMES_KANBAN_WORKSPACES_ROOT",
               "HERMES_KANBAN_HOME", "HERMES_KANBAN_BOARD"):
        env.pop(var, None)
    return subprocess.run(
        [sys.executable, "-m", "hermes_cli.main", "kanban"] + args,
        env=env, capture_output=True, text=True, cwd=str(_WORKTREE), timeout=30,
    )


def _create_blocked_task(home: Path, board, title: str) -> str:
    """Create+block a task on `board`, return its id. `board=None` -> default."""
    args = [] if board is None else ["--board", board]
    r = _cli(args + ["create", title, "--assignee", "dev", "--json"], home)
    assert r.returncode == 0, r.stderr
    tid = json.loads(r.stdout)["id"]
    r = _cli(args + ["block", tid, "needs approval"], home)
    assert r.returncode == 0, r.stderr
    return tid


class TestAutoResolveSingleBoard:
    """The id is found on exactly one OTHER board — act there, say so."""

    def test_unblock_without_board_flag_finds_and_acts_on_other_board(self, fresh_home):
        assert _cli(["boards", "create", "other"], fresh_home).returncode == 0
        # current board stays 'default'; the task lives on 'other'.
        tid = _create_blocked_task(fresh_home, "other", "needs sign-off")

        # Sanity: the bug this reproduces — bare verb against the WRONG current board.
        r_direct_other = _cli(["--board", "other", "show", tid, "--json"], fresh_home)
        assert json.loads(r_direct_other.stdout)["task"]["status"] == "blocked"

        r = _cli(["unblock", tid], fresh_home)
        assert r.returncode == 0, r.stderr
        assert "other" in r.stdout
        assert f"Unblocked {tid}" in r.stdout

        # It actually landed on 'other', not on 'default'.
        show = _cli(["--board", "other", "show", tid, "--json"], fresh_home)
        assert json.loads(show.stdout)["task"]["status"] == "ready"
        show_default = _cli(["list", "--json"], fresh_home)
        assert json.loads(show_default.stdout) == []

    def test_show_without_board_flag_resolves(self, fresh_home):
        assert _cli(["boards", "create", "proj"], fresh_home).returncode == 0
        r = _cli(["--board", "proj", "create", "card", "--assignee", "dev", "--json"], fresh_home)
        tid = json.loads(r.stdout)["id"]

        r = _cli(["show", tid], fresh_home)
        assert r.returncode == 0, r.stderr
        assert "proj" in r.stdout
        assert "card" in r.stdout

    def test_explicit_board_flag_is_never_overridden(self, fresh_home):
        """An explicit --board always wins, even if it's the 'wrong' one."""
        assert _cli(["boards", "create", "other"], fresh_home).returncode == 0
        tid = _create_blocked_task(fresh_home, "other", "x")
        # Force --board default, where the id does NOT exist: must fail, never
        # silently redirect to 'other'.
        r = _cli(["--board", "default", "unblock", tid], fresh_home)
        assert r.returncode != 0
        assert "other" not in r.stdout  # no silent cross-board note


class TestAutoResolveNotFoundAnywhere:
    """A genuinely bogus id must fail exactly as it always did."""

    def test_unblock_nonexistent_id_still_fails_normally(self, fresh_home):
        assert _cli(["boards", "create", "other"], fresh_home).returncode == 0
        r = _cli(["unblock", "t_doesnotexist"], fresh_home)
        assert r.returncode != 0
        assert "cannot unblock t_doesnotexist" in r.stderr


class TestAutoResolveFoundOnMultipleBoards:
    """Ambiguous — refuse rather than guess which board wins."""

    def test_unblock_ambiguous_id_refuses(self, fresh_home):
        # Same literal id string can exist on two boards. Build one task per
        # board, then rename the second to match the first's id by direct
        # DB surgery (CLI ids are randomly generated and can't collide by
        # construction without this).
        assert _cli(["boards", "create", "alpha"], fresh_home).returncode == 0
        assert _cli(["boards", "create", "beta"], fresh_home).returncode == 0
        tid = _create_blocked_task(fresh_home, "alpha", "alpha task")

        with kbc.connect_closing(board="beta") as conn:
            kb.create_task(conn, title="beta task", assignee="dev")
            conn.execute("UPDATE tasks SET id=? WHERE title='beta task'", (tid,))
            conn.commit()

        r = _cli(["unblock", tid], fresh_home)
        assert r.returncode != 0
        assert "alpha" in r.stderr and "beta" in r.stderr
        assert "--board" in r.stderr

        # Neither board was mutated by the refused call.
        a = _cli(["--board", "alpha", "show", tid, "--json"], fresh_home)
        assert json.loads(a.stdout)["task"]["status"] == "blocked"


class TestAutoResolveSameBoard:
    """The id IS on the current board — zero behavior change, no extra note."""

    def test_unblock_on_current_board_is_silent_about_boards(self, fresh_home):
        tid = _create_blocked_task(fresh_home, None, "default board task")
        r = _cli(["unblock", tid], fresh_home)
        assert r.returncode == 0, r.stderr
        assert "current board" not in r.stdout
        assert "found on" not in r.stdout


class TestAutoResolvedUnblockAuditTrail:
    """The event an auto-resolved unblock writes must be indistinguishable
    from one written by a direct `--board` call — same kind, same NULL
    run_id, same comment-author convention — so board_grants.find_board_grant
    (which just reads task_events off whichever board the dispatcher later
    pins HERMES_KANBAN_BOARD/DB to) needs no special-casing at all.
    """

    def test_auto_resolved_unblock_event_matches_direct_board_unblock(self, fresh_home):
        assert _cli(["boards", "create", "other"], fresh_home).returncode == 0
        assert _cli(["boards", "create", "ctrl"], fresh_home).returncode == 0

        tid_auto = _create_blocked_task(fresh_home, "other", "auto-resolved")
        tid_direct = _create_blocked_task(fresh_home, "ctrl", "direct")

        r1 = _cli(["unblock", tid_auto], fresh_home)  # no --board: auto-resolve path
        assert r1.returncode == 0, r1.stderr
        r2 = _cli(["--board", "ctrl", "unblock", tid_direct], fresh_home)  # explicit path
        assert r2.returncode == 0, r2.stderr

        def _unblock_event(board, tid):
            with kbc.connect_closing(board=board) as conn:
                events = kb.list_events(conn, tid)
            ub = [e for e in events if e.kind == "unblocked"]
            assert len(ub) == 1
            return ub[0]

        ev_auto = _unblock_event("other", tid_auto)
        ev_direct = _unblock_event("ctrl", tid_direct)

        # Both are operator actions: no run attached either way.
        assert ev_auto.run_id is None
        assert ev_direct.run_id is None
        assert ev_auto.kind == ev_direct.kind == "unblocked"
