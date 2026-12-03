"""Audit Git index blobs (including staged content); never print matched secrets."""
import re
import subprocess
import sys
from pathlib import Path

KEY = re.compile(rb"sk-(?:or-v1-[A-Za-z0-9_-]{20,}|[A-Za-z0-9]{20,})")
PRIVATE = re.compile(r"(?:^|/)(?:\.env(?:\..+)?|workbuddy[^/]*\.md|岗位调研_[^/]*\.md)$|(?:^|/)(?:docs|skills/private)/|\.(?:sqlite3|parquet)$", re.I)


def audit(root):
    def git(*args):
        return subprocess.check_output(["git", "-C", str(root), *args])
    issues = []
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
        data = git("cat-file", "blob", oid.decode())
        if b"\0" in data[:8192]:
            continue
        if KEY.search(data):
            issues.append(path + "：疑似凭据")
        if path == "README.md" and re.search(r"100\s*%\s*精准|稳赚|荐股", data.decode("utf8")):
            issues.append(path + "：宣传措辞")
    return issues


if __name__ == "__main__":
    issues = audit(Path(sys.argv[1]) if len(sys.argv)>1 else Path(__file__).resolve().parents[1])
    print("\n".join(issues) or "Git 索引扫描通过")
    print("仅推送目标分支，绝不执行 git push --tags。")
    raise SystemExit(bool(issues))
