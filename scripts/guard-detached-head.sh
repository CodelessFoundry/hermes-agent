#!/bin/sh
# Pre-commit guard (lefthook): block commits made with HEAD detached in the shared
# DEPLOY checkout's MAIN worktree (~/.hermes/hermes-agent). t_c2e1d97a.
#
# Why: 9+ documented git-drift-watchdog "materialization drift" incidents (t_3cd73c46,
# t_cd103545, t_41acae43, t_dac7d764, t_37024b50, t_7cb06cf9, t_d7e281ea, t_56bcfede,
# t_74aaacea) all trace back to the same root behavior: someone committing directly on a
# detached HEAD in this exact checkout instead of in a disposable `git worktree`, per the
# documented convention in hermes-infrastructure-debugging skill ->
# references/deploy-checkout-worktree-hygiene.md. Every prior fix only improved the
# watchdog's ability to NOTICE this after the fact; this is the first fix that stops the
# commit from landing in the first place.
#
# Scope, deliberately narrow:
#   - Only the DEPLOY clone (~/.hermes/hermes-agent), not the dev clone (~/repos/hermes-agent)
#     or anywhere else -- lefthook.yml is a tracked file shared by both clones' history, so
#     this script runs in both; it self-scopes by checking the resolved common-dir root.
#   - Only that clone's MAIN worktree. A linked worktree (`.worktrees/<task>`, or any
#     `git worktree add` elsewhere pointed at this clone's objects, e.g.
#     ~/repos/.worktrees-harness-prs/<name>) has its OWN HEAD ref, checked out to its own
#     branch -- that's the documented escape hatch this guard is pushing people toward, so
#     it must stay exempt, not get caught by the same check.

DEPLOY_CLONE="/home/scott/.hermes/hermes-agent"

common_dir="$(git rev-parse --git-common-dir)" || exit 0
common_root="$(cd "$(dirname "$common_dir")" && pwd)" || exit 0

# Not the deploy clone at all (e.g. the dev clone) -- nothing to enforce here.
if [ "$common_root" != "$DEPLOY_CLONE" ]; then
    exit 0
fi

git_dir="$(git rev-parse --git-dir)" || exit 0
case "$git_dir" in
    */worktrees/*)
        # Linked worktree of the deploy clone's object db -- has its own HEAD ref, exempt.
        exit 0
        ;;
esac

if git symbolic-ref -q HEAD >/dev/null 2>&1; then
    exit 0
fi

cat >&2 <<'EOF'
BLOCKED: HEAD is detached in the shared deploy checkout (~/.hermes/hermes-agent).

Committing directly on a detached HEAD here is the exact pattern behind 9+ confirmed
git-drift-watchdog "materialization drift" incidents (t_3cd73c46 and friends). Use a
disposable worktree instead:

    git worktree add /path/to/scratch/wt-<task> main
    cd /path/to/scratch/wt-<task>
    # commit there, then land it on main (cherry-pick/fast-forward/merge) and:
    git worktree remove /path/to/scratch/wt-<task>

See hermes-infrastructure-debugging skill -> references/deploy-checkout-worktree-hygiene.md
for the full convention and the recovery recipe if a fix is already stuck on a detached
commit.
EOF
exit 1
