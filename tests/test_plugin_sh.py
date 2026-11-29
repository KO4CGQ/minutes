"""deploy/plugin.sh: a plugin's code is built as the app's user, never as root (the real run needs root and a server)."""
import re
import shutil
import subprocess
from pathlib import Path

SCRIPT = Path(__file__).parents[1] / "deploy" / "plugin.sh"


def test_plugin_sh_parses():
    assert subprocess.run(["bash", "-n", str(SCRIPT)], check=False, capture_output=True).returncode == 0


def test_plugin_build_is_unprivileged_and_root_installs_only_the_wheel():
    text = SCRIPT.read_text()
    assert re.search(r"setpriv --reuid=minutes .*\\\n.*\n.*uv build .*--wheel", text)  # the build runs as the app's user
    installs = [line for line in text.splitlines() if "uv pip install" in line]
    assert installs and all("--no-build" in line and ".whl" in line for line in installs)  # root: wheels only
    assert "git+" not in "".join(line for line in installs)  # never a git requirement as root
    assert "eval " not in text


def test_the_app_user_is_the_one_the_service_runs_as():
    unit = (SCRIPT.parent / "club-minutes.service").read_text()
    assert "User=minutes" in unit


def test_plugin_sh_shellcheck_clean():
    if not shutil.which("shellcheck"):
        return
    assert subprocess.run(["shellcheck", str(SCRIPT)], check=False, capture_output=True).returncode == 0


def test_root_refuses_a_wheel_that_would_run_on_its_own():
    """Root runs the app's Python after installing: a .pth, sitecustomize or .data/ in the wheel would run as root."""
    text = SCRIPT.read_text()
    assert "/usr/bin/python3 -I -S" in text and '".pth"' in text and "sitecustomize.py" in text and '.endswith(".data")' in text
