from django.urls import path

from . import views
from .deletion_views import DeleteAccountView

app_name = "website"

urlpatterns = [
    path("", views.DownloadPage.as_view(template_name="website/home.html"), name="home"),
    path("telecharger/", views.DownloadPage.as_view(), name="download"),
    path("telecharger/android/", views.download_android, name="download-android"),
    path("confidentialite/", views.SitePage.as_view(template_name="website/legal/privacy.html"), name="privacy"),
    path("conditions/", views.SitePage.as_view(template_name="website/legal/terms.html"), name="terms"),
    path("supprimer-mon-compte/", DeleteAccountView.as_view(), name="delete-account"),
    path("robots.txt", views.robots_txt, name="robots"),
    path("sitemap.xml", views.sitemap_xml, name="sitemap"),
]
