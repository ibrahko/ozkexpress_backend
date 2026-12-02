from django.core.management.base import BaseCommand

from apps.services.expiry import expire_stale_requests


class Command(BaseCommand):
    help = "Annule les livraisons et courses restées en attente au-delà de PENDING_EXPIRY_MINUTES."

    def handle(self, *args, **options):
        count = expire_stale_requests(force=True)
        self.stdout.write(f"{count} demande(s) expirée(s).")
