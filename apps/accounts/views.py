from rest_framework import generics, status, viewsets
from rest_framework.decorators import action
from rest_framework.response import Response
from rest_framework.permissions import IsAuthenticated, AllowAny
from rest_framework_simplejwt.tokens import RefreshToken
from rest_framework_simplejwt.exceptions import TokenError

from core.throttles import (
    LoginPhoneThrottle, LoginThrottle, OtpRequestHourlyThrottle, OtpRequestPhoneThrottle,
    OtpRequestThrottle, OtpVerifyThrottle,
)
from .models import UserAddress
from .serializers import (
    PhoneSerializer,
    OTPVerifySerializer,
    UserSerializer,
    UserUpdateSerializer,
    UserAddressSerializer,
    PasswordLoginSerializer,
    ChangePasswordSerializer,
    CourierRegisterSerializer,
    DriverRegisterSerializer,
)
from .services import OTPQuotaExceeded, OTPService, AuthService


class RequestOTPView(generics.GenericAPIView):
    """
    POST /api/v1/auth/otp/request/
    Envoie un code OTP par SMS.
    """
    serializer_class = PhoneSerializer
    permission_classes = [AllowAny]
    # Par adresse IP (minute et heure), et par numéro (évite d'inonder une
    # victime de SMS facturés). Le plafond global est vérifié par OTPService.
    throttle_classes = [OtpRequestThrottle, OtpRequestHourlyThrottle, OtpRequestPhoneThrottle]

    def post(self, request):
        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        phone = serializer.validated_data["phone"]

        try:
            success = OTPService.request_otp(phone)
        except OTPQuotaExceeded:
            return Response(
                {"detail": "Trop de demandes de code en ce moment. Réessayez dans quelques minutes."},
                status=status.HTTP_429_TOO_MANY_REQUESTS,
            )

        if not success:
            return Response(
                {"detail": "Impossible d'envoyer le SMS. Réessayez."},
                status=status.HTTP_503_SERVICE_UNAVAILABLE
            )

        return Response(
            {"detail": f"Code OTP envoyé au {phone}."},
            status=status.HTTP_200_OK
        )


class VerifyOTPView(generics.GenericAPIView):
    """
    POST /api/v1/auth/otp/verify/
    Vérifie l'OTP et authentifie l'utilisateur (ou le crée s'il est nouveau).
    """
    serializer_class = OTPVerifySerializer
    permission_classes = [AllowAny]
    throttle_classes = [OtpVerifyThrottle]

    def post(self, request):
        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)

        phone = serializer.validated_data["phone"]
        user_type = serializer.validated_data["user_type"]
        otp = serializer.validated_data["otp"]

        # Consommer l'OTP (refusé si une autre requête vient de l'utiliser)
        if not otp.consume():
            return Response(
                {"detail": "Code OTP déjà utilisé. Demandez-en un nouveau."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        # Récupérer ou créer l'utilisateur
        user, is_new = AuthService.get_or_create_user(phone, user_type)

        # Lier l'OTP à l'utilisateur
        if not otp.user:
            otp.user = user
            otp.save(update_fields=["user"])

        tokens = AuthService.get_tokens_for_user(user)

        return Response({
            "access": tokens["access"],
            "refresh": tokens["refresh"],
            "user": UserSerializer(user).data,
            "is_new_user": is_new,
        }, status=status.HTTP_200_OK)


class RefreshTokenView(generics.GenericAPIView):
    """
    POST /api/v1/auth/token/refresh/
    Renouvelle l'access token via le refresh token.
    """
    permission_classes = [AllowAny]

    def post(self, request):
        refresh_token = request.data.get("refresh")
        if not refresh_token:
            return Response(
                {"detail": "Refresh token requis."},
                status=status.HTTP_400_BAD_REQUEST
            )
        try:
            token = RefreshToken(refresh_token)
            return Response({"access": str(token.access_token)})
        except TokenError as e:
            return Response({"detail": str(e)}, status=status.HTTP_401_UNAUTHORIZED)


class LogoutView(generics.GenericAPIView):
    """
    POST /api/v1/auth/logout/
    Blackliste le refresh token.
    """
    permission_classes = [IsAuthenticated]

    def post(self, request):
        refresh_token = request.data.get("refresh")
        if not refresh_token:
            return Response(
                {"detail": "Refresh token requis."},
                status=status.HTTP_400_BAD_REQUEST
            )
        try:
            token = RefreshToken(refresh_token)
            token.blacklist()
            return Response({"detail": "Déconnexion réussie."}, status=status.HTTP_200_OK)
        except TokenError:
            return Response({"detail": "Token invalide."}, status=status.HTTP_400_BAD_REQUEST)


class MeView(generics.RetrieveUpdateAPIView):
    """
    GET  /api/v1/auth/me/   → profil de l'utilisateur connecté
    PATCH /api/v1/auth/me/  → mise à jour du profil
    """
    permission_classes = [IsAuthenticated]

    def get_serializer_class(self):
        if self.request.method in ("PUT", "PATCH"):
            return UserUpdateSerializer
        return UserSerializer

    def get_object(self):
        return self.request.user


class UserAddressViewSet(viewsets.ModelViewSet):
    """
    CRUD des adresses sauvegardées de l'utilisateur connecté.
    GET    /api/v1/addresses/
    POST   /api/v1/addresses/
    PATCH  /api/v1/addresses/{id}/
    DELETE /api/v1/addresses/{id}/
    """
    serializer_class = UserAddressSerializer
    permission_classes = [IsAuthenticated]

    def get_queryset(self):
        return UserAddress.objects.filter(user=self.request.user)

    @action(detail=True, methods=["post"])
    def set_default(self, request, pk=None):
        address = self.get_object()
        UserAddress.objects.filter(user=request.user, is_default=True).update(is_default=False)
        address.is_default = True
        address.save(update_fields=["is_default"])
        return Response(self.get_serializer(address).data)


# ── Auth par mot de passe ─────────────────────────────────────────────────────

class PasswordLoginView(generics.GenericAPIView):
    """
    POST /api/v1/auth/login/
    Connexion par téléphone + mot de passe, une fois que l'utilisateur en a
    choisi un. Limitée par adresse IP et par numéro (anti-brute-force).
    """
    serializer_class = PasswordLoginSerializer
    permission_classes = [AllowAny]
    throttle_classes = [LoginThrottle, LoginPhoneThrottle]

    def post(self, request):
        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        user = serializer.validated_data["user"]
        tokens = AuthService.get_tokens_for_user(user)
        return Response({
            "access": tokens["access"],
            "refresh": tokens["refresh"],
            "user": UserSerializer(user).data,
        }, status=status.HTTP_200_OK)


class ChangePasswordView(generics.GenericAPIView):
    """
    POST /api/v1/auth/change-password/
    Choix (première fois, sans mot de passe actuel) ou changement du mot de passe.
    """
    serializer_class = ChangePasswordSerializer
    permission_classes = [IsAuthenticated]

    def post(self, request):
        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        request.user.set_password(serializer.validated_data["new_password"])
        request.user.save(update_fields=["password"])
        return Response({"detail": "Mot de passe enregistré."}, status=status.HTTP_200_OK)


# ── Inscription coursier & chauffeur ──────────────────────────────────────────

class WorkerRegisterView(generics.GenericAPIView):
    """
    Inscription d'un travailleur : le numéro est prouvé par le code OTP reçu
    (champ `code`). Le compte est créé sans mot de passe et reste en attente
    de validation par le back-office.
    """
    permission_classes = [AllowAny]
    throttle_classes = [OtpVerifyThrottle]  # le code OTP ne se devine pas ici non plus

    def post(self, request):
        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        user = serializer.save()
        tokens = AuthService.get_tokens_for_user(user)
        return Response({
            "access": tokens["access"],
            "refresh": tokens["refresh"],
            "user": UserSerializer(user).data,
            "message": "Inscription réussie. Votre dossier est en cours de validation.",
        }, status=status.HTTP_201_CREATED)


class CourierRegisterView(WorkerRegisterView):
    """POST /api/v1/auth/register/courier/"""
    serializer_class = CourierRegisterSerializer


class DriverRegisterView(WorkerRegisterView):
    """POST /api/v1/auth/register/driver/"""
    serializer_class = DriverRegisterSerializer


class DeletionRequestView(generics.GenericAPIView):
    """
    POST /api/v1/auth/me/deletion-request/ — demande de suppression de compte
    depuis l'app (exigée par Google Play). Même traitement que la page web :
    le back-office supprime le compte sous ACCOUNT_DELETION_DAYS jours.
    GET : la demande en cours, s'il y en a une.
    """
    permission_classes = [IsAuthenticated]

    def _payload(self, deletion):
        from django.conf import settings
        return {"status": deletion.status if deletion else None, "days": settings.ACCOUNT_DELETION_DAYS,
                "requested_at": deletion.created_at if deletion else None}

    def get(self, request):
        from .models import AccountDeletionRequest
        pending = request.user.deletion_requests.filter(status=AccountDeletionRequest.Status.PENDING).first()
        return Response(self._payload(pending))

    def post(self, request):
        from .deletion import request_deletion
        reason = str(request.data.get("reason", "")).strip()[:1000]
        deletion = request_deletion(request.user, "app", reason)
        return Response(self._payload(deletion), status=status.HTTP_201_CREATED)
