import plistlib
import runpy
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from tubescribe import dashboard

agent = runpy.run_path(
    str(Path(__file__).resolve().parents[1] / "scripts/install_dashboard_agent.py")
)


class DashboardAgentTests(unittest.TestCase):
    def test_loopback_socket_and_library(self):
        root = Path("/example/checkout & test")
        library = root / ".local/library"
        config = agent["configuration"](root, Path("/example"), "/example/python", library)
        self.assertEqual(config, plistlib.loads(plistlib.dumps(config)))
        self.assertFalse(config.get("RunAtLoad") or config.get("KeepAlive"))
        sock = config["Sockets"]["Dashboard"]
        self.assertEqual(sock["SockNodeName"], "127.0.0.1")
        self.assertEqual(sock["SockServiceName"], "5182")
        args = config["ProgramArguments"]
        self.assertEqual(args[args.index("--library") + 1], str(library))
        self.assertIn("--launchd", args)
        self.assertEqual(args[-2:], ["--port", "5182"])

    def test_existing_job_is_protected(self):
        with tempfile.TemporaryDirectory() as folder:
            target = Path(folder) / "job.plist"
            original = plistlib.dumps({"Label": "other"})
            target.write_bytes(original)
            with self.assertRaisesRegex(SystemExit, "Different configuration"):
                agent["install"]({}, target, False)
            self.assertEqual(target.read_bytes(), original)

    def test_idle_exit_and_source_reload_leave_connection_for_launchd(self):
        for readable in ([], [True]):
            with (
                patch("tubescribe.activation.listener") as listener,
                patch.object(dashboard.select, "select", return_value=(readable, [], [])) as wait,
                patch.object(dashboard, "source_version", return_value="changed"),
                patch.object(dashboard.DashboardServer, "handle_request") as handle,
                patch("builtins.print"),
            ):
                dashboard.serve(Path("unused"), 5182, launchd=True)
                self.assertEqual(wait.call_args.args[-1], 30)
                handle.assert_not_called()
                listener.return_value.close.assert_called_once()
