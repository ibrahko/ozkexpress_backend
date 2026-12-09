"""
Notifications push par le service d'Expo (https://exp.host).

L'app envoie au serveur son jeton Expo (`ExponentPushToken[...]`) ; le serveur
demande à Expo de livrer, et Expo passe par Firebase Cloud Messaging (Android)
ou APNs (iPhone). Aucune clé Firebase côté serveur ; `EXPO_ACCESS_TOKEN`, si
défini, n'autorise que nos propres envois.

Envoi après validation de la transaction, par lots de 100 (limite d'Expo).
Un jeton qu'Expo déclare invalide (app désinstallée) est effacé du compte.
"""
import logging

import requests
from django.conf import settings
from django.db import transaction

logger = logging.getLogger(__name__)

EXPO_PUSH_URL = "https://exp.host/--/api/v2/push/send"
BATCH = 100
# Canaux Android créés par l'app : alertes de nouvelles demandes, et le reste
CHANNEL_REQUESTS = "requests"
CHANNEL_DEFAULT = "default"


def is_expo_token(token) -> bool:
    return isinstance(token, str) and token.startswith(("ExponentPushToken[", "ExpoPushToken["))


def message(token: str, title: str, body: str, data: dict | None = None, channel: str = CHANNEL_DEFAULT) -> dict:
    return {
        "to": token, "title": title, "body": body, "data": data or {},
        "sound": "default", "priority": "high", "channelId": channel,
    }


def send_push(messages: list[dict]) -> int:
    """Envoie tout de suite ; retourne le nombre de notifications acceptées par Expo."""
    messages = [m for m in messages if is_expo_token(m.get("to"))]
    headers = {"Accept": "application/json", "Content-Type": "application/json"}
    if getattr(settings, "EXPO_ACCESS_TOKEN", ""):
        headers["Authorization"] = f"Bearer {settings.EXPO_ACCESS_TOKEN}"
    accepted = 0
    for start in range(0, len(messages), BATCH):
        batch = messages[start:start + BATCH]
        try:
            response = requests.post(EXPO_PUSH_URL, json=batch, headers=headers, timeout=10)
            tickets = response.json().get("data") or []
        except (requests.RequestException, ValueError) as exc:
            logger.error("Push Expo impossible (%s), %d notification(s) perdue(s)", exc.__class__.__name__, len(batch))
            continue
        for sent, ticket in zip(batch, tickets):
            if ticket.get("status") == "ok":
                accepted += 1
            elif (ticket.get("details") or {}).get("error") == "DeviceNotRegistered":
                _forget_token(sent["to"])
            else:
                logger.warning("Push refusé par Expo : %s", ticket.get("message", "raison inconnue"))
    return accepted


def send_push_on_commit(messages: list[dict]) -> None:
    """Envoie une fois la transaction validée (rien n'est envoyé si elle est annulée)."""
    if messages:
        transaction.on_commit(lambda: send_push(messages))


def _forget_token(token: str) -> None:
    from apps.accounts.models import User
    User.objects.filter(push_token=token).update(push_token=None)
    logger.info("Jeton push effacé : app désinstallée ou notifications désactivées")
