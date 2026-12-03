"""固定问题和独立答案，比较两种回答策略，默认全程离线。"""
from rag_pipeline import SOURCE, Retriever, answer, read_chunks

# (问题, 证据章节, 必须命中的事实片段)；None 表示语料没有答案。
QUESTIONS = [
    ("When did the fiscal year end?", "S01", "January 26, 2025"),
    ("How much was annual consolidated revenue?", "S02", "$130.5 billion"),
    ("What are the two reportable segments?", "S03", "Compute & Networking and Graphics"),
    ("How much was fourth-quarter Data Center revenue?", "S04", "$35.6 billion"),
    ("What was fourth-quarter consolidated GAAP gross margin?", "S05", "73.0 percent"),
    ("What manufacturing partners introduce supply chain risk?", "S06", "third-party foundries"),
    ("What was first-quarter revenue guidance?", "S07", "$43.0 billion"),
    ("What was the quarterly cash dividend per share?", "S09", "$0.01"),
    ("How many new employees were hired in Berlin?", None, None),
    ("How much was the exact standalone Data Center gross margin in dollars?", None, None),
]


def evaluate(size, overlap):
    index = Retriever(read_chunks(SOURCE, size, overlap))
    retrieved = answerable = 0
    errors = [0, 0]
    refused = [0, 0]
    for question, section, fact in QUESTIONS:
        hits = index.search(question, 5)
        if section:
            answerable += 1
            retrieved += any(chunk.section == section for _, chunk in hits)
        for i, guarded in enumerate((False, True)):
            reply = answer(question, hits, guarded)
            if reply.refused:
                refused[i] += bool(section)
            elif section is None or reply.section != section or fact.lower() not in reply.text.lower():
                errors[i] += 1
    total = len(QUESTIONS)
    print(f"{size:>5}/{overlap:<3} | {retrieved}/{answerable} = {retrieved/answerable:.1%} | "
          f"{errors[0]}/{total} → {errors[1]}/{total} ({100*(errors[1]-errors[0])/total:+.0f} 个百分点) | "
          f"{refused[0]} → {refused[1]}")


if __name__ == "__main__":
    print("词数/重叠 | Top-5 章节召回 | 无据作答率(无门槛 → 强制证据引用) | 有答案却拒答")
    for config in [(24, 6), (40, 8), (80, 12)]:
        evaluate(*config)
