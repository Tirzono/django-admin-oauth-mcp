from django.db import models


class Warehouse(models.Model):
    """A warehouse that stock is shipped from."""

    name = models.CharField(max_length=100)
    address = models.CharField(max_length=200)
    postcode = models.CharField(max_length=10, blank=True)
    part_of = models.ForeignKey("self", null=True, blank=True, on_delete=models.SET_NULL)

    def __str__(self) -> str:
        return self.name


class WarehouseEvent(models.Model):
    """A row of a warehouse's history, as django-pghistory keeps one."""

    pgh_tracked_model = Warehouse

    pgh_obj = models.ForeignKey(Warehouse, on_delete=models.CASCADE)
    name = models.CharField(max_length=100)
    address = models.CharField(max_length=200)

    def __str__(self) -> str:
        return self.name
