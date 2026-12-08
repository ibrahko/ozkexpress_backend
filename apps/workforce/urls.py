from django.urls import path

from .document_api import MyDocumentsView

urlpatterns = [
    path("workers/me/documents/", MyDocumentsView.as_view(), name="my-documents"),
]
