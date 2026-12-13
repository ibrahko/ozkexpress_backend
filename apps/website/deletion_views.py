"""
Page « Supprimer mon compte », exigée par Google Play et l'App Store.

1. Le visiteur saisit son numéro ; si un compte existe, un code part par SMS
   (même réponse qu'il existe ou non : la page ne révèle pas qui est inscrit).
2. Il saisit le code : la demande est enregistrée, le back-office supprime le
   compte sous ACCOUNT_DELETION_DAYS jours.
"""
from django.conf import settings
from django.core.cache import cache
from django.shortcuts import render
from django.views import View

from apps.accounts.deletion import request_deletion
from apps.accounts.models import OTPCode, User
from apps.accounts.services import OTPQuotaExceeded, OTPService
from core.phone import normalize_phone

from .views import site_context

SESSION_KEY = "deletion_phone"
TEMPLATE = "website/delete_account.html"
LIMITS = (("ip", 10), ("phone", 3))  # demandes de code par heure


def _over_limit(request, phone: str) -> bool:
    # Dernière adresse ajoutée par le proxy de Railway (la première peut être inventée par le client)
    ip = request.META.get("HTTP_X_FORWARDED_FOR", "").split(",")[-1].strip() or request.META.get("REMOTE_ADDR", "")
    over = False
    for kind, limit in LIMITS:
        key = f"ozk:deletion:{kind}:{ip if kind == 'ip' else phone}"
        cache.add(key, 0, 3600)
        over = cache.incr(key) > limit or over
    return over


class DeleteAccountView(View):
    def render(self, request, step: str, **extra):
        context = {**site_context(request), "step": step, "phone": request.session.get(SESSION_KEY, ""), **extra}
        return render(request, TEMPLATE, context)

    def get(self, request):
        request.session.pop(SESSION_KEY, None)
        return self.render(request, "phone")

    def post(self, request):
        if request.POST.get("step") == "code":
            return self.confirm(request)
        return self.send_code(request)

    def send_code(self, request):
        raw = request.POST.get("phone", "").strip()
        try:
            phone = normalize_phone(raw)
        except ValueError as exc:
            return self.render(request, "phone", error=str(exc), typed=raw)
        if _over_limit(request, phone):
            return self.render(request, "phone", typed=raw,
                               error="Trop de demandes de code. Réessayez dans une heure.")
        try:
            sent = not User.objects.filter(phone=phone, is_active=True).exists() or OTPService.request_otp(phone)
        except OTPQuotaExceeded:
            return self.render(request, "phone", typed=raw,
                               error="Trop de demandes de code en ce moment. Réessayez dans quelques minutes.")
        if not sent:
            return self.render(request, "phone", typed=raw,
                               error="Le code n'a pas pu être envoyé. Réessayez plus tard ou contactez-nous.")
        request.session[SESSION_KEY] = phone
        return self.render(request, "code")

    def confirm(self, request):
        phone = request.session.get(SESSION_KEY)
        if not phone:
            return self.render(request, "phone", error="Saisissez d'abord votre numéro.")
        otp = OTPService.find_valid(phone, request.POST.get("code", "").strip())
        user = User.objects.filter(phone=phone, is_active=True).first()
        if otp is None or user is None:
            return self.render(request, "code", error="Code incorrect ou expiré. Vérifiez le SMS ou recommencez.")
        OTPCode.objects.filter(pk=otp.pk).update(is_used=True)
        request_deletion(user, "web", request.POST.get("reason", "").strip()[:1000])
        request.session.pop(SESSION_KEY, None)
        return self.render(request, "done", days=settings.ACCOUNT_DELETION_DAYS)
