from django.contrib import admin, messages
from django.template.response import TemplateResponse
from django.utils import timezone

from .models import Link, Note, Section


class NoteInline(admin.TabularInline):
    model = Note
    fields = ("title", "url")
    extra = 0


@admin.register(Section)
class SectionAdmin(admin.ModelAdmin):
    inlines = [NoteInline]


@admin.register(Link)
class LinkAdmin(admin.ModelAdmin):
    list_display = ("name", "checked_on")
    actions = ["checked_today", "merge", "send_to_everyone"]

    @admin.action(description="Mark checked today", permissions=["change"])
    def checked_today(self, request, queryset):
        done = queryset.update(checked_on=timezone.localdate())
        self.message_user(request, f"{done} marked as checked today.", messages.SUCCESS)

    @admin.action(description="Merge", permissions=["delete"])
    def merge(self, request, queryset):
        """Asks which one to keep, then deletes the others."""
        chosen = list(queryset)
        keep_pk = request.POST.get("keep")
        if keep_pk is None:
            return TemplateResponse(request, "help/merge.html", {"links": chosen})
        keep = next(each for each in chosen if str(each.pk) == keep_pk)
        for each in chosen:
            if each.pk != keep.pk:
                each.delete()
        self.message_user(request, f"Merged into {keep}.", messages.SUCCESS)
        return None

    @admin.action(description="Send to everyone", permissions=["change"])
    def send_to_everyone(self, request, queryset):
        """Never run by a connector: settings.DJANGO_ADMIN_OAUTH_MCP's NO_ACTIONS."""
        self.message_user(request, "Sent.", messages.SUCCESS)
