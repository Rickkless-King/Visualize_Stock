# 独立盲写考卷

在仓库根目录，用当前解释器显式指定一份试卷，例如：

```powershell
.\.venv\Scripts\python.exe -m pytest -x tests/contracts/contract_stage04.py
```

Stage 04（均线、差量）、05（别名、回撤、筛选差量）、06_lite（样本外窗口）、07（纸上风控）、08（截至某日的回放）、09_lite（模拟账户）分别对应同名文件。双均线练习只定义两条 SMA 的交叉；后续的私人复合规则另行定义。初始运行预期在对应骨架抛出 NotImplementedError。不要用 xfail 把未做的题标成通过。默认 pytest 收集 test_*.py 与 *_test.py，日常回归不会收集 contract_stage*.py。
