from django.db import models


class Section(models.Model):
    name = models.CharField(max_length=50)

    def __str__(self) -> str:
        return self.name


class Link(models.Model):
    section = models.ForeignKey(Section, on_delete=models.PROTECT)
    name = models.CharField(max_length=50)
    url = models.URLField()
    checked_on = models.DateField(null=True, blank=True)

    def __str__(self) -> str:
        return self.name


class Note(models.Model):
    """Edited only on its section's page, as an inline: it has no admin of its own."""

    section = models.ForeignKey(Section, on_delete=models.CASCADE, related_name="notes")
    #: Who asked for it, if anybody: a customer's page lists their notes too,
    #: but a note is still edited on its section's, which it can't be without.
    customer = models.ForeignKey(
        "customers.Customer", null=True, blank=True, on_delete=models.SET_NULL, related_name="notes"
    )
    title = models.CharField(max_length=100)
    url = models.URLField()
    created_at = models.DateTimeField(auto_now_add=True)

    def __str__(self) -> str:
        return self.title
