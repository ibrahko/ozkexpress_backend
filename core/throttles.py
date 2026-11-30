from rest_framework.throttling import AnonRateThrottle, SimpleRateThrottle, UserRateThrottle


class LoginThrottle(AnonRateThrottle):
    """Anti-brute-force sur la connexion par mot de passe (par adresse IP)."""
    scope = "login"


class LoginPhoneThrottle(SimpleRateThrottle):
    """Anti-brute-force par numéro visé, même si l'attaque vient de plusieurs adresses IP."""
    scope = "login_phone"

    def get_cache_key(self, request, view):
        phone = "".join(c for c in str(request.data.get("phone", "")) if c.isdigit())
        if not phone:
            return None
        return self.cache_format % {"scope": self.scope, "ident": phone}


class OtpVerifyThrottle(UserRateThrottle):
    """Anti-brute-force sur la vérification OTP."""
    scope = "otp_verify"


class OtpRequestThrottle(AnonRateThrottle):
    """Limite les demandes d'envoi de SMS OTP."""
    scope = "otp_request"


class PaymentInitiateThrottle(UserRateThrottle):
    """Limite les tentatives de paiement successives."""
    scope = "payment_initiate"


class ServiceCreateThrottle(UserRateThrottle):
    """Limite la création de commandes de livraison."""
    scope = "service_create"


class CourierLocationThrottle(UserRateThrottle):
    """Limite les mises à jour de position GPS coursier."""
    scope = "courier_location"
