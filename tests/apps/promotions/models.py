from django.db import models

from tests.apps.warehouses.models import Warehouse


class PromotionType(models.Model):
    name = models.CharField(max_length=50)

    def __str__(self) -> str:
        return self.name


class Campaign(models.Model):
    title = models.CharField(max_length=100)

    def __str__(self) -> str:
        return self.title


class Promotion(models.Model):
    """Something that happens, somewhere, on a day."""

    class Status(models.TextChoices):
        PUBLISHED = "published", "Published"
        CANCELLED = "cancelled", "Cancelled"

    title = models.CharField(max_length=100)
    starts_on = models.DateField()
    ends_on = models.DateField()
    start_time = models.TimeField(null=True, blank=True)
    end_time = models.TimeField(null=True, blank=True)
    warehouse = models.ForeignKey(Warehouse, on_delete=models.CASCADE)
    type = models.ForeignKey(PromotionType, null=True, blank=True, on_delete=models.SET_NULL)
    campaign = models.ForeignKey(Campaign, null=True, blank=True, on_delete=models.SET_NULL)
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.PUBLISHED)
    capacity = models.PositiveIntegerField(null=True, blank=True)
    photo = models.ImageField(upload_to="promotions", blank=True)
    notes = models.TextField(blank=True)
    opens_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        permissions = [("preview_promotion", "Can see it before it is published")]

    def __str__(self) -> str:
        return self.title
