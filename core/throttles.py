from rest_framework.throttling import AnonRateThrottle, SimpleRateThrottle, UserRateThrottle


class LoginThrottle(AnonRateThrottle):
    """Anti-brute-force sur la connexion par mot de passe (par adresse IP)."""
    scope = "login"


class PhoneRateThrottle(SimpleRateThrottle):
    """
    Limite par numéro visé (champ `phone`), même si les requêtes viennent de
    plusieurs adresses IP. Le numéro est normalisé : « 76123456 » et
    « +22376123456 » partagent le même compteur.
    """

    def get_cache_key(self, request, view):
        from core.phone import normalize_phone
        raw = str(request.data.get("phone", ""))
        try:
            ident = normalize_phone(raw)
        except ValueError:
            ident = "".join(c for c in raw if c.isdigit())
        if not ident:
            return None
        return self.cache_format % {"scope": self.scope, "ident": ident}


class LoginPhoneThrottle(PhoneRateThrottle):
    """Anti-brute-force sur la connexion, par numéro visé."""
    scope = "login_phone"


class OtpRequestPhoneThrottle(PhoneRateThrottle):
    """Limite les envois d'OTP vers un même numéro (SMS/WhatsApp facturés)."""
    scope = "otp_request_phone"


class OtpVerifyThrottle(UserRateThrottle):
    """Anti-brute-force sur la vérification OTP."""
    scope = "otp_verify"


class OtpRequestThrottle(AnonRateThrottle):
    """Limite les demandes d'envoi de SMS OTP."""
    scope = "otp_request"


class OtpRequestHourlyThrottle(AnonRateThrottle):
    """Limite horaire par adresse IP, en plus de la limite à la minute."""
    scope = "otp_request_hour"


class PaymentInitiateThrottle(UserRateThrottle):
    """Limite les tentatives de paiement successives."""
    scope = "payment_initiate"


class ServiceCreateThrottle(UserRateThrottle):
    """Limite la création de commandes de livraison."""
    scope = "service_create"


class CourierLocationThrottle(UserRateThrottle):
    """Limite les mises à jour de position GPS coursier."""
    scope = "courier_location"
