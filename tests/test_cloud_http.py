"""Verify the framework web entrypoint reaches protected maintenance handlers."""

import importlib
import os
import sqlite3
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest.mock import call, patch

import httpx


class CloudHTTP(unittest.TestCase):
    def setUp(self):
        class Reader(BaseHTTPRequestHandler):
            def log_message(self, *_):
                pass

            def do_GET(self):
                self.send_response(200)
                self.end_headers()
                self.wfile.write(b"reader")

        with patch("tubescribe.hosting.hosted_handler", return_value=Reader):
            module = importlib.import_module("api.index")
            module = importlib.reload(module)
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), module.handler)
        thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.client = httpx.Client(base_url=f"http://127.0.0.1:{self.server.server_port}",
                                   trust_env=False)
        self.addCleanup(self.client.close)
        environment = patch.dict(os.environ, {"CRON_SECRET": "synthetic-maintenance-" + "x" * 32})
        environment.start()
        self.addCleanup(environment.stop)
        self.headers = {"Authorization": "Bearer " + os.environ["CRON_SECRET"]}

    def test_reader_still_routes_normally_and_maintenance_requires_its_capability(self):
        self.assertEqual(self.client.get("/").text, "reader")
        with patch("tubescribe.cloud_auth.workflow_send") as probe, patch(
            "tubescribe.workflow_dispatch.call"
        ) as dispatch:
            self.assertEqual(self.client.get("/api/maintenance?check=proxy").status_code, 401)
            probe.assert_not_called()
            dispatch.assert_not_called()

    def test_explicit_proxy_check_never_dispatches_or_calls_a_model(self):
        with patch("tubescribe.cloud_auth.workflow_send", return_value={
            "status": 200, "proxy_ready": True
        }) as probe, patch("tubescribe.workflow_dispatch.call") as dispatch:
            response = self.client.get("/api/maintenance?check=proxy", headers=self.headers)
            self.assertEqual(response.status_code, 204)
            probe.assert_called_once_with({}, probe=True)
            dispatch.assert_not_called()

    def test_provider_readiness_checks_both_services_without_dispatch(self):
        response_body = {"status": 200, "provider_ready": True}
        with patch("tubescribe.cloud_auth.workflow_send", return_value=response_body) as send, patch(
            "tubescribe.workflow_dispatch.call"
        ) as dispatch:
            path = "/api/maintenance?check=providers"
            self.assertEqual(self.client.get(path).status_code, 401)
            send.assert_not_called()
            response = self.client.get(path, headers=self.headers)
            self.assertEqual(response.status_code, 204)
            self.assertEqual(response.headers["X-TubeScribe-Provider-Check"], "ready")
            self.assertEqual(send.call_args_list, [
                call({"operation": "probe"}, service="openrouter", request_token=None, runvault_readiness=False),
                call({"operation": "probe"}, service="apify", request_token=None, runvault_readiness=False),
            ])
            dispatch.assert_not_called()

    def test_runvault_canary_requires_authentication_and_uses_runvault(self):
        headers = {**self.headers, "x-vercel-oidc-token": "fixture.workload.assertion"}
        path = "/api/maintenance?check=runvault-providers"
        with patch("tubescribe.runvault_cloud.launch", return_value={"status": 200, "provider_ready": True}) as send, patch(
            "tubescribe.cloud_auth.workflow_proxy"
        ) as legacy, patch("tubescribe.workflow_dispatch.call") as dispatch, patch.dict(
            os.environ, {"TUBESCRIBE_CLOUD_TRANSPORT": "agent-vault"}
        ):
            self.assertEqual(self.client.get(path).status_code, 401)
            send.assert_not_called()
            response = self.client.get(path, headers=headers)
            self.assertEqual(response.status_code, 204)
            self.assertEqual(response.headers["X-TubeScribe-Provider-Check"], "ready")
            self.assertEqual([item.kwargs["service"] for item in send.call_args_list], ["openrouter", "apify"])
            self.assertTrue(all("assertion" not in item.kwargs for item in send.call_args_list))
            legacy.assert_not_called()
            dispatch.assert_not_called()

    def test_provider_readiness_failure_is_redacted_and_bad_checks_do_not_dispatch(self):
        with patch("tubescribe.cloud_auth.workflow_send", side_effect=[
            {"status": 200, "provider_ready": True}, {"status": 403, "detail": "synthetic-private"},
        ]) as send, patch("tubescribe.workflow_dispatch.call") as dispatch:
            response = self.client.get("/api/maintenance?check=providers", headers=self.headers)
            self.assertEqual(response.status_code, 503)
            self.assertEqual(response.headers["X-TubeScribe-Provider-Check"], "apify")
            self.assertNotIn("synthetic-private", response.text)
            response = self.client.get("/api/maintenance?check=providers&check=proxy", headers=self.headers)
            self.assertEqual(response.status_code, 400)
            self.assertEqual(send.call_count, 2)
            dispatch.assert_not_called()

    def test_disabled_backend_has_a_successful_noop_cron(self):
        with patch("tubescribe.workflow_dispatch.call", return_value={"configured": False}):
            self.assertEqual(self.client.get("/api/maintenance", headers=self.headers).status_code, 204)

    def test_workflow_queue_check_reads_durable_counts_without_dispatch(self):
        db = sqlite3.connect(":memory:", check_same_thread=False)
        self.addCleanup(db.close)
        db.execute("CREATE TABLE submissions (dedupe TEXT, request TEXT, state TEXT)")
        db.executemany("INSERT INTO submissions VALUES (?, ?, ?)", [
            ("manual-openrouter:fixture", "{}", "queued"),
            ("rollup:fixture", '{"command": "rollups", "options": {}}', "active"),
            ("background:fixture", "{}", "active"),
            ("manual-openrouter:finished", "{}", "complete"),
        ])
        db.execute("PRAGMA query_only=ON")
        path = "/api/maintenance?check=workflow-queue"
        with patch("tubescribe.workflow_dispatch.validate_runtime"), patch(
            "tubescribe.workflow_dispatch.connect", return_value=db
        ) as connect, patch("tubescribe.workflow_dispatch.call") as dispatch:
            self.assertEqual(self.client.get(path).status_code, 401)
            connect.assert_not_called()
            response = self.client.get(path, headers=self.headers)
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.headers["Cache-Control"], "no-store")
            self.assertEqual(response.json(), {"queued": 1, "active": 1})
            self.assertEqual(connect.call_args.kwargs, {"readonly": True, "must_exist": True})
            dispatch.assert_not_called()

    def test_unavailable_workflow_queue_is_not_reported_empty(self):
        with patch(
            "tubescribe.workflow_dispatch.pending_selections", side_effect=ValueError("synthetic-private")
        ), patch("tubescribe.workflow_dispatch.call") as dispatch:
            response = self.client.get("/api/maintenance?check=workflow-queue", headers=self.headers)
            self.assertEqual(response.status_code, 503)
            self.assertEqual(response.content, b"")
            dispatch.assert_not_called()

    def test_proxy_failure_returns_only_a_fixed_diagnostic_code(self):
        from tubescribe.cloud_auth import CloudProxyError, native_failure

        self.assertEqual(native_failure(b"Unknown flag with a synthetic secret value"), "flags")
        self.assertEqual(str(CloudProxyError("synthetic-secret-not-a-diagnostic")), "unavailable")
        with patch("tubescribe.cloud_auth.workflow_send", side_effect=CloudProxyError("client-flags")):
            response = self.client.get("/api/maintenance?check=proxy", headers=self.headers)
            self.assertEqual(response.status_code, 503)
            self.assertEqual(response.headers["X-TubeScribe-Proxy-Check"], "client-flags")
            self.assertEqual(response.content, b"")
