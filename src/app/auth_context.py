"""Multi-tenant PrincipalContext, stateless HMAC session tokens, password hashing, and API-key encryption at rest."""
from __future__ import annotations

import base64
from contextvars import ContextVar
from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import hmac
import json
import os
from pathlib import Path
import secrets
import uuid

from storage.db_pool import db_write, get_connection

SESSION_COOKIE_NAME = "vs_session"


@dataclass(frozen=True)
class PrincipalContext:
    user_id: str = "local"
    auth_type: str = "local"  # "local" | "guest" | "user"
    is_authenticated: bool = False
    email: str = ""
    display_name: str = ""


current_principal: ContextVar[PrincipalContext] = ContextVar(
    "current_principal",
    default=PrincipalContext(),
)


def get_current_user_id() -> str:
    return current_principal.get().user_id or "local"


def _signing_secret() -> bytes:
    env_sec = os.getenv("WORKSPACE_SIGNING_SECRET", "").strip()
    if env_sec:
        return env_sec.encode("utf-8")
    # Deterministic local fallback key derived from workspace path (never exposed externally)
    return hashlib.sha256(f"vs_local_dev::{Path(__file__).resolve()}".encode("utf-8")).digest()


def _enc_key() -> bytes:
    return hashlib.sha256(b"vs_vault_key_v1::" + _signing_secret()).digest()


def encrypt_secret(plaintext: str) -> str:
    """Encrypt API keys at rest with authenticated XOR stream + HMAC-SHA256 tag."""
    clean = (plaintext or "").strip()
    if not clean:
        return ""
    if clean.startswith("enc:v1:"):
        return clean
    key = _enc_key()
    nonce = secrets.token_bytes(16)
    raw = clean.encode("utf-8")
    blocks = []
    for idx in range(0, len(raw), 32):
        blk = hashlib.sha256(key + nonce + idx.to_bytes(4, "big")).digest()
        blocks.append(blk)
    pad = b"".join(blocks)[: len(raw)]
    cipher = bytes(a ^ b for a, b in zip(raw, pad))
    tag = hmac.new(key, nonce + cipher, hashlib.sha256).digest()[:16]
    token = base64.urlsafe_b64encode(nonce + tag + cipher).decode("ascii")
    return f"enc:v1:{token}"


def decrypt_secret(stored: str) -> str:
    """Decrypt enc:v1 keys; transparently return legacy plaintext keys."""
    val = (stored or "").strip()
    if not val:
        return ""
    if not val.startswith("enc:v1:"):
        return val
    try:
        blob = base64.urlsafe_b64decode(val[7:].encode("ascii"))
        if len(blob) < 32:
            return ""
        nonce, tag, cipher = blob[:16], blob[16:32], blob[32:]
        key = _enc_key()
        expected = hmac.new(key, nonce + cipher, hashlib.sha256).digest()[:16]
        if not hmac.compare_digest(tag, expected):
            return ""
        blocks = []
        for idx in range(0, len(cipher), 32):
            blk = hashlib.sha256(key + nonce + idx.to_bytes(4, "big")).digest()
            blocks.append(blk)
        pad = b"".join(blocks)[: len(cipher)]
        return bytes(a ^ b for a, b in zip(cipher, pad)).decode("utf-8")
    except Exception:
        return ""


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    dk = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, 120_000)
    return f"pbkdf2$120000${base64.urlsafe_b64encode(salt).decode()}${base64.urlsafe_b64encode(dk).decode()}"


def verify_password(password: str, stored_hash: str) -> bool:
    try:
        scheme, iters_s, salt_b64, dk_b64 = stored_hash.split("$", 3)
        if scheme != "pbkdf2":
            return False
        salt = base64.urlsafe_b64decode(salt_b64)
        expected = base64.urlsafe_b64decode(dk_b64)
        actual = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, int(iters_s))
        return hmac.compare_digest(actual, expected)
    except Exception:
        return False


def create_session_token(user_id: str, email: str = "", display_name: str = "", ttl_seconds: int = 30 * 86400) -> str:
    exp = int(datetime.now(timezone.utc).timestamp()) + ttl_seconds
    payload = json.dumps(
        {"uid": user_id, "email": email, "name": display_name, "exp": exp},
        separators=(",", ":"),
        ensure_ascii=False,
    ).encode("utf-8")
    body = base64.urlsafe_b64encode(payload).decode("ascii")
    sig = hmac.new(_signing_secret(), body.encode("ascii"), hashlib.sha256).hexdigest()
    return f"{body}.{sig}"


def verify_session_token(token: str | None) -> PrincipalContext | None:
    if not token or "." not in token:
        return None
    body, _, sig = token.partition(".")
    expected = hmac.new(_signing_secret(), body.encode("ascii"), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(sig, expected):
        return None
    try:
        data = json.loads(base64.urlsafe_b64decode(body.encode("ascii")).decode("utf-8"))
        if int(data.get("exp", 0)) < int(datetime.now(timezone.utc).timestamp()):
            return None
        uid = str(data.get("uid") or "")
        if not uid:
            return None
        return PrincipalContext(
            user_id=uid,
            auth_type="user",
            is_authenticated=True,
            email=str(data.get("email") or ""),
            display_name=str(data.get("name") or ""),
        )
    except Exception:
        return None


def register_user(db_path: str | Path, email: str, password: str, display_name: str = "") -> dict:
    clean_email = (email or "").strip().lower()
    if "@" not in clean_email or len(clean_email) < 5:
        raise ValueError("请输入有效邮箱地址")
    if len(password or "") < 6:
        raise ValueError("密码长度至少为 6 位")
    uid = f"usr_{uuid.uuid4().hex[:12]}"
    name = (display_name or "").strip() or clean_email.split("@", 1)[0]
    pw_hash = hash_password(password)
    now = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")

    with db_write(db_path) as conn:
        exists = conn.execute("SELECT user_id FROM users WHERE email = ?", (clean_email,)).fetchone()
        if exists:
            raise ValueError("该邮箱已注册")
        conn.execute(
            "INSERT INTO users (user_id, email, password_hash, display_name, created_at) VALUES (?, ?, ?, ?, ?)",
            (uid, clean_email, pw_hash, name, now),
        )
        conn.commit()
    return {"user_id": uid, "email": clean_email, "display_name": name, "created_at": now}


def authenticate_user(db_path: str | Path, email: str, password: str) -> dict | None:
    clean_email = (email or "").strip().lower()
    if not clean_email or not password:
        return None
    conn = get_connection(db_path)
    row = conn.execute(
        "SELECT user_id, email, password_hash, display_name FROM users WHERE email = ?",
        (clean_email,),
    ).fetchone()
    if not row or not verify_password(password, row[2]):
        return None
    return {"user_id": row[0], "email": row[1], "display_name": row[3]}


def claim_guest_data(db_path: str | Path, from_user_id: str, to_user_id: str) -> dict[str, int]:
    """Migrate guest sheets, threads, messages, snapshots, and vault keys into an authenticated user account."""
    if not from_user_id or not to_user_id or from_user_id == to_user_id:
        return {"migrated_sheets": 0, "migrated_threads": 0}
    with db_write(db_path) as conn:
        # Only claim guest sheets if target user does not already have sheets
        existing_target = conn.execute(
            "SELECT COUNT(*) FROM workspace_sheets WHERE user_id = ?",
            (to_user_id,),
        ).fetchone()[0]
        migrated_sheets = 0
        migrated_threads = 0
        if existing_target == 0:
            cur_s = conn.execute(
                "UPDATE workspace_sheets SET user_id = ? WHERE user_id = ?",
                (to_user_id, from_user_id),
            )
            migrated_sheets = int(cur_s.rowcount or 0)
            cur_t = conn.execute(
                "UPDATE chat_threads SET user_id = ? WHERE user_id = ?",
                (to_user_id, from_user_id),
            )
            migrated_threads = int(cur_t.rowcount or 0)
            conn.execute(
                "UPDATE chat_messages SET user_id = ? WHERE user_id = ?",
                (to_user_id, from_user_id),
            )
            conn.execute(
                "UPDATE canvas_snapshots SET user_id = ? WHERE user_id = ?",
                (to_user_id, from_user_id),
            )
        # Claim vault slot if user has no personal vault config yet
        user_slot = f"{to_user_id}:default"
        has_vault = conn.execute(
            "SELECT 1 FROM llm_vault WHERE slot_id = ?",
            (user_slot,),
        ).fetchone()
        if not has_vault:
            guest_slot = f"{from_user_id}:default"
            g_row = conn.execute(
                "SELECT provider, base_url, model, api_key FROM llm_vault WHERE slot_id = ?",
                (guest_slot,),
            ).fetchone()
            if g_row:
                conn.execute(
                    "INSERT OR REPLACE INTO llm_vault (slot_id, user_id, provider, base_url, model, api_key) VALUES (?, ?, ?, ?, ?, ?)",
                    (user_slot, to_user_id, g_row[0], g_row[1], g_row[2], g_row[3]),
                )
        conn.commit()
    return {"migrated_sheets": migrated_sheets, "migrated_threads": migrated_threads}
