"""Sealed files. Everything the job reads or writes in the store is sealed with one 32-byte key:
4 bytes of magic, a 12-byte nonce, then AES-256-GCM. The app writes and reads the same format."""
import base64
import json
import os

from cryptography.hazmat.primitives.ciphers.aead import AESGCM

MAGIC = b"TV1\x00"


def key_from(text):
    raw = base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))
    if len(raw) != 32:
        raise ValueError("key")
    return raw


def seal(key, obj):
    nonce = os.urandom(12)
    plain = json.dumps(obj, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    return MAGIC + nonce + AESGCM(key).encrypt(nonce, plain, None)


def unseal(key, blob):
    if len(blob) < 32 or blob[:4] != MAGIC:
        raise ValueError("format")
    return json.loads(AESGCM(key).decrypt(blob[4:16], blob[16:], None).decode("utf-8"))


def read(key, path):
    """The sealed object at path, or None when the file is missing or will not open."""
    try:
        with open(path, "rb") as f:
            return unseal(key, f.read())
    except Exception:
        return None


def write(key, path, obj):
    """Seal obj into path unless the file already holds the same object. Returns True when it wrote."""
    if read(key, path) == obj:
        return False
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as f:
        f.write(seal(key, obj))
    return True
