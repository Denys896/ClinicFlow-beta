import hashlib  # standard library: scrypt lives here
import hmac  # standard library: constant-time comparison
import secrets  # standard library: cryptographically secure random values

N, R, P = 2**14, 8, 1  # scrypt cost: N = CPU/memory cost (16384), R = block size, P = parallelism


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)  # a new random salt for every password
    digest = hashlib.scrypt(password.encode(), salt=salt, n=N, r=R, p=P)
    return f"scrypt${salt.hex()}${digest.hex()}"


def verify_password(password: str, stored: str) -> bool:
    parts = stored.split("$")
    if len(parts) != 3 or parts[0] != "scrypt":
        return False  # a malformed value is simply "not a match"
    try:
        salt, expected = bytes.fromhex(parts[1]), bytes.fromhex(parts[2])
    except ValueError:
        return False
    digest = hashlib.scrypt(password.encode(), salt=salt, n=N, r=R, p=P)  # hash again with the STORED salt
    return hmac.compare_digest(digest, expected)  # constant time, so timing leaks nothing


DUMMY_HASH = hash_password("not-a-real-password")  # checked when the email is unknown, so timing does not reveal it
