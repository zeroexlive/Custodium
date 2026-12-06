"""Worker entrypoint for the withdrawal lifecycle: dispatch
approved requests, reclaim expired dispatch leases, expire
stale approval windows, refresh in-flight requests, and
deliver the transactional outbox. Designed to be run
repeatedly (cron/Temporal in production); every step is
idempotent and lease-guarded so concurrent workers are safe.
"""

from __future__ import annotations

import os
import socket

from django.core.management.base import BaseCommand
from django.db.models import Q
from django.utils import timezone

from waas.modules.operations import services
from waas.modules.operations.models import WithdrawalRequest


class Command(BaseCommand):
    help = "Dispatch approved withdrawals and refresh in-flight ones."

    def handle(self, *args, **options) -> None:
        worker_id = f"{socket.gethostname()}:{os.getpid()}"
        now = timezone.now()
        expired = WithdrawalRequest.objects.filter(
            status=WithdrawalRequest.Status.PENDING_POLICY,
            approvals_expires_at__lt=now,
        ).update(
            status=WithdrawalRequest.Status.EXPIRED,
            status_reason="approval window expired",
        )
        dispatched = 0
        claimable = WithdrawalRequest.objects.filter(
            Q(status=WithdrawalRequest.Status.APPROVED)
            | Q(
                status=WithdrawalRequest.Status.SIGNING,
                lease_expires_at__lt=now,
            )
        ).filter(Q(next_attempt_at__isnull=True) | Q(next_attempt_at__lte=now))
        for request in claimable:
            try:
                services.dispatch_withdrawal(request=request, worker_id=worker_id)
            except services.OperationsError:
                continue  # another worker claimed it, or a halt applies
            dispatched += 1
        refreshed = 0
        for request in WithdrawalRequest.objects.filter(
            status__in=[
                WithdrawalRequest.Status.BROADCAST,
                WithdrawalRequest.Status.CONFIRMING,
            ]
        ):
            before = request.status
            services.refresh_withdrawal(request=request)
            if request.status != before:
                refreshed += 1
        delivered = services.process_outbox(worker_id=worker_id)
        self.stdout.write(
            f"dispatched={dispatched} transitions={refreshed} "
            f"expired={expired} outbox_delivered={delivered}"
        )
