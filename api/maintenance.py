"""Daily Hobby-compatible repair trigger; never admits unselected videos."""

import hmac
import json
import os
from http.server import BaseHTTPRequestHandler
from urllib.parse import parse_qs, urlsplit


class handler(BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def do_GET(self):
        expected = os.environ.get("CRON_SECRET", "")
        if len(expected) < 32 or not hmac.compare_digest(
            self.headers.get("Authorization", ""), "Bearer " + expected
        ):
            self.send_response(401)
            self.end_headers()
            return
        query = parse_qs(urlsplit(self.path).query, keep_blank_values=True)
        check = query.get("check")
        if check in (["providers"], ["runvault-providers"]):
            from tubescribe.production_readiness import provider_results

            results = provider_results(
                self.headers.get("x-vercel-oidc-token"),
                runvault_readiness=check == ["runvault-providers"],
            )
            diagnostic = next((name for name, healthy in results.items() if not healthy), "ready")
            self.send_response(204 if diagnostic == "ready" else 503)
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-TubeScribe-Provider-Check", diagnostic)
            self.end_headers()
            return
        if query.get("check") == ["proxy"]:
            # Authenticated, no-model transport check before admitting paid work.
            from tubescribe.cloud_auth import CloudProxyError, workflow_send
            diagnostic = "ready"
            try:
                result = workflow_send({}, probe=True)
                healthy = result.get("status") == 200 and result.get("proxy_ready") is True
            except CloudProxyError as error:
                healthy = False
                diagnostic = str(error)
            except Exception:
                healthy = False
                diagnostic = "configuration-or-client"
            self.send_response(204 if healthy else 503)
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-TubeScribe-Proxy-Check", diagnostic)
            self.end_headers()
            return
        if check == ["workflow-queue"]:
            from tubescribe.workflow_dispatch import pending_selections

            try:
                data = json.dumps(pending_selections()).encode()
            except Exception:
                self.send_response(503)
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                return
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
            return
        if "check" in query:
            self.send_response(400)
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            return
        from tubescribe.workflow_dispatch import call

        result = call("wake", request_token=self.headers.get("x-vercel-oidc-token"))
        self.send_response(204 if not result.get("configured") or result.get("notified") else 503)
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
