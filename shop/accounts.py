"""Who can sign in to the shop. Everything here is made up, and only for this shop."""
import base64
import hashlib
import hmac
import struct
import time

PASSWORD = "mug-lover-7"
SMS_CODE = "123456"
MFA_KEY = "JBSWY3DPEHPK3PXP"  # the authenticator app of Kim
API_KEY = "key-for-the-shop"
WEBHOOK_KEY = "sign-with-this"
JWT_SECRET = "a-long-secret-only-for-this-shop"
PARTNER = "coffee-corner"
PEOPLE = {"sam@example.com": "Sam", "lee@example.com": "Lee", "kim@example.com": "Kim"}


def authenticator_codes(key):
    """The 6 digits that an authenticator app shows right now, and those from just before."""
    period = int(time.time()) // 30
    return [authenticator_code(key, period), authenticator_code(key, period - 1)]


def authenticator_code(key, period):
    digest = hmac.new(base64.b32decode(key), struct.pack(">Q", period), hashlib.sha1).digest()
    start = digest[-1] & 15
    return f"{(struct.unpack('>I', digest[start:start + 4])[0] & 0x7FFFFFFF) % 1_000_000:06d}"
