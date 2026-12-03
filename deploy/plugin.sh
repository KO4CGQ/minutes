#!/usr/bin/env bash
# Plugins from outside the app (server admin guide → Plugins). Run as root.
#   plugin.sh add NAME URL [KEY]   install NAME's newest release (a vX.Y.Z tag) from a Git repo, e.g.
#                                  git+ssh://git@git.example.org/OWNER/REPO.git#subdirectory=plugin; KEY: a read-only
#                                  deploy key for a private repo, copied to /etc/club-minutes/plugin-keys/NAME
#   plugin.sh remove NAME          uninstall it and forget it
#   plugin.sh list                 what's installed, at which release
#   plugin.sh install [newest]     (update.sh) put every plugin back after the app's install: at its release, or newest
# The list is root's (/etc/club-minutes/plugins: NAME DIST URL TAG), outside the app's files, so the app's user can't
# change what gets installed. A plugin does nothing until an admin ticks it on Site → Features.
# Each plugin goes in a folder of its own, /opt/club-minutes-plugins/NAME, outside the app's environment (install_wheel).
main() {
  set -Eeuo pipefail
  trap 'echo "Stopped: \"$BASH_COMMAND\" failed (exit $?)." >&2' ERR
  umask 022  # what's installed: readable by the app's user, writable only by root
  local APP=/opt/club-minutes ETC=/etc/club-minutes PLUGINS=/opt/club-minutes-plugins
  local LIST=$ETC/plugins KEYS=$ETC/plugin-keys
  # each plugin's built wheel, NAME/TAG/*.whl, root's alone: an update or a rollback doesn't need the plugin's repository
  local KEPT=/var/lib/club-minutes-plugins
  export UV_CACHE_DIR=/var/cache/club-minutes-uv UV_PYTHON_INSTALL_DIR="$APP/.uv-python"  # root's, as update.sh's
  lock() {  # one updater at a time, with update.sh (it holds the lock itself while it runs plugin.sh install)
    [ -z "${CLUB_MINUTES_UPDATE_LOCKED:-}" ] || return 0
    exec 9>/run/club-minutes-update.lock
    flock -n 9 || { echo "Another update or plugin change is running; try again when it has finished." >&2; exit 1; }
  }
  retry() {  # the network steps: three tries, a short pause between
    local n; for n in 1 2 3; do "$@" && return 0; echo "Try $n of 3 failed." >&2; [ "$n" = 3 ] || sleep 5; done; return 1
  }
  # shellcheck disable=SC2317,SC2329  # called through retry
  fresh_clone() {  # $1 repo, $2 TAG, $3 folder: each try starts from an empty folder (a failed try leaves one behind)
    rm -rf "$3" && timeout 120 git clone -q --depth 1 --branch "$2" -- "$1" "$3"
  }
  git_env() {  # $1 NAME: its key, if it has one; host keys kept beside the keys (the first connection, at add, sets
    # them; a changed one is refused). Never a prompt: the nightly update runs with no one there.
    local key=""; [ -f "$KEYS/$1" ] && key="-i $KEYS/$1 -o IdentitiesOnly=yes"
    export GIT_SSH_COMMAND="ssh $key -o BatchMode=yes -o ConnectTimeout=20 -o UserKnownHostsFile=$KEYS/known_hosts -o StrictHostKeyChecking=accept-new"
    install -d -m 700 "$KEYS"
  }
  newest() {  # $1 NAME, $2 URL: the highest vX.Y.Z tag in its repo (release candidates aren't releases)
    git_env "$1"
    local repo=${2#git+}; repo=${repo%%#*}
    timeout 120 git ls-remote --tags --refs "$repo" | sed -n 's|.*refs/tags/\(v[0-9]*\.[0-9]*\.[0-9]*\)$|\1|p' | sort -V | tail -1
  }
  put() {  # $1 NAME, $2 URL, $3 TAG: install that release in the plugin's folder, from the wheel kept when it was
    # built, else (none, or it won't install: damaged, or built for another Python) by building it. Nothing from the plugin's repo
    # runs as root: root only clones it (git runs no plugin code; root keeps the deploy key), the app's own user builds
    # the wheel (the build backend runs as that user, which can write only the throwaway folder), and root installs that
    # wheel alone with building off (--no-build), so a dependency that ships only source fails the install, not built as root.
    git_env "$1"
    local repo=${2%%#*} sub=""; repo=${repo#git+}
    if [[ "$2" == *#subdirectory=* ]]; then sub=${2##*#subdirectory=}; sub=${sub%%&*}; fi
    case "/${sub:-.}/" in */../*|//*) echo "URL: subdirectory must be a folder inside the repository" >&2; return 1 ;; esac
    local pins w; pins=$(mktemp) && w=$(mktemp -d) || return 1
    chmod 755 "$w"; mkdir "$w/wheel" "$w/work"  # work: the unprivileged user's; wheel: root's, where the built file is copied
    local rc=0; kept_or_built "$repo" "$sub" "$3" "$pins" "$w" "$KEPT/$1/$3" "$PLUGINS/$1" || rc=$?
    rm -rf "$pins" "$w"; return "$rc"
  }
  kept_or_built() {  # $1 repo, $2 subdirectory, $3 TAG, $4 pins file, $5 throwaway folder (put removes it), $6 the kept
    # wheel's folder, $7 the plugin's folder
    # never moving the app's own packages from the versions it was tested with (its uv.lock)
    # and the app itself pinned too, so a plugin that depends on club-minutes can't pull another copy from PyPI
    { (cd "$APP" && uv export -q --frozen --no-dev --no-hashes --no-emit-project -o "$4") &&
      "$APP/.venv/bin/python" -c 'from importlib.metadata import version; print("club-minutes==" + version("club-minutes"))' >>"$4"; } || return 1
    local kept=("$6"/*.whl)
    if [ "${#kept[@]}" = 1 ] && [ -f "${kept[0]}" ] && [ ! -L "${kept[0]}" ]; then
      install_wheel "${kept[0]}" "$4" "$7" && return 0
      [ $? != 3 ] || return 1  # refused (osv): a build from the repository brings the same packages
      echo "The kept copy of $3 didn't install; building it from its repository." >&2
    fi
    retry fresh_clone "$1" "$3" "$5/work/src" || return 1
    chown -R minutes:minutes "$5/work" || return 1
    # as the app's own user (it exists, runs the app's Python, reaches the network): no groups, no new privileges, none
    # of root's environment; its home and uv cache are in the throwaway folder
    retry timeout 600 setpriv --reuid=minutes --regid=minutes --clear-groups --no-new-privs \
      env -i PATH="$PATH" HOME="$5/work" UV_CACHE_DIR="$5/work/cache" UV_PYTHON_INSTALL_DIR="$APP/.uv-python" \
      uv build -q --no-config --directory "$5/work" --wheel --python "$APP/.venv/bin/python" --out-dir "$5/work/out" "$5/work/src/$2" || return 1
    local whl=("$5"/work/out/*.whl)  # written by the unprivileged build: exactly one, copied out of its reach before root reads it
    { [ "${#whl[@]}" = 1 ] && [ -f "${whl[0]}" ] && [ ! -L "${whl[0]}" ]; } || { echo "The build made no single wheel" >&2; return 1; }
    timeout 60 cp -P -- "${whl[0]}" "$5/wheel/" || return 1  # -P: never follows a link the build left; timeout: nor waits on a pipe
    whl=("$5"/wheel/*.whl)
    [ ! -L "${whl[0]}" ] || { echo "The build's wheel became a link: refused." >&2; return 1; }  # swapped between the check and the copy
    install_wheel "${whl[0]}" "$4" "$7" || return 1
    keep "${whl[0]}" "$6" || echo "Couldn't keep a copy of $3 in $KEPT: the next update needs its repository." >&2
  }
  keep() {  # $1 wheel, $2 its folder: whole or not at all
    install -d -m 700 "$KEPT" && rm -rf "$2.new" && mkdir -p "$2.new" && cp -- "$1" "$2.new/" && rm -rf "$2" && mv "$2.new" "$2"
  }
  prune() {  # the kept wheels of releases the list no longer has: before an update, so the release it leaves stays until the next
    local d
    for d in "$PLUGINS"/*; do  # and the folder of a plugin that isn't on the list (the app would load it)
      [ -d "$d" ] && ! awk -v n="${d##*/}" '$1 == n {f = 1} END {exit !f}' "$LIST" && rm -rf "$d"
    done
    for d in "$KEPT"/*; do
      [ -d "$d" ] || continue
      find "$d" -mindepth 1 -maxdepth 1 ! -name "$(awk -v n="${d##*/}" '$1 == n {print $4}' "$LIST")" -exec rm -rf {} +
      rmdir --ignore-fail-on-non-empty "$d"
    done
  }
  install_wheel() {  # $1 wheel, $2 pins file, $3 the plugin's folder
    # Not in the app's environment: root's uv and Python (every update's uv sync, this script) start that environment's
    # Python, which runs any .pth in it, so a package a plugin brings would run as root. In a folder of its own instead,
    # which the app adds to its path itself (plugins.py, PLUGIN_DIR), where Python runs no .pth or sitecustomize. First a
    # dry run against the app's environment: a plugin needing other versions of the app's own packages is refused. Then
    # only what it adds goes in its folder (the app's packages left out). Wheels only (--no-build): nothing built as root.
    local drop; drop=$(mktemp) || return 1
    # a package the app has only on some systems (a marker) stays: dropped, a plugin needing it would get it nowhere
    sed -n "/;/! s/^\([A-Za-z0-9][A-Za-z0-9._-]*\)[ =].*/\1 ; sys_platform == 'never'/p" "$2" >"$drop"
    install -d -m 755 "$PLUGINS" && rm -rf "$3.new" || return 1
    local plan fits=1
    if ! plan=$(retry timeout 600 uv pip install --dry-run --no-build --python "$APP/.venv/bin/python" -c "$2" "$1" 2>&1); then  # $1: a .whl
      printf '%s\n' "$plan" >&2; fits=""
    elif ! osv "$plan"; then
      rm -f "$drop"; return 3  # refused: kept_or_built doesn't build it again
    fi
    if [ -n "$fits" ] &&
      retry timeout 600 uv pip install -q --no-build --python "$APP/.venv/bin/python" --target "$3.new" -c "$2" --overrides "$drop" "$1"; then  # .whl
      rm -f "$drop" "$3.new/.lock"; rm -rf "$3.old"  # .lock: uv's, left writable by anyone
      chmod -R go-w "$3.new" || return 1
      { [ ! -e "$3" ] || mv "$3" "$3.old"; } && mv "$3.new" "$3" && rm -rf "$3.old"
    else
      rm -rf "$drop" "$3.new"
      echo "Install failed. Dependencies must come as wheels (a package that ships only source isn't built as root), at versions that fit the app's own." >&2; return 1
    fi
  }
  osv() {  # $1 the dry run's output: ask OSV (osv.dev) about each package it would add from PyPI (names and versions
    # only). One it lists as malicious (a MAL- advisory) is refused (exit 1); known vulnerabilities are listed, not
    # refused; no answer, or one that isn't what OSV sends, is said and passed (a night's update isn't held by it). The system's Python, no site; curl for the request (Debian's minimal Python has no http).
    /usr/bin/python3 -I -S - "$1" <<'PY'
import json, re, subprocess, sys
# " + name==version"; the plugin's own package says "(from file://...)" after it: not on PyPI, so not asked
pk = re.findall(r"^ \+ ([A-Za-z0-9._-]+)==([^\s(]+)\s*$", sys.argv[1], re.M)
if not pk:
    sys.exit(0)
q = json.dumps({"queries": [{"package": {"name": n, "ecosystem": "PyPI"}, "version": v} for n, v in pk]})
try:  # -q first: not root's .curlrc
    out = subprocess.run(["curl", "-q", "-sSf", "--max-time", "20", "--max-filesize", "8000000", "-H", "Content-Type: application/json",
                          "--data-binary", "@-", "https://api.osv.dev/v1/querybatch"], input=q, capture_output=True, text=True, check=True).stdout
    res = json.loads(out)["results"]
    assert isinstance(res, list) and len(res) == len(pk) and all(isinstance(r, dict) for r in res)
    found = [[x.get("id") for x in r.get("vulns") or [] if isinstance(x, dict)] for r in res]
except Exception:
    print("Couldn't ask OSV (osv.dev) about the plugin's packages; installing without that check.", file=sys.stderr)
    sys.exit(0)
bad = 0
for (n, v), got in zip(pk, found):
    # only what an id looks like: the answer's text goes to the Updates page and the update email
    ids = sorted(i for i in got if isinstance(i, str) and re.fullmatch(r"[A-Za-z0-9._-]{1,40}", i))
    if mal := [i for i in ids if i.startswith("MAL-")]:
        print(f"{n} {v} is a known malicious package ({', '.join(mal)}, osv.dev): refused.", file=sys.stderr)
        bad = 1
    elif ids:
        more = f" and {len(ids) - 5} more" if len(ids) > 5 else ""
        print(f"{n} {v} has known vulnerabilities ({', '.join(ids[:5])}{more}, osv.dev); the plugin's author can move to a fixed version.", file=sys.stderr)
sys.exit(bad)
PY
  }
  dist_of() {  # $1 NAME: the package in its folder whose entry point is NAME, read as text (none of its code runs)
    local f d
    for f in "$PLUGINS/$1"/*.dist-info/entry_points.txt; do
      [ -f "$f" ] || continue
      awk -v n="$1" '/^\[/ {s = ($0 == "[club_minutes.plugins]")} s && $0 ~ "^" n " *=" {ok = 1} END {exit !ok}' "$f" || continue
      d=${f%/*}; d=${d##*/}; d=${d%%-*}
      [[ "$d" =~ ^[A-Za-z0-9._]+$ ]] && echo "$d"; return 0  # it goes in root's list: one plain word
    done
  }
  local cmd=${1:-}
  case "$cmd" in
    add)
      local name=${2:-} url=${3:-} key=${4:-}
      lock
      [[ "$name" =~ ^[a-z0-9]+$ ]] || { echo "NAME: lowercase letters and digits, the plugin's own name" >&2; exit 2; }
      [[ "$url" =~ ^git\+(ssh|https|file):// ]] || { echo "URL: git+ssh://…, git+https://… (or git+file://… for a test)" >&2; exit 2; }
      if [ -f "$LIST" ] && grep -q "^$name " "$LIST"; then echo "$name is installed already: remove it first" >&2; exit 1; fi
      [[ "$url" =~ ^git\+https://[^/]*@ ]] && { echo "No token in the URL (other programs would see it): use git+ssh:// and a deploy key" >&2; exit 2; }
      if [ -n "$key" ]; then install -d -m 700 "$KEYS"; install -m 600 "$key" "$KEYS/$name"; fi
      # shellcheck disable=SC2064  # expanded now on purpose: KEYS is local to main, gone when EXIT runs; NAME is checked above
      trap "rm -f $KEYS/$name" EXIT  # a failed add leaves nothing behind
      local tag; tag=$(newest "$name" "$url")
      [ -n "$tag" ] || { echo "No release (vX.Y.Z tag) found in $url" >&2; exit 1; }
      rm -rf "${KEPT:?}/$name" "${PLUGINS:?}/$name"  # never a wheel kept from another add: that one's URL may have been another
      # shellcheck disable=SC2064
      trap "rm -f $KEYS/$name; rm -rf $KEPT/$name $PLUGINS/$name" EXIT
      put "$name" "$url" "$tag"
      local dist; dist=$(dist_of "$name")
      [ -n "$dist" ] || { echo "Installed, but no plugin named $name is in it (nothing was kept): check NAME" >&2; exit 1; }
      trap - EXIT
      echo "$name $dist $url $tag" >>"$LIST"
      chmod 600 "$LIST"
      systemctl restart club-minutes
      echo "Installed $name $tag. Turn it on at Admin → Site → Features." ;;
    remove)
      local name=${2:-}
      lock
      [[ "$name" =~ ^[a-z0-9]+$ ]] || { echo "NAME: lowercase letters and digits, the plugin's own name" >&2; exit 2; }  # a path below
      grep -q "^$name " "$LIST" 2>/dev/null || { echo "$name isn't installed by this command" >&2; exit 1; }
      rm -rf "${PLUGINS:?}/$name"
      grep -v "^$name " "$LIST" >"$LIST.new" || true
      mv "$LIST.new" "$LIST"; chmod 600 "$LIST"
      rm -f "$KEYS/$name"
      rm -rf "${KEPT:?}/$name"
      systemctl restart club-minutes
      echo "Removed $name. Its data stays in the data folder (plugins/$name.json)." ;;
    list) [ -s "$LIST" ] && awk '{print $1, $4, $3}' "$LIST" || echo "No plugins installed by this command." ;;
    install)
      lock
      [ -s "$LIST" ] || return 0
      prune || true  # old copies left behind never stop an update
      local name dist url tag new out=""
      while read -r name dist url tag <&3; do  # fd 3: ssh and uv may read stdin
        new=$tag
        if [ "${2:-}" = newest ]; then
          new=$(newest "$name" "$url" || true)
          if [ -z "$new" ]; then echo "Plugin $name: couldn't reach its releases; keeping $tag" >&2; new=$tag; fi
        fi
        # one plugin that won't install never stops the app's update, or a rollback: it stays out, and says so
        if put "$name" "$url" "$new"; then [ "$new" = "$tag" ] || echo "Plugin $name: $tag → $new"
        elif [ "$new" != "$tag" ] && put "$name" "$url" "$tag"; then echo "Plugin $name: $new didn't install; kept $tag" >&2; new=$tag
        else rm -rf "${PLUGINS:?}/$name"; echo "Plugin $name: couldn't be installed, so it isn't running (plugin.sh install puts it back)" >&2; new=$tag; fi
        out+="$name $dist $url $new"$'\n'
      done 3<"$LIST"
      printf %s "$out" >"$LIST.new"; chmod 600 "$LIST.new"; mv "$LIST.new" "$LIST" ;;
    *) sed -n '2,10p' "$0" >&2; exit 2 ;;
  esac
}
main "$@"; exit
