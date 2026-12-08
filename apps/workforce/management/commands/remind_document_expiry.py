from django.core.management.base import BaseCommand

from apps.workforce.documents import remind_document_expiry


class Command(BaseCommand):
    help = ("Rappelle aux coursiers et chauffeurs leurs documents qui expirent bientôt, "
            "et passe hors ligne ceux dont un document a expiré. À lancer chaque jour.")

    def handle(self, *args, **options):
        count = remind_document_expiry(force=True)
        self.stdout.write(f"{count} rappel(s) envoyé(s).")
