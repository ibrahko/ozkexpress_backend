"""Champs photo du back-office : aperçu de l'image choisie avant l'enregistrement."""
from django.db import models
from unfold.widgets import UnfoldAdminFileFieldWidget, UnfoldAdminImageFieldWidget


class ImagePreviewWidget(UnfoldAdminImageFieldWidget):
    template_name = "ozk_admin/image_preview.html"


class FilePreviewWidget(UnfoldAdminFileFieldWidget):
    """Fichier qui peut être une photo (documents) : aperçu si c'en est une."""
    template_name = "ozk_admin/file_preview.html"


# À mettre dans formfield_overrides d'un ModelAdmin
PREVIEW_OVERRIDES = {
    models.ImageField: {"widget": ImagePreviewWidget},
    models.FileField: {"widget": FilePreviewWidget},
}
