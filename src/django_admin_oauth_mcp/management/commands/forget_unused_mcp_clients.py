"""Tidies the OAuth server: expired tokens, and clients never used.

Safe to run as often as anybody likes. Run it every night, from cron or a
project's task queue (``services.forget_unused`` is what it calls).
"""

from __future__ import annotations

from typing import Any

from django.core.management.base import BaseCommand

from django_admin_oauth_mcp import services


class Command(BaseCommand):
    help = "Delete expired OAuth tokens, and clients registered and never used."

    def handle(self, *args: Any, **options: Any) -> None:
        forgotten = services.forget_unused()
        self.stdout.write(f"{forgotten} unused clients forgotten.")
