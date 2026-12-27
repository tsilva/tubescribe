import copy
import importlib.util
import json
import shutil
import struct
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch
from uuid import uuid4

from tubescribe import runvault_cloud

SCRIPT = Path(__file__).resolve().parents[1] / "scripts/package-runvault.py"
SPEC = importlib.util.spec_from_file_location("package_runvault", SCRIPT)
package_runvault = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(package_runvault)


def fixture_binary(*, machine=62, dynamic=False):
    """Make an inert ELF header fixture with one executable segment."""
    header = bytearray(64 + (112 if dynamic else 56))
    header[:7] = b"\x7fELF\x02\x01\x01"
    struct.pack_into("<HH", header, 16, 3, machine)
    struct.pack_into("<Q", header, 32, 64)
    struct.pack_into("<HH", header, 54, 56, 2 if dynamic else 1)
    struct.pack_into("<II", header, 64, 1, 5)
    if dynamic:
        struct.pack_into("<II", header, 120, 3, 4)
    return header


class RunvaultPrebuilt(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.root = Path(scratch.name).resolve()
        self.package = self.root / package_runvault.PACKAGE_PATH
        self.package.parent.mkdir(parents=True)
        self.binary = self.root / "compiled"
        self.binary.write_bytes(fixture_binary())
        self.revision = "ab" * 20
        self.bindings = {"runvault_revision": self.revision, "services": {}}
        for service, key in package_runvault.SERVICES.items():
            label = f"tubescribe-{service}"
            self.bindings["services"][service] = {
                "policy": {
                    "project": package_runvault.BROKER_PROJECT,
                    "bundle": f"{label}-fixture",
                    "bundle_id": str(uuid4()),
                    "service_id": str(uuid4()),
                    "service": label,
                    "issuer_uid": 501,
                    "max_seconds": 900,
                    "proxy": "127.0.0.1:19000",
                    "source": {
                        "project": package_runvault.SOURCE_PROJECT, "environment": "prod",
                        "folder": f"/{service}", "key": key,
                    },
                    "route": {"kind": label, "placeholder": f"tubescribe_{service}_proxy_placeholder"},
                },
            }

    def prepare(self):
        package_runvault.prepare(self.root, self.binary, self.bindings, self.revision)

    def test_bundled_artifact_is_relocatable_and_verifies_both_pins(self):
        self.prepare()
        output = self.root / ".vercel/output"
        functions = output / "functions"
        for path in ("python.func", "_py_workflows/cloud__workflows__wf.func"):
            function = functions / path
            shutil.copytree(self.package, function / package_runvault.VENDORED_PACKAGE_PATH)
            (function / ".vc-config.json").write_text('{"runtime":"python3.13","architecture":"x86_64"}')
        package_runvault.verify(self.root, output)
        for path, extra in (
            ("python.func", "_vendor/yt_dlp"),
            ("_py_workflows/cloud__workflows__wf.func", "image-assets"),
        ):
            with self.subTest(path=path, extra=extra):
                unexpected = functions / path / extra
                unexpected.mkdir()
                with self.assertRaisesRegex(ValueError, "Unexpected local content"):
                    package_runvault.verify(self.root, output)
                unexpected.rmdir()
        relocated = functions / "_py_workflows/cloud__workflows__wf.func" / package_runvault.VENDORED_PACKAGE_PATH
        with patch.object(runvault_cloud, "PACKAGED_RUNVAULT", relocated):
            executable, services = runvault_cloud.settings({"VERCEL": "1"})
            self.assertEqual(executable, relocated / "runvault")
            self.assertEqual(services, self.bindings["services"])
            with self.assertRaisesRegex(ValueError, "requires the bundled"):
                runvault_cloud.settings({"VERCEL": "1", "TUBESCRIBE_RUNVAULT_CONFIG": "/tmp/external"})
            executable.chmod(0o644)
            with self.assertRaisesRegex(ValueError, "execute permission"):
                package_runvault.verify(self.root, output)
            package_runvault.verify(self.root, output, restore_execute=True)
            self.assertTrue(executable.stat().st_mode & 0o100)
            package_runvault.verify(self.root, output)
            executable.chmod(0o644)
            executable.write_bytes(fixture_binary(machine=183))
            with self.assertRaisesRegex(ValueError, "dropped or changed"):
                package_runvault.verify(self.root, output, restore_execute=True)
            self.assertFalse(executable.stat().st_mode & 0o100)
            with self.assertRaisesRegex(ValueError, "differs from its pin"):
                runvault_cloud.settings({"VERCEL": "1"})

    def test_only_selected_credential_reaches_the_issuer_pipe(self):
        environment = {
            "PATH": "/usr/bin:/bin",
            "APIFY_TOKEN": "fixture_apify_value",
            "OPENROUTER_API_KEY": "fixture_openrouter_value",
        }
        for service, key in package_runvault.SERVICES.items():
            process = MagicMock()
            process.poll.return_value = None
            with (
                self.subTest(service=service),
                patch.object(runvault_cloud, "settings", return_value=(self.binary, self.bindings["services"])),
                patch.object(runvault_cloud.subprocess, "Popen", return_value=process) as start,
                patch.object(runvault_cloud, "readiness", side_effect=ValueError("fixture stops before network")),
                self.assertRaisesRegex(ValueError, "fixture stops before network"),
            ):
                runvault_cloud.launch(b"{}", environment=environment, service=service)
            bootstrap = process.stdin.__enter__.return_value.write.call_args.args[0]
            self.assertEqual(json.loads(bootstrap)["authentication"], {
                "kind": "provisioned", "credential": environment[key],
            })
            for name in package_runvault.SERVICES.values():
                self.assertNotIn(name, start.call_args.kwargs["env"])
                self.assertNotIn(environment[name], start.call_args.args[0])
                if name != key:
                    self.assertNotIn(environment[name].encode(), bootstrap)
            process.terminate.assert_called_once()

    def test_binary_and_revision_rejections(self):
        for fixture in (fixture_binary(machine=183), fixture_binary(dynamic=True), b"uncompiled"):
            with self.subTest(fixture=fixture[:4]):
                self.binary.write_bytes(fixture)
                with self.assertRaises(ValueError):
                    self.prepare()
                self.assertFalse(self.package.exists())
        with self.assertRaisesRegex(ValueError, "revision"):
            package_runvault.prepare(self.root, self.binary, self.bindings, "cd" * 20)

    def test_duplicate_bundles_and_unreviewed_paths_are_rejected(self):
        reused = copy.deepcopy(self.bindings)
        reused["services"]["apify"]["policy"]["bundle_id"] = reused["services"]["openrouter"]["policy"]["bundle_id"]
        with self.assertRaisesRegex(ValueError, "distinct bundle"):
            package_runvault.reviewed_services(reused)
        self.bindings["services"]["apify"]["policy"]["source"]["folder"] = "/openrouter"
        with self.assertRaisesRegex(ValueError, "Secret Manager scope"):
            self.prepare()


if __name__ == "__main__":
    unittest.main()
