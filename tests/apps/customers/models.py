from django.db import models


class Customer(models.Model):
    name = models.CharField(max_length=100, blank=True)
    #: Lets a customer's own code call the shop: a credential (settings.DJANGO_ADMIN_OAUTH_MCP).
    api_key = models.CharField(max_length=20, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    def __str__(self) -> str:
        return self.name or f"Customer {self.pk}"


class Ticket(models.Model):
    """Something sent in to be checked; each kind by somebody else."""

    kind = models.CharField(max_length=20)
    text = models.TextField(blank=True)
    #: What was sent, shown as a table drawn by a method (``@shows``).
    data = models.JSONField(default=dict, blank=True)

    def __str__(self) -> str:
        return f"{self.kind} {self.pk}"
