"""
Envoi de SMS par SMPP (passerelle SwiftSMSPro).

Une session courte par envoi : connexion, bind transceiver, submit_sm, lecture
du submit_sm_resp, unbind. Suffisant pour les OTP ; un fort volume demandera
une session permanente (worker dédié avec enquire_link et accusés de livraison).
"""
import logging
import socket

from django.conf import settings

logger = logging.getLogger(__name__)


def is_configured() -> bool:
    return all((settings.SWIFTSMS_SMPP_HOST, settings.SWIFTSMS_SYSTEM_ID,
                settings.SWIFTSMS_PASSWORD, settings.SWIFTSMS_SENDER_ID))


def _addresses(phone: str) -> dict:
    """Expéditeur alphanumérique (« OzkExpress ») ou numérique ; destinataire international sans « + »."""
    from smpplib import consts
    sender = settings.SWIFTSMS_SENDER_ID
    numeric = sender.lstrip("+").isdigit()
    return dict(
        source_addr=sender.lstrip("+"),
        source_addr_ton=consts.SMPP_TON_INTL if numeric else consts.SMPP_TON_ALNUM,
        source_addr_npi=consts.SMPP_NPI_ISDN if numeric else consts.SMPP_NPI_UNK,
        destination_addr=phone.lstrip("+"),
        dest_addr_ton=consts.SMPP_TON_INTL,
        dest_addr_npi=consts.SMPP_NPI_ISDN,
    )


def send_sms(phone: str, text: str):
    """Envoie `text` au numéro E.164 `phone`. Retourne le message_id, ou None en cas d'échec."""
    import smpplib.client
    import smpplib.exceptions
    import smpplib.gsm

    acks = []
    client = smpplib.client.Client(settings.SWIFTSMS_SMPP_HOST, settings.SWIFTSMS_SMPP_PORT,
                                   timeout=settings.SWIFTSMS_SMPP_TIMEOUT, allow_unknown_opt_params=True)
    client.set_message_sent_handler(lambda pdu: acks.append(pdu.message_id))
    try:
        with client:  # unbind + déconnexion garantis
            client.connect()
            client.bind_transceiver(system_id=settings.SWIFTSMS_SYSTEM_ID,
                                    password=settings.SWIFTSMS_PASSWORD)
            parts, coding, esm_class = smpplib.gsm.make_parts(text)
            for part in parts:
                client.send_message(short_message=part, data_coding=coding, esm_class=esm_class,
                                    registered_delivery=False, **_addresses(phone))
            for _ in range(10 * len(parts)):  # des deliver_sm peuvent précéder la réponse
                if len(acks) >= len(parts):
                    break
                client.read_once(auto_send_enquire_link=False)
    except (smpplib.exceptions.PDUError, smpplib.exceptions.ConnectionError, socket.error) as exc:
        logger.error("SMPP : envoi vers %s échoué (%s)", phone, exc)
        return None
    if len(acks) < len(parts):
        logger.error("SMPP : pas d'accusé de soumission pour %s", phone)
        return None
    message_id = acks[0].decode() if isinstance(acks[0], bytes) else str(acks[0])
    logger.info("SMPP : SMS soumis à %s (message_id=%s)", phone, message_id)
    return message_id
