"""Launch one scoped Runvault broker for a hosted provider request."""

import hashlib
import json
import os
import re
import signal
import socket
import ssl
import stat
import subprocess
import sys
import time
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import UUID

import httpx

SERVICES = {
    "openrouter": ("OPENROUTER_API_KEY", "tubescribe.openrouter", "tubescribe_openrouter_proxy_placeholder"),
    "apify": ("APIFY_TOKEN", "tubescribe.apify_client", "tubescribe_apify_proxy_placeholder"),
}
PROBE_PAYLOAD = b'{"operation":"probe"}'
SOURCE_PROJECT = "1f9874ad-12bc-44a6-b0aa-59027a494b70"
PACKAGED_RUNVAULT = Path(__file__).resolve().with_name("_runvault")


def pinned_file(path, digest, maximum):
    if not isinstance(path, str) or not re.fullmatch(r"[a-f0-9]{64}", digest or ""):
        raise ValueError("Invalid Runvault artifact pin")
    file = Path(path)
    if not file.is_absolute() or file.resolve() != file or not file.is_file():
        raise ValueError("Invalid Runvault artifact path")
    with file.open("rb") as stream:
        contents = stream.read(maximum + 1)
    if len(contents) > maximum or hashlib.sha256(contents).hexdigest() != digest:
        raise ValueError("Runvault artifact differs from its pin")
    return file, contents


def settings(environment):
    external_path = environment.get("TUBESCRIBE_RUNVAULT_CONFIG")
    external_digest = environment.get("TUBESCRIBE_RUNVAULT_CONFIG_SHA256")
    if external_path or external_digest:
        if environment.get("VERCEL") == "1":
            raise ValueError("Vercel requires the bundled Runvault artifact")
        _, raw = pinned_file(external_path, external_digest, 65_536)
    else:
        digest_path = PACKAGED_RUNVAULT / "manifest.sha256"
        with digest_path.open("rb") as stream:
            digest = stream.read(66).decode().strip()
        _, raw = pinned_file(str(PACKAGED_RUNVAULT / "manifest.json"), digest, 65_536)
    value = json.loads(raw)
    if set(value) != {"executable", "executable_sha256", "services"} or set(value["services"]) != set(SERVICES):
        raise ValueError("Unexpected Runvault configuration")
    executable_path = value["executable"]
    if not external_path:
        if executable_path != "runvault":
            raise ValueError("Unexpected bundled Runvault executable")
        executable_path = str(PACKAGED_RUNVAULT / executable_path)
    executable, _ = pinned_file(executable_path, value["executable_sha256"], 64 * 1024 * 1024)
    if not os.access(executable, os.X_OK):
        raise ValueError("Runvault executable is unavailable")
    bundles = set()
    bundle_ids = set()
    for service, entry in value["services"].items():
        key, _, placeholder = SERVICES[service]
        if set(entry) != {"policy"}:
            raise ValueError("Unexpected Runvault provider entry")
        policy = entry["policy"]
        bundle_id = UUID(policy["bundle_id"])
        if (
            bundle_id.int == 0 or bundle_id in bundle_ids
            or
            policy["route"] != {"kind": "tubescribe-" + service, "placeholder": placeholder}
            or policy["max_seconds"] != 900
            or policy["bundle"] in bundles
            or policy["source"] != {
                "project": SOURCE_PROJECT, "environment": "prod",
                "folder": "/" + service, "key": key,
            }
        ):
            raise ValueError("Runvault provider scope changed")
        bundle_ids.add(bundle_id)
        bundles.add(policy["bundle"])
    return executable, value["services"]


def readiness(process, issuer):
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        if process.poll() is not None:
            raise ValueError("Runvault exited before startup")
        try:
            info = issuer.lstat()
        except FileNotFoundError:
            time.sleep(.05)
            continue
        if not stat.S_ISSOCK(info.st_mode) or info.st_uid != os.getuid():
            raise ValueError("Unexpected Runvault issuer socket")
        if info.st_mode & 0o077:
            time.sleep(.05)
            continue
        try:
            with httpx.Client(transport=httpx.HTTPTransport(uds=str(issuer)), trust_env=False, timeout=2) as client:
                with client.stream("GET", "http://localhost/_agent-vault/ca") as result:
                    result.raise_for_status()
                    raw = bytearray()
                    for chunk in result.iter_bytes():
                        if len(raw) + len(chunk) > 65_536:
                            raise ValueError("Unexpected Runvault issuer response")
                        raw.extend(chunk)
                return json.loads(raw)
        except httpx.ConnectError:
            time.sleep(.05)
    raise ValueError("Runvault did not start")


def request_client(command, environment, home, payload):
    with subprocess.Popen(
        command, cwd=home, env=environment, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL, start_new_session=True,
    ) as client:
        try:
            stdout, _ = client.communicate(payload, timeout=230)
        finally:
            if client.poll() is None:
                try:
                    os.killpg(client.pid, signal.SIGTERM)
                except ProcessLookupError:
                    pass
                try:
                    client.communicate(timeout=5)
                except subprocess.TimeoutExpired:
                    try:
                        os.killpg(client.pid, signal.SIGKILL)
                    except ProcessLookupError:
                        pass
                    client.communicate()
        if client.returncode:
            raise ValueError("Runvault provider request did not return a verified result")
        return stdout


def launch(payload, *, environment, service, probe=False):
    executable, services = settings(environment)
    entry = services[service]
    key, module, marker = SERVICES[service]
    credential = environment.get(key, "")
    if credential == marker or not re.fullmatch(r"[!-~]{8,2048}", credential):
        raise ValueError("A provisioned Runvault credential is required")
    with TemporaryDirectory(prefix="rv-") as directory:
        home = Path(directory).resolve()
        issuer = home / "issuer.sock"
        ca_path = home / "ca.pem"
        with socket.socket() as reservation:
            reservation.bind(("127.0.0.1", 0))
            address = f"127.0.0.1:{reservation.getsockname()[1]}"
        policy = {**entry["policy"], "proxy": address, "issuer_uid": os.getuid()}
        bootstrap = {
            "policy": policy,
            "authentication": {"kind": "provisioned", "credential": credential},
        }
        base_env = {key: environment[key] for key in ("PATH", "LANG", "LC_ALL") if key in environment}
        base_env["HOME"] = str(home)
        process = subprocess.Popen(
            [str(executable), "agent-vault", "proxy", "--socket", str(issuer)],
            cwd=home, env=base_env, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )
        try:
            with process.stdin as pipe:
                pipe.write(json.dumps(bootstrap).encode())
            description = readiness(process, issuer)
            pem = description["certificate"]
            if pem.count("-----BEGIN") != 1 or "PRIVATE KEY" in pem:
                raise ValueError("Unexpected Runvault public CA")
            fingerprint = "SHA256:" + ":".join(
                f"{byte:02X}" for byte in hashlib.sha256(ssl.PEM_cert_to_DER_cert(pem)).digest()
            )
            if (
                description["fingerprint"] != fingerprint or description["proxy"] != address
                or description["proxyId"] != policy["bundle_id"]
            ):
                raise ValueError("Runvault issuer binding differs from the selected route")
            ca_path.write_text(pem)
            child_env = {**base_env, key: marker, "TUBESCRIBE_OPENROUTER_TIMEOUT": "210"}
            child_env["PYTHONPATH"] = os.pathsep.join(str(Path(path or ".").resolve()) for path in sys.path)
            result = request_client(
                [
                    str(executable), "agent-vault", "run", "--socket", str(issuer),
                    "--project-id", policy["project"], "--access-bundle", policy["bundle"],
                    "--ttl", "15m", "--proxy", address,
                    "--ca-file", str(ca_path), "--ca-fingerprint", fingerprint,
                    "--", sys.executable, "-B", "-m", module,
                ],
                child_env, home, PROBE_PAYLOAD if probe else payload,
            )
            value = json.loads(result)
            if not isinstance(value, dict) or type(value.get("status")) is not int:
                raise ValueError("Unexpected Runvault provider result")
            if probe:
                return {"status": value["status"], "proxy_ready": value.get("provider_ready") is True}
            return value
        finally:
            if process.poll() is None:
                process.terminate()
                try:
                    process.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait()
