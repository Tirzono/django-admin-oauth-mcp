from django.apps import AppConfig


class Config(AppConfig):
    name = "tests.apps.promotions"
    label = "promotions"
    verbose_name = "Promotions"
    default_auto_field = "django.db.models.BigAutoField"
