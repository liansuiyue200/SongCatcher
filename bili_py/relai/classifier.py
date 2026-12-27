# -*- coding: utf-8 -*-
"""
relai.classifier — 本地相关性判别模型

· RelevanceModel：逻辑回归 + 规则层兜底，权重存 JSON，零第三方依赖。
· 语义：score>0 → 与查询相关；score<=0 → 不相关（伴奏/翻唱/铃声/蹭词文案等）。
· 支持增量训练（train.py 调 SGD），支持 explain() 逐特征解释。
"""
from __future__ import annotations

import json
import math
import os
from typing import Dict, Iterable, List, Optional

try:  # pragma: no cover
    from . import core
except Exception:  # pragma: no cover
    import core  # type: ignore

DEFAULT_BIAS = -0.60          # 无任何证据时的保守偏置
DEFAULT_RULE_MARGIN = 2.5     # 规则层覆盖权重层的置信阈值


class RelevanceModel:
    def __init__(self, weights: Optional[Dict[str, float]] = None, bias: float = DEFAULT_BIAS,
                 rule_margin: float = DEFAULT_RULE_MARGIN) -> None:
        self.weights: Dict[str, float] = dict(weights or {})
        self.bias = float(bias)
        self.rule_margin = float(rule_margin)
        self.trained_n = 0

    # ------------------------------------------------------------------
    def score_raw(self, query: str, title: str, uploader: str = "", desc: str = "") -> float:
        feats = core.extract_features(query, title, uploader, desc)
        return core.dot(self.weights, feats) + self.bias

    # ------------------------------------------------------------------
    def _rule_override(self, query: str, title: str, feats: Dict[str, float]) -> Optional[float]:
        """硬规则：高置信直接判，避免小样本下线性层学不牢。"""
        q, t = core.normalize(query), core.normalize(title)
        # 规则1：标题命中 ≥1 个负类词 → 不相关
        # （数据依据：77 条训练正例 0 命中负词，负例全命中 ≥1）
        if feats.get("neg_title", 0.0) >= 1.0:
            return -99.0
        # 规则2：标题 == 查询（完全一致）→ 相关
        if q and t and q == t:
            return 99.0
        # 规则3：标题完整包含查询 + 含官方/完整版/MV等正类词 + 全文无负类词 → 相关
        if (feats.get("title_contains_q", 0.0) == 1.0
                and feats.get("pos_hits", 0.0) >= 1.0
                and feats.get("neg_title", 0.0) == 0.0
                and feats.get("neg_elsewhere", 0.0) == 0.0):
            return 99.0
        return None

    def predict(self, query: str, title: str, uploader: str = "", desc: str = "") -> Dict[str, object]:
        feats = core.extract_features(query, title, uploader, desc)
        rule = self._rule_override(query, title, feats)
        if rule is not None and abs(rule) >= 90.0:
            z = rule
            p = 1.0 if z > 0 else 0.0
            via = "rule"
        else:
            z = core.dot(self.weights, feats) + self.bias
            # 规则硬命中（-99）也直接采纳
            if rule is not None:
                z = rule
                via = "rule"
            else:
                via = "model"
            p = core.sigmoid(z)
        return {
            "relevant": bool(z > 0),
            "score": round(float(z), 4),
            "prob": round(float(p), 4),
            "via": via,
            "features": feats,
        }

    # ------------------------------------------------------------------
    def explain(self, query: str, title: str, uploader: str = "", desc: str = "",
                topk: int = 8) -> str:
        r = self.predict(query, title, uploader, desc)
        feats: Dict[str, float] = r["features"]  # type: ignore[assignment]
        contrib = sorted(
            ((k, self.weights.get(k, 0.0) * v) for k, v in feats.items() if v != 0.0),
            key=lambda kv: abs(kv[1]), reverse=True,
        )[:topk]
        lines = [f"[{'相关' if r['relevant'] else '不相关'}] score={r['score']} via={r['via']}"]
        for k, v in contrib:
            lines.append(f"  {k:<16} feat={feats[k]:>6.2f}  w={self.weights.get(k, 0.0):>6.2f}  → {v:>+7.2f}")
        if r["via"] == "rule":
            lines.append("  （硬规则层直接裁定）")
        return "\n".join(lines)

    # ------------------------------------------------------------------
    # 训练支持（供 train.py 的 SGD 使用）
    def fit_example(self, query: str, title: str, label: int, uploader: str = "",
                    desc: str = "", lr: float = 0.05, l2: float = 1e-5,
                    weight: float = 1.0) -> float:
        """单样本 SGD 一步；label: 1=相关 0=不相关；weight 样本权重；返回损失。"""
        feats = core.extract_features(query, title, uploader, desc)
        z = core.dot(self.weights, feats) + self.bias
        p = core.sigmoid(z)
        g = weight * (p - float(label))  # 交叉熵梯度（加权）
        for k, v in feats.items():
            w = self.weights.get(k, 0.0)
            self.weights[k] = w - lr * (g * v + l2 * w)
        self.bias -= lr * g
        self.trained_n += 1
        # 数值卫生
        for k in list(self.weights):
            if abs(self.weights[k]) > 50.0:
                self.weights[k] = math.copysign(50.0, self.weights[k])
        self.bias = max(-10.0, min(10.0, self.bias))
        eps = 1e-9
        return -(label * math.log(p + eps) + (1 - label) * math.log(1 - p + eps))

    # ------------------------------------------------------------------
    def save(self, path: str) -> None:
        data = {
            "format": "relai-weights",
            "version": 1,
            "bias": self.bias,
            "rule_margin": self.rule_margin,
            "trained_n": self.trained_n,
            "weights": self.weights,
        }
        os.makedirs(os.path.dirname(os.path.abspath(path)) or ".", exist_ok=True)
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(data, fh, ensure_ascii=False, indent=1)
        os.replace(tmp, path)  # 原子写

    @classmethod
    def load(cls, path: str) -> "RelevanceModel":
        with open(path, "r", encoding="utf-8") as fh:
            data = json.load(fh)
        if data.get("format") != "relai-weights":
            raise ValueError(f"模型文件格式不符: {path}")
        m = cls(weights=data.get("weights"), bias=data.get("bias", DEFAULT_BIAS),
                rule_margin=data.get("rule_margin", DEFAULT_RULE_MARGIN))
        m.trained_n = int(data.get("trained_n", 0))
        return m


def evaluate(model: RelevanceModel, samples: Iterable[Dict[str, object]]) -> Dict[str, float]:
    """简单评估：accuracy / 相关召回 / 不相关精确。"""
    tp = fp = tn = fn = 0
    for s in samples:
        r = model.predict(str(s["query"]), str(s["title"]),
                          str(s.get("uploader", "")), str(s.get("desc", "")))
        y = bool(r["relevant"])
        t = bool(s["label"])
        if t and y:
            tp += 1
        elif t and not y:
            fn += 1
        elif not t and y:
            fp += 1
        else:
            tn += 1
    total = max(1, tp + fp + tn + fn)
    return {
        "acc": (tp + tn) / total,
        "recall_pos": tp / max(1, tp + fn),
        "precision_neg": tn / max(1, tn + fp),
        "n": float(total),
    }
