from django.contrib import admin, messages
from django.utils import timezone
from django.utils.html import format_html
from unfold.admin import ModelAdmin
from unfold.decorators import action, display

from .documents import due_documents, notify_review, reminder_days
from .models import EXPIRING_DOCUMENTS, WorkerDocument
from core.admin_widgets import PREVIEW_OVERRIDES

REVIEW_FIELDS = {"is_verified", "rejection_reason"}


class ExpiryFilter(admin.SimpleListFilter):
    title = "expiration"
    parameter_name = "expiry"

    def lookups(self, request, model_admin):
        return [("due", f"À renouveler (expiré ou sous {reminder_days()} jours)")]

    def queryset(self, request, queryset):
        return due_documents(queryset) if self.value() == "due" else queryset


@admin.register(WorkerDocument)
class WorkerDocumentAdmin(ModelAdmin):
    formfield_overrides = PREVIEW_OVERRIDES  # aperçu de la photo choisie
    list_display = ["owner", "doc_type", "file_link", "verified_badge", "expires_at", "created_at", "verified_by"]
    list_filter = ["is_verified", ExpiryFilter, "doc_type", "content_type"]
    list_select_related = ["content_type", "verified_by"]
    readonly_fields = ["owner", "file_link", "verified_at", "verified_by", "created_at"]
    fields = [
        "owner", "doc_type", "file", "file_link", "expires_at", "is_verified",
        "rejection_reason", "verified_at", "verified_by", "created_at",
    ]
    actions = ["verify_documents", "reject_documents"]

    def has_add_permission(self, request):
        # Les documents sont ajoutés depuis la fiche du coursier ou du chauffeur
        return False

    @display(description="Travailleur")
    def owner(self, obj):
        model = obj.content_type.model_class()
        worker = model.objects.select_related("user").filter(pk=obj.object_id).first() if model else None
        if not worker:
            return "—"
        return f"{worker.user.get_full_name() or worker.user.phone} ({model._meta.verbose_name})"

    @display(description="Fichier")
    def file_link(self, obj):
        if not obj.file:
            return "—"
        return format_html('<a href="{}" target="_blank" rel="noopener">Ouvrir</a>', obj.file.url)

    @display(description="Vérification", label={"ok": "success", "rejected": "danger", "todo": "warning"})
    def verified_badge(self, obj):
        if obj.is_verified:
            return "ok", "Vérifié"
        if obj.rejection_reason:
            return "rejected", "Refusé"
        return "todo", "À vérifier"

    @action(description="Marquer comme vérifiés")
    def verify_documents(self, request, queryset):
        today, done = timezone.localdate(), 0
        for doc in queryset.select_related("content_type"):
            if doc.doc_type in EXPIRING_DOCUMENTS and not doc.expires_at:
                self.message_user(request, f"{doc} : indiquez d'abord la date d'expiration lue sur le document.",
                                  messages.ERROR)
            elif doc.expires_at and doc.expires_at < today:
                self.message_user(request, f"{doc} : document expiré, refusez-le plutôt.", messages.ERROR)
            else:
                doc.verify(request.user)
                notify_review(doc)
                done += 1
        if done:
            self.message_user(request, f"{done} document(s) vérifié(s).", messages.SUCCESS)

    @action(description="Refuser (à refaire par le travailleur)")
    def reject_documents(self, request, queryset):
        docs = list(queryset.select_related("content_type"))
        for doc in docs:
            doc.reject("Document illisible, expiré ou non conforme.", request.user)
            notify_review(doc)
        self.message_user(request, f"{len(docs)} document(s) refusé(s). Précisez le motif dans chaque fiche si besoin.")

    def save_model(self, request, obj, form, change):
        stamp_review(obj, form, request.user)
        super().save_model(request, obj, form, change)
        if REVIEW_FIELDS & set(form.changed_data):
            notify_review(obj)


def stamp_review(doc, form, admin_user):
    """Cocher « vérifié » ou saisir un motif de refus enregistre qui l'a fait et quand."""
    if not REVIEW_FIELDS & set(form.changed_data):
        return
    if doc.is_verified:
        doc.rejection_reason = ""
    doc.verified_at, doc.verified_by = timezone.now(), admin_user
