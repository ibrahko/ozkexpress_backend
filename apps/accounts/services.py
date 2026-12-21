import hmac
import logging
import secrets
from datetime import timedelta
from django.db.models import F
from django.utils import timezone
from django.conf import settings
from core import review_access
from .models import OTPCode, User

logger = logging.getLogger(__name__)


class OTPQuotaExceeded(Exception):
    """Plafond global d'envois de codes atteint pour l'heure en cours."""


class OTPService:
    OTP_EXPIRY_MINUTES = 10
    MAX_ATTEMPTS = 5  # mauvais codes tolérés avant d'invalider le code en cours

    @classmethod
    def generate_code(cls) -> str:
        """6 chiffres tirés par un générateur cryptographique (pas `random`)."""
        return str(100000 + secrets.randbelow(900000))

    @classmethod
    def create_otp(cls, phone: str, code: str = "") -> OTPCode:
        """Invalide les anciens OTPs et en crée un nouveau (code tiré au hasard par défaut)."""
        # Invalider les OTPs existants non utilisés
        OTPCode.objects.filter(phone=phone, is_used=False).update(is_used=True)

        otp = OTPCode.objects.create(
            phone=phone,
            code=code or cls.generate_code(),
            expires_at=timezone.now() + timedelta(minutes=cls.OTP_EXPIRY_MINUTES),
        )
        return otp

    @classmethod
    def find_valid(cls, phone: str, code: str):
        """
        Code OTP en cours pour ce numéro s'il correspond, sinon None.
        Chaque mauvais code compte : au 5e, le code en cours est invalidé
        (il faut en redemander un), ce qui rend la devinette inutile.
        """
        review = review_access.is_review_phone(phone)
        if review and review_access.is_locked(phone):
            return None  # code fixe : blocage d'une heure après 5 erreurs
        otp = OTPCode.objects.filter(phone=phone, is_used=False).order_by("-created_at").first()
        if otp is None or not otp.is_valid():
            return None
        if hmac.compare_digest(otp.code, str(code)):
            return otp
        if review:
            review_access.record_failure(phone)
        OTPCode.objects.filter(pk=otp.pk).update(attempts=F("attempts") + 1)
        OTPCode.objects.filter(pk=otp.pk, attempts__gte=cls.MAX_ATTEMPTS).update(is_used=True)
        return None

    @classmethod
    def _twilio_client(cls):
        from twilio.rest import Client
        return Client(settings.TWILIO_ACCOUNT_SID, settings.TWILIO_AUTH_TOKEN)

    @classmethod
    def send_sms(cls, phone: str, code: str) -> bool:
        """
        Envoie le code OTP par SMS via Twilio.
        Retourne True si l'envoi a réussi.
        """
        try:
            client = cls._twilio_client()
            message = client.messages.create(
                body=cls.otp_message(code),
                from_=settings.TWILIO_PHONE_NUMBER,
                to=phone,
            )
            logger.info("SMS OTP envoyé à %s, SID: %s", phone, message.sid)
            return True
        except Exception as e:
            logger.error("Erreur envoi SMS OTP à %s: %s", phone, str(e))
            return False

    @classmethod
    def send_whatsapp(cls, phone: str, code: str) -> bool:
        """
        Envoie le code OTP via WhatsApp (Twilio Content API), avec le template
        "Authentication" approuvé par Meta. Beaucoup moins cher que le SMS
        (pas de sender_id à faire valider, tarif Meta "Rest of Africa").
        Retourne True si l'envoi a réussi.
        """
        try:
            client = cls._twilio_client()
            message = client.messages.create(
                from_=settings.TWILIO_WHATSAPP_NUMBER,  # "whatsapp:+14155238886"
                to=f"whatsapp:{phone}",
                content_sid=settings.TWILIO_WHATSAPP_CONTENT_SID,
                content_variables=f'{{"1":"{code}"}}',
            )
            logger.info("WhatsApp OTP envoyé à %s, SID: %s", phone, message.sid)
            return True
        except Exception as e:
            logger.error("Erreur envoi WhatsApp OTP à %s: %s", phone, str(e))
            return False

    @classmethod
    def otp_message(cls, code: str) -> str:
        # ASCII uniquement : un seul SMS en alphabet GSM 7 bits
        return f"OzkExpress : votre code est {code}. Valide {cls.OTP_EXPIRY_MINUTES} min. Ne le partagez pas."

    @classmethod
    def _deliver(cls, phone: str, code: str) -> bool:
        """
        Canal principal selon OTP_CHANNEL : "swiftsms" (API HTTP SwiftSMSPro),
        "whatsapp" ou "sms" (Twilio). Twilio sert de secours s'il est configuré.
        "console" : aucun envoi (développement : le code s'affiche dans le
        terminal en DEBUG ; hors DEBUG la demande échoue).
        False si rien n'est parti.
        """
        from core import swiftsms
        if settings.OTP_CHANNEL == "console":
            return False
        if settings.OTP_CHANNEL == "swiftsms" and swiftsms.is_configured():
            if swiftsms.send_sms(phone, cls.otp_message(code)):
                return True
            logger.warning("SwiftSMSPro OTP échoué pour %s, tentative Twilio en secours.", phone)
        if not (settings.TWILIO_ACCOUNT_SID and settings.TWILIO_AUTH_TOKEN):
            return False
        has_whatsapp = bool(settings.TWILIO_WHATSAPP_NUMBER and settings.TWILIO_WHATSAPP_CONTENT_SID)
        if settings.OTP_CHANNEL == "whatsapp" and has_whatsapp:
            if cls.send_whatsapp(phone, code):
                return True
            logger.warning("WhatsApp OTP échoué pour %s, tentative SMS en secours.", phone)
        return bool(settings.TWILIO_PHONE_NUMBER) and cls.send_sms(phone, code)

    @classmethod
    def request_otp(cls, phone: str) -> bool:
        """
        Génère et envoie un OTP. Retourne True si le code est parti.
        Lève OTPQuotaExceeded si le plafond global de l'heure est atteint.
        Le code n'apparaît JAMAIS dans les logs, sauf :
          - en DEBUG (développement local) ;
          - en mode test explicite OTP_ALLOW_SMS_FAILURE=1, quand l'envoi échoue
            (trial Twilio) : à ne jamais activer en production.
        """
        from core import sms_budget
        if review_access.is_review_phone(phone):
            # Compte d'examen Google Play : code fixe, aucun SMS ni crédit consommé
            cls.create_otp(phone, code=review_access.review_code())
            logger.info("Connexion d'examen préparée pour %s (aucun SMS).", phone)
            return True
        if not sms_budget.allow_otp_sms():
            raise OTPQuotaExceeded
        otp = cls.create_otp(phone)
        if settings.DEBUG:
            logger.info(">>> OTP [%s] code=%s (DEBUG uniquement) <<<", phone, otp.code)
        if cls._deliver(phone, otp.code):
            return True
        if settings.DEBUG:
            return True  # développement : le code se lit dans la console
        if getattr(settings, "OTP_ALLOW_SMS_FAILURE", False):
            logger.warning("OTP non envoyé à %s (mode test OTP_ALLOW_SMS_FAILURE) : code=%s", phone, otp.code)
            return True
        logger.error("OTP non envoyé à %s : canal indisponible.", phone)
        return False


class AuthService:
    @classmethod
    def get_or_create_user(cls, phone: str, user_type: str) -> tuple:
        """
        Récupère ou crée l'utilisateur après vérification OTP.
        Retourne (user, is_new_user).
        """
        user, created = User.objects.get_or_create(
            phone=phone,
            defaults={
                "user_type": user_type,
                "is_phone_verified": True,
                "status": "active",
            }
        )

        if created:
            # Pas de mot de passe tant que l'utilisateur n'en choisit pas un
            user.set_unusable_password()
            user.save(update_fields=["password"])
        else:
            # L'utilisateur existait, on marque le téléphone comme vérifié
            if not user.is_phone_verified:
                user.is_phone_verified = True
                user.save(update_fields=["is_phone_verified"])

        # P3 : l'app mobile connecte les coursiers/chauffeurs par OTP —
        # on garantit l'existence du profil métier (statut "pending",
        # infos véhicule à compléter ensuite via PATCH /couriers/me/).
        cls._ensure_worker_profile(user)

        return user, created

    @classmethod
    def _ensure_worker_profile(cls, user: User) -> None:
        """
        Crée le profil Courier/Driver s'il manque.
        vehicle_plate / chassis_number / license_number sont uniques et
        obligatoires : on pose des placeholders "TMP-xxxx" que le worker
        remplacera via PATCH /couriers/me/ (ou /drivers/me/).
        """
        suffix = str(user.id).replace("-", "")[:10].upper()
        placeholders = {
            "vehicle_brand": "",
            "vehicle_model": "",
            "vehicle_plate": f"TMP-P{suffix}",
            "chassis_number": f"TMP-C{suffix}",
            "license_number": f"TMP-L{suffix}",
        }
        if user.user_type == "courier":
            from apps.couriers.models import Courier
            Courier.objects.get_or_create(user=user, defaults=placeholders)
        elif user.user_type == "driver":
            from apps.drivers.models import Driver
            Driver.objects.get_or_create(user=user, defaults=placeholders)

    @classmethod
    def get_tokens_for_user(cls, user: User) -> dict:
        """Génère les tokens JWT pour l'utilisateur."""
        from rest_framework_simplejwt.tokens import RefreshToken
        refresh = RefreshToken.for_user(user)
        return {
            "access": str(refresh.access_token),
            "refresh": str(refresh),
        }
