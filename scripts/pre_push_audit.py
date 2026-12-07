"""Audit Git index blobs (including staged content) via single-process git cat-file --batch."""
import re
import subprocess
import sys
from pathlib import Path

KEY = re.compile(rb"sk-(?:or-v1-[A-Za-z0-9_-]{20,}|[A-Za-z0-9]{20,})")
PRIVATE = re.compile(
    r"(?:^|/)(?:\.env(?:\..+)?|workbuddy[^/]*\.md|岗位调研_[^/]*\.md)$|(?:^|/)(?:docs|skills/private)/|\.(?:sqlite3|parquet)$",
    re.I,
)


def _batch_read_blobs(root: Path, oids: list[bytes]) -> dict[bytes, bytes]:
    if not oids:
        return {}
    payload = b"\n".join(oids) + b"\n"
    proc = subprocess.run(
        ["git", "-C", str(root), "cat-file", "--batch"],
        input=payload,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        check=True,
    )
    out: dict[bytes, bytes] = {}
    buf = memoryview(proc.stdout)
    pos = 0
    total = len(buf)
    while pos < total:
        nl = proc.stdout.find(b"\n", pos)
        if nl < 0:
            break
        header = bytes(buf[pos:nl])
        pos = nl + 1
        parts = header.split()
        if len(parts) < 3 or parts[1] == b"missing":
            continue
        oid = parts[0]
        size = int(parts[2])
        out[oid] = bytes(buf[pos : pos + size])
        pos += size + 1  # consume trailing LF
    return out


def audit(root):
    def git(*args):
        return subprocess.check_output(["git", "-C", str(root), *args])

    issues = []
    blobs_to_check: list[tuple[str, bytes]] = []
    for entry in git("ls-files", "--stage", "-z").split(b"\0"):
        if not entry:
            continue
        meta, raw = entry.split(b"\t", 1)
        path = raw.decode("utf8")
        mode, oid, stage = meta.split()
        if PRIVATE.search(path) and Path(path).name != ".env.example":
            issues.append(path + "：私密路径")
            continue
        if stage != b"0":
            issues.append(path + "：未解决合并冲突")
            continue
        if mode == b"160000":
            continue
        blobs_to_check.append((path, oid))

    blob_map = _batch_read_blobs(Path(root), [oid for _, oid in blobs_to_check])
    for path, oid in blobs_to_check:
        data = blob_map.get(oid, b"")
        if b"\0" in data[:8192]:
            continue
        if KEY.search(data):
            issues.append(path + "：疑似凭据")
        if path == "README.md" and re.search(r"100\s*%\s*精准|稳赚|荐股", data.decode("utf8")):
            issues.append(path + "：宣传措辞")
    return issues


if __name__ == "__main__":
    issues = audit(Path(sys.argv[1]) if len(sys.argv) > 1 else Path(__file__).resolve().parents[1])
    print("\n".join(issues) or "Git 索引扫描通过")
    print("仅推送目标分支，绝不执行 git push --tags。")
    raise SystemExit(bool(issues))
