"""deploy/plugin.sh: a plugin's code is built as the app's user, never as root (the real run needs root and a server)."""
import json
import os
import re
import shutil
import subprocess
import zipfile
from pathlib import Path

import pytest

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


class Server:
    """plugin.sh run for real in a folder of its own: git and the files are real; uv and what needs root are stand-ins."""
    def __init__(self, tmp: Path):
        self.kept, self.list, self.log, self.repo = tmp / "kept", tmp / "etc/plugins", tmp / "log", tmp / "repo"
        self.plugins, self.app = tmp / "app-plugins", tmp / "app"  # /opt/club-minutes-plugins, /opt/club-minutes
        self.script = tmp / "plugin.sh"
        self.script.write_text(SCRIPT.read_text().replace("/opt/club-minutes", f"{tmp}/app").replace("/etc/club-minutes", f"{tmp}/etc")
                               .replace("/var/lib/club-minutes-plugins", str(self.kept)))
        (tmp / "etc").mkdir()
        stubs = {
            "bin/uv": f'''case "$1" in
  export) while [ "$1" != -o ]; do shift; done; printf 'idna==3.7\\n    # via httpx\\nuvloop==0.21 ; sys_platform != "win32"\\n' >"$2" ;;
  build) echo build >>{self.log}; while [ "$1" != --out-dir ]; do shift; done; mkdir -p "$2"
    /usr/bin/python3 -c 'import sys, zipfile; zipfile.ZipFile(sys.argv[1], "w").writestr("hello.py", "")' "$2/hello-1-py3-none-any.whl" ;;
  pip) [ ! -e {tmp}/pip-fails ] || exit 1
    /usr/bin/python3 -c 'import sys, zipfile; zipfile.ZipFile(sys.argv[1])' "${{@: -1}}" 2>/dev/null || exit 1  # a damaged wheel
    case " $* " in *" --dry-run "*) printf 'Would install 2 packages\\n + extra==1.0\\n + hello==1 (from file:///w.whl)\\n' >&2; exit 0 ;; esac
    t=""; o=""; while [ $# -gt 1 ]; do case "$1" in --target) t=$2 ;; --overrides) o=$2 ;; esac; shift; done
    [ -n "$t" ] || exit 9  # never into the app's environment
    cp "$o" {tmp}/overrides; mkdir -p "$t/hello-1.dist-info" && touch "$t/x.pth" && install -m 666 /dev/null "$t/.lock"
    printf '[console_scripts]\\nhello = hello:main\\n\\n[club_minutes.plugins]\\nhello = hello\\n' >"$t/hello-1.dist-info/entry_points.txt"
    echo "install $1" >>{self.log} ;;
esac''',
            "bin/curl": f'cat >{tmp}/osv-asked; [ -e {tmp}/osv ] && cat {tmp}/osv || exit 7',  # osv.dev; no file: unreachable
            "bin/setpriv": 'while [[ "$1" = --* ]]; do shift; done; exec "$@"',
            "bin/chown": "", "bin/systemctl": "", "bin/sleep": "",
            "app/.venv/bin/python": "echo club-minutes==1",
        }
        for name, body in stubs.items():
            p = tmp / name
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(f"#!/usr/bin/env bash\n{body}\n")
            p.chmod(0o755)
        (tmp / "osv").write_text('{"results": [{}]}')  # nothing known about the one package the stand-in uv adds
        self.env = {**os.environ, "PATH": f"{tmp}/bin:{os.environ['PATH']}", "CLUB_MINUTES_UPDATE_LOCKED": "1"}
        subprocess.run(["git", "init", "-q", str(self.repo)], check=True)
        self.release("v1.0.0")

    def release(self, tag: str) -> None:
        git = ["git", "-C", str(self.repo), "-c", "user.name=Jane Doe", "-c", "user.email=jane@example.org", "-c", "commit.gpgsign=false"]
        subprocess.run([*git, "commit", "-q", "--allow-empty", "-m", tag], check=True)
        subprocess.run([*git, "tag", tag], check=True)

    def run(self, *args: str) -> subprocess.CompletedProcess:
        self.log.write_text("")
        return subprocess.run(["bash", str(self.script), *args], check=False, capture_output=True, text=True, env=self.env)

    def did(self) -> list[str]:
        return [re.sub(r"/tmp\.[^/]+", "/built", line).split("/")[-3] if line.startswith("install ") else line
                for line in self.log.read_text().splitlines()]  # "build", or the folder above the installed wheel's

    def copies(self) -> list[str]:
        return sorted(p.name for p in self.kept.glob("*/*"))


@pytest.fixture
def server(tmp_path):
    s = Server(tmp_path)
    r = s.run("add", "hello", f"git+file://{s.repo}")
    assert r.returncode == 0 and "Installed hello v1.0.0" in r.stdout, r.stderr
    assert s.copies() == ["v1.0.0"] and s.kept.stat().st_mode & 0o777 == 0o700
    assert s.list.read_text().startswith("hello hello ")  # its package's name, read from the folder's metadata
    return s


def test_a_plugin_goes_in_its_own_folder_outside_the_apps_environment(server):
    """Root's uv and Python start the environment's Python, which would run a .pth a plugin's package brought."""
    assert (server.plugins / "hello" / "x.pth").exists() and not list(server.app.glob(".venv/lib*/**/*.pth"))
    assert server.plugins.stat().st_mode & 0o777 == 0o755  # the app's user reads it; only root writes
    drop = (server.script.parent / "overrides").read_text().splitlines()  # the app's own packages stay out of the folder
    assert drop == ["idna ; sys_platform == 'never'", "club-minutes ; sys_platform == 'never'"]  # not uvloop: a marker
    assert not (server.plugins / "hello" / ".lock").exists()  # uv's, writable by anyone
    (server.plugins / "stray").mkdir()  # not on the list: the app would load it
    assert server.run("install").returncode == 0 and sorted(p.name for p in server.plugins.iterdir()) == ["hello"]
    (server.script.parent / "pip-fails").touch()
    r = server.run("install")
    assert "isn't running" in r.stderr and not (server.plugins / "hello").exists()  # no stale copy for the app to load


def test_an_update_without_the_plugins_repository_installs_the_kept_wheel(server):
    server.repo.rename(server.repo.with_name("gone"))
    r = server.run("install", "newest")
    assert r.returncode == 0 and "keeping v1.0.0" in r.stderr and "isn't running" not in r.stderr
    assert server.did() == ["hello"] and server.list.read_text().endswith(" v1.0.0\n")  # kept/hello/v1.0.0/*.whl, nothing built


def test_a_release_already_kept_is_not_built_again(server):
    assert server.run("install", "newest").returncode == 0 and server.did() == ["hello"]


def test_a_rollback_without_the_repository_gets_the_release_before(server):
    before = server.list.read_text()
    server.release("v1.1.0")
    assert "v1.0.0 → v1.1.0" in server.run("install", "newest").stdout
    assert server.did()[0] == "build" and server.copies() == ["v1.0.0", "v1.1.0"]
    server.repo.rename(server.repo.with_name("gone"))
    server.list.write_text(before)  # as update.sh's rollback does
    r = server.run("install", "")
    assert r.returncode == 0 and not r.stderr and server.did() == ["hello"] and server.copies() == ["v1.0.0"]


def test_the_next_update_drops_the_release_before_the_last(server):
    for tag in ("v1.1.0", "v1.2.0"):
        server.release(tag)
        server.run("install", "newest")
    assert server.copies() == ["v1.1.0", "v1.2.0"]


def test_a_kept_wheel_that_is_damaged_is_built_again(server):
    whl = next(server.kept.glob("hello/v1.0.0/*.whl"))
    whl.write_bytes(whl.read_bytes()[:20])
    r = server.run("install")
    assert r.returncode == 0 and "building it from its repository" in r.stderr
    assert server.did()[0] == "build" and len(server.did()) == 2  # only the new one was installed
    assert zipfile.ZipFile(next(server.kept.glob("hello/v1.0.0/*.whl"))).namelist() == ["hello.py"]


def test_remove_and_a_failed_add_leave_no_kept_wheel_or_folder(server):
    assert server.run("remove", "..").returncode == 2 and server.kept.is_dir()  # a name, never a path
    assert server.run("remove", "hello").returncode == 0 and not server.copies() and not list(server.plugins.iterdir())
    (server.kept / "hello/v1.0.0").mkdir(parents=True)  # left by something else: an add never uses it
    shutil.copy(server.script, server.kept / "hello/v1.0.0/other.whl")
    (server.script.parent / "pip-fails").touch()
    assert server.run("add", "hello", f"git+file://{server.repo}").returncode != 0
    assert server.did()[0] == "build" and not server.copies() and not list(server.plugins.iterdir())


@pytest.mark.parametrize("answer", ["malicious", "vulnerable", "none"])
def test_osv_refuses_a_known_malicious_package_and_lists_known_vulnerabilities(tmp_path, answer):
    s = Server(tmp_path)
    ids = {"malicious": ["MAL-2024-0001"], "vulnerable": [f"GHSA-000{i}" for i in range(7)] + ["X\n\x1b[2Jfake line"]}.get(answer)
    if not ids:
        (tmp_path / "osv").unlink()
    else:
        (tmp_path / "osv").write_text(json.dumps({"results": [{"vulns": [{"id": i} for i in ids]}]}))
    r = s.run("add", "hello", f"git+file://{s.repo}")
    asked = json.loads((tmp_path / "osv-asked").read_text())["queries"]
    assert asked == [{"package": {"name": "extra", "ecosystem": "PyPI"}, "version": "1.0"}]  # not the plugin's own
    if answer == "malicious":
        assert r.returncode != 0 and "extra 1.0 is a known malicious package (MAL-2024-0001" in r.stderr
        assert "Install failed" not in r.stderr and not s.list.exists() and not list(s.plugins.glob("*")) and not s.copies()
    else:
        assert r.returncode == 0 and "Installed hello" in r.stdout
        assert ("GHSA-0004 and 2 more, osv.dev" in r.stderr and "\x1b" not in r.stderr) if ids else "Couldn't ask OSV" in r.stderr


def test_a_refused_kept_wheel_isnt_built_again_and_a_garbled_answer_passes(server):
    osv = server.script.parent / "osv"
    osv.write_text('{"results": [{"vulns": [{"id": "MAL-2024-0001"}]}]}')
    r = server.run("install")
    assert "known malicious" in r.stderr and "building it" not in r.stderr and "build" not in server.did()
    assert not (server.plugins / "hello").exists()  # stops running until its author fixes it
    osv.write_text('{"results": [{"vulns": [1, {"id": 5}]}]}')
    r = server.run("install")
    assert r.returncode == 0 and (server.plugins / "hello").exists() and "Traceback" not in r.stderr


def test_root_never_installs_into_the_apps_environment():
    installs = [line for line in SCRIPT.read_text().splitlines() if "uv pip install" in line]
    assert len(installs) == 2 and all("--dry-run" in line or "--target" in line for line in installs)
    assert "uv pip uninstall" not in SCRIPT.read_text()  # remove deletes the folder: uv would start the app's Python
