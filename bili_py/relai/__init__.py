# -*- coding: utf-8 -*-
"""relai — 本地歌曲搜索相关性判别 AI（纯标准库）。

快速上手：
    from relai import RelevanceModel
    m = RelevanceModel.load("relai/weights.json")
    m.predict("晴天", "晴天钢琴版伴奏")   # -> {"relevant": False, ...}
"""
from .classifier import RelevanceModel, evaluate
from .core import extract_features, feature_names

__all__ = ["RelevanceModel", "evaluate", "extract_features", "feature_names"]
