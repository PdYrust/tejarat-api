"""RSA-OAEP-256 encryption of the login fields (spec section 5)."""

from __future__ import annotations

import base64
import json

from cryptography.exceptions import UnsupportedAlgorithm
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa

from .constants import ENC_ALG, ENC_KID, ENC_VERSION
from .errors import EncryptionError, ExchangeError

__all__ = ["Encryptor", "OAEP_PADDING"]

# RSA/ECB/OAEPWithSHA-256AndMGF1Padding as Conscrypt applies it: SHA-256 for
# both the OAEP digest and MGF1, empty label. MGF1=SHA-1 fails live.
OAEP_PADDING = padding.OAEP(
    mgf=padding.MGF1(algorithm=hashes.SHA256()),
    algorithm=hashes.SHA256(),
    label=None,
)


class Encryptor:
    """Encrypts the login fields with the server key from ``authentication/exchange``."""

    def __init__(self, public_key: rsa.RSAPublicKey) -> None:
        self._public_key = public_key

    @classmethod
    def from_base64(cls, key: str) -> Encryptor:
        """Build an encryptor from the Base64 DER X.509 key of the exchange response."""
        try:
            der = base64.b64decode("".join(key.split()), validate=True)
            public_key = serialization.load_der_public_key(der)
        except (ValueError, UnsupportedAlgorithm) as exc:
            raise ExchangeError("exchange key is not a Base64 X.509 public key") from exc
        if not isinstance(public_key, rsa.RSAPublicKey):
            raise ExchangeError(f"exchange key is {type(public_key).__name__}, expected RSA")
        return cls(public_key)

    @property
    def public_key(self) -> rsa.RSAPublicKey:
        return self._public_key

    def encrypt(self, plaintext: str) -> str:
        """Return the Base64 ciphertext of ``plaintext``: raw UTF-8, RSA-OAEP-256, MGF1-SHA-256."""
        try:
            ciphertext = self._public_key.encrypt(plaintext.encode("utf-8"), OAEP_PADDING)
        except ValueError as exc:  # plaintext longer than the key allows
            raise EncryptionError(f"cannot encrypt login field: {exc}") from exc
        return base64.b64encode(ciphertext).decode("ascii")

    def enc_data(self, plaintext: str) -> str:
        """Return ``plaintext`` encrypted and wrapped as the compact EncData JSON string."""
        wrapper = {
            "v": ENC_VERSION,
            "alg": ENC_ALG,
            "kid": ENC_KID,
            "encr": self.encrypt(plaintext),
        }
        return json.dumps(wrapper, separators=(",", ":"))
