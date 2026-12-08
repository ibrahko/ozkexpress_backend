"""
Envoi de SMS par l'API HTTP de SwiftSMSPro (https://sms.swiftsmspro.com).

Une requête HTTPS POST par SMS, avec les identifiants de la page « API Keys »
du portail. `manage.py swiftsms_check` vérifie le compte (solde, nom
d'expéditeur) sans rien envoyer.

Les journaux ne contiennent jamais la clé API ni le texte du SMS (code OTP) :
seulement le numéro, le statut renvoyé et le message_id.
"""
import logging

import requests
from django.conf import settings

logger = logging.getLogger(__name__)

SEND_PATH = "/restsms/httppost"
# Statuts qui signifient que SwiftSMSPro a pris le SMS en charge
SENT_STATUSES = {"MESSAGE_ACCEPTED", "DELIVERED_TO_OPERATOR", "DELIVERED_TO_HANDSET"}
# Refus fréquents expliqués en clair dans les journaux
REASONS = {
    "NOT_CREDIT": "solde insuffisant, recharger le compte SwiftSMSPro",
    "UNKNOWN_HEADER": "nom d'expéditeur inconnu ou non approuvé (SWIFTSMS_SENDER_ID)",
    "ROUTE_NOT_SET": "pas de couverture pour ce réseau",
    "UNKNOWN_NETWORK": "numéro invalide ou réseau inconnu",
    "NO_PROVIDER": "aucun fournisseur configuré pour cette route",
    "UN_AUTHORISED": "identifiants API refusés (SWIFTSMS_API_USER, SWIFTSMS_API_KEY, SWIFTSMS_USER_ID)",
}
REQUIRED_SETTINGS = ("SWIFTSMS_API_USER", "SWIFTSMS_API_KEY", "SWIFTSMS_USER_ID", "SWIFTSMS_SENDER_ID")


class SwiftSmsError(Exception):
    """Réponse refusée ou illisible ; le message ne contient aucun secret."""


def missing_settings() -> list[str]:
    return [name for name in REQUIRED_SETTINGS if not getattr(settings, name, "")]


def is_configured() -> bool:
    return not missing_settings()


def explain(status: str) -> str:
    return f"{status} : {REASONS[status]}" if status in REASONS else status


def credentials() -> dict:
    return {
        "api_user": settings.SWIFTSMS_API_USER,
        "api_key": settings.SWIFTSMS_API_KEY,
        "userid": settings.SWIFTSMS_USER_ID,
    }


def call(method: str, path: str, **kwargs) -> tuple[int, dict]:
    """
    Appelle l'API et renvoie (code HTTP, JSON). Lève SwiftSmsError si l'API est
    injoignable ou répond autre chose que du JSON. On ne journalise que le nom de
    l'exception : son texte peut contenir l'URL avec la clé (requêtes GET).
    """
    url = settings.SWIFTSMS_API_URL.rstrip("/") + path
    try:
        response = requests.request(method, url, timeout=settings.SWIFTSMS_TIMEOUT, **kwargs)
    except requests.RequestException as exc:
        raise SwiftSmsError(f"API injoignable ({exc.__class__.__name__})") from None
    try:
        data = response.json()
    except ValueError:
        raise SwiftSmsError(f"réponse illisible (HTTP {response.status_code})") from None
    if not isinstance(data, dict):
        raise SwiftSmsError(f"réponse inattendue (HTTP {response.status_code})")
    return response.status_code, data


def send_sms(phone: str, text: str) -> str | None:
    """Envoie `text` au numéro E.164 `phone`. Retourne le message_id, ou None en cas d'échec."""
    payload = {**credentials(), "senderid": settings.SWIFTSMS_SENDER_ID, "phones": phone, "sms": text}
    try:
        http_status, data = call("POST", SEND_PATH, json=payload)
    except SwiftSmsError as exc:
        logger.error("SwiftSMSPro : envoi vers %s impossible, %s", phone, exc)
        return None
    messages = data.get("messages") or [{}]
    first = messages[0] if isinstance(messages[0], dict) else {}
    status = first.get("sms_status") or data.get("error") or f"HTTP {http_status}"
    if http_status < 400 and status in SENT_STATUSES and first.get("message_id"):
        logger.info("SwiftSMSPro : SMS pris en charge pour %s (%s, message_id=%s)",
                    phone, status, first["message_id"])
        return str(first["message_id"])
    logger.error("SwiftSMSPro : SMS vers %s refusé (%s)", phone, explain(str(status)))
    return None
