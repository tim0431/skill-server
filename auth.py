"""口令哈希与会话串。仅用标准库：hashlib.scrypt + secrets。"""
import base64
import hashlib
import hmac
import os
import secrets
import time

_N, _R, _P, _LEN = 16384, 8, 1, 32
SCRYPT_MAXMEM = 64 * 1024 * 1024


def hash_password(pw: str) -> str:
    salt = os.urandom(16)
    dk = hashlib.scrypt(pw.encode("utf-8"), salt=salt, n=_N, r=_R, p=_P,
                        dklen=_LEN, maxmem=SCRYPT_MAXMEM)
    return "scrypt$%d$%d$%d$%s$%s" % (
        _N, _R, _P,
        base64.b64encode(salt).decode(), base64.b64encode(dk).decode())


def verify_password(pw: str, stored: str) -> bool:
    try:
        scheme, n, r, p, salt_b64, hash_b64 = stored.split("$")
        if scheme != "scrypt":
            return False
        salt = base64.b64decode(salt_b64)
        want = base64.b64decode(hash_b64)
        got = hashlib.scrypt(pw.encode("utf-8"), salt=salt,
                             n=int(n), r=int(r), p=int(p),
                             dklen=len(want), maxmem=SCRYPT_MAXMEM)
        return hmac.compare_digest(got, want)
    except Exception:
        return False


def new_token() -> str:
    return secrets.token_urlsafe(32)


def expiry(days: int) -> str:
    return time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(time.time() + days * 86400))


def check_password_policy(pw: str, username: str = "") -> str:
    """返空串表示通过。

    仅用于设置新口令；既有弱口令仍可由 verify_password 正常校验。
    """
    if not isinstance(pw, str):
        return "密码必须为文本"
    if len(pw) < 8:
        return "密码至少 8 位"
    if len(pw) > 200:
        return "密码过长"
    has_alpha = any(("a" <= c <= "z") or ("A" <= c <= "Z") for c in pw)
    has_digit = any("0" <= c <= "9" for c in pw)
    if not (has_alpha and has_digit):
        return "密码须同时包含字母和数字"
    if username and pw.strip().lower() == str(username).strip().lower():
        return "新密码不能与用户名相同"
    return ""
