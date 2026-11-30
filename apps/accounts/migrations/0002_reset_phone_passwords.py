"""
Les anciennes inscriptions coursier/chauffeur fixaient mot de passe = numéro,
et les comptes créés par OTP gardaient un mot de passe vide. Ces mots de passe
deviennent inutilisables : connexion par OTP, puis l'utilisateur choisit le sien
(POST /auth/change-password/).
"""
from django.contrib.auth.hashers import check_password, make_password
from django.db import migrations


def reset_phone_passwords(apps, schema_editor):
    User = apps.get_model("accounts", "User")
    for user in User.objects.all().iterator():
        if not user.password or check_password(user.phone, user.password):
            user.password = make_password(None)
            user.save(update_fields=["password"])


class Migration(migrations.Migration):
    dependencies = [("accounts", "0001_initial")]

    operations = [
        migrations.RunPython(reset_phone_passwords, migrations.RunPython.noop),
    ]
