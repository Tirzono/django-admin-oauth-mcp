from django.apps import AppConfig


class Config(AppConfig):
    name = "tests.apps.help"
    label = "help"
    verbose_name = "Help"
    default_auto_field = "django.db.models.BigAutoField"
