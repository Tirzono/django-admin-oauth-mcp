from django.contrib import admin
from guardian.admin import GuardedModelAdmin

from .models import Campaign, Promotion, PromotionType


@admin.register(Promotion)
class PromotionAdmin(GuardedModelAdmin):
    """With an Object permissions page: django-guardian's."""

    list_display = ("title", "starts_on", "status")
    fields = (
        "title",
        ("starts_on", "ends_on"),
        ("start_time", "end_time"),
        "warehouse",
        "type",
        "status",
        "capacity",
        "photo",
        "notes",
        "opens_at",
    )
    search_fields = ("title",)


@admin.register(Campaign)
class CampaignAdmin(admin.ModelAdmin):
    search_fields = ("title",)


@admin.register(PromotionType)
class PromotionTypeAdmin(admin.ModelAdmin):
    pass
