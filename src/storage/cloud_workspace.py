"""Keep each guest's existing workspace schema in an independent transactional document."""
from __future__ import annotations

import hashlib
import hmac
import os
import secrets
import tempfile
import zlib
from contextvars import ContextVar
from functools import wraps
from pathlib import Path

from fastapi import HTTPException

guest_id: ContextVar[str | None] = ContextVar("guest_id", default=None)


def guest_cookie(value: str | None, secret: str) -> tuple[str, str]:
    def sign(uid: str) -> str:
        return hmac.new(secret.encode(), uid.encode(), hashlib.sha256).hexdigest()

    uid, _, signature = (value or "").partition(".")
    if len(uid) == 32 and uid.isascii() and uid.isalnum() and hmac.compare_digest(signature.encode(), sign(uid).encode()):
        return uid, value or ""
    uid = secrets.token_hex(16)
    return uid, uid + "." + sign(uid)


def guest_storage(operation):
    @wraps(operation)
    def run(db_path, *args, **kwargs):
        if os.getenv("CLOUD_WORKSPACES") != "1":
            return operation(db_path, *args, **kwargs)
        from google.cloud import firestore
        from storage.model_budget import client

        uid = guest_id.get()
        if not uid:
            raise HTTPException(401, "请刷新网页以恢复访客身份")
        db = client()
        ref = db.collection("guest_workspaces").document(uid)

        @firestore.transactional
        def apply(transaction):
            snapshot = ref.get(transaction=transaction)
            packed = (snapshot.to_dict() or {}).get("workspace")
            with tempfile.TemporaryDirectory() as directory:
                path = Path(directory) / "workspace.db"
                before = zlib.decompress(packed) if packed else b""
                if before:
                    path.write_bytes(before)
                result = operation(path, *args, **kwargs)
                after = path.read_bytes()
                if before != after:
                    encoded = zlib.compress(after)
                    if len(encoded) > 800_000:
                        raise HTTPException(413, "工作区已达容量上限，请清理部分历史对话后再试")
                    transaction.set(ref, {"workspace": encoded})
                return result

        return apply(db.transaction())

    return run
