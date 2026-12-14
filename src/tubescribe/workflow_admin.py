"""Read-only cloud configuration check. Never provisions or changes a plan."""

import json
import os
import re

from .cloud_auth import configured_transport

REQUIRED = (
    "TUBESCRIBE_DATABASE_URL", "TUBESCRIBE_S3_BUCKET", "TUBESCRIBE_S3_ENDPOINT",
    "AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY",
    "CRON_SECRET",
)
AGENT_VAULT_REQUIRED = (
    "INFISICAL_AGENT_VAULT_PROXY_TOKEN",
    "TUBESCRIBE_VAULT_CA_FINGERPRINT",
    "TUBESCRIBE_APIFY_VAULT_SESSION_TOKEN",
)


def check(env=None):
    env = os.environ if env is None else env
    missing = [name for name in REQUIRED if not env.get(name)]
    invalid = []
    transport = configured_transport(env)
    if transport == "runvault":
        from .runvault_cloud import SERVICES, settings

        missing.extend(key for key, _, _ in SERVICES.values() if not env.get(key))

        try:
            settings(env)
        except (KeyError, OSError, TypeError, ValueError):
            invalid.append("TUBESCRIBE_RUNVAULT_CONFIG")
    elif transport == "agent-vault":
        missing.extend(name for name in AGENT_VAULT_REQUIRED if not env.get(name))
        mode = env.get("TUBESCRIBE_VAULT_AUTH", "oidc")
        credential = "INFISICAL_AGENT_VAULT_SESSION_TOKEN" if mode == "session" else "TUBESCRIBE_INFISICAL_IDENTITY_ID"
        if not env.get(credential):
            missing.append(credential)
        if mode not in {"oidc", "session"}:
            invalid.append("TUBESCRIBE_VAULT_AUTH")
    else:
        invalid.append("TUBESCRIBE_CLOUD_TRANSPORT")
    image, snapshot = env.get("TUBESCRIBE_MEDIA_IMAGE"), env.get("TUBESCRIBE_MEDIA_SNAPSHOT")
    if bool(image) == bool(snapshot):
        invalid.append("TUBESCRIBE_MEDIA_IMAGE/TUBESCRIBE_MEDIA_SNAPSHOT")
    if snapshot and not re.fullmatch(r"snap_[a-zA-Z0-9]+", snapshot):
        invalid.append("TUBESCRIBE_MEDIA_SNAPSHOT")
    for key, expected in (("TUBESCRIBE_MANUAL_QUEUE", "1"), ("TUBESCRIBE_DISPATCH", "queue"),
                          ("TUBESCRIBE_MIGRATIONS", "check")):
        if env.get(key) != expected:
            invalid.append(key)
    if env.get("TUBESCRIBE_MEDIA_IMAGE") and not re.fullmatch(
        r"[a-zA-Z0-9./_-]+@sha256:[a-f0-9]{64}", env["TUBESCRIBE_MEDIA_IMAGE"]
    ):
        invalid.append("TUBESCRIBE_MEDIA_IMAGE")
    if env.get("CRON_SECRET") and len(env["CRON_SECRET"]) < 32:
        invalid.append("CRON_SECRET")
    return {"ready": not missing and not invalid, "missing": missing, "invalid": invalid,
            "backend_enabled": env.get("TUBESCRIBE_PROCESSING_BACKEND") == "workflow",
            "manual_only": env.get("TUBESCRIBE_MANUAL_QUEUE") == "1"}


def main():
    result = check()
    print(json.dumps(result, indent=2))
    return 0 if result["ready"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
