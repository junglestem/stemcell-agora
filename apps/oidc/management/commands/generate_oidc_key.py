from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from django.core.management.base import BaseCommand


class Command(BaseCommand):
    help = "Print a new 3072-bit RSA signing key (PEM) to stdout for the vault. Nothing is written to disk. Rotation: move the current key to OIDC_RSA_PRIVATE_KEY_INACTIVE, set this one active, redeploy; drop the inactive key after the longest token lifetime."

    def handle(self, *args, **opts):
        key = rsa.generate_private_key(public_exponent=65537, key_size=3072)
        self.stdout.write(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()).decode(), ending="")
