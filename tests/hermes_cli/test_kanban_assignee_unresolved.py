"""Regression tests for #4c4f70cb — tasks created with a persona/typo'd
assignee (not a real Hermes profile) sat on ``ready`` for hours with zero
visibility: the dispatcher's existing profile-exists guard (#20105) routed
them into ``skipped_nonspawnable`` silently (no persisted event), so the
only signal was the slow, threshold-escalating ``stranded_in_ready``
diagnostic.

Two additive, advisory (never creation-blocking) fixes under test:

1. ``kanban_db.create_task`` persists an ``assignee_unresolved`` event the
   moment a task lands with an assignee that doesn't resolve to a live
   profile — visible immediately via ``kanban_show``/``kanban tail``.
2. ``kanban_db_dispatch._dispatch_lane_task`` persists a ``skipped_nonspawnable``
   event (once, not per-tick) for the same reason, covering a profile that
   is deleted/renamed *after* a task was created against it.
3. ``hermes kanban create`` (CLI/slash) prints the same warning to stderr
   immediately, for an interactive caller who isn't reading events.

Both lanes fail OPEN: a plugin-registered non-spawnable lane (not yet a
paved path — see docs/kanban-worker-lanes.md) is a legitimate assignee
shape, so an unimportable/erroring profiles module must never flag anything.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from hermes_cli import kanban as kc
from hermes_cli import kanban_db as kb
from hermes_cli import kanban_db_connect as kbc
from hermes_cli import kanban_db_dispatch as kbd


@pytest.fixture
def kanban_home(tmp_path, monkeypatch):
    home = tmp_path / ".hermes"
    home.mkdir()
    monkeypatch.setenv("HERMES_HOME", str(home))
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    kb.init_db()
    return home


def _event_kinds(conn, task_id: str) -> list[str]:
    return [e.kind for e in kb.list_events(conn, task_id)]


def _fake_spawn(task, workspace, board=None):
    return 42


# ---------------------------------------------------------------------------
# 1. create_task flags an unresolved assignee immediately
# ---------------------------------------------------------------------------


def test_create_task_flags_unresolved_assignee_immediately(kanban_home, monkeypatch):
    import hermes_cli.profiles as profmod
    monkeypatch.setattr(profmod, "profile_exists", lambda name: name == "alice")

    with kbc.connect() as conn:
        task_id = kb.create_task(conn, title="t1", assignee="ray")
        kinds = _event_kinds(conn, task_id)

    assert "assignee_unresolved" in kinds
    # Still created and still ready — advisory only, never blocks creation.
    with kbc.connect() as conn:
        task = kb.get_task(conn, task_id)
    assert task is not None and task.status == "ready" and task.assignee == "ray"


def test_create_task_does_not_flag_a_real_profile(kanban_home, monkeypatch):
    import hermes_cli.profiles as profmod
    monkeypatch.setattr(profmod, "profile_exists", lambda name: name == "alice")

    with kbc.connect() as conn:
        task_id = kb.create_task(conn, title="t1", assignee="alice")
        kinds = _event_kinds(conn, task_id)

    assert "assignee_unresolved" not in kinds


def test_create_task_fails_open_without_assignee(kanban_home, monkeypatch):
    """No assignee at all (unassigned-on-purpose) is a different, existing
    diagnostic (skipped_unassigned) — must not also get flagged here."""
    import hermes_cli.profiles as profmod
    monkeypatch.setattr(profmod, "profile_exists", lambda name: False)

    with kbc.connect() as conn:
        task_id = kb.create_task(conn, title="t1", assignee=None)
        kinds = _event_kinds(conn, task_id)

    assert "assignee_unresolved" not in kinds


def test_create_task_fails_open_when_profiles_module_errors(kanban_home, monkeypatch):
    """A broken/unimportable profiles module must never falsely flag a task
    (fail OPEN — a missed warning beats crying wolf on every create)."""
    import hermes_cli.profiles as profmod

    def _boom(name):
        raise RuntimeError("boom")

    monkeypatch.setattr(profmod, "profile_exists", _boom)

    with kbc.connect() as conn:
        task_id = kb.create_task(conn, title="t1", assignee="ray")
        kinds = _event_kinds(conn, task_id)

    assert "assignee_unresolved" not in kinds


# ---------------------------------------------------------------------------
# 2. dispatcher persists skipped_nonspawnable once, not per-tick
# ---------------------------------------------------------------------------


def test_dispatch_persists_skipped_nonspawnable_once(kanban_home, monkeypatch):
    """This live tree already ships its own dispatch-side persistence
    (_dispatch_lane_task, #122422) with its own tested dedup contract
    (tests/hermes_cli/test_kanban_dispatch_unknown_assignee_event.py) —
    deliberately NOT touched by this change. So create_task's new
    'assignee_unresolved' and the dispatcher's existing 'skipped_nonspawnable'
    both fire once each for the same bad assignee; that's intentional,
    harmless redundancy, not deduped against each other. What must hold is
    that NEITHER one grows across repeat ticks."""
    import hermes_cli.profiles as profmod
    monkeypatch.setattr(profmod, "profile_exists", lambda name: False)

    with kbc.connect() as conn:
        task_id = kb.create_task(conn, title="t1", assignee="ray")
        res = kbd.dispatch_once(conn, spawn_fn=_fake_spawn)
        kinds_after_first_tick = _event_kinds(conn, task_id)
        res2 = kbd.dispatch_once(conn, spawn_fn=_fake_spawn)
        kinds_after_second_tick = _event_kinds(conn, task_id)

    assert res.skipped_nonspawnable == [task_id]
    assert res2.skipped_nonspawnable == [task_id]
    assert kinds_after_first_tick.count("assignee_unresolved") == 1
    assert kinds_after_first_tick.count("skipped_nonspawnable") == 1
    # No growth across ticks — this is the "surfaced once, not spammed" contract.
    assert kinds_after_second_tick == kinds_after_first_tick


def test_dispatch_flags_profile_deleted_after_creation(kanban_home, monkeypatch):
    """Assignee was valid at creation time (no assignee_unresolved event),
    then the profile disappears before the first dispatch tick — the
    dispatcher must still persist a visible event, not just the in-memory
    DispatchResult list."""
    import hermes_cli.profiles as profmod
    monkeypatch.setattr(profmod, "profile_exists", lambda name: True)

    with kbc.connect() as conn:
        task_id = kb.create_task(conn, title="t1", assignee="ray")
        assert "assignee_unresolved" not in _event_kinds(conn, task_id)

    monkeypatch.setattr(profmod, "profile_exists", lambda name: False)
    with kbc.connect() as conn:
        res = kbd.dispatch_once(conn, spawn_fn=_fake_spawn)
        kinds = _event_kinds(conn, task_id)

    assert res.skipped_nonspawnable == [task_id]
    assert "skipped_nonspawnable" in kinds


# ---------------------------------------------------------------------------
# 3. CLI/slash surfaces the same warning immediately, to stderr
# ---------------------------------------------------------------------------


def test_cli_create_warns_immediately_for_unresolved_assignee(kanban_home, monkeypatch):
    import hermes_cli.profiles as profmod
    monkeypatch.setattr(profmod, "profile_exists", lambda name: name == "alice")

    out = kc.run_slash("create 'some task' --assignee ray")

    assert "does not match any profile" in out
    assert "ray" in out


def test_cli_create_silent_for_a_real_profile(kanban_home, monkeypatch):
    import hermes_cli.profiles as profmod
    monkeypatch.setattr(profmod, "profile_exists", lambda name: name == "alice")

    out = kc.run_slash("create 'some task' --assignee alice")

    assert "does not match any profile" not in out
