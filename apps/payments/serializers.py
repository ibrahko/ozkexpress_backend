from decimal import Decimal

from rest_framework import serializers
from .models import Transaction, Wallet, WithdrawalRequest, PaymentProvider


class TransactionSerializer(serializers.ModelSerializer):
    status_display = serializers.CharField(source="get_status_display", read_only=True)
    provider_display = serializers.CharField(source="get_provider_display", read_only=True)

    class Meta:
        model = Transaction
        fields = [
            "id", "reference", "provider", "provider_display", "payment_type",
            "status", "status_display", "amount", "currency",
            "phone_number", "initiated_at", "completed_at",
        ]
        read_only_fields = fields


class InitiatePaymentSerializer(serializers.Serializer):
    provider = serializers.ChoiceField(choices=PaymentProvider.choices)
    phone_number = serializers.CharField(max_length=20, required=False, allow_blank=True)
    service_request_id = serializers.UUIDField(required=False)
    ride_request_id = serializers.UUIDField(required=False)
    rental_id = serializers.UUIDField(required=False)

    def validate(self, data):
        count = sum([
            bool(data.get("service_request_id")),
            bool(data.get("ride_request_id")),
            bool(data.get("rental_id")),
        ])
        if count != 1:
            raise serializers.ValidationError(
                "Exactly one of service_request_id, ride_request_id, rental_id is required."
            )
        if data["provider"] in (PaymentProvider.ORANGE_MONEY, PaymentProvider.WAVE):
            if not data.get("phone_number"):
                raise serializers.ValidationError(
                    {"phone_number": "Numéro requis pour Mobile Money."}
                )
        return data


class WalletSerializer(serializers.ModelSerializer):
    user_name = serializers.CharField(source="user.get_full_name", read_only=True)
    # Commissions dues sur les paiements reçus en direct, et plafond avant blocage
    commission_debt = serializers.DecimalField(max_digits=12, decimal_places=2, read_only=True)
    debt_limit = serializers.SerializerMethodField()

    class Meta:
        model = Wallet
        fields = [
            "id", "user_name", "balance", "total_earned", "total_withdrawn", "currency",
            "commission_debt", "debt_limit",
        ]
        read_only_fields = fields

    def get_debt_limit(self, obj):
        from django.conf import settings
        return settings.COMMISSION_DEBT_LIMIT


class WithdrawalRequestSerializer(serializers.ModelSerializer):
    status_display = serializers.CharField(source="get_status_display", read_only=True)
    # Un montant négatif, une fois approuvé, aurait crédité le portefeuille
    amount = serializers.DecimalField(max_digits=10, decimal_places=2, min_value=Decimal("1"))

    class Meta:
        model = WithdrawalRequest
        fields = ["id", "amount", "provider", "phone_number", "status", "status_display", "created_at"]
        read_only_fields = ["id", "status", "created_at"]

    # Retrait versé sur Orange Money ou Wave (le seul moyen d'envoyer l'argent)
    WITHDRAWAL_PROVIDERS = ("orange_money", "wave")

    def validate_provider(self, value):
        if value not in self.WITHDRAWAL_PROVIDERS:
            raise serializers.ValidationError("Choisissez Orange Money ou Wave.")
        return value

    def validate_phone_number(self, value):
        from core.phone import normalize_phone
        try:
            return normalize_phone(value)
        except ValueError as exc:
            raise serializers.ValidationError(str(exc))

    def validate_amount(self, value):
        from django.db.models import Sum
        user = self.context["request"].user
        try:
            wallet = user.wallet
        except Exception:
            raise serializers.ValidationError("Portefeuille introuvable.")
        # Les retraits encore en attente sont déjà réservés sur le solde
        pending = wallet.withdrawals.filter(
            status=WithdrawalRequest.WithdrawalStatus.PENDING
        ).aggregate(total=Sum("amount"))["total"] or 0
        available = wallet.balance - pending
        if value > available:
            raise serializers.ValidationError(
                f"Solde disponible insuffisant : {max(available, 0):.0f} FCFA."
            )
        return value

    def create(self, validated_data):
        validated_data["wallet"] = self.context["request"].user.wallet
        return super().create(validated_data)
