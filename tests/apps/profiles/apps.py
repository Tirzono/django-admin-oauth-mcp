from django.apps import AppConfig


class Config(AppConfig):
    name = "tests.apps.profiles"
    label = "profiles"
    verbose_name = "Profiles"
    default_auto_field = "django.db.models.BigAutoField"
