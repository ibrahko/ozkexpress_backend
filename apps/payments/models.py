from django.core.validators import MinValueValidator
from django.db import models
from django.utils import timezone
from core.models import BaseModel


class PaymentProvider(models.TextChoices):
    STRIPE = "stripe", "Stripe (Carte bancaire)"
    ORANGE_MONEY = "orange_money", "Orange Money"
    WAVE = "wave", "Wave"
    CASH = "cash", "Espèces"


class PaymentStatus(models.TextChoices):
    PENDING = "pending", "En attente"
    PROCESSING = "processing", "En cours"
    COMPLETED = "completed", "Complété"
    FAILED = "failed", "Échoué"
    REFUNDED = "refunded", "Remboursé"
    CANCELLED = "cancelled", "Annulé"


class PaymentType(models.TextChoices):
    SERVICE_DELIVERY = "service_delivery", "Livraison de colis"
    RIDE = "ride", "Course / Transport"
    RENTAL = "rental", "Location de véhicule"
    DEPOSIT = "deposit", "Caution"


class Transaction(BaseModel):
    """Enregistrement de chaque transaction financière."""
    client = models.ForeignKey(
        "accounts.User", on_delete=models.CASCADE, related_name="transactions"
    )
    provider = models.CharField(max_length=20, choices=PaymentProvider.choices, db_index=True)
    payment_type = models.CharField(max_length=30, choices=PaymentType.choices)
    status = models.CharField(
        max_length=20, choices=PaymentStatus.choices, default=PaymentStatus.PENDING, db_index=True
    )
    amount = models.DecimalField(max_digits=12, decimal_places=2)
    currency = models.CharField(max_length=5, default="XOF")

    # Référence interne
    reference = models.CharField(max_length=100, unique=True, db_index=True)

    # Référence externe (retournée par le provider)
    provider_transaction_id = models.CharField(max_length=200, blank=True)
    provider_response = models.JSONField(null=True, blank=True)

    # Lien vers la commande
    service_request = models.OneToOneField(
        "services.ServiceRequest", null=True, blank=True,
        on_delete=models.SET_NULL, related_name="transaction"
    )
    ride_request = models.OneToOneField(
        "services.RideRequest", null=True, blank=True,
        on_delete=models.SET_NULL, related_name="transaction"
    )
    rental = models.OneToOneField(
        "fleet.VehicleRental", null=True, blank=True,
        on_delete=models.SET_NULL, related_name="transaction"
    )

    # Timing
    initiated_at = models.DateTimeField(auto_now_add=True)
    completed_at = models.DateTimeField(null=True, blank=True)
    failed_at = models.DateTimeField(null=True, blank=True)
    failure_reason = models.TextField(blank=True)

    # Numéro de téléphone utilisé pour Mobile Money
    phone_number = models.CharField(max_length=20, blank=True)

    class Meta:
        verbose_name = "Transaction"
        verbose_name_plural = "Transactions"
        ordering = ["-created_at"]
        indexes = [
            models.Index(fields=["client", "status"]),
            models.Index(fields=["provider", "status"]),
        ]

    def __str__(self):
        return f"{self.reference} - {self.amount} {self.currency} ({self.get_status_display()})"

    def mark_completed(self, provider_tx_id: str = "", response: dict = None):
        from django.utils import timezone
        self.status = PaymentStatus.COMPLETED
        self.provider_transaction_id = provider_tx_id
        self.provider_response = response or {}
        self.completed_at = timezone.now()
        self.save(update_fields=[
            "status", "provider_transaction_id", "provider_response", "completed_at"
        ])

    def mark_failed(self, reason: str = ""):
        from django.utils import timezone
        self.status = PaymentStatus.FAILED
        self.failure_reason = reason
        self.failed_at = timezone.now()
        self.save(update_fields=["status", "failure_reason", "failed_at"])


class Wallet(BaseModel):
    """Portefeuille interne de chaque travailleur (coursier ou chauffeur)."""
    user = models.OneToOneField(
        "accounts.User", on_delete=models.CASCADE, related_name="wallet"
    )
    balance = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    total_earned = models.DecimalField(max_digits=14, decimal_places=2, default=0)
    total_withdrawn = models.DecimalField(max_digits=14, decimal_places=2, default=0)
    currency = models.CharField(max_length=5, default="XOF")

    class Meta:
        verbose_name = "Portefeuille"

    def __str__(self):
        return f"Wallet {self.user.get_full_name()} — {self.balance} {self.currency}"

    # Les mises à jour passent par des expressions F() (calcul fait par la base) :
    # deux opérations simultanées ne peuvent pas s'écraser l'une l'autre.

    @property
    def commission_debt(self):
        """Commissions dues à OZK : la part négative du solde."""
        return -self.balance if self.balance < 0 else 0

    def credit(self, amount):
        self._apply(balance=amount, total_earned=amount)

    def debit(self, amount):
        updated = Wallet.objects.filter(pk=self.pk, balance__gte=amount).update(
            balance=models.F("balance") - amount,
            total_withdrawn=models.F("total_withdrawn") + amount,
            updated_at=timezone.now(),
        )
        if not updated:
            raise ValueError("Solde insuffisant.")
        self.refresh_from_db(fields=["balance", "total_withdrawn", "updated_at"])

    def _apply(self, **deltas):
        Wallet.objects.filter(pk=self.pk).update(
            updated_at=timezone.now(),
            **{field: models.F(field) + amount for field, amount in deltas.items()},
        )
        self.refresh_from_db(fields=[*deltas, "updated_at"])

    @classmethod
    def apply_earning(cls, user, net, commission, paid_in_cash: bool):
        """
        Répercute une course/livraison terminée sur le portefeuille du travailleur.
        - Paiement électronique : l'entreprise a encaissé → on crédite le net.
        - Espèces : le travailleur a déjà le montant total en poche → il doit la
          commission à l'entreprise, déduite du solde (qui peut devenir négatif,
          ce qui bloque les retraits jusqu'à régularisation).
        Dans les deux cas, total_earned augmente du net.
        """
        wallet, _ = cls.objects.get_or_create(user=user)
        if paid_in_cash:
            wallet._apply(balance=-commission, total_earned=net)
        else:
            wallet._apply(balance=net, total_earned=net)
        return wallet


class SettlementMethod(models.TextChoices):
    ORANGE_MONEY = "orange_money", "Orange Money"
    WAVE = "wave", "Wave"
    CASH = "cash", "Espèces (au bureau)"


class CommissionSettlement(BaseModel):
    """
    Règlement par un travailleur des commissions dues sur les paiements reçus
    en direct (espèces, Mobile Money). Saisi au back-office, jamais modifié ni
    supprimé : à l'enregistrement, le montant est ajouté au solde du portefeuille.
    """
    wallet = models.ForeignKey(Wallet, on_delete=models.PROTECT, related_name="settlements")
    amount = models.DecimalField(max_digits=10, decimal_places=2, validators=[MinValueValidator(1)])
    method = models.CharField(max_length=20, choices=SettlementMethod.choices)
    reference = models.CharField(max_length=100, blank=True, help_text="ID de transaction Orange Money / Wave")
    note = models.TextField(blank=True)
    recorded_by = models.ForeignKey(
        "accounts.User", null=True, blank=True, on_delete=models.SET_NULL, related_name="recorded_settlements"
    )

    class Meta:
        verbose_name = "Règlement de commission"
        verbose_name_plural = "Règlements de commission"
        ordering = ["-created_at"]

    def __str__(self):
        return f"Règlement {self.amount} F — {self.wallet.user.get_full_name() or self.wallet.user.phone}"

    def save(self, *args, **kwargs):
        from django.db import transaction
        creating = self._state.adding
        with transaction.atomic():
            super().save(*args, **kwargs)
            if creating:
                self.wallet._apply(balance=self.amount)


class WithdrawalRequest(BaseModel):
    """Demande de retrait de gains par un travailleur."""

    class WithdrawalStatus(models.TextChoices):
        PENDING = "pending", "En attente"
        APPROVED = "approved", "Approuvée"
        REJECTED = "rejected", "Rejetée"
        PAID = "paid", "Payée"

    wallet = models.ForeignKey(Wallet, on_delete=models.CASCADE, related_name="withdrawals")
    amount = models.DecimalField(max_digits=10, decimal_places=2)
    provider = models.CharField(max_length=20, choices=PaymentProvider.choices)
    phone_number = models.CharField(max_length=20)
    status = models.CharField(
        max_length=20, choices=WithdrawalStatus.choices, default=WithdrawalStatus.PENDING
    )
    admin_note = models.TextField(blank=True)
    processed_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        verbose_name = "Demande de retrait"
        verbose_name_plural = "Demandes de retrait"
        ordering = ["-created_at"]

    def __str__(self):
        return f"Retrait {self.amount} F — {self.wallet.user.get_full_name() or self.wallet.user.phone}"

    # Décisions du back-office. Chaque transition est conditionnée au statut
    # attendu : un double clic ne peut pas débiter deux fois le portefeuille.

    def _move(self, expected, new_status, note=""):
        updated = WithdrawalRequest.objects.filter(pk=self.pk, status=expected).update(
            status=new_status,
            processed_at=timezone.now(),
            admin_note=note or self.admin_note,
            updated_at=timezone.now(),
        )
        if not updated:
            raise ValueError(f"Demande déjà traitée (statut : {self.get_status_display()}).")
        self.refresh_from_db()

    def approve(self, note=""):
        """Débite le portefeuille. Refusé si le solde est insuffisant."""
        from django.db import transaction
        with transaction.atomic():
            self._move(self.WithdrawalStatus.PENDING, self.WithdrawalStatus.APPROVED, note)
            self.wallet.debit(self.amount)  # lève ValueError → annule l'approbation

    def reject(self, note=""):
        self._move(self.WithdrawalStatus.PENDING, self.WithdrawalStatus.REJECTED, note)

    def mark_paid(self, note=""):
        """L'argent a été envoyé au travailleur (Orange Money, Wave…)."""
        self._move(self.WithdrawalStatus.APPROVED, self.WithdrawalStatus.PAID, note)
