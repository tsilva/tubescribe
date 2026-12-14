"""Bounded provider and durable queue diagnostics for the library owner."""

from .cloud_auth import configured_transport


def provider_results(request_token=None, *, runvault_readiness=False):
    from .cloud_auth import workflow_send

    results = {}
    for service in ("openrouter", "apify"):
        try:
            result = workflow_send(
                {"operation": "probe"}, service=service, request_token=request_token,
                runvault_readiness=runvault_readiness,
            )
            results[service] = result.get("status") == 200 and result.get("provider_ready") is True
        except Exception:
            results[service] = False
    return results


def check(selection):
    if selection == ["providers"]:
        import os

        transport = configured_transport(os.environ)
        if transport != "runvault":
            return {"error": "Runvault is not selected"}, 503
        results = provider_results()
        return {"transport": transport, "providers": results}, 200 if all(results.values()) else 503
    if selection == ["workflow-queue"]:
        from .workflow_dispatch import pending_selections

        try:
            return pending_selections(), 200
        except Exception:
            return {"error": "Workflow queue is unavailable"}, 503
    return {"error": "Select providers or workflow-queue"}, 400
