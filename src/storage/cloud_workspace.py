"""Keep each guest's or user's workspace schema in an independent transactional document (re-entrant coalesced)."""
from __future__ import annotations

from contextvars import ContextVar
from functools import wraps
import hashlib
import hmac
import os
from pathlib import Path
import secrets
import tempfile
import zlib

from fastapi import HTTPException

from app.auth_context import PrincipalContext, current_principal
from storage.db_pool import close_db_connections

guest_id: ContextVar[str | None] = ContextVar("guest_id", default=None)
_active_cloud_tx_db: ContextVar[Path | None] = ContextVar("_active_cloud_tx_db", default=None)


def guest_cookie(value: str | None, secret: str) -> tuple[str, str]:
    def sign(uid: str) -> str:
        return hmac.new(secret.encode(), uid.encode(), hashlib.sha256).hexdigest()

    uid, _, signature = (value or "").partition(".")
    if len(uid) == 32 and uid.isascii() and uid.isalnum() and hmac.compare_digest(signature.encode(), sign(uid).encode()):
        return uid, value or ""
    uid = secrets.token_hex(16)
    return uid, uid + "." + sign(uid)


def guest_storage(operation):
    """Coalesce nested Firestore workspace operations within the same call stack into ONE transaction."""
    @wraps(operation)
    def run(db_path, *args, **kwargs):
        if os.getenv("CLOUD_WORKSPACES") != "1":
            return operation(db_path, *args, **kwargs)

        # Re-entrant fast path: reuse the already-open temporary SQLite DB from outer transaction!
        active_tmp = _active_cloud_tx_db.get()
        if active_tmp is not None:
            return operation(active_tmp, *args, **kwargs)

        from google.cloud import firestore
        from storage.model_budget import client

        principal = current_principal.get()
        doc_key = principal.user_id if principal.is_authenticated else guest_id.get()
        if not doc_key:
            raise HTTPException(401, "请刷新网页以恢复访客身份")
        db = client()
        ref = db.collection("guest_workspaces").document(doc_key)

        @firestore.transactional
        def apply(transaction):
            snapshot = ref.get(transaction=transaction)
            packed = (snapshot.to_dict() or {}).get("workspace")
            with tempfile.TemporaryDirectory() as directory:
                path = Path(directory) / "workspace.db"
                before = zlib.decompress(packed) if packed else b""
                if before:
                    path.write_bytes(before)
                tok = _active_cloud_tx_db.set(path)
                p_tok = None
                if not principal.is_authenticated:
                    p_tok = current_principal.set(
                        PrincipalContext(user_id=f"guest:{doc_key}", auth_type="guest", is_authenticated=False)
                    )
                try:
                    result = operation(path, *args, **kwargs)
                finally:
                    if p_tok is not None:
                        current_principal.reset(p_tok)
                    _active_cloud_tx_db.reset(tok)
                    close_db_connections(path)

                after = path.read_bytes() if path.exists() else b""
                if before != after:
                    encoded = zlib.compress(after)
                    if len(encoded) > 800_000:
                        raise HTTPException(413, "工作区已达容量上限，请清理部分历史对话后再试")
                    transaction.set(ref, {"workspace": encoded})
                return result

        return apply(db.transaction())

    return run
