# -*- coding: utf-8 -*-
"""
relai.core — 文本特征引擎（纯标准库）

从「歌曲名 / 用户查询」与「候选条目文案（标题+UP主+简介）」抽取可训练特征。
设计要点：特征全部可命名、可序列化、可解释，供逻辑回归等线性模型训练。
"""
from __future__ import annotations

import math
import re
import unicodedata
from typing import Dict, List, Sequence, Tuple

# ---------------------------------------------------------------------------
# 资源加载（优先用户可编辑的 vocab.py，缺失时用内置兜底词表）
# ---------------------------------------------------------------------------
try:  # pragma: no cover - 依赖环境
    from . import vocab as _vocab
except Exception:  # pragma: no cover
    import vocab as _vocab  # type: ignore

NEG_PATTERNS = list(getattr(_vocab, "NEG_PATTERNS", []))
POS_PATTERNS = list(getattr(_vocab, "POS_PATTERNS", []))
GENERIC_TOKENS = set(getattr(_vocab, "GENERIC_TOKENS", []))

# 模糊匹配中文风格的干扰词（不依赖空格分词）
_FUZZY_NEG_RE = re.compile("|".join(re.escape(p) for p in NEG_PATTERNS)) if NEG_PATTERNS else None
_FUZZY_POS_RE = re.compile("|".join(re.escape(p) for p in POS_PATTERNS)) if POS_PATTERNS else None

_NAME_SUFFIX_RE = re.compile(
    r"\((?:[^()]*)\)|（(?:[^（）]*)）|\[(?:[^\[\]]*)\]|【(?:[^【】]*)】|「(?:[^「」]*)」"
)

_PUNCT_SPLIT_RE = re.compile(r"[^\w\u4e00-\u9fff\u3040-\u30ff]+")


# ---------------------------------------------------------------------------
# 基础文本工具
# ---------------------------------------------------------------------------
def normalize(text: str) -> str:
    """全角转半角、小写、去多余空白。"""
    if not text:
        return ""
    t = unicodedata.normalize("NFKC", str(text))
    return re.sub(r"\s+", " ", t).strip().lower()


def tokens(text: str) -> List[str]:
    """轻量分词：标点切分 + 英数词 + 连续 CJK 二元组。"""
    t = normalize(text)
    if not t:
        return []
    parts = [p for p in _PUNCT_SPLIT_RE.split(t) if p]
    out: List[str] = []
    for p in parts:
        out.append(p)
        # 对 CJK 连续段补 bigram（配合命中计数特征使用）
        cjk = re.findall(r"[\u4e00-\u9fff\u3040-\u30ff]{2,}", p)
        for seg in cjk:
            for i in range(len(seg) - 1):
                out.append(seg[i : i + 2])
    return out


def has_cjk(text: str) -> bool:
    return any("\u4e00" <= ch <= "\u9fff" for ch in text or "")


def edit_distance(a: str, b: str, cap: int = 8) -> int:
    """限幅编辑距离（性能保护，cap 后返回 cap+1）。"""
    a, b = normalize(a), normalize(b)
    if abs(len(a) - len(b)) > cap:
        return cap + 1
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        cur = [i] + [0] * len(b)
        for j, cb in enumerate(b, 1):
            cur[j] = min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (ca != cb))
        if min(cur) > cap:
            return cap + 1
        prev = cur
    return prev[len(b)]


# ---------------------------------------------------------------------------
# 关键交互特征
# ---------------------------------------------------------------------------
def overlap_ratio(query: str, title: str) -> float:
    """查询 token 在标题中的覆盖率（CJK bigram 提供模糊容忍）。"""
    q = [t for t in tokens(query) if t not in GENERIC_TOKENS]
    if not q:
        return 0.0
    t = set(tokens(title))
    hit = sum(1 for tok in q if tok in t)
    return hit / len(q)


def match_density(query: str, text: str) -> float:
    """查询关键内容字符在候选文案中的出现密度（命中字符 / 查询关键字符）。"""
    q = normalize(query)
    key = [ch for ch in q if ch.isalnum() or has_cjk(ch)]
    key = [ch for ch in key if ch not in GENERIC_TOKENS]
    if not key:
        return 0.0
    t = normalize(text)
    hit = sum(1 for ch in set(key) if ch in t)
    return hit / len(set(key))


def best_window_ratio(query: str, title: str, window: int = 1) -> float:
    """标题最佳连续窗口对查询的覆盖率（局部乱序容忍，捕捉「完整短语存在」）。"""
    q = [t for t in tokens(query) if t not in GENERIC_TOKENS]
    if not q:
        return 0.0
    t = tokens(title)
    if not t:
        return 0.0
    best = 0.0
    for i in range(max(1, len(t) - window + 1)):
        seg = set(t[i : i + window])
        r = sum(1 for tok in q if tok in seg) / len(q)
        if r > best:
            best = r
    return best


def suffix_penalty(query: str, title: str) -> float:
    """查询之外被塞进标题的内容量（相对惩罚：查询越短，塞入越伤分）。"""
    q_tokens = [t for t in tokens(query) if t not in GENERIC_TOKENS]
    t_tokens = [t for t in tokens(title) if t not in GENERIC_TOKENS]
    extra = len(t_tokens) - len(q_tokens)
    if extra <= 0:
        return 0.0
    denom = max(1, len(q_tokens))
    return extra / denom


def order_ratio(query: str, title: str) -> float:
    """查询 token 在标题中保持原有顺序的比例（天然短语应保序）。"""
    q = [t for t in tokens(query) if t not in GENERIC_TOKENS]
    if len(q) < 2:
        return 0.0
    t = tokens(title)
    pos, idx = [], 0
    for tok in q:
        found = -1
        for j in range(idx, len(t)):
            if t[j] == tok:
                found = j
                break
        if found >= 0:
            pos.append(found)
            idx = found + 1
    return len(pos) / len(q)


def count_pattern_hits(patterns: Sequence[str], text: str, use_fuzzy: bool) -> int:
    if not patterns or not text:
        return 0
    if use_fuzzy:
        rx = _FUZZY_NEG_RE if patterns is NEG_PATTERNS else _FUZZY_POS_RE
        if rx is None:
            return 0
        return len(rx.findall(normalize(text)))
    t = normalize(text)
    return sum(1 for p in patterns if p in t)


# ---------------------------------------------------------------------------
# 特征提取主入口
# ---------------------------------------------------------------------------
def extract_features(query: str, title: str, uploader: str = "", desc: str = "") -> Dict[str, float]:
    f: Dict[str, float] = {}

    q, t = normalize(query), normalize(title)
    full = " ".join(x for x in (t, normalize(uploader), normalize(desc)) if x)

    # --- 查询 × 标题 交互 ---
    f["ov_full"] = overlap_ratio(query, title)
    f["ov_win3"] = best_window_ratio(query, title, window=3)
    f["ov_win5"] = best_window_ratio(query, title, window=5)
    f["density"] = match_density(query, full)
    f["order"] = order_ratio(query, title)
    f["suffix_pen"] = suffix_penalty(query, title)
    f["len_ratio"] = len(t) / max(1.0, float(len(q)))

    # --- 词面命中（语义词表）---
    neg_title = count_pattern_hits(NEG_PATTERNS, title, use_fuzzy=True)
    neg_all = count_pattern_hits(NEG_PATTERNS, full, use_fuzzy=True)
    pos_all = count_pattern_hits(POS_PATTERNS, full, use_fuzzy=True)
    f["neg_title"] = float(min(neg_title, 5))
    f["neg_elsewhere"] = float(min(max(neg_all - neg_title, 0), 5))
    f["pos_hits"] = float(min(pos_all, 5))

    # --- 结构特征 ---
    stripped = _NAME_SUFFIX_RE.sub("", title or "")
    f["bracket_content"] = 1.0 if stripped.strip() != (title or "").strip() else 0.0
    f["cjk"] = 1.0 if has_cjk(title) else 0.0
    f["q_has_cjk"] = 1.0 if has_cjk(query) else 0.0
    f["q_len"] = float(min(len(q), 40))
    f["t_len"] = float(min(len(t), 60))

    # --- 精确相似度 ---
    ed = edit_distance(q, t, cap=8)
    f["edit_eq"] = 1.0 if q == t else 0.0
    f["edit_close"] = 1.0 if ed <= 2 and len(q) >= 4 else 0.0
    f["title_contains_q"] = 1.0 if q and q in t else 0.0
    f["query_contains_title"] = 1.0 if t and t in q else 0.0
    return f


def feature_names() -> List[str]:
    dummy = extract_features("示例查询", "示例标题", "UP主", "简介")
    return sorted(dummy.keys())


def dot(weights: Dict[str, float], feats: Dict[str, float]) -> float:
    return sum(w * feats.get(k, 0.0) for k, w in weights.items())


def sigmoid(x: float) -> float:
    if x >= 0:
        z = math.exp(-min(x, 30.0))
        return 1.0 / (1.0 + z)
    z = math.exp(max(x, -30.0))
    return z / (1.0 + z)


def title_and_uploader(item_title: str, item_uploader: str = "", item_desc: str = "") -> Tuple[str, str, str]:
    return item_title or "", item_uploader or "", item_desc or ""
