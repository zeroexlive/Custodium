"""Prune HMAC replay-protection nonces older than the retention window.

Nonces only need to outlive the HMAC timestamp window (300s) plus
clock skew; default retention is 7 days for audit headroom. Run on a
schedule (systemd timer / cron) in production.
"""
from __future__ import annotations

from datetime import timedelta

from django.core.management.base import BaseCommand
from django.utils import timezone

from waas.modules.api_credentials.models import UsedNonce


class Command(BaseCommand):
    help = "Delete UsedNonce rows older than --days (default 7)."

    def add_arguments(self, parser) -> None:
        parser.add_argument("--days", type=int, default=7)

    def handle(self, *args, **options) -> None:
        cutoff = timezone.now() - timedelta(days=max(options["days"], 1))
        deleted, _ = UsedNonce.objects.filter(used_at__lt=cutoff).delete()
        self.stdout.write(f"Pruned {deleted} used nonces older than {cutoff.isoformat()}")
