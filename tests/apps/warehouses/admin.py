from django.contrib import admin
from django.db.models import Count

from .models import Warehouse


@admin.register(Warehouse)
class WarehouseAdmin(admin.ModelAdmin):
    list_display = ("name", "address", "promotions")
    fields = ("name", "address", "postcode", "part_of")
    search_fields = ("name",)

    def get_queryset(self, request):
        # Joins promotions in, as an admin counting something does.
        return super().get_queryset(request).annotate(promotion_count=Count("promotion"))

    def get_form(self, request, obj=None, **kwargs):
        form = super().get_form(request, obj, **kwargs)
        form.base_fields["postcode"].required = True
        return form

    @admin.display(description="promotions")
    def promotions(self, obj):
        return obj.promotion_count
