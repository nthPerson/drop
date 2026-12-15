import os
import re
import threading
import time

_ALPHABET = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"
# 26 Crockford base32 characters; the first is 0-7 because a ULID holds 128 bits.
_ULID = re.compile(r"[0-7][0-9A-HJKMNP-TV-Z]{25}")
_lock = threading.Lock()
_last_ms = -1
_last_rand = 0


def _encode(value: int, length: int) -> str:
    chars = []
    for _ in range(length):
        chars.append(_ALPHABET[value & 31])
        value >>= 5
    return "".join(reversed(chars))


def is_id(value: object) -> bool:
    """True for a canonical (upper-case) ULID such as `new_id` returns."""
    return isinstance(value, str) and _ULID.fullmatch(value) is not None


def new_id() -> str:
    """26-character ULID; strictly increasing within the process."""
    global _last_ms, _last_rand
    with _lock:
        ms = time.time_ns() // 1_000_000
        if ms > _last_ms:
            _last_ms = ms
            _last_rand = int.from_bytes(os.urandom(10), "big")
        else:
            # Same millisecond (or clock stepped back): keep the timestamp, bump the random part.
            _last_rand += 1
            if _last_rand >= 1 << 80:
                _last_ms += 1
                _last_rand = 0
        return _encode(_last_ms, 10) + _encode(_last_rand, 16)


def ulid_ms(value: str) -> int:
    """The timestamp of the ULID `value`, in milliseconds since the epoch (its first 10
    characters). Raises `ValueError` for anything `is_id` refuses."""
    if not is_id(value):
        raise ValueError("not a ULID")
    ms = 0
    for ch in value[:10]:
        ms = ms * 32 + _ALPHABET.index(ch)
    return ms
