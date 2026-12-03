"""Vercel routes the dashboard to the existing HTTP handler."""

from urllib.parse import urlsplit

from api.maintenance import handler as maintenance_handler
from tubescribe.database import probe_neon_tls
from tubescribe.hosting import hosted_handler


class handler(hosted_handler()):
    """Framework entrypoint for the reader and protected maintenance."""

    def do_GET(self):
        # A Python framework deployment emits one web Function. File-based
        # Python API siblings are not emitted separately in this mode.
        path = urlsplit(self.path).path
        if path == "/" and self.headers.get("x-neon-tls-test") == "tubescribe-hybrid-probe":
            try:
                probe_neon_tls()
            except Exception:
                # The transport probe must never prevent the reader response.
                pass
        if path == "/api/maintenance":
            return maintenance_handler.do_GET(self)
        return super().do_GET()
