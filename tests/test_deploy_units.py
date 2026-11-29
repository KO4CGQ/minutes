"""Checks over deploy/: the update script finds the app's background jobs by name."""
import re
from pathlib import Path

DEPLOY = Path(__file__).parents[1] / "deploy"

# Units that don't start with club-minutes, and why (update.sh neither installs nor rolls them back).
OTHER_NAMES = {
    "club-stage-sync": "stage only: installed by hand on the stage server (stage-sync.sh), never by an update",
}


def test_every_background_job_is_named_club_minutes():
    """update.sh installs and (on a rollback) removes units by the pattern `club-minutes*.service|timer|path`: a job named
    otherwise would never be installed, and would keep running after a rollback to a version without it."""
    units = [p for ext in ("service", "timer", "path") for p in DEPLOY.glob(f"*.{ext}")]
    assert units
    bad = {p.stem for p in units if not p.stem.startswith("club-minutes")} - set(OTHER_NAMES)
    assert not bad, f"{sorted(bad)}: name it club-minutes-..., or list it in OTHER_NAMES with a reason"
    assert not {n for n in OTHER_NAMES if not list(DEPLOY.glob(f"{n}.*"))}, "listed in OTHER_NAMES but gone"


def test_the_update_rollback_removes_new_units_by_that_pattern():
    script = (DEPLOY / "update.sh").read_text()
    loop = re.search(r"for f in ([^;]*); do", script[script.index("units and timers the version we're back at"):]).group(1)
    for ext in ("service", "timer", "path"):
        assert f"/etc/systemd/system/club-minutes*.{ext}" in loop
