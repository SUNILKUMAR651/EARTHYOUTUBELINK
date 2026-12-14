import base64
import hashlib
import hmac
import ipaddress
import json
import re
import secrets
import socket
import threading
import time
import urllib.parse

from fastapi import HTTPException, status

_SCRYPT_N = 16384
_SCRYPT_R = 8
_SCRYPT_P = 1


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    digest = hashlib.scrypt(
        password.encode("utf-8"),
        salt=salt,
        n=_SCRYPT_N,
        r=_SCRYPT_R,
        p=_SCRYPT_P,
        dklen=32,
    )
    return f"scrypt${_SCRYPT_N}${_SCRYPT_R}${_SCRYPT_P}${salt.hex()}${digest.hex()}"


def verify_password(password: str, stored_hash: str) -> bool:
    try:
        scheme, n_str, r_str, p_str, salt_hex, hash_hex = stored_hash.split("$")
        if scheme != "scrypt":
            return False
        derived = hashlib.scrypt(
            password.encode("utf-8"),
            salt=bytes.fromhex(salt_hex),
            n=int(n_str),
            r=int(r_str),
            p=int(p_str),
            dklen=32,
        )
        return hmac.compare_digest(derived, bytes.fromhex(hash_hex))
    except Exception:
        return False


def hash_token(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def generate_numeric_otp(digits: int = 6) -> str:
    """Generate a cryptographically secure zero-padded numeric OTP."""
    if digits < 4 or digits > 10:
        raise ValueError("OTP length must be between 4 and 10 digits.")
    return f"{secrets.randbelow(10**digits):0{digits}d}"


def hash_keyed_value(value: str, secret: str, context: str = "") -> str:
    """Derive a server-keyed HMAC-SHA256 digest so OTPs/tokens cannot be cracked offline."""
    msg = f"{context}:{value}".encode("utf-8")
    return hmac.new(secret.encode("utf-8"), msg, hashlib.sha256).hexdigest()


def verify_keyed_value(value: str, stored_digest: str, secret: str, context: str = "") -> bool:
    """Constant-time verification of a keyed HMAC-SHA256 digest."""
    if not stored_digest:
        return False
    expected = hash_keyed_value(value, secret, context=context)
    return hmac.compare_digest(expected, stored_digest)


def sign_session_token(
    session_id: str,
    user_id: str,
    expires_at_epoch: int,
    secret: str,
) -> str:
    payload = json.dumps(
        {"sid": session_id, "uid": user_id, "exp": int(expires_at_epoch)},
        separators=(",", ":"),
        sort_keys=True,
    ).encode("utf-8")
    b64_payload = base64.urlsafe_b64encode(payload).rstrip(b"=").decode("ascii")
    sig = hmac.new(secret.encode("utf-8"), b64_payload.encode("ascii"), hashlib.sha256).digest()
    b64_sig = base64.urlsafe_b64encode(sig).rstrip(b"=").decode("ascii")
    return f"{b64_payload}.{b64_sig}"


def verify_session_token(token: str, secret: str) -> dict | None:
    try:
        b64_payload, b64_sig = token.strip().split(".", 1)
        expected_sig = hmac.new(
            secret.encode("utf-8"),
            b64_payload.encode("ascii"),
            hashlib.sha256,
        ).digest()
        expected_b64_sig = base64.urlsafe_b64encode(expected_sig).rstrip(b"=").decode("ascii")
        if not hmac.compare_digest(b64_sig, expected_b64_sig):
            return None
        padded = b64_payload + "=" * (-len(b64_payload) % 4)
        payload = json.loads(base64.urlsafe_b64decode(padded.encode("ascii")).decode("utf-8"))
        if not isinstance(payload, dict):
            return None
        if int(payload.get("exp", 0)) < int(time.time()):
            return None
        if not payload.get("sid") or not payload.get("uid"):
            return None
        return payload
    except Exception:
        return None


def _is_forbidden_ip(ip_str: str) -> bool:
    ip_obj = ipaddress.ip_address(ip_str)
    return bool(
        ip_obj.is_private
        or ip_obj.is_loopback
        or ip_obj.is_link_local
        or ip_obj.is_reserved
        or ip_obj.is_multicast
        or ip_obj.is_unspecified
    )


def validate_public_http_url(raw_url: str, *, allow_private: bool = False) -> str:
    """
    Validate an external HTTP/HTTPS URL and block SSRF targets including localhost,
    loopback, link-local cloud metadata (169.254.169.254), and RFC1918 private subnets.
    """
    trimmed = raw_url.strip()
    if not trimmed:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="A valid URL is required.",
        )

    parsed = urllib.parse.urlparse(trimmed)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc or not parsed.hostname:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="URL must use http:// or https:// with a valid public hostname.",
        )
    if parsed.username or parsed.password:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="URLs containing embedded user credentials are not allowed.",
        )

    hostname = parsed.hostname.strip().lower()
    if not allow_private:
        if hostname in {"localhost", "ip6-localhost"} or hostname.endswith((".local", ".internal", ".localhost")):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Access to local or internal hostnames is blocked for security.",
            )

        # Direct IP literal check
        try:
            if _is_forbidden_ip(hostname):
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail="Access to private, loopback, or metadata IP addresses is blocked.",
                )
        except ValueError:
            # Resolve DNS hostname and validate all resolved IP addresses
            try:
                addr_info = socket.getaddrinfo(hostname, parsed.port or (443 if parsed.scheme == "https" else 80), proto=socket.IPPROTO_TCP)
            except socket.gaierror as exc:
                raise HTTPException(
                    status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                    detail=f"Could not resolve hostname '{hostname}'.",
                ) from exc
            for family, _socktype, _proto, _canonname, sockaddr in addr_info:
                if family in {socket.AF_INET, socket.AF_INET6} and sockaddr:
                    ip_part = str(sockaddr[0]).split("%")[0]
                    if _is_forbidden_ip(ip_part):
                        raise HTTPException(
                            status_code=status.HTTP_400_BAD_REQUEST,
                            detail="Target host resolves to a restricted private or loopback network.",
                        )

    return trimmed


_SECRET_REDACT_RE = re.compile(
    r"(Bearer\s+[A-Za-z0-9._-]+|AIza[0-9A-Za-z_-]{16,}|password[\"']?\s*[:=]\s*[\"']?[^\"',\s]+)",
    re.IGNORECASE,
)


def redact_sensitive_text(text: str) -> str:
    return _SECRET_REDACT_RE.sub("[REDACTED]", text or "")


class SlidingWindowRateLimiter:
    """Thread-safe sliding-window rate limiter keyed by client IP/action."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._hits: dict[str, list[float]] = {}

    def check_and_record(self, key: str, max_attempts: int, window_seconds: int) -> tuple[bool, int]:
        now = time.monotonic()
        cutoff = now - max(1, window_seconds)
        with self._lock:
            timestamps = [ts for ts in self._hits.get(key, []) if ts > cutoff]
            if len(timestamps) >= max(1, max_attempts):
                retry_after = max(1, int(timestamps[0] + window_seconds - now) + 1)
                self._hits[key] = timestamps
                return False, retry_after
            timestamps.append(now)
            self._hits[key] = timestamps
            return True, 0

    def reset(self, key: str | None = None) -> None:
        with self._lock:
            if key is None:
                self._hits.clear()
            else:
                self._hits.pop(key, None)
