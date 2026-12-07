from django.apps import AppConfig


class BitcoinConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "waas.modules.bitcoin"
    label = "bitcoin"
    verbose_name = "Bitcoin UTXO integration (disabled by default)"
