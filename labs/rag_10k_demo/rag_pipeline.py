"""Offline fiscal-document retrieval with stable citations and optional embeddings."""
from __future__ import annotations

import argparse
from collections import Counter
from dataclasses import dataclass
import json
import math
import os
from pathlib import Path
import re
from urllib.request import Request, urlopen

SOURCE = Path(__file__).with_name("sample_nvda_10k_excerpt.md")
STOP = set("a an the of and are is was were what when which how much many for on in at to did does "
           "with per as company nvidia its report reported reporting fiscal during give tell me".split())


@dataclass(frozen=True)
class Chunk:
    id: str
    section: str
    title: str
    text: str


@dataclass(frozen=True)
class Answer:
    text: str
    section: str | None
    refused: bool


def tokenize(text: str) -> list[str]:
    # 该语料为英文；去掉提问套语，保留数字与金融术语。
    return [word for word in re.findall(r"[a-z0-9]+", text.lower())
            if word not in STOP]


def read_chunks(path: Path, chunk_size: int, overlap: int) -> list[Chunk]:
    """以词为窗口，章节之间不拼接；引用中的章节号不随窗口大小变化。"""
    if chunk_size < 1 or not 0 <= overlap < chunk_size:
        raise ValueError("需要 chunk_size > overlap >= 0")
    document = path.read_text(encoding="utf-8")
    parts = re.split(r"^## (S\d+) \| (.+)$", document, flags=re.MULTILINE)
    chunks = []
    for section, title, body in zip(parts[1::3], parts[2::3], parts[3::3]):
        words = body.split()
        for number, start in enumerate(range(0, len(words), chunk_size - overlap), 1):
            piece = " ".join(words[start:start + chunk_size])
            chunks.append(Chunk(f"{section}.{number}", section, title, piece))
            if start + chunk_size >= len(words):
                break
    if not chunks:
        raise ValueError("文档没有带 S 编号的章节")
    return chunks


def norm(vector) -> float:
    return math.sqrt(sum(value * value for value in vector))


class TfidfIndex:
    def __init__(self, chunks):
        self.counts = [Counter(tokenize(c.title + " " + c.text)) for c in chunks]
        df = Counter(term for counts in self.counts for term in counts)
        self.idf = {term: math.log((1 + len(chunks)) / (1 + freq)) + 1
                    for term, freq in df.items()}
        self.vectors = [self.vector(counts) for counts in self.counts]

    def vector(self, counts):
        return {word: (1 + math.log(count)) * self.idf[word]
                for word, count in counts.items() if word in self.idf}

    def scores(self, question):
        query = self.vector(Counter(tokenize(question)))
        qnorm = norm(query.values())
        scores = []
        for vector in self.vectors:
            dot = sum(weight * vector.get(term, 0) for term, weight in query.items())
            denominator = qnorm * norm(vector.values())
            scores.append(dot / denominator if denominator else 0)
        return scores


class EmbeddingIndex:
    """只有显式选择 embeddings 才访问配置的兼容 API。"""
    def __init__(self, chunks):
        self.endpoint = os.environ["EMBEDDING_BASE_URL"].rstrip("/") + "/embeddings"
        self.model = os.environ["EMBEDDING_MODEL"]
        self.vectors = self.embed([c.title + "\n" + c.text for c in chunks])

    def embed(self, texts):
        body = json.dumps({"model": self.model, "input": texts}).encode()
        headers = {"Content-Type": "application/json"}
        if key := os.getenv("EMBEDDING_API_KEY"):
            headers["Authorization"] = "Bearer " + key
        request = Request(self.endpoint, data=body, headers=headers)
        with urlopen(request, timeout=40) as response:
            records = sorted(json.load(response)["data"], key=lambda item: item["index"])
        if [item["index"] for item in records] != list(range(len(texts))):
            raise ValueError("Embedding 响应条数或索引异常")
        return [record["embedding"] for record in records]

    def scores(self, question):
        query, = self.embed([question])
        result = []
        for vector in self.vectors:
            denominator = norm(query) * norm(vector)
            dot = sum(a * b for a, b in zip(query, vector, strict=True))
            result.append(dot / denominator if denominator else 0)
        return result


class Retriever:
    def __init__(self, chunks, backend="tfidf"):
        self.chunks = chunks
        self.index = EmbeddingIndex(chunks) if backend == "embedding" else TfidfIndex(chunks)

    def search(self, question, k=5):
        if k < 1:
            raise ValueError("k 应为正数")
        pairs = zip(self.index.scores(question), self.chunks, strict=True)
        return sorted(pairs, key=lambda pair: pair[0], reverse=True)[:k]


def answer(question, hits, require_evidence=True):
    """选择检索片段中的原句。加引用版本须通过词项覆盖与数值证据门槛。"""
    terms = set(tokenize(question))
    candidates = []
    for retrieval_score, chunk in hits:
        for sentence in re.split(r"(?<=[.!?])\s+", chunk.text):
            found = set(tokenize(sentence))
            coverage = len(terms & found) / max(len(terms), 1)
            candidates.append((coverage, retrieval_score, sentence, chunk))
    if not candidates:
        return Answer("原文证据不足。", None, True)
    coverage, _, sentence, chunk = max(candidates, key=lambda row: row[:2])
    needs_number = re.search(r"how much|how many|percentage|in dollars|amount", question, re.I)
    if require_evidence and (coverage < 0.6 or (needs_number and not re.search(r"\d", sentence))):
        return Answer("原文证据不足。", None, True)
    suffix = f" [Chunk#{chunk.id}]" if require_evidence else ""
    return Answer(sentence + suffix, chunk.section, False)


def display_hits(hits, show_evidence: bool):
    """用同一个 Chunk ID 对照回答、召回顺序和原文片段。"""
    for rank, (score, chunk) in enumerate(hits, start=1):
        print(f"{rank}. {score:.3f} [Chunk#{chunk.id}] {chunk.title}")
        if show_evidence:
            print("   ", chunk.text)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("question")
    parser.add_argument("--chunk-size", type=int, default=48)
    parser.add_argument("--overlap", type=int, default=8)
    parser.add_argument("--top-k", type=int, default=5)
    parser.add_argument("--source", type=Path, default=SOURCE,
                        help="使用相同 S 编号标题格式的本地 Markdown 文档")
    parser.add_argument("--show-evidence", action="store_true",
                        help="逐条显示检索片段，核验引用是否支持回答")
    parser.add_argument("--backend", choices=["tfidf", "embedding"], default="tfidf")
    args = parser.parse_args()
    try:
        chunks = read_chunks(args.source, args.chunk_size, args.overlap)
        hits = Retriever(chunks, args.backend).search(args.question, args.top_k)
    except KeyError as exc:
        parser.exit(2, f"请为可选 embedding 服务配置 {exc.args[0]}。\n")
    except (ValueError, OSError) as exc:
        parser.exit(2, f"读取或检索失败：{exc}\n")
    display_hits(hits, args.show_evidence)
    print(answer(args.question, hits).text)


if __name__ == "__main__":
    main()
