"""Cryptographic primitives for the BLUETTI encrypted BLE link.

Implements supakov/ubms ``docs/protocols/bluetti.md`` section 4: the XOR/MD5
temporary AES-128 key, the ``2A 2A`` key-exchange frame codec, ECDSA P-256
raw ``r‖s`` signatures, ECDH P-256 and AES-CBC without PKCS#7 padding.

The three static values come from the vendor Android app and are identical for
every unit (spec 4.2). The scheme is open to a man in the middle and requires
no cloud service, pairing or licence file.
"""

from __future__ import annotations

import hashlib
import os

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.utils import (
    decode_dss_signature,
    encode_dss_signature,
)
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

# ubms spec 4.2 (packages/bms-drivers/src/bluetti/keys.js).
LOCAL_AES_KEY = bytes.fromhex("459fc535808941f17091e0993ee3e93d")
PRIVATE_KEY_L1 = bytes.fromhex(
    "4f19a16e3e87bdd9bd24d3e5495b8804"
    "1511943cbc8b969ade9641d0f56af337"
)
PUBLIC_KEY_K2 = bytes.fromhex(
    "a73abf5d2232c8c1c72e68304343c272"
    "495e3a8fd6f30ea96de2f4b3ce60b251"
    "ee21ac667cf8a71e18b46b664eaeffe3"
    "c489f24f695b6411db7e22ccc85a8594"
)

FRAME_MAGIC = b"\x2a\x2a"
TYPE_CHALLENGE = 0x01
TYPE_CHALLENGE_RESPONSE = 0x02
TYPE_CHALLENGE_ACCEPTED = 0x03
TYPE_PEER_PUBKEY = 0x04
TYPE_HOST_PUBKEY = 0x05
TYPE_PUBKEY_ACCEPTED = 0x06

KEY_FRAME_DATA = 64 + 64        # raw P-256 point + raw r‖s signature
MAX_KEY_DATA = 255


def md5(data: bytes) -> bytes:
    return hashlib.md5(bytes(data)).digest()


def xor_bytes(left: bytes, right: bytes) -> bytes:
    if len(left) != len(right):
        raise ValueError("xor inputs must have equal length")
    return bytes(a ^ b for a, b in zip(left, right))


def padded_size(length: int) -> int:
    """AES-CBC zero-padding: round up to 16, no extra block when aligned."""
    return ((max(0, length) + 15) // 16) * 16


def frame_sum(body: bytes) -> int:
    return sum(body) & 0xFFFF


def build_key_frame(frame_type: int, data: bytes) -> bytes:
    """``2A 2A | T | L | data | S_hi S_lo`` (spec 4.3)."""
    data = bytes(data)
    if len(data) > MAX_KEY_DATA:
        raise ValueError("key frame data too long")
    body = bytes((frame_type & 0xFF, len(data))) + data
    return FRAME_MAGIC + body + frame_sum(body).to_bytes(2, "big")


def parse_key_frame(frame: bytes) -> tuple[int, bytes]:
    """Validate magic/length/checksum and return ``(type, data)``."""
    frame = bytes(frame)
    if len(frame) < 6 or frame[:2] != FRAME_MAGIC:
        raise ValueError("not a 2A2A key frame")
    length = frame[3]
    if len(frame) != 4 + length + 2:
        raise ValueError("key frame length mismatch")
    body = frame[2:-2]
    if frame_sum(body) != int.from_bytes(frame[-2:], "big"):
        raise ValueError("key frame checksum mismatch")
    return body[0], body[2:]


def challenge_keys(challenge: bytes) -> tuple[bytes, bytes]:
    """Return ``(IV_u, K_u)`` from the 4 challenge bytes (spec 4.5)."""
    challenge = bytes(challenge)
    if len(challenge) != 4:
        raise ValueError("BLUETTI challenge must be 4 bytes")
    iv = md5(challenge[::-1])
    return iv, xor_bytes(iv, LOCAL_AES_KEY)


def challenge_response_frame(iv: bytes) -> bytes:
    if len(iv) != 16:
        raise ValueError("IV_u must be 16 bytes")
    return build_key_frame(TYPE_CHALLENGE_RESPONSE, iv[8:12])


def _aes_cbc_encrypt(key: bytes, iv: bytes, plaintext: bytes) -> bytes:
    padded = plaintext + b"\x00" * (padded_size(len(plaintext)) - len(plaintext))
    if not padded:
        return b""
    encryptor = Cipher(algorithms.AES(key), modes.CBC(iv)).encryptor()
    return encryptor.update(padded) + encryptor.finalize()


def _aes_cbc_decrypt(key: bytes, iv: bytes, ciphertext: bytes) -> bytes:
    if not ciphertext:
        return b""
    decryptor = Cipher(algorithms.AES(key), modes.CBC(iv)).decryptor()
    return decryptor.update(ciphertext) + decryptor.finalize()


def encrypt_temp(key: bytes, iv: bytes, plaintext: bytes) -> bytes:
    """Temporary-phase envelope: ``LEN_hi LEN_lo | AES-128-CBC``."""
    plaintext = bytes(plaintext)
    return len(plaintext).to_bytes(2, "big") + _aes_cbc_encrypt(key, iv, plaintext)


def decrypt_temp(key: bytes, iv: bytes, envelope: bytes) -> bytes | None:
    envelope = bytes(envelope)
    if len(envelope) < 2:
        return None
    length = int.from_bytes(envelope[:2], "big")
    ciphertext = envelope[2:]
    if length <= 0 or len(ciphertext) != padded_size(length):
        return None
    return _aes_cbc_decrypt(key, iv, ciphertext)[:length]


def encrypt_data(key: bytes, plaintext: bytes, seed: bytes | None = None) -> bytes:
    """Data-phase envelope: ``LEN | seed | AES-256-CBC(MD5(seed))``."""
    plaintext = bytes(plaintext)
    seed = os.urandom(4) if seed is None else bytes(seed)
    if len(seed) != 4:
        raise ValueError("data-phase seed must be 4 bytes")
    return (len(plaintext).to_bytes(2, "big") + seed +
            _aes_cbc_encrypt(key, md5(seed), plaintext))


def decrypt_data(key: bytes, envelope: bytes) -> bytes | None:
    envelope = bytes(envelope)
    if len(envelope) < 6:
        return None
    length = int.from_bytes(envelope[:2], "big")
    seed = envelope[2:6]
    ciphertext = envelope[6:]
    if length <= 0 or len(ciphertext) != padded_size(length):
        return None
    return _aes_cbc_decrypt(key, md5(seed), ciphertext)[:length]


def _curve() -> ec.EllipticCurve:
    return ec.SECP256R1()


def private_key_from_scalar(scalar: bytes) -> ec.EllipticCurvePrivateKey:
    scalar = bytes(scalar)
    if len(scalar) != 32:
        raise ValueError("P-256 private scalar must be 32 bytes")
    return ec.derive_private_key(int.from_bytes(scalar, "big"), _curve())


def public_raw(public_key: ec.EllipticCurvePublicKey) -> bytes:
    numbers = public_key.public_numbers()
    return numbers.x.to_bytes(32, "big") + numbers.y.to_bytes(32, "big")


def public_key_from_raw(raw: bytes) -> ec.EllipticCurvePublicKey:
    raw = bytes(raw)
    if len(raw) != 64:
        raise ValueError("P-256 public point must be 64 bytes (X‖Y)")
    numbers = ec.EllipticCurvePublicNumbers(
        int.from_bytes(raw[:32], "big"),
        int.from_bytes(raw[32:], "big"),
        _curve(),
    )
    return numbers.public_key()


def generate_keypair() -> tuple[ec.EllipticCurvePrivateKey, bytes]:
    private = ec.generate_private_key(_curve())
    return private, public_raw(private.public_key())


def l1_private_key() -> ec.EllipticCurvePrivateKey:
    return private_key_from_scalar(PRIVATE_KEY_L1)


def k2_public_key() -> ec.EllipticCurvePublicKey:
    return public_key_from_raw(PUBLIC_KEY_K2)


def sign_raw(private_key: ec.EllipticCurvePrivateKey, message: bytes) -> bytes:
    """ECDSA P-256/SHA-256 in the wire's raw 32+32-byte ``r‖s`` form."""
    der = private_key.sign(bytes(message), ec.ECDSA(hashes.SHA256()))
    r, s = decode_dss_signature(der)
    return r.to_bytes(32, "big") + s.to_bytes(32, "big")


def verify_raw(public_key: ec.EllipticCurvePublicKey, message: bytes,
               signature: bytes) -> bool:
    signature = bytes(signature)
    if len(signature) != 64:
        return False
    r = int.from_bytes(signature[:32], "big")
    s = int.from_bytes(signature[32:], "big")
    try:
        public_key.verify(encode_dss_signature(r, s), bytes(message),
                          ec.ECDSA(hashes.SHA256()))
        return True
    except InvalidSignature:
        return False


def ecdh(private_key: ec.EllipticCurvePrivateKey,
         peer_public_raw: bytes) -> bytes:
    """32-byte X coordinate of the shared P-256 point (AES-256 key)."""
    shared = private_key.exchange(ec.ECDH(), public_key_from_raw(peer_public_raw))
    return shared[-32:].rjust(32, b"\x00")
