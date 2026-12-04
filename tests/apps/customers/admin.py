from django.contrib import admin
from django.utils.html import format_html_join

from django_admin_oauth_mcp import shows
from tests.apps.help.models import Note

from .models import Customer, Ticket


class NoteInline(admin.TabularInline):
    """The notes a customer asked for. Registered before the sections' page,
    which is where a note belongs."""

    model = Note
    fk_name = "customer"
    fields = ("title", "url")
    extra = 0


@admin.register(Customer)
class CustomerAdmin(admin.ModelAdmin):
    fields = ("created_at", "updated_at")
    readonly_fields = fields
    inlines = [NoteInline]


@admin.register(Ticket)
class TicketAdmin(admin.ModelAdmin):
    list_display = ("kind",)
    fields = ("kind", "text", "the_change")
    readonly_fields = ("the_change",)

    @shows("data")
    @admin.display(description="what was sent")
    def the_change(self, ticket):
        return format_html_join("", "<p>{}: {}</p>", ticket.data.items())

    def get_queryset(self, request):
        rows = super().get_queryset(request)
        # Somebody checks only the kind their role checks.
        return rows if request.user.is_superuser else rows.filter(kind="refund")
