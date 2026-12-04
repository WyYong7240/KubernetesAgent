import hashlib
import hmac
import secrets


def hash_password(password: str) -> str:
    if not 12 <= len(password) <= 256:
        raise ValueError("Password must contain 12–256 characters")
    salt = secrets.token_hex(16)
    digest = hashlib.scrypt(password.encode(), salt=bytes.fromhex(salt), n=16384, r=8, p=1).hex()
    return f"scrypt$16384$8$1${salt}${digest}"


def valid_hash(value: str) -> bool:
    parts = value.split("$")
    try:
        return (len(parts) == 6 and parts[:4] == ["scrypt", "16384", "8", "1"]
                and len(bytes.fromhex(parts[4])) == 16 and len(bytes.fromhex(parts[5])) == 64)
    except ValueError:
        return False


def verify_password(password: str, value: str) -> bool:
    if not valid_hash(value):
        return False
    parts = value.split("$")
    digest = hashlib.scrypt(password.encode(), salt=bytes.fromhex(parts[4]), n=16384, r=8, p=1).hex()
    return hmac.compare_digest(parts[5], digest)
