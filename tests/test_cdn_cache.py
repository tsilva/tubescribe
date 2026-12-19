import json
import unittest
from pathlib import Path


class ProtectedDelivery(unittest.TestCase):
    def test_downstream_caches_cannot_store_protected_responses(self):
        config = json.loads((Path(__file__).parents[1] / "vercel.json").read_text())
        for key in ("cloudflare-cdn-cache-control", "cdn-cache-control"):
            directives = [
                (rule["source"], header["value"])
                for rule in config["headers"]
                for header in rule["headers"]
                if header["key"].lower() == key
            ]
            self.assertEqual(directives, [("/(.*)", "no-store")])
