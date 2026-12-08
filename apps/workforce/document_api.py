"""
API « Mes documents » des coursiers et chauffeurs.

GET  /api/v1/workers/me/documents/  pièces exigées et statut de chacune
POST /api/v1/workers/me/documents/  envoi d'une pièce (multipart : doc_type, file,
                                    expires_at AAAA-MM-JJ pour les pièces à expiration)

Seules les photos (JPEG, PNG, WEBP) sont acceptées. Un envoi remplace le document
du même type encore en attente de vérification ; un document vérifié reste
valable jusqu'à la vérification du nouveau (renouvellement).
"""
import logging
from datetime import timedelta

from django.conf import settings
from django.utils import timezone
from rest_framework import serializers, status
from rest_framework.exceptions import NotFound
from rest_framework.parsers import FormParser, MultiPartParser
from rest_framework.response import Response
from rest_framework.throttling import ScopedRateThrottle
from rest_framework.views import APIView

from core.permissions import IsCourierOrDriver

from .documents import document_states, reminder_days
from .models import EXPIRING_DOCUMENTS, REQUIRED_DOCUMENTS, WorkerDocument

logger = logging.getLogger(__name__)
IMAGE_FORMATS = {"JPEG", "PNG", "WEBP"}


def worker_of(user):
    name = {"courier": "courier_profile", "driver": "driver_profile"}.get(user.user_type)
    worker = getattr(user, name, None) if name else None
    if worker is None:
        raise NotFound("Profil coursier ou chauffeur introuvable.")
    return worker


class DocumentUploadSerializer(serializers.Serializer):
    doc_type = serializers.ChoiceField(choices=[(t.value, t.label) for t in REQUIRED_DOCUMENTS])
    file = serializers.ImageField()
    expires_at = serializers.DateField(required=False, allow_null=True)

    def validate_file(self, file):
        limit = settings.DOCUMENT_MAX_UPLOAD_MB
        if file.size > limit * 1024 * 1024:
            raise serializers.ValidationError(f"Photo trop lourde : {limit} Mo maximum.")
        image = getattr(file, "image", None)
        if image is not None and image.format not in IMAGE_FORMATS:
            raise serializers.ValidationError("Envoyez une photo JPEG, PNG ou WEBP.")
        return file

    def validate(self, attrs):
        if attrs["doc_type"] not in EXPIRING_DOCUMENTS:
            attrs["expires_at"] = None
            return attrs
        expires_at, today = attrs.get("expires_at"), timezone.localdate()
        if not expires_at:
            raise serializers.ValidationError({"expires_at": "Indiquez la date d'expiration du document."})
        if expires_at < today:
            raise serializers.ValidationError(
                {"expires_at": "Ce document a déjà expiré : envoyez celui en cours de validité."})
        if expires_at > today + timedelta(days=366 * 20):
            raise serializers.ValidationError({"expires_at": "Date d'expiration invalide."})
        return attrs


def _document(doc):
    if doc is None:
        return None
    return {
        "id": str(doc.id),
        "file_url": doc.file.url if doc.file else None,
        "expires_at": doc.expires_at,
        "rejection_reason": doc.rejection_reason,
        "uploaded_at": doc.created_at,
    }


def documents_payload(worker) -> dict:
    states = document_states(worker)
    return {
        "required_count": len(states),
        "verified_count": sum(1 for s in states if s["valid"] is not None),
        "complete": all(s["valid"] is not None for s in states),
        "blocked": any(s["blocking"] for s in states),
        "reminder_days": reminder_days(),
        "documents": [{
            "doc_type": s["doc_type"], "label": s["label"], "needs_expiry": s["needs_expiry"],
            "status": s["status"], "blocking": s["blocking"],
            "valid_until": s["valid"].expires_at if s["valid"] else None,
            "document": _document(s["latest"]),
        } for s in states],
    }


class MyDocumentsView(APIView):
    permission_classes = [IsCourierOrDriver]
    parser_classes = [MultiPartParser, FormParser]
    throttle_scope = "document_upload"

    def get_throttles(self):
        throttles = super().get_throttles()
        if self.request.method == "POST":
            throttles.append(ScopedRateThrottle())
        return throttles

    def get(self, request):
        return Response(documents_payload(worker_of(request.user)))

    def post(self, request):
        worker = worker_of(request.user)
        serializer = DocumentUploadSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data
        # Le document du même type encore en attente est remplacé (pas d'empilement)
        for old in worker.documents.filter(doc_type=data["doc_type"], is_verified=False, rejection_reason=""):
            try:
                old.file.delete(save=False)
            except Exception:  # fichier déjà absent du stockage : on retire quand même la fiche
                logger.warning("Fichier du document %s introuvable au remplacement", old.pk)
            old.delete()
        WorkerDocument.objects.create(
            content_object=worker, doc_type=data["doc_type"], file=data["file"], expires_at=data["expires_at"],
        )
        worker = type(worker).objects.get(pk=worker.pk)  # documents relus après l'envoi
        return Response(documents_payload(worker), status=status.HTTP_201_CREATED)

