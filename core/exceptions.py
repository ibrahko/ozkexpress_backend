from rest_framework.views import exception_handler
from rest_framework.exceptions import APIException
from rest_framework import status
from django.http import Http404
from django.core.exceptions import PermissionDenied
import logging

logger = logging.getLogger(__name__)


def readable_message(detail) -> str:
    """
    Premier message lisible d'une erreur DRF : « Code OTP invalide ou expiré. »
    plutôt que la représentation Python du dictionnaire des champs.
    """
    if isinstance(detail, dict):
        return next((readable_message(v) for v in detail.values()), "")
    if isinstance(detail, (list, tuple)):
        return readable_message(detail[0]) if detail else ""
    return str(detail)


def is_storage_error(exc) -> bool:
    try:
        from cloudinary.exceptions import Error as CloudinaryError
    except ImportError:  # pragma: no cover
        return False
    return isinstance(exc, CloudinaryError)


def custom_exception_handler(exc, context):
    """
    Handler global d'exceptions DRF.
    Retourne toujours une réponse JSON structurée.
    """
    # Cloudinary refuse l'envoi (réglages faux, service en panne) : message clair
    # plutôt qu'une erreur 500 ; le détail reste dans les journaux du serveur
    if is_storage_error(exc):
        logger.error("Envoi de fichier refusé par Cloudinary : %s", exc)
        exc = ServiceUnavailableError("Les photos et documents ne peuvent pas être enregistrés pour le moment. "
                                      "Réessayez plus tard.")
    # Convertir les exceptions Django standard en DRF
    elif isinstance(exc, Http404):
        from rest_framework.exceptions import NotFound
        exc = NotFound()
    elif isinstance(exc, PermissionDenied):
        from rest_framework.exceptions import PermissionDenied as DRFPermissionDenied
        exc = DRFPermissionDenied()

    response = exception_handler(exc, context)

    if response is not None:
        error_data = {
            "success": False,
            "error": {
                "code": getattr(exc, "default_code", "error"),
                "message": readable_message(exc.detail) if hasattr(exc, "detail") else str(exc),
                "status_code": response.status_code,
            }
        }

        # Détails de validation (erreurs par champ)
        if hasattr(exc, "detail") and isinstance(exc.detail, dict):
            error_data["error"]["fields"] = exc.detail

        response.data = error_data

    return response


class BusinessLogicError(APIException):
    """Exception pour les erreurs métier (pas des erreurs serveur)."""
    status_code = status.HTTP_400_BAD_REQUEST
    default_code = "business_error"

    def __init__(self, detail, code=None):
        self.detail = detail
        if code:
            self.default_code = code


class ServiceUnavailableError(APIException):
    """Exception pour les services tiers indisponibles."""
    status_code = status.HTTP_503_SERVICE_UNAVAILABLE
    default_code = "service_unavailable"
