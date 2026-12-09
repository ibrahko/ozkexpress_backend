"""
Site public OZK Express : pages servies par Django, sur le même domaine que l'API.

Le bouton Android mène à Google Play dès que APP_PLAY_STORE_URL est renseigné,
sinon au fichier APK (APP_ANDROID_APK_URL), sinon à la page « bientôt ».
"""
from django.conf import settings
from django.http import HttpResponse
from django.shortcuts import redirect
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.cache import cache_control
from django.views.generic import TemplateView

PAGES = ["website:home", "website:download", "website:privacy", "website:terms", "website:delete-account"]


def whatsapp_link() -> str:
    digits = "".join(c for c in settings.SITE_WHATSAPP_NUMBER if c.isdigit())
    return f"https://wa.me/{digits}" if digits else ""


def site_context(request) -> dict:
    """Liens de téléchargement, contacts et identité légale, communs à toutes les pages."""
    agent = request.META.get("HTTP_USER_AGENT", "")
    play, apk = settings.APP_PLAY_STORE_URL, settings.APP_ANDROID_APK_URL
    return {
        "site": {
            "legal_name": settings.SITE_LEGAL_NAME,
            "legal_address": settings.SITE_LEGAL_ADDRESS,
            "email": settings.SITE_CONTACT_EMAIL,
            "phone": settings.SITE_CONTACT_PHONE,
            "whatsapp": whatsapp_link(),
            "deletion_days": settings.ACCOUNT_DELETION_DAYS,
            "year": timezone.localdate().year,
        },
        "app": {
            "android_ready": bool(play or apk),
            "play_url": play,
            "apk": bool(apk) and not play,
            "android_url": play or (reverse("website:download-android") if apk else reverse("website:download")),
            "version": settings.APP_ANDROID_VERSION,
            "size_mb": settings.APP_ANDROID_APK_SIZE_MB,
            "ios_url": settings.APP_IOS_URL,
            "visitor_on_ios": "iPhone" in agent or "iPad" in agent,
        },
    }


class SitePage(TemplateView):
    def get_context_data(self, **kwargs):
        return {**super().get_context_data(**kwargs), **site_context(self.request)}


class DownloadPage(SitePage):
    template_name = "website/download.html"

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        if context["app"]["android_ready"]:
            context["qr_svg"] = qr_svg(self.request.build_absolute_uri(context["app"]["android_url"]))
        return context


def qr_svg(url: str) -> str:
    """QR code du lien Android, en SVG intégré (pour installer depuis un ordinateur)."""
    import segno
    return segno.make(url, error="m").svg_inline(scale=5, dark="#091A54", light=None, border=1)


def download_android(request):
    """Lien stable à partager : Google Play si publiée, sinon l'APK, sinon la page de téléchargement."""
    target = settings.APP_PLAY_STORE_URL or settings.APP_ANDROID_APK_URL
    return redirect(target) if target else redirect("website:download")


@cache_control(max_age=86400, public=True)
def robots_txt(request):
    lines = ["User-agent: *", "Disallow: /admin/", "Disallow: /api/",
             f"Sitemap: {request.build_absolute_uri(reverse('website:sitemap'))}"]
    return HttpResponse("\n".join(lines) + "\n", content_type="text/plain")


@cache_control(max_age=86400, public=True)
def sitemap_xml(request):
    urls = "".join(f"<url><loc>{request.build_absolute_uri(reverse(name))}</loc></url>" for name in PAGES)
    xml = f'<?xml version="1.0" encoding="UTF-8"?><urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">{urls}</urlset>'
    return HttpResponse(xml, content_type="application/xml")
