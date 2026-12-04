from django.apps import AppConfig


class Config(AppConfig):
    name = "tests.apps.warehouses"
    label = "warehouses"
    verbose_name = "Warehouses"
    default_auto_field = "django.db.models.BigAutoField"
