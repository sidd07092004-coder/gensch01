import base64
import os
from passlib.context import CryptContext
from cryptography.hazmat.primitives import serialization, hashes
from cryptography.hazmat.primitives.asymmetric import rsa, padding

pwd_context = CryptContext(schemes=["bcrypt"], deprecated="auto")

# Minimum/maximum password length policy enforced on all create/change paths.
MIN_PASSWORD_LENGTH = 8
MAX_PASSWORD_LENGTH = 128

_ENV_RSA_KEY = os.environ.get("AUTH_RSA_PRIVATE_KEY")
if _ENV_RSA_KEY:
    _RSA_PRIVATE_KEY = serialization.load_pem_private_key(
        _ENV_RSA_KEY.replace("\\n", "\n").encode("utf-8"),
        password=None,
    )
else:
    _RSA_PRIVATE_KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)

_RSA_PUBLIC_KEY_PEM: str = _RSA_PRIVATE_KEY.public_key().public_bytes(
    encoding=serialization.Encoding.PEM,
    format=serialization.PublicFormat.SubjectPublicKeyInfo,
).decode("utf-8")


def get_rsa_public_key_pem() -> str:
    return _RSA_PUBLIC_KEY_PEM


def resolve_incoming_password(raw_or_encrypted: str | None) -> str | None:
    """Decrypt 'enc:<base64>' RSA-OAEP ciphertext if prefixed, else return as-is."""
    if raw_or_encrypted is None:
        return None
    if not raw_or_encrypted.startswith("enc:"):
        return raw_or_encrypted
    cipher_b64 = raw_or_encrypted[4:]
    try:
        plaintext_bytes = _RSA_PRIVATE_KEY.decrypt(
            base64.b64decode(cipher_b64),
            padding.OAEP(
                mgf=padding.MGF1(algorithm=hashes.SHA256()),
                algorithm=hashes.SHA256(),
                label=None,
            ),
        )
        return plaintext_bytes.decode("utf-8")
    except Exception as exc:
        raise ValueError("Invalid or expired encrypted password payload") from exc

def hash_password(password: str) -> str:
    return pwd_context.hash(password)


def verify_password(plain_password: str, hashed_password: str) -> bool:
    return pwd_context.verify(plain_password, hashed_password)


def validate_password_strength(password: str | None) -> None:
    """Enforce the password policy.

    Call *before* hashing a new or reset password.  Raises ValueError with a
    user-facing message when the password does not satisfy policy.  `None` is
    treated as "not provided" and allowed so optional password fields pass
    through unchanged.
    """
    if password is None:
        return
    if len(password) < MIN_PASSWORD_LENGTH:
        raise ValueError(
            f"Password must be at least {MIN_PASSWORD_LENGTH} characters long"
        )
    if len(password) > MAX_PASSWORD_LENGTH:
        raise ValueError(
            f"Password must be at most {MAX_PASSWORD_LENGTH} characters long"
        )
