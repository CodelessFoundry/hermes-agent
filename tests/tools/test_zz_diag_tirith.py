# Intentionally empty.
#
# This file briefly held a throwaway diagnostic used while working kanban task
# t_3e6f29b4 (it established that tests/conftest.py sets TIRITH_ENABLED=false
# globally, so the live tirith scanner returns "allow" under pytest).
#
# That finding is now encoded properly in
# tests/tools/test_unattended_allowlist_ordering.py, whose tirith assertions
# drive an explicit stub and assert the stub is in effect.
#
# The file is emptied rather than deleted: deletion is gated by the local
# policy guard (POL-FILE-DESTROY) and needs a human approval round-trip that
# this cleanup does not warrant. Safe to delete by hand.
