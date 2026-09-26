# Intentionally empty.
#
# This file briefly held the probe that answered kanban task t_3e6f29b4's design
# question: whether an `execute_code` entry in command_allowlist should be
# rejected at config-load time.
#
# Answer (measured): NO. With a denier registered in an attended gateway session,
# the entry flips the verdict deny -> allow, so it is genuinely load-bearing and
# the harness itself writes it when a user answers "[a]lways". Rejecting it would
# break the harness's own persistence feature.
#
# The probe and its captured output now live outside the test tree, at
# /home/scott/shared/harness/approvals-redesign/t_3e6f29b4/
#   probe_06c_measure_pytest.py   (run with: pytest <file> -s)
#   probe_06c_output.txt
# It was a MEASUREMENT, not a regression test, so it does not belong in the suite.
#
# The behaviour it established is pinned as a real test in
# tests/tools/test_unattended_allowlist_ordering.py
# (class TestExecuteCodeGuardIsPresenceBased).
#
# Emptied rather than deleted: deletion is gated by the local policy guard
# (POL-FILE-DESTROY) and needs a human approval round-trip this cleanup does not
# warrant. Safe to delete by hand.
