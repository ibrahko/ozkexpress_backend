"""
Comptes de démonstration pour les examinateurs de Google Play.

Les examinateurs ne reçoivent pas les SMS envoyés au Mali : Google exige des
identifiants réutilisables qui contournent le code à usage unique. Pour les
numéros listés dans OTP_REVIEW_PHONES, aucun SMS ne part et le code est
OTP_REVIEW_CODE (6 chiffres). Inactif tant que ces variables sont vides.

Contre la devinette d'un code fixe : après REVIEW_MAX_FAILURES mauvais codes,
le numéro est bloqué REVIEW_LOCK_SECONDS, même avec le bon code.
"""
from django.conf import settings
from django.core.cache import cache

from core.phone import normalize_phone

REVIEW_MAX_FAILURES = 5
REVIEW_LOCK_SECONDS = 3600


def review_code() -> str:
    code = settings.OTP_REVIEW_CODE
    return code if len(code) == 6 and code.isdigit() else ""


def is_review_phone(phone: str) -> bool:
    return phone in review_numbers()


def _failures_key(phone: str) -> str:
    return f"ozk:otp:review-failures:{phone}"


def is_locked(phone: str) -> bool:
    return cache.get(_failures_key(phone), 0) >= REVIEW_MAX_FAILURES


def record_failure(phone: str) -> None:
    key = _failures_key(phone)
    cache.add(key, 0, timeout=REVIEW_LOCK_SECONDS)
    try:
        cache.incr(key)
    except ValueError:
        cache.set(key, 1, timeout=REVIEW_LOCK_SECONDS)


# ── Cloisonnement : les comptes d'examen ne touchent jamais les vrais comptes ──
# Une demande d'un client d'examen n'est proposée qu'aux travailleurs d'examen,
# et ceux-ci ne voient jamais les demandes des vrais clients.

def review_numbers() -> set:
    if not review_code():
        return set()
    numbers = set()
    for raw in settings.OTP_REVIEW_PHONES:
        try:
            numbers.add(normalize_phone(raw))
        except ValueError:
            continue
    return numbers


def same_side(qs, user, field: str = "client__phone"):
    """
    Garde les lignes dont le numéro `field` (par défaut le client de la
    demande) est du même côté, examen ou réel, que `user`.
    """
    numbers = review_numbers()
    if not numbers:
        return qs
    if user.phone in numbers:
        return qs.filter(**{f"{field}__in": numbers})
    return qs.exclude(**{f"{field}__in": numbers})
