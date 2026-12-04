from django.apps import AppConfig


class Config(AppConfig):
    name = "tests.apps.customers"
    label = "customers"
    verbose_name = "Customers"
    default_auto_field = "django.db.models.BigAutoField"
