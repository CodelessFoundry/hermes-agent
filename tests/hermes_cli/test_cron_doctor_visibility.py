"""`cron doctor` visibility checks beyond the original late-fire scan (t_82463d38).

Regression coverage for two confirmed blind spots:

1. A ``[paused]`` job has ``enabled=False`` (see ``cron.jobs.pause_job``), and the original
   ``cron_doctor()`` built its job list from ``list_jobs(include_disabled=False)`` — so every
   paused job was invisible, and a profile with everything paused still reported "no issues".
2. The late-fire check only looks at a job's MOST RECENT fire, so a job with an open
   (``detected``/``alerted``) failure incident that has since fired on time again read as clean.

Both checks are additive: they must never touch the original late-fire behavior, covered
separately by ``test_cron_satellite_diagnostics.py``.
"""

from __future__ import annotations


def test_doctor_surfaces_paused_job_without_flipping_exit_code(capsys):
    """A paused job must be LISTED (the Nov blind spot) but a deliberate pause is not a failure."""
    from cron.jobs import create_job, pause_job
    from hermes_cli.cron import cron_doctor

    job = create_job(prompt="probe", schedule="every 1h")
    pause_job(job["id"], reason="waiting on vendor ticket #4412")

    assert cron_doctor() == 0
    output = capsys.readouterr().out
    assert "✓ Cron doctor found no issues" not in output
    assert "1 paused job(s)" in output
    assert job["id"] in output
    assert "waiting on vendor ticket #4412" in output
    assert "ago" in output  # paused_at age is rendered, not just the raw timestamp


def test_doctor_paused_job_without_reason_shows_fallback(capsys):
    from cron.jobs import create_job, pause_job
    from hermes_cli.cron import cron_doctor

    job = create_job(prompt="probe", schedule="every 1h")
    pause_job(job["id"])  # no reason given

    cron_doctor()
    output = capsys.readouterr().out
    assert "no reason recorded" in output


def test_doctor_open_incident_is_visible_and_flips_exit_code(capsys):
    """An open incident on an otherwise-healthy job must surface and fail doctor (t_82463d38 #2)."""
    from cron.incidents import set_incident_state, upsert_incident
    from cron.jobs import create_job
    from hermes_cli.cron import cron_doctor

    job = create_job(prompt="probe", schedule="every 1h")
    incident_id, _ = upsert_incident(job["id"], "delivery adapter rejected the message: 500")

    assert cron_doctor() == 1
    output = capsys.readouterr().out
    assert "1 open cron incident(s)" in output
    assert incident_id in output
    assert "delivery adapter rejected" in output
    assert "hermes cron incidents ack" in output

    # Acking still shows it (ack == closed is not in {detected, alerted}); simulate recovery
    # instead, which is the path that should make it disappear.
    set_incident_state(incident_id, "resolved")
    assert cron_doctor() == 0
    output = capsys.readouterr().out
    assert "open cron incident" not in output


def test_doctor_closed_incident_stays_silent(capsys):
    """`closed` (operator-acked) must not re-appear, distinct from `resolved`."""
    from cron.incidents import ack_incident, upsert_incident
    from cron.jobs import create_job
    from hermes_cli.cron import cron_doctor

    job = create_job(prompt="probe", schedule="every 1h")
    incident_id, _ = upsert_incident(job["id"], "boom")
    assert ack_incident(incident_id) is True

    assert cron_doctor() == 0
    assert "open cron incident" not in capsys.readouterr().out


def test_doctor_combines_paused_and_incident_sections(capsys):
    """Both additive sections render together without clobbering each other."""
    from cron.incidents import upsert_incident
    from cron.jobs import create_job, pause_job
    from hermes_cli.cron import cron_doctor

    healthy = create_job(prompt="healthy", schedule="every 1h", name="Healthy Job")
    paused = create_job(prompt="paused one", schedule="every 1h")
    pause_job(paused["id"], reason="maintenance window")
    upsert_incident(healthy["id"], "transient 500 from provider")

    assert cron_doctor() == 1
    output = capsys.readouterr().out
    assert "1 paused job(s)" in output
    assert "1 open cron incident(s)" in output
    assert paused["id"] in output
    # The incident line resolves job_id -> job name (see test_doctor_incident_shows_job_name_when_available).
    assert "Healthy Job" in output


def test_doctor_incident_shows_job_name_when_available(capsys):
    """Incident lines resolve ``job_id`` to the job's current name, not just the raw id."""
    from cron.incidents import upsert_incident
    from cron.jobs import create_job
    from hermes_cli.cron import cron_doctor

    job = create_job(prompt="probe", schedule="every 1h", name="Nightly Vendor Sync")
    upsert_incident(job["id"], "boom")

    cron_doctor()
    output = capsys.readouterr().out
    assert "Nightly Vendor Sync" in output
