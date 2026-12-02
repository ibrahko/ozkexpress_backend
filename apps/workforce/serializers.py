"""Champs Mobile Money partagés par les fiches coursier et chauffeur (`me`)."""
from rest_framework import serializers

from core.phone import normalize_phone

MOMO_FIELDS = ["momo_provider", "momo_phone", "momo_verified"]


class MomoFieldsMixin(serializers.Serializer):
    """
    Numéro Mobile Money modifiable par le travailleur. Toute modification
    annule la vérification : le back-office doit revérifier le titulaire.
    """
    momo_verified = serializers.BooleanField(source="has_verified_momo", read_only=True)

    def validate_momo_phone(self, value):
        if not value:
            return ""
        try:
            return normalize_phone(value)
        except ValueError:
            raise serializers.ValidationError("Numéro Mobile Money invalide (numéro malien attendu).")

    def update(self, instance, validated_data):
        momo_keys = ("momo_phone", "momo_provider")
        if any(k in validated_data and validated_data[k] != getattr(instance, k) for k in momo_keys):
            validated_data["momo_verified_at"] = None
        return super().update(instance, validated_data)


# Contrôlés par OzkExpress à la validation (carte grise, permis)
LOCKED_VEHICLE_FIELDS = ("vehicle_plate", "license_number")


class VehicleLockMixin(serializers.Serializer):
    """
    Plaque et permis modifiables par le travailleur tant que son compte est
    en attente de validation. Une fois vérifiés par OzkExpress, ils ne
    changent plus que par le back-office (sinon : plaque non contrôlée).
    Marque, modèle, année et couleur restent modifiables.
    """

    def validate(self, attrs):
        attrs = super().validate(attrs)
        worker = self.instance
        if worker is not None and not worker.is_pending:
            changed = [f for f in LOCKED_VEHICLE_FIELDS if f in attrs and attrs[f] != getattr(worker, f)]
            if changed:
                raise serializers.ValidationError(
                    "Plaque et permis déjà vérifiés par OzkExpress : contactez le support pour les modifier."
                )
        if "vehicle_plate" in attrs:
            attrs["vehicle_plate"] = attrs["vehicle_plate"].strip().upper()
        return attrs
