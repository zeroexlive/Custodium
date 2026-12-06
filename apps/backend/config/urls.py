from django.conf import settings
from django.contrib import admin
from django.db import connection
from django.http import HttpResponse, JsonResponse
from django.urls import path

from waas.api.router import api


def healthz(request):
    """Liveness: the process is up. No dependencies checked."""
    return JsonResponse({"status": "ok"})


def readyz(request):
    """Readiness: the database answers. Used by orchestrators
    to gate traffic during deploys and failovers."""
    try:
        with connection.cursor() as cursor:
            cursor.execute("SELECT 1")
            cursor.fetchone()
    except Exception:  # noqa: BLE001 - readiness must not leak details
        return JsonResponse({"status": "unavailable"}, status=503)
    return JsonResponse({"status": "ready"})


def metrics(request):
    """Prometheus text metrics (Phase 17), token-gated and disabled
    by default. Aggregate counts only — no tenant identifiers, no
    amounts, no secrets in labels."""
    import hmac as _hmac

    configured = getattr(settings, "METRICS_TOKEN", "")
    if not configured:
        return HttpResponse(status=404)
    supplied = request.headers.get("X-Metrics-Token", "")
    if not _hmac.compare_digest(supplied, configured):
        return HttpResponse(status=403)
    from django.db.models import Count

    from waas.modules.operations.models import OutboxEvent, ScopedHalt, WithdrawalRequest
    from waas.modules.webhooks.models import WebhookDelivery

    lines = [
        "# HELP custodium_signer_enabled 1 if the MPC signer gate is open",
        "# TYPE custodium_signer_enabled gauge",
        f"custodium_signer_enabled {1 if settings.MPC_SIGNER_ENABLED else 0}",
        "# HELP custodium_withdrawals Withdrawal requests by status",
        "# TYPE custodium_withdrawals gauge",
    ]
    for row in WithdrawalRequest.objects.values("status").annotate(n=Count("id")):
        lines.append(f'custodium_withdrawals{{status="{row["status"]}"}} {row["n"]}')
    lines += [
        "# HELP custodium_outbox_events Outbox events by status",
        "# TYPE custodium_outbox_events gauge",
    ]
    for row in OutboxEvent.objects.values("status").annotate(n=Count("id")):
        lines.append(f'custodium_outbox_events{{status="{row["status"]}"}} {row["n"]}')
    lines += [
        "# HELP custodium_webhook_deliveries Webhook deliveries by status",
        "# TYPE custodium_webhook_deliveries gauge",
    ]
    for row in WebhookDelivery.objects.values("status").annotate(n=Count("id")):
        lines.append(
            f'custodium_webhook_deliveries{{status="{row["status"]}"}} {row["n"]}'
        )
    lines += [
        "# HELP custodium_active_scoped_halts Active scoped halts by scope",
        "# TYPE custodium_active_scoped_halts gauge",
    ]
    for row in (
        ScopedHalt.objects.filter(active=True).values("scope").annotate(n=Count("id"))
    ):
        lines.append(
            f'custodium_active_scoped_halts{{scope="{row["scope"]}"}} {row["n"]}'
        )
    return HttpResponse(
        "\n".join(lines) + "\n", content_type="text/plain; version=0.0.4"
    )


urlpatterns = [
    path("admin/", admin.site.urls),
    path("api/v1/", api.urls),
    path("healthz", healthz),
    path("readyz", readyz),
    path("metrics", metrics),
]
