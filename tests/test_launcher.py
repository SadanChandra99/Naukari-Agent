"""The end-user launcher (launcher/naukri-agent.sh), run against fake docker / curl / open / pkill / lsof programs.

Nothing real is touched: every external program is a small script that records its calls and pretends to be Docker, Chromium and the agent."""
from __future__ import annotations

import hashlib
import os
import stat
import subprocess
import zipfile
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parent.parent / "launcher" / "naukri-agent.sh"

FAKES = {
    "docker": '''#!/bin/sh
echo "docker $*" >> "$FAKE/calls.log"
case "$1" in
  info) [ -f "$FAKE/engine_down" ] && exit 1; exit 0 ;;
  image) [ -f "$FAKE/image_present" ] && exit 0; exit 1 ;;
  pull) touch "$FAKE/image_present"; exit 0 ;;
  inspect) if [ "$2" = "-f" ]; then if [ -f "$FAKE/running" ]; then echo true; else echo false; fi; fi; [ -f "$FAKE/exists" ]; exit $? ;;
  run) case "$2" in
         -d) touch "$FAKE/running" "$FAKE/exists"; echo cid; exit 0 ;;
         --rm) cat "$FAKE/launcher_out" 2>/dev/null; exit 0 ;;
       esac ;;
  exec) echo "tok-123"; exit 0 ;;
  stop) echo CONTAINER_STOP >> "$FAKE/order.log"; rm -f "$FAKE/running"; exit 0 ;;
  rm) rm -f "$FAKE/running" "$FAKE/exists"; exit 0 ;;
  volume|rmi) exit 0 ;;
esac
exit 0
''',
    "curl": '''#!/bin/sh
echo "curl $*" >> "$FAKE/calls.log"
for a; do url=$a; done
out=""; prev=""; for a in "$@"; do [ "$prev" = "-o" ] && out=$a; prev=$a; done
case "$url" in
  */api/v1/health) [ -f "$FAKE/running" ] && exit 0; exit 7 ;;
  */api/v1/system/quiesce) echo QUIESCE >> "$FAKE/order.log"; echo '{}'; exit 0 ;;
  */json/version) [ -f "$FAKE/chromium_up" ] && exit 0; exit 7 ;;
  *chromium-browser-snapshots*) cp "$FAKE/fake.zip" "$out"; exit 0 ;;
esac
exit 22
''',
    "open": '''#!/bin/sh
if [ "$1" = "-na" ]; then echo "OPEN_CHROMIUM $*" >> "$FAKE/calls.log"; touch "$FAKE/chromium_up"; else echo "OPEN_URL $*" >> "$FAKE/calls.log"; fi
exit 0
''',
    "pgrep": '''#!/bin/sh
[ -f "$FAKE/chromium_up" ] && echo 4242
exit 0
''',
    "pkill": '''#!/bin/sh
echo "pkill $*" >> "$FAKE/calls.log"; echo CHROMIUM_STOP >> "$FAKE/order.log"; rm -f "$FAKE/chromium_up"; exit 0
''',
    "lsof": '''#!/bin/sh
for a; do case "$a" in -iTCP:*) port=${a#-iTCP:} ;; esac; done
grep -qx "$port" "$FAKE/busy_ports" 2>/dev/null && echo "fake  1 user  3u IPv4 TCP *:$port (LISTEN)"
exit 0
''',
    "chromium": '''#!/bin/sh
echo "$@" > "$FAKE/chromium_args"; touch "$FAKE/chromium_up"; sleep 30
''',
}


@pytest.fixture(scope="session")
def sysbin(tmp_path_factory):
    """The system tools (sh, sed, uname...) WITHOUT a real docker or podman: CI machines have both installed, and a test about
    'no engine' or 'engine not running' must never fall through to them."""
    d = tmp_path_factory.mktemp("sysbin")
    seen: set[Path] = set()
    for src in ("/usr/bin", "/bin"):
        real = Path(src).resolve()  # on Ubuntu /bin is a symlink to /usr/bin: list it once
        if real in seen:
            continue
        seen.add(real)
        for f in real.iterdir():
            link = d / f.name
            if f.name in ("docker", "podman", "docker-compose", "podman-compose") or link.is_symlink():  # is_symlink: broken links count too
                continue
            link.symlink_to(f)
    return d


@pytest.fixture()
def box(tmp_path, sysbin):
    fake = tmp_path / "fake"
    fake.mkdir()
    binp = tmp_path / "bin"
    binp.mkdir()
    for name, body in FAKES.items():
        p = binp / name
        p.write_text(body)
        p.chmod(p.stat().st_mode | stat.S_IEXEC)
    app = tmp_path / "Chromium.app"
    app.mkdir()
    zp = fake / "fake.zip"
    with zipfile.ZipFile(zp, "w") as z:
        z.writestr("chrome-mac/Chromium.app/Contents/MacOS/Chromium", "#!/bin/sh\n")
    home = tmp_path / "home"
    home.mkdir()

    class B:
        pass

    b = B()
    b.fake, b.bin, b.home, b.app, b.zip, b.tmp = fake, binp, home, app, zp, tmp_path

    def run(*args, uname="Darwin", arch="arm64", env_extra=None, script=SCRIPT, stdin=None, path_dirs=None, chromium=True, piped=False):
        env = {"PATH": f"{binp if path_dirs is None else path_dirs}:{sysbin}", "HOME": str(home), "FAKE": str(fake), "NAUKRI_UNAME": uname,
               "NAUKRI_ARCH": arch, "NAUKRI_IMAGE": "acme/naukri-agent:latest", "NAUKRI_ENGINE_WAIT": "0"}
        if chromium:
            env["NAUKRI_CHROMIUM"] = str(app) if uname == "Darwin" else str(binp / "chromium")
        env.update(env_extra or {})
        cmd = ["sh", "-s", "--", *args] if piped else ["sh", str(script), *args]
        if piped:
            stdin = Path(script).read_text()
        return subprocess.run(cmd, env=env, capture_output=True, text=True, timeout=60, start_new_session=True,
                              input=stdin, stdin=None if stdin is not None else subprocess.DEVNULL)

    b.run = run
    b.calls = lambda: (fake / "calls.log").read_text() if (fake / "calls.log").exists() else ""
    b.order = lambda: (fake / "order.log").read_text().split() if (fake / "order.log").exists() else []
    return b


def test_first_start_on_a_mac_starts_chromium_then_the_container_and_opens_the_signed_in_dashboard(box) -> None:
    r = box.run("start")
    assert r.returncode == 0, r.stdout + r.stderr
    calls = box.calls()
    assert "OPEN_CHROMIUM -na " + str(box.app) in calls and "--remote-debugging-port=9222" in calls and "--enable-automation" in calls
    assert f"--user-data-dir={box.home}/.naukri-agent/chromium-profile" in calls
    run = next(line for line in calls.splitlines() if line.startswith("docker run -d"))
    for part in ("--restart unless-stopped", "--stop-timeout 60", "-p 127.0.0.1:8742:8000", "--add-host host.docker.internal:host-gateway",
                 "NA_BROWSER__REMOTE_URL=http://host.docker.internal:9222", "DASHBOARD_HOST_PORT=8742", "naukri-agent-data:/data", "naukri-agent-config:/app/config",
                 "acme/naukri-agent:latest"):
        assert part in run, part
    assert "OPEN_URL http://localhost:8742/#token=tok-123" in calls
    assert calls.index("OPEN_CHROMIUM") < calls.index("docker run -d")  # the browser is ready before the agent starts
    assert "Google Chrome" not in calls


def test_starting_twice_is_harmless(box) -> None:
    assert box.run("start").returncode == 0
    r = box.run("start")
    assert r.returncode == 0 and "already running" in r.stdout
    assert box.calls().count("docker run -d") == 1 and box.calls().count("OPEN_CHROMIUM") == 1


def test_busy_ports_are_skipped_and_wired_into_both_sides(box) -> None:
    (box.fake / "busy_ports").write_text("8742\n9222\n8743\n")
    assert box.run("start").returncode == 0
    calls = box.calls()
    assert "--remote-debugging-port=9223" in calls
    assert "-p 127.0.0.1:8744:8000" in calls and "NA_BROWSER__REMOTE_URL=http://host.docker.internal:9223" in calls
    assert box.run("status").stdout.count("running") == 2  # the chosen ports are remembered


def test_linux_shares_the_host_network_so_the_debug_port_stays_on_localhost(box) -> None:
    r = box.run("start", "--no-open", uname="Linux", arch="x86_64")
    assert r.returncode == 0, r.stdout + r.stderr
    run = next(line for line in box.calls().splitlines() if line.startswith("docker run -d"))
    assert "--network host" in run and "WEB_HOST=127.0.0.1" in run and "WEB_PORT=8742" in run
    assert "NA_BROWSER__REMOTE_URL=http://127.0.0.1:9222" in run and " -p " not in run
    assert "--remote-debugging-port=9222" in (box.fake / "chromium_args").read_text()


def test_no_container_engine_gives_one_clear_next_step(box) -> None:
    empty = box.tmp / "emptybin"
    empty.mkdir()
    for n in ("curl", "open", "pgrep", "pkill", "lsof"):
        (empty / n).symlink_to(box.bin / n)
    r = box.run("start", path_dirs=str(empty))
    assert r.returncode != 0 and "Docker or Podman" in r.stderr and "brew install podman" in r.stderr
    assert "docker run" not in box.calls()


def test_an_engine_that_is_installed_but_not_running_is_reported(box) -> None:
    (box.fake / "engine_down").touch()
    r = box.run("start")
    assert r.returncode != 0 and "not running" in r.stderr


def test_a_chromium_download_with_the_wrong_checksum_is_deleted_and_never_used(box) -> None:
    r = box.run("start", chromium=False)  # nothing installed: it downloads, and the fake zip does not match the pinned checksum
    assert r.returncode != 0 and "does not match its checksum" in r.stderr
    assert not (box.home / ".naukri-agent" / "chromium").exists() and not (box.home / ".naukri-agent" / "tmp" / "chromium.zip").exists()
    assert "OPEN_CHROMIUM" not in box.calls() and "docker run -d" not in box.calls()


def test_a_verified_chromium_download_is_installed_and_used(box) -> None:
    sha = hashlib.sha256(box.zip.read_bytes()).hexdigest()
    patched = box.tmp / "patched.sh"
    text = SCRIPT.read_text()
    old = next(line for line in text.splitlines() if line.startswith("PIN_DARWIN_ARM64="))
    patched.write_text(text.replace(old, f'PIN_DARWIN_ARM64="Mac_Arm/1/chrome-mac.zip {sha}"'))
    r = box.run("start", chromium=False, script=patched)
    assert r.returncode == 0, r.stdout + r.stderr
    installed = box.home / ".naukri-agent" / "chromium" / "chrome-mac" / "Chromium.app"
    assert installed.exists() and (box.home / ".naukri-agent" / "chromium" / ".pin").read_text().strip() == "Mac_Arm/1/chrome-mac.zip"
    assert f"OPEN_CHROMIUM -na {installed}" in box.calls()


def test_stop_ends_the_runs_first_then_the_browser_then_the_container(box) -> None:
    assert box.run("start", "--no-open").returncode == 0
    r = box.run("stop")
    assert r.returncode == 0, r.stdout + r.stderr
    assert box.order() == ["QUIESCE", "CHROMIUM_STOP", "CONTAINER_STOP"]
    assert "Authorization: Bearer tok-123" in box.calls()
    assert not (box.fake / "running").exists() and not (box.fake / "chromium_up").exists()
    assert "volume rm" not in box.calls()  # stopping never deletes data


def test_uninstall_does_nothing_without_a_clear_yes_and_keeps_data_unless_told(box) -> None:
    assert box.run("start", "--no-open").returncode == 0
    r = box.run("uninstall")  # no terminal, no --yes: nothing is removed
    assert r.returncode != 0 and "nothing was removed" in r.stderr
    assert (box.fake / "running").exists() and "volume rm" not in box.calls()
    r = box.run("uninstall", "--yes")
    assert r.returncode == 0 and "volume rm -f naukri-agent-data naukri-agent-config" in box.calls()


def test_started_from_the_image_it_installs_itself_and_carries_on(box) -> None:
    (box.fake / "launcher_out").write_text(SCRIPT.read_text())
    r = box.run("--no-open", piped=True)  # what `docker run ... host-launcher | sh` does
    assert r.returncode == 0, r.stdout + r.stderr
    installed = box.home / ".naukri-agent" / "naukri-agent"
    assert installed.exists() and os.access(installed, os.X_OK)
    assert "docker run --rm acme/naukri-agent:latest host-launcher" in box.calls() and "docker run -d" in box.calls()


def test_an_unknown_option_is_rejected(box) -> None:
    r = box.run("--frobnicate")
    assert r.returncode != 0 and "unknown option" in r.stderr


@pytest.mark.parametrize("name", ["launcher/naukri-agent.sh", "launcher/naukri-agent.ps1"])
def test_the_placeholder_appears_exactly_once_so_the_images_substitution_cannot_break_the_fallback(name) -> None:
    assert (SCRIPT.parent.parent / name).read_text().count("__DEFAULT_IMAGE__") == 1


def test_a_launcher_printed_by_the_image_defaults_to_that_images_own_name(box) -> None:
    printed = box.tmp / "printed.sh"
    printed.write_text(SCRIPT.read_text().replace("__DEFAULT_IMAGE__", "acme/naukri-agent:1.2"))  # what the image's `host-launcher` does with sed
    env_extra = {"NAUKRI_IMAGE": ""}
    r = box.run("start", "--no-open", script=printed, env_extra=env_extra)
    assert r.returncode == 0, r.stdout + r.stderr
    assert "acme/naukri-agent:1.2" in next(line for line in box.calls().splitlines() if line.startswith("docker run -d"))


def test_update_pulls_the_new_image_replaces_the_launcher_stops_cleanly_and_starts_again(box) -> None:
    (box.fake / "launcher_out").write_text(SCRIPT.read_text())
    assert box.run("start", "--no-open").returncode == 0
    (box.home / ".naukri-agent" / "naukri-agent").write_text("old")
    r = box.run("update", "--no-open")
    assert r.returncode == 0, r.stdout + r.stderr
    assert "docker pull acme/naukri-agent:latest" in box.calls()
    assert (box.home / ".naukri-agent" / "naukri-agent").read_text() == SCRIPT.read_text()  # the launcher itself was refreshed from the image
    assert box.order() == ["QUIESCE", "CHROMIUM_STOP", "CONTAINER_STOP"] or box.order()[:3] == ["QUIESCE", "CHROMIUM_STOP", "CONTAINER_STOP"]
    assert box.calls().count("docker run -d") == 2 and "naukri-agent-data:/data" in box.calls()  # restarted, same data volume


def test_the_windows_one_liner_never_pipes_straight_into_iex() -> None:
    """`| iex` runs each output line on its own and breaks a multi-line script; it must be `| Out-String | iex` (or Invoke-Expression after Out-String)."""
    import re

    root = SCRIPT.parent.parent
    for rel in ("share/README.txt", "docs/LAUNCHER.md", "scripts/entrypoint.sh", "launcher/naukri-agent.ps1", ".github/workflows/docker-publish.yml"):
        for line in (root / rel).read_text().splitlines():
            if "host-launcher-ps1" in line:
                assert not re.search(r"host-launcher-ps1\s*\|\s*(iex|Invoke-Expression)\b", line), f"{rel}: {line.strip()}"


def test_every_command_in_the_user_guide_uses_the_fully_qualified_image_name() -> None:
    """Podman cannot guess the registry of a short name (it prompts or fails), so the guide must always say docker.io/<user>/naukri-agent."""
    text = (SCRIPT.parent.parent / "share" / "README.txt").read_text()
    runs = [line for line in text.splitlines() if " run --rm " in line and "host-launcher" in line]
    assert len(runs) >= 6 and all("docker.io/sadanchandra99/naukri-agent" in line for line in runs)
    for engine in ("With Docker", "With Podman"):
        assert engine in text
    for situation in ("NEITHER Docker nor Podman", "DOCKER DESKTOP", "PODMAN", "BOTH Docker and Podman", "not running"):
        assert situation in text


SHARE = Path(__file__).resolve().parent.parent / "share"


def test_the_double_click_files_in_share_match_the_launchers() -> None:
    """share/ holds the real launchers with the image name filled in; regenerate them with  python scripts/make_share.py ."""
    import importlib.util

    spec = importlib.util.spec_from_file_location("make_share", SHARE.parent / "scripts" / "make_share.py")
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    for name, (content, _) in mod.build().items():
        # .gitattributes checks .ps1/.bat out with CRLF and .command with LF, so compare the text, not the line endings
        on_disk = (SHARE / name).read_bytes().decode().replace("\r\n", "\n")
        assert on_disk == content.replace("\r\n", "\n"), f"share/{name} is out of date: run  python scripts/make_share.py"
    assert (SHARE / "Naukri-Agent.command").stat().st_mode & stat.S_IXUSR  # a double-click needs the executable bit


def test_double_clicking_the_shared_launcher_starts_everything_with_the_published_image(box) -> None:
    r = box.run(script=SHARE / "Naukri-Agent.command", env_extra={"NAUKRI_IMAGE": ""})
    assert r.returncode == 0, r.stdout + r.stderr
    assert "docker.io/sadanchandra99/naukri-agent:latest" in box.calls()
    assert (box.fake / "running").exists() and (box.fake / "chromium_up").exists()


def test_double_clicking_stop_ends_runs_then_browser_then_container(box) -> None:
    assert box.run("--no-open", script=SHARE / "Naukri-Agent.command", env_extra={"NAUKRI_IMAGE": ""}).returncode == 0
    r = box.run(script=SHARE / "Stop-Naukri-Agent.command", env_extra={"NAUKRI_IMAGE": ""})
    assert r.returncode == 0, r.stdout + r.stderr
    assert box.order() == ["QUIESCE", "CHROMIUM_STOP", "CONTAINER_STOP"]


def test_the_windows_double_click_files_call_the_shipped_script_and_keep_the_window_open() -> None:
    start, stop = (SHARE / "Naukri-Agent.bat").read_bytes(), (SHARE / "Stop-Naukri-Agent.bat").read_bytes()
    for raw in (start, stop):
        assert b"\r\n" in raw and b"-ExecutionPolicy Bypass" in raw and b"Naukri-Agent.ps1" in raw and b"pause" in raw
    assert b" stop" in stop and b" stop" not in start


def test_the_windows_launcher_never_calls_the_engine_directly() -> None:
    """Windows PowerShell 5.1 + $ErrorActionPreference='Stop' turns ANY stderr line from docker/podman into a terminating error, so a
    harmless 'WARNING: No blkio throttle...' aborted the launcher. Every engine call must go through Native, which relaxes that."""
    import re

    text = (SCRIPT.parent / "naukri-agent.ps1").read_text()
    assert "function Native" in text
    assert not re.findall(r"&\s+(\$script:Engine|\$e\s|podman|docker)", text), "call the engine through Native, never with a bare &"


def test_the_users_env_file_is_mounted_read_only_only_when_it_exists(box) -> None:
    r = box.run("start")
    assert r.returncode == 0, r.stdout + r.stderr
    assert "/app/share/.env" not in box.calls()  # nothing filled in: no mount (and never an empty directory made by the engine)
    box.run("stop")
    home = box.home / ".naukri-agent"
    home.mkdir(parents=True, exist_ok=True)
    (home / ".env").write_text("SITE_ACCOUNT_EMAIL=me@example.org\n")
    r = box.run("start")
    assert r.returncode == 0, r.stdout + r.stderr
    assert f"-v {home}/.env:/app/share/.env:ro" in box.calls()
    assert "--env-file" not in box.calls()  # a mounted file, not environment variables: the per-user file must still beat it


def test_a_dot_env_next_to_the_script_is_copied_private_into_the_launchers_folder(box) -> None:
    folder = box.tmp / "sharefolder"
    folder.mkdir()
    script = folder / "naukri-agent.sh"
    script.write_text(SCRIPT.read_text())
    (folder / ".env").write_text("SITE_ACCOUNT_EMAIL=me@example.org\nSITE_ACCOUNT_PASSWORD=pw\n")
    r = box.run("start", script=script)
    assert r.returncode == 0, r.stdout + r.stderr
    kept = box.home / ".naukri-agent" / ".env"
    assert kept.read_text() == (folder / ".env").read_text() and (kept.stat().st_mode & 0o777) == 0o600
    assert f"-v {kept}:/app/share/.env:ro" in box.calls()
