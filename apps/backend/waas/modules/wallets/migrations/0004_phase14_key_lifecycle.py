from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("wallets", "0003_phase13_derivation_path_length"),
    ]

    operations = [
        migrations.AddField(
            model_name="wallet",
            name="ecdsa_key_state",
            field=models.CharField(
                choices=[
                    ("requested", "Requested"),
                    ("generating", "Generating"),
                    ("active", "Active"),
                    ("suspended", "Suspended"),
                    ("retired", "Retired"),
                    ("recovery_required", "Recovery required"),
                ],
                default="requested",
                max_length=24,
            ),
        ),
        migrations.AddField(
            model_name="wallet",
            name="ed25519_key_state",
            field=models.CharField(
                choices=[
                    ("requested", "Requested"),
                    ("generating", "Generating"),
                    ("active", "Active"),
                    ("suspended", "Suspended"),
                    ("retired", "Retired"),
                    ("recovery_required", "Recovery required"),
                ],
                default="requested",
                max_length=24,
            ),
        ),
        migrations.AddField(
            model_name="wallet",
            name="provisioning_operation_id",
            field=models.CharField(blank=True, default="", max_length=64),
        ),
    ]
