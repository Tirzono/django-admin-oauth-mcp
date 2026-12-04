from django.conf import settings
from django.db import models


class Profile(models.Model):
    """Not in the admin: read by a superuser only, and never changed."""

    user = models.OneToOneField(settings.AUTH_USER_MODEL, on_delete=models.CASCADE)
    phone = models.CharField(max_length=20, blank=True)

    def __str__(self) -> str:
        return f"Profile of {self.user}"
