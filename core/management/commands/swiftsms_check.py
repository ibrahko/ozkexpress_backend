"""
Vérifie le compte SwiftSMSPro sans envoyer de SMS : identifiants, solde et
nom d'expéditeur. Avec --send, envoie en plus un SMS de test (facturé).

    python manage.py swiftsms_check
    python manage.py swiftsms_check --send 76123456

N'affiche jamais la clé API.
"""
from django.conf import settings
from django.core.management.base import BaseCommand, CommandError

from core import swiftsms
from core.phone import normalize_phone

TEST_MESSAGE = "OZK Express : SMS de test, l'envoi des codes fonctionne."


class Command(BaseCommand):
    help = "Vérifie le compte SwiftSMSPro (solde, nom d'expéditeur) et envoie un SMS de test avec --send."

    def add_arguments(self, parser):
        parser.add_argument("--send", metavar="NUMERO", help="Envoie un SMS de test à ce numéro (facturé).")

    def handle(self, *args, **options):
        missing = swiftsms.missing_settings()
        if missing:
            raise CommandError(f"Variables manquantes : {', '.join(missing)}.")
        self.stdout.write(f"Compte SwiftSMSPro : {settings.SWIFTSMS_USER_ID} ({settings.SWIFTSMS_API_URL})")
        self.check_balance(self.fetch("balance"))
        self.check_sender(self.fetch("sender-ids"))
        if options["send"]:
            self.send_test(options["send"])

    def fetch(self, resource: str) -> dict:
        try:
            http_status, data = swiftsms.call("GET", f"/restsms/client-info/{resource}",
                                              params=swiftsms.credentials())
        except swiftsms.SwiftSmsError as exc:
            raise CommandError(f"SwiftSMSPro : {exc}.") from None
        error = data.get("error")
        if http_status >= 400 or error:
            raise CommandError(f"SwiftSMSPro refuse la demande : {swiftsms.explain(str(error or f'HTTP {http_status}'))}.")
        return data

    def check_balance(self, data: dict):
        balance = data.get("balance")
        if balance is None:
            self.stdout.write(self.style.WARNING(f"Solde : champ absent (reçu : {', '.join(sorted(data))})."))
            return
        shown = data.get("formattedBalance") or balance
        line = f"Solde : {shown} {data.get('currency', '')}".rstrip()
        try:
            empty = float(balance) <= 0
        except (TypeError, ValueError):
            empty = False
        if empty:
            self.stdout.write(self.style.WARNING(f"{line} : aucun SMS ne partira avant une recharge."))
        else:
            self.stdout.write(self.style.SUCCESS(line))

    def check_sender(self, data: dict):
        wanted = settings.SWIFTSMS_SENDER_ID
        entries = [e for e in data.get("senderIds") or [] if isinstance(e, dict)]
        for entry in entries:
            if wanted in entry.values():
                status = next((str(v) for k, v in entry.items() if "status" in k.lower()), "")
                style = self.style.SUCCESS if status.upper() == "APPROVED" else self.style.WARNING
                self.stdout.write(style(f"Nom d'expéditeur « {wanted} » : {status or 'statut inconnu'}."))
                return
        names = sorted({v for e in entries for k, v in e.items() if isinstance(v, str) and "status" not in k.lower()})
        found = ", ".join(f"« {n} »" for n in names) or "aucun"
        self.stdout.write(self.style.WARNING(
            f"Nom d'expéditeur « {wanted} » introuvable sur le compte (trouvés : {found}). "
            "Il doit être identique, majuscules et espaces compris."))

    def send_test(self, number: str):
        try:
            phone = normalize_phone(number)
        except ValueError as exc:
            raise CommandError(f"--send : {exc}") from None
        message_id = swiftsms.send_sms(phone, TEST_MESSAGE)
        if not message_id:
            raise CommandError(f"SMS de test vers {phone} refusé : voir le message d'erreur ci-dessus.")
        self.stdout.write(self.style.SUCCESS(
            f"SMS de test pris en charge pour {phone} (message_id={message_id}). "
            "Le statut final s'affiche dans Reports sur le portail SwiftSMSPro."))
