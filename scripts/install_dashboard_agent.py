"""Install or check TubeScribe's per-user macOS dashboard."""

import argparse
import os
import plistlib
import re
import socket
import subprocess
import sys
import time
from http.client import HTTPConnection
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
LABEL = "eu.tsilva.tubescribe.dashboard"
PORT = 5182


def configuration(root, home, python, library):
    log = str(home / "Library/Logs" / f"{LABEL}.log")
    return {
        "Label": LABEL,
        "WorkingDirectory": str(root),
        "ProgramArguments": [
            str(python),
            "-B",
            "-s",
            "-P",
            "-m",
            "tubescribe.cli",
            "--library",
            str(library),
            "dashboard",
            "serve",
            "--launchd",
            "--port",
            str(PORT),
        ],
        "EnvironmentVariables": {"PYTHONPATH": str(root / "src"), "HOME": str(home)},
        "Sockets": {
            "Dashboard": {
                "SockFamily": "IPv4",
                "SockNodeName": "127.0.0.1",
                "SockServiceName": str(PORT),
                "SockType": "stream",
            }
        },
        "ThrottleInterval": 2,
        "Umask": 0o077,
        "StandardOutPath": log,
        "StandardErrorPath": log,
    }


def job(service, target):
    info = subprocess.run(["/bin/launchctl", "print", service], text=True, capture_output=True)
    if info.returncode == 113:
        return None
    if info.returncode:
        raise SystemExit(f"Cannot inspect {service} in this session.")
    if not target.is_file() or not any(
        line.strip() == f"path = {target}" for line in info.stdout.splitlines()
    ):
        raise SystemExit(f"Another job owns {service}. Left it alone.")
    return info.stdout


def ready(status):
    match = re.search(r"^\s*pid = (\d+)$", status or "", re.M)
    if not match:
        # A connection wakes a dormant job without requesting private content.
        try:
            with socket.create_connection(("127.0.0.1", PORT), timeout=1):
                pass
        except OSError:
            pass
        return False
    result = subprocess.run(
        ["/usr/sbin/lsof", "-nP", "-a", "-p", match[1], "-iTCP", "-sTCP:LISTEN", "-Fn"],
        text=True,
        capture_output=True,
    )
    if f"n127.0.0.1:{PORT}" not in result.stdout.splitlines():
        return False
    client = HTTPConnection("127.0.0.1", PORT, timeout=2)
    try:
        client.request("GET", "/revision")
        response = client.getresponse()
        return response.status == 200 and bool(re.fullmatch(rb"[0-9a-f]{32}", response.read()))
    except OSError:
        return False
    finally:
        client.close()


def install(config, target, check):
    domain = f"gui/{os.getuid()}"
    service = f"{domain}/{LABEL}"
    if target.is_symlink() or (target.exists() and plistlib.loads(target.read_bytes()) != config):
        raise SystemExit(f"Different configuration at {target}. Existing agent left alone.")
    if job(service, target) is None:
        if check:
            raise SystemExit(f"{service} is not loaded.")
        with socket.socket() as probe:
            try:
                probe.bind(("127.0.0.1", PORT))
            except OSError as exc:
                raise SystemExit(f"Cannot bind dashboard port {PORT}. {exc}") from exc
        log = Path(config["StandardOutPath"])
        log.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        if log.is_symlink() or (log.exists() and not log.is_file()):
            raise SystemExit(f"Unexpected log at {log}.")
        if not log.exists():
            log.touch(mode=0o600, exist_ok=False)
        target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        if not target.exists():
            with target.open("xb") as output:
                os.fchmod(output.fileno(), 0o600)
                plistlib.dump(config, output)
        subprocess.run(["/bin/launchctl", "bootstrap", domain, str(target)], check=True)
    for _ in range(40):
        if ready(job(service, target)):
            print(f"Dashboard available at http://127.0.0.1:{PORT}/")
            return
        time.sleep(0.25)
    raise SystemExit(f"Dashboard unavailable. Check {config['StandardErrorPath']}.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--check", action="store_true", help="Verify the running service without installing."
    )
    args = parser.parse_args()
    if sys.platform != "darwin" or os.getuid() == 0 or sys.version_info < (3, 11):
        parser.error("Use Python 3.11 or newer from a macOS login session, without sudo.")
    home = Path.home()
    library = (
        Path(os.environ.get("TUBESCRIBE_HOME", ROOT / ".local/library")).expanduser().resolve()
    )
    if library.is_relative_to(ROOT) and not library.is_relative_to(ROOT / ".local"):
        parser.error("Choose a library under .local/ or outside this repository.")
    install(
        configuration(ROOT, home, sys.executable, library),
        home / "Library/LaunchAgents" / f"{LABEL}.plist",
        args.check,
    )
