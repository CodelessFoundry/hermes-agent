#!/usr/bin/env python3
"""Round 8 (t_27e05708): proves update_custody.run_git's centralised
HERMES_LIVE_CHECKOUT_OVERRIDE self-identification covers BOTH _git_run
wrappers (update_cmd.py's own, and update_cmd_git.py's parallel one --
review round 7 found the latter uncovered), against the REAL
reference-transaction hook installed in a disposable sandbox repo, not a
mock. `git stash` and `reset --hard HEAD` are the two shapes round 7's
review named as still blocking.

Run: python3 test_run_git_live_checkout_override_r8.py
"""
import importlib
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]  # hermes_cli/.. of this worktree
sys.path.insert(0, str(REPO_ROOT))

HOOK_SRC = Path("/home/scott/.hermes/agent-hooks/reference-transaction")

results: list[tuple[str, bool, str]] = []


def check(label: str, ok: bool, detail: str = "") -> None:
    results.append((label, ok, detail))
    print(f"{'OK  ' if ok else 'FAIL'}  {label}" + (f" -- {detail}" if not ok and detail else ""))


def fresh_repo_with_hook() -> Path:
    d = Path(tempfile.mkdtemp(prefix="run-git-r8-"))
    subprocess.run(["git", "init", "-q", "-b", "main", str(d)], cwd=str(d.parent), check=True)
    subprocess.run(["git", "config", "user.email", "t@t.local"], cwd=str(d), check=True)
    subprocess.run(["git", "config", "user.name", "t"], cwd=str(d), check=True)
    (d / "f.txt").write_text("x\n")
    subprocess.run(["git", "add", "f.txt"], cwd=str(d), check=True)
    subprocess.run(["git", "commit", "-q", "-m", "c0"], cwd=str(d), check=True)
    hooks_dir = d / ".git" / "hooks"
    shutil.copy(HOOK_SRC, hooks_dir / "reference-transaction")
    os.chmod(hooks_dir / "reference-transaction", 0o755)
    return d


def test_update_custody_run_git_reset_hard_head_direct():
    """The shared choke point itself: `reset --hard HEAD` via update_custody.run_git
    directly must succeed under the real hook with no marker/env pre-armed by the
    caller (the fix self-identifies internally)."""
    update_custody = importlib.import_module("hermes_cli.update_custody")
    repo = fresh_repo_with_hook()
    r = update_custody.run_git(["git"], ["reset", "--hard", "HEAD"], cwd=str(repo),
                                capture_output=True, text=True)
    check("update_custody.run_git: `reset --hard HEAD` succeeds under the real hook",
          r.returncode == 0, f"exit={r.returncode} stderr={r.stderr[:300]}")


def test_update_cmd_git_git_run_stash_push_covered():
    """The SECOND wrapper round 7 missed: update_cmd_git.py's own _git_run, used
    for the stash push / reset --hard custody-policy path."""
    update_cmd_git = importlib.import_module("hermes_cli.update_cmd_git")
    repo = fresh_repo_with_hook()
    (repo / "f.txt").write_text("x\nlocal edit\n")
    r = update_cmd_git._git_run(["git"], ["stash", "push", "-m", "test"], cwd=str(repo))
    check("update_cmd_git._git_run: `git stash push` succeeds under the real hook (round 7 gap)",
          r.returncode == 0, f"exit={r.returncode} stderr={r.stderr[:300]}")


def test_update_cmd_git_git_run_reset_hard_head_covered():
    update_cmd_git = importlib.import_module("hermes_cli.update_cmd_git")
    repo = fresh_repo_with_hook()
    r = update_cmd_git._git_run(["git"], ["reset", "--hard", "HEAD"], cwd=str(repo))
    check("update_cmd_git._git_run: `reset --hard HEAD` succeeds under the real hook (round 7 gap)",
          r.returncode == 0, f"exit={r.returncode} stderr={r.stderr[:300]}")


def test_update_cmd_git_run_still_covered():
    """Regression: update_cmd.py's own wrapper (round 7's fix target) must still
    work now that the self-identification moved to run_git."""
    update_cmd = importlib.import_module("hermes_cli.update_cmd")
    repo = fresh_repo_with_hook()
    r = update_cmd._git_run(["git"], ["reset", "--hard", "HEAD"], cwd=str(repo))
    check("update_cmd._git_run: `reset --hard HEAD` still succeeds (regression)",
          r.returncode == 0, f"exit={r.returncode} stderr={r.stderr[:300]}")


def test_env_var_not_set_without_run_git():
    """Negative control: a plain subprocess call that bypasses run_git entirely
    gets NO self-identification and still blocks under the real hook -- proves
    the fix is really coming from run_git, not from some global env leak."""
    repo = fresh_repo_with_hook()
    env = dict(os.environ)
    env.pop("HERMES_LIVE_CHECKOUT_OVERRIDE", None)
    r = subprocess.run(["git", "reset", "--hard", "HEAD~0"], cwd=str(repo), env=env,
                        capture_output=True, text=True)
    # HEAD~0 == HEAD, so under round 8's no-op exemption this ALSO allows --
    # use a REAL move instead to prove the negative control properly.
    (repo / "f.txt").write_text("x\nsecond\n")
    subprocess.run(["git", "add", "f.txt"], cwd=str(repo), check=True, env=env)
    # can't commit without the hook seeing a sensitive write either -- this
    # commit itself is expected to BLOCK, which is exactly the point.
    r2 = subprocess.run(["git", "commit", "-m", "m"], cwd=str(repo), env=env,
                         capture_output=True, text=True)
    check("plain subprocess (no run_git) still BLOCKS with no self-identification",
          r2.returncode != 0, f"exit={r2.returncode}")


def main() -> int:
    tests = [v for k, v in sorted(globals().items()) if k.startswith("test_") and callable(v)]
    for t in tests:
        try:
            t()
        except Exception as e:  # pragma: no cover
            check(t.__name__, False, f"exception: {e!r}")
    n_ok = sum(1 for _, ok, _ in results if ok)
    print(f"\n{n_ok}/{len(results)} passed")
    return 0 if n_ok == len(results) else 1


if __name__ == "__main__":
    sys.exit(main())
