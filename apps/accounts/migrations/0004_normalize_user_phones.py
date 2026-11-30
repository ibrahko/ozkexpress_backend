"""
Numéros déjà en base mis au format international (« 76123456 » → « +22376123456 »),
pour qu'ils correspondent aux numéros désormais normalisés à la connexion.
Un numéro invalide, ou dont la forme normalisée appartient déjà à un autre
compte, est laissé tel quel (à régler à la main dans le back-office).
"""
from django.db import migrations


def normalize_user_phones(apps, schema_editor):
    from core.phone import normalize_phone

    User = apps.get_model("accounts", "User")
    for user in User.objects.all().iterator():
        try:
            phone = normalize_phone(user.phone)
        except ValueError:
            continue
        if phone == user.phone or User.objects.filter(phone=phone).exists():
            continue
        user.phone = phone
        user.save(update_fields=["phone"])


class Migration(migrations.Migration):
    dependencies = [("accounts", "0003_otpcode_attempts")]

    operations = [
        migrations.RunPython(normalize_user_phones, migrations.RunPython.noop),
    ]
