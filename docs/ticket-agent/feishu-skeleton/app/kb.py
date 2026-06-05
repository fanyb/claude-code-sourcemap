"""
Markdown 知识库 + 检索 —— 给 agent 的 search_kb 工具用。

策略（精简、零外部依赖、对中文友好）：
- 加载 kb/ 下所有 .md，按 `## 标题` 切块（每块 = 一个问题/主题）。
- 检索用「字符 n-gram 重叠」打分：对中文无需分词即可工作。

什么时候该升级检索：
- 知识块超过几百个，或要语义匹配（用户问法和文档措辞不一样）时，
  把 retrieve() 换成向量检索：Anthropic 推荐 Voyage AI 做 embedding（中文效果好），
  配一个向量库（Chroma / pgvector / Qdrant）。接口形状不变，只换实现。
- 也可考虑 jieba 分词 + BM25（rank_bm25）作为中间档。

另一种思路：若整个 KB 很小（< ~5 万 token），可以不做检索，
直接把全部 KB 放进 system 并用 prompt caching 缓存，质量最高、最省事。
"""
import os
import re
import glob
from dataclasses import dataclass


@dataclass
class Chunk:
    source: str   # 形如 faq.md#退款政策，用于回答时标注依据
    title: str
    text: str


def load_chunks(kb_dir: str) -> list[Chunk]:
    chunks: list[Chunk] = []
    for path in glob.glob(os.path.join(kb_dir, "**", "*.md"), recursive=True):
        with open(path, encoding="utf-8") as f:
            content = f.read()
        fname = os.path.basename(path)
        # 按 ## 切块；# 一级标题当文件名用，忽略
        parts = re.split(r"(?m)^##\s+", content)
        for i, part in enumerate(parts):
            part = part.strip()
            if not part or part.startswith("#"):
                # 跳过开头的 # 一级标题/引言区
                if i == 0:
                    continue
            if i == 0:
                continue
            lines = part.split("\n", 1)
            title = lines[0].strip()
            body = lines[1].strip() if len(lines) > 1 else ""
            if not title:
                continue
            chunks.append(Chunk(source=f"{fname}#{title}", title=title, text=f"{title}\n{body}"))
    return chunks


def _ngrams(s: str, n: int = 2) -> set[str]:
    s = re.sub(r"\s+", "", s.lower())
    if len(s) < n:
        return {s} if s else set()
    return {s[i : i + n] for i in range(len(s) - n + 1)}


def retrieve(query: str, chunks: list[Chunk], top_k: int = 3) -> list[tuple[Chunk, float]]:
    """返回 [(块, 分数)]，按相关度降序，已过滤 0 分。"""
    q = _ngrams(query)
    if not q:
        return []
    scored: list[tuple[Chunk, float]] = []
    for c in chunks:
        cg = _ngrams(c.text)
        if not cg:
            continue
        # 命中片段占问题的比例（偏向覆盖问题里的关键词）
        score = len(q & cg) / (len(q) + 1e-9)
        if score > 0:
            scored.append((c, score))
    scored.sort(key=lambda x: x[1], reverse=True)
    return scored[:top_k]
