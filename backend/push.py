"""Web Push. Encrypts a short message for one browser (RFC 8291, aes128gcm) and signs the request
so the push service accepts it (RFC 8292). Nothing here knows what the message says."""
import base64
import hashlib
import json
import os
import struct
import time
import urllib.error
import urllib.request
from urllib.parse import urlsplit

from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.utils import decode_dss_signature
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

# Push services a browser can hand out an address for. Anything else is not sent to.
HOSTS = (".push.apple.com", "fcm.googleapis.com", ".push.services.mozilla.com", ".notify.windows.com")


def b64d(text):
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def b64e(raw):
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def allowed(endpoint, hosts=HOSTS):
    try:
        u = urlsplit(endpoint)
    except Exception:
        return False
    if u.scheme != "https" or not u.hostname:
        return False
    return any(u.hostname == h or (h.startswith(".") and u.hostname.endswith(h)) for h in hosts)


def encrypt(p256dh, auth, plaintext, sender=None, salt=None):
    """One aes128gcm record for the browser that owns (p256dh, auth)."""
    their_bytes = b64d(p256dh)
    secret = b64d(auth)
    if len(their_bytes) != 65 or len(secret) != 16:
        raise ValueError("keys")
    theirs = ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), their_bytes)
    sender = sender or ec.generate_private_key(ec.SECP256R1())
    salt = salt or os.urandom(16)
    ours = sender.public_key().public_bytes(serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint)
    shared = sender.exchange(ec.ECDH(), theirs)
    ikm = HKDF(hashes.SHA256(), 32, secret, b"WebPush: info\x00" + their_bytes + ours).derive(shared)
    cek = HKDF(hashes.SHA256(), 16, salt, b"Content-Encoding: aes128gcm\x00").derive(ikm)
    nonce = HKDF(hashes.SHA256(), 12, salt, b"Content-Encoding: nonce\x00").derive(ikm)
    if len(plaintext) > 3900:
        raise ValueError("size")
    body = AESGCM(cek).encrypt(nonce, plaintext + b"\x02", None)
    return salt + struct.pack(">IB", 4096, len(ours)) + ours + body


def signature(endpoint, vapid, now=None):
    """The Authorization value that proves the sender owns the key the browser subscribed with."""
    u = urlsplit(endpoint)
    head = b64e(json.dumps({"typ": "JWT", "alg": "ES256"}, separators=(",", ":")).encode())
    claims = {"aud": u.scheme + "://" + u.netloc, "exp": int((now if now is not None else time.time()) + 12 * 3600), "sub": vapid["subject"]}
    body = b64e(json.dumps(claims, separators=(",", ":")).encode())
    key = ec.derive_private_key(int.from_bytes(b64d(vapid["private"]), "big"), ec.SECP256R1())
    r, s = decode_dss_signature(key.sign((head + "." + body).encode("ascii"), ec.ECDSA(hashes.SHA256())))
    return "vapid t=" + head + "." + body + "." + b64e(r.to_bytes(32, "big") + s.to_bytes(32, "big")) + ", k=" + vapid["public"]


def topic(text):
    """A push service keeps only the newest undelivered message per topic. 32 URL-safe characters at most."""
    return b64e(hashlib.sha256(text.encode("utf-8")).digest())[:24]


def _post(url, data, headers):
    request = urllib.request.Request(url, data=data, headers=headers, method="POST")
    try:
        with urllib.request.urlopen(request, timeout=20) as answer:
            return answer.status
    except urllib.error.HTTPError as refused:
        return refused.code
    except Exception:
        return -1


def send(sub, message, vapid, ttl=3600, urgency="normal", replace=None, post=None, now=None, hosts=HOSTS):
    """Send message (bytes) to one subscription. Returns the push service's status, -1 when it could not be reached,
    -2 when the record is not something to send to."""
    try:
        endpoint = sub["endpoint"]
        if not allowed(endpoint, hosts):
            return -2
        data = encrypt(sub["keys"]["p256dh"], sub["keys"]["auth"], message)
    except Exception:
        return -2
    headers = {
        "Content-Encoding": "aes128gcm",
        "Content-Type": "application/octet-stream",
        "TTL": str(max(0, int(ttl))),
        "Urgency": urgency,
        "Authorization": signature(endpoint, vapid, now),
    }
    if replace:
        headers["Topic"] = topic(replace)
    return (post or _post)(endpoint, data, headers)
