# 财报检索实验

从仓库根目录运行。默认只用 Python 标准库和本地语料。

```powershell
python labs/rag_10k_demo/rag_pipeline.py "How much was annual consolidated revenue?" --chunk-size 40 --overlap 8 --top-k 5
python labs/rag_10k_demo/eval_rag.py
```

滑窗按英文词计数。先按章节限定窗口，再做 TF-IDF 余弦检索；引用形如 [Chunk#S02.1]。原文为基于公开披露的教学改写，来源见样本文首。可选 --backend embedding 使用显式指定的 EMBEDDING_BASE_URL 和 EMBEDDING_MODEL，服务商要求鉴权时从 EMBEDDING_API_KEY 取值。

评测分母为八道有答案题（Top-5 是否召回正确章节）及十道全部问题（无证据却回答或事实错误的比例）。另报有答案却拒答的题数。无门槛基线直接选原句；强制证据引用同时检查词项覆盖和数字证据。变化来自整套回答策略，不能归因于引用标记本身。这是抽取式离线代理指标，没有测量真实聊天模型的幻觉概率。
