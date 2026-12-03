from pathlib import Path
import subprocess
import sys

SCRIPT = Path(__file__).resolve().parents[1] / "scripts/pre_push_audit.py"


def test_current_index():
    subprocess.run([sys.executable, str(SCRIPT)], check=True)


def test_staged_content_and_redaction(tmp_path):
    subprocess.run(["git","init","-q",str(tmp_path)],check=True)
    for name, content in [("README.md","稳赚"),("demo.py","sk-"+"a"*26),(".env","private")]:
        (tmp_path/name).write_text(content,encoding="utf8")
    subprocess.run(["git","-C",str(tmp_path),"add","-f","."],check=True)
    (tmp_path/"demo.py").write_text("mock")
    result=subprocess.run([sys.executable,str(SCRIPT),str(tmp_path)],capture_output=True)
    assert result.returncode == 1
    assert all(n in result.stdout for n in (b".env",b"demo.py",b"README.md"))
    assert b"a"*26 not in result.stdout
