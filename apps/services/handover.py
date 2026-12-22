"""
Remise du colis : code de remise exigé pour terminer une livraison, et photos
facultatives du colis (le client à la commande, le coursier au retrait).

POST /api/v1/services/{id}/photo/    multipart : kind (package | pickup), photo
POST /api/v1/services/{id}/deliver/  { "code": "4821" }
"""
import logging
import secrets

from django.conf import settings
from django.core.cache import cache
from django.utils.crypto import constant_time_compare
from rest_framework import serializers
from rest_framework.exceptions import APIException, PermissionDenied

logger = logging.getLogger(__name__)
MAX_FAILURES = 5          # essais faux avant blocage
LOCK_SECONDS = 30 * 60    # durée du blocage après le 5e essai faux
IMAGE_FORMATS = {"JPEG", "PNG", "WEBP"}

# Qui envoie quelle photo, et à quelles étapes de la livraison
PHOTO_RULES = {
    "package": {"field": "package_photo", "by": "client", "statuses": ("pending", "accepted", "pickup")},
    "pickup": {"field": "pickup_photo", "by": "courier", "statuses": ("accepted", "pickup", "in_progress")},
}


def new_delivery_code() -> str:
    """4 chiffres tirés au hasard (0000 à 9999)."""
    return f"{secrets.randbelow(10_000):04d}"


class DeliveryCodeRefused(APIException):
    status_code = 400
    default_code = "delivery_code_invalid"


def _failures_key(request_id) -> str:
    return f"ozk:delivery-code-failures:{request_id}"


def check_delivery_code(req, code) -> None:
    """Refuse la fin de livraison sans le bon code ; 5 essais faux bloquent 30 min."""
    if not req.delivery_code:
        return  # livraison créée avant le code de remise
    code = str(code or "").strip()
    if not code:
        raise DeliveryCodeRefused("Demandez le code de remise au destinataire. "
                                  "Si l'application ne le demande pas, mettez-la à jour.")
    key = _failures_key(req.pk)
    failures = cache.get(key, 0)
    if failures >= MAX_FAILURES:
        raise DeliveryCodeRefused("Trop de codes faux. Réessayez dans 30 minutes, "
                                  "ou demandez au client de contacter le service client.")
    if not constant_time_compare(code, req.delivery_code):
        cache.set(key, failures + 1, LOCK_SECONDS)
        left = MAX_FAILURES - failures - 1
        raise DeliveryCodeRefused(f"Code de remise incorrect. Encore {left} essai(s)." if left
                                  else "Code de remise incorrect. Nouvel essai possible dans 30 minutes.")
    cache.delete(key)


class PhotoUploadSerializer(serializers.Serializer):
    kind = serializers.ChoiceField(choices=list(PHOTO_RULES))
    photo = serializers.ImageField()

    def validate_photo(self, photo):
        limit = settings.DOCUMENT_MAX_UPLOAD_MB
        if photo.size > limit * 1024 * 1024:
            raise serializers.ValidationError(f"Photo trop lourde : {limit} Mo maximum.")
        image = getattr(photo, "image", None)
        if image is not None and image.format not in IMAGE_FORMATS:
            raise serializers.ValidationError("Envoyez une photo JPEG, PNG ou WEBP.")
        return photo


def save_photo(req, user, kind, photo) -> None:
    """Le client photographie le colis à la commande, le coursier assigné au retrait."""
    rule = PHOTO_RULES[kind]
    allowed = req.client_id == user.id if rule["by"] == "client" else (
        req.courier is not None and req.courier.user_id == user.id)
    if not allowed:
        raise PermissionDenied("Vous ne pouvez pas ajouter cette photo.")
    if req.status not in rule["statuses"]:
        raise PermissionDenied("Photo impossible à cette étape de la livraison.")
    old = getattr(req, rule["field"])
    setattr(req, rule["field"], photo)
    req.save(update_fields=[rule["field"], "updated_at"])
    if old and old.name != getattr(req, rule["field"]).name:
        try:
            old.storage.delete(old.name)  # l'ancienne photo, remplacée
        except Exception:  # un fichier resté en ligne ne doit pas faire échouer l'envoi
            logger.warning("Ancienne photo non supprimée : %s", old.name)


def photo_url(serializer, image):
    """Adresse complète de la photo (Cloudinary en production), ou None."""
    if not image:
        return None
    url = image.url
    request = serializer.context.get("request")
    return request.build_absolute_uri(url) if url.startswith("/") and request else url
