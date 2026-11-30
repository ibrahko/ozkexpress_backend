"""
Numéros de téléphone : un seul format en base, le format international E.164
(« 76 12 34 56 » → « +22376123456 »), et seulement les pays autorisés.
Sans cela, « 76123456 » et « +22376123456 » donnaient deux comptes, et Twilio
refusait les numéros saisis au format local.
"""
import phonenumbers
from django.conf import settings


def normalize_phone(value) -> str:
    """Numéro au format E.164. ValueError s'il est invalide ou hors des pays autorisés."""
    region = getattr(settings, "PHONE_DEFAULT_REGION", "ML")
    allowed = getattr(settings, "PHONE_ALLOWED_REGIONS", [region])
    try:
        number = phonenumbers.parse(str(value), region)
    except phonenumbers.NumberParseException as exc:
        raise ValueError("Numéro illisible.") from exc
    if not phonenumbers.is_valid_number(number):
        raise ValueError("Numéro invalide.")
    if phonenumbers.region_code_for_number(number) not in allowed:
        raise ValueError("Pays non desservi.")
    return phonenumbers.format_number(number, phonenumbers.PhoneNumberFormat.E164)
