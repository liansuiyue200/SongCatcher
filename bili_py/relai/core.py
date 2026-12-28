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
# 繁体→简体映射（whisper 中文输出常漂移成繁体；仅覆盖高频字，未收录字原样保留）
# 每项 2 字符 = (繁, 简)，成对结构防错位
_T2S_PAIRS = (
    "邊边", "轉转", "裡里", "沒没", "時时", "來来", "對对", "說说",
    "會会", "個个", "們们", "這这", "麼么", "為为", "與与", "從从",
    "樂乐", "聽听", "聲声", "響响", "夢梦", "離离", "開开", "關关",
    "見见", "現现", "愛爱", "戀恋", "傷伤", "淚泪", "風风", "雲云",
    "飛飞", "書书", "寫写", "圖图", "畫画", "語语", "詞词", "詩诗",
    "話话", "談谈", "請请", "讓让", "認认", "識识", "隨随", "難难",
    "願愿", "點点", "頭头", "顏颜", "類类", "髮发", "復复", "後后",
    "體体", "兒儿", "覺觉", "學学", "練练", "紅红", "綠绿", "線线",
    "純纯", "紙纸", "給给", "經经", "網网", "絕绝", "緣缘", "錯错",
    "鐘钟", "錢钱", "銀银", "間间", "門门", "問问", "閃闪", "陽阳",
    "陰阴", "際际", "車车", "輕轻", "遠远", "運运", "過过", "還还",
    "進进", "選选", "鄉乡", "補补", "裝装", "親亲", "記记", "訪访",
    "許许", "設设", "該该", "誤误", "誰谁", "課课", "調调", "論论",
    "買买", "費费", "資资", "質质", "貼贴", "贏赢", "趕赶", "軟软",
    "輸输", "辦办", "鋼钢", "錄录", "長长", "閉闭", "隊队", "階阶",
    "雙双", "電电", "靜静", "頂顶", "項项", "順顺", "須须", "顧顾",
    "頻频", "顯显", "飯饭", "館馆", "馬马", "麗丽", "齊齐", "龍龙",
    "廣广", "慶庆", "張张", "強强", "應应", "懷怀", "態态", "佈布",
    "佔占", "餘余", "億亿", "準准", "溝沟", "滿满", "滾滚", "潑泼",
    "燙烫", "牆墙", "實实", "寧宁", "導导", "層层", "屬属", "島岛",
    "師师", "帶带", "幾几", "廠厂", "彈弹", "徹彻", "憶忆", "敵敌",
    "數数", "斷断", "舊旧", "曆历", "條条", "極极", "構构", "標标",
    "樣样", "機机", "檔档", "檢检", "歲岁", "殘残", "畢毕", "當当",
    "發发", "盤盘", "眾众", "確确", "礙碍", "積积", "穩稳", "窮穷",
    "節节", "簡简", "紀纪", "約约", "級级", "細细", "織织", "續续",
    "編编", "縣县", "縮缩", "繼继", "針针",
)
_T2S = str.maketrans("".join(p[0] for p in _T2S_PAIRS),
                     "".join(p[1] for p in _T2S_PAIRS))


def normalize(text: str) -> str:
    """全角转半角、小写、繁→简、去多余空白。"""
    if not text:
        return ""
    t = unicodedata.normalize("NFKC", str(text))
    t = t.translate(_T2S)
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
    # ASR 唱词 query 天然带空格分词（"雨下整夜 我的爱溢出就像雨水"），
    # 与标题连写形式（"雨下整夜我的爱溢出就像雨水"）应视为互相包含——
    # 中文无词边界，空格只是分词伪影，比较时剥离空格再判（2026-12-28 实测 4 例误判根因）
    _qc, _tc = q.replace(" ", ""), t.replace(" ", "")
    f["title_contains_q"] = 1.0 if _qc and _qc in _tc else 0.0
    f["query_contains_title"] = 1.0 if _tc and _tc in _qc else 0.0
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
