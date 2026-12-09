from django.apps import AppConfig


class WebsiteConfig(AppConfig):
    """Site public OZK Express : accueil, téléchargement, pages légales, suppression de compte."""
    default_auto_field = "django.db.models.BigAutoField"
    name = "apps.website"
    verbose_name = "Site public"
