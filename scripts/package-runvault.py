#!/usr/bin/env python3
"""Package and verify the scoped Runvault executable in a Vercel build."""

import argparse
import hashlib
import json
import re
import stat
import struct
from pathlib import Path
from uuid import UUID

PACKAGE_PATH = Path("src/tubescribe/_runvault")
VENDORED_PACKAGE_PATH = Path("_vendor/tubescribe/_runvault")
FUNCTIONS = ("python.func", "_py_workflows/cloud__workflows__wf.func")
BROKER_PROJECT = "5078c850-3f93-46d8-8afe-82107df8b931"
SOURCE_PROJECT = "1f9874ad-12bc-44a6-b0aa-59027a494b70"
SERVICES = {
    "openrouter": "OPENROUTER_API_KEY",
    "apify": "APIFY_TOKEN",
}
MAX_EXECUTABLE_BYTES = 64 * 1024 * 1024


def static_linux_binary(path):
    with path.open("rb") as stream:
        contents = stream.read(MAX_EXECUTABLE_BYTES + 1)
    if not 64 <= len(contents) <= MAX_EXECUTABLE_BYTES:
        raise ValueError("Invalid Runvault artifact size")
    if contents[:7] != b"\x7fELF\x02\x01\x01":
        raise ValueError("Runvault must be a 64-bit little-endian ELF executable")
    elf_type, machine = struct.unpack_from("<HH", contents, 16)
    offset = struct.unpack_from("<Q", contents, 32)[0]
    entry_size, count = struct.unpack_from("<HH", contents, 54)
    if elf_type not in (2, 3) or machine != 62 or not 1 <= count <= 64 or entry_size != 56 or not (
        64 <= offset <= len(contents) - count * entry_size
    ):
        raise ValueError("Invalid Linux x86-64 Runvault executable")
    segments = [struct.unpack_from("<II", contents, offset + index * entry_size) for index in range(count)]
    if any(kind == 3 for kind, _ in segments) or not any(kind == 1 and flags & 1 for kind, flags in segments):
        raise ValueError("Runvault must have a static executable segment")
    return contents


def reviewed_services(bindings):
    services = bindings["services"]
    if bindings.keys() != {"runvault_revision", "services"} or not re.fullmatch(
        r"[0-9a-f]{40}", bindings["runvault_revision"]
    ) or services.keys() != SERVICES.keys():
        raise ValueError("Unexpected Runvault build bindings")
    bundles = set()
    bundle_ids = set()
    for service, key in SERVICES.items():
        entry = services[service]
        if entry.keys() != {"policy"}:
            raise ValueError("Unexpected Runvault provider entry")
        policy = entry["policy"]
        bundle_id = UUID(policy["bundle_id"])
        if bundle_id.int == 0 or bundle_id in bundle_ids:
            raise ValueError("Runvault needs a distinct bundle for each provider")
        if policy["project"] != BROKER_PROJECT or policy["max_seconds"] != 900 or policy["bundle"] in bundles:
            raise ValueError("Unexpected Runvault broker project, lifetime, or bundle")
        if policy["source"] != {"project": SOURCE_PROJECT, "environment": "prod", "folder": f"/{service}", "key": key}:
            raise ValueError("Unexpected Runvault Secret Manager scope")
        if policy["route"] != {
            "kind": f"tubescribe-{service}", "placeholder": f"tubescribe_{service}_proxy_placeholder"
        }:
            raise ValueError("Unexpected Runvault provider route")
        bundle_ids.add(bundle_id)
        bundles.add(policy["bundle"])
    return services


def prepare(app_root, binary, bindings, revision):
    if revision != bindings["runvault_revision"]:
        raise ValueError("Runvault source revision differs from the reviewed build input")
    services = reviewed_services(bindings)
    contents = static_linux_binary(binary)
    package = app_root / PACKAGE_PATH
    package.mkdir(mode=0o755)
    executable = package / "runvault"
    executable.write_bytes(contents)
    executable.chmod(0o755)
    manifest = json.dumps({
        "executable": executable.name,
        "executable_sha256": hashlib.sha256(contents).hexdigest(),
        "services": services,
    }, indent=2, sort_keys=True).encode() + b"\n"
    (package / "manifest.json").write_bytes(manifest)
    (package / "manifest.sha256").write_text(hashlib.sha256(manifest).hexdigest() + "\n")


def verify(app_root, output, *, restore_execute=False):
    package = app_root / PACKAGE_PATH
    output = output.resolve()
    executables = []
    for path in FUNCTIONS:
        function = output / "functions" / path
        config = json.loads((function / ".vc-config.json").read_text())
        if not str(config.get("runtime", "")).startswith("python") or config.get(
            "architecture", "x86_64"
        ) != "x86_64":
            raise ValueError("TubeScribe Function runtime or architecture changed")
        for name in ("runvault", "manifest.json", "manifest.sha256"):
            expected = package / name
            bundled = function / VENDORED_PACKAGE_PATH / name
            if (bundled.resolve() != bundled or not bundled.is_file()
                    or bundled.read_bytes() != expected.read_bytes()):
                raise ValueError("Vercel build dropped or changed the Runvault package")
        for local_file in ("_vendor/yt_dlp", "image-assets", "logo.png", "docs", "experiments",
                           "deploy", "design-qa.md"):
            if (function / local_file).exists():
                raise ValueError(f"Unexpected local content in {path}: {local_file}")
        executables.append(function / VENDORED_PACKAGE_PATH / "runvault")
    for executable in executables:
        info = executable.stat()
        if restore_execute and not info.st_mode & stat.S_IXUSR:
            if info.st_nlink != 1:
                raise ValueError("Runvault output is linked to another file")
            executable.chmod(stat.S_IMODE(info.st_mode) | stat.S_IXUSR)
        if not executable.stat().st_mode & stat.S_IXUSR:
            raise ValueError("Vercel build lost the Runvault execute permission")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--app-root", required=True, type=Path)
    commands = parser.add_subparsers(dest="command", required=True)
    stage = commands.add_parser("prepare")
    stage.add_argument("--binary", required=True, type=Path)
    stage.add_argument("--bindings", required=True, type=Path)
    stage.add_argument("--revision", required=True)
    check = commands.add_parser("verify")
    check.add_argument("--output", required=True, type=Path)
    check.add_argument("--restore-execute", action="store_true",
                       help="Restore the verified executable mode normalized by the Python builder")
    args = parser.parse_args()
    try:
        if args.command == "prepare":
            prepare(args.app_root, args.binary, json.loads(args.bindings.read_text()), args.revision)
        else:
            verify(args.app_root, args.output, restore_execute=args.restore_execute)
    except (KeyError, OSError, TypeError, ValueError):
        raise SystemExit("Runvault package failed its reviewed build checks") from None
    print("Runvault package checks passed.")


if __name__ == "__main__":
    main()
