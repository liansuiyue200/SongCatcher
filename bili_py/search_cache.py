#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""search_cache.py · 让"连续搜同一首歌"结果一致。

用户报的致命问题：搜两次结果完全不一样。三个浮动源：
  ① B 站搜索接口按热度/时间/个性化排序，每次返回顺序与条目略有不同
  ② 纯评分池"只留高于平均分"——平均分依赖候选集，候选集一变结果就变
  ③ 作者核验四路短超时，哪一路赶回来不定

这里做**会话内快照**：同一 (歌名, 作者, 关键词, 来源集合) 的第一次原始
结果锁定下来，之后复用，直到显式 --refresh / 「强制重搜」。
并且把原始结果按 bvid 稳定排序后再取前 N，杜绝接口顺序抖动。
"""
import hashlib
import json
import threading
from pathlib import Path

_LOCK = threading.Lock()
_MEM = {}          # key -> {"items": [...], "evidence": ..., "duration": ...}
_ENABLED = True


def key_of(song, author="", must_kw=(), opt_kw=(), opt_author="", sources=("bilibili",)):
    raw = json.dumps([song.strip(), author.strip(), list(must_kw), list(opt_kw),
                      opt_author.strip(), sorted(sources)],
                     ensure_ascii=False, sort_keys=True)
    return hashlib.md5(raw.encode("utf-8")).hexdigest()[:16]


def stable_items(items):
    """按 bvid 稳定排序 + 去重；不依赖接口返回顺序。"""
    seen, out = set(), []
    for it in items or []:
        bv = (it.get("bvid") or "").strip()
        if not bv or bv in seen:
            continue
        seen.add(bv)
        out.append(dict(it))
    out.sort(key=lambda x: x["bvid"])
    return out


def get(k, field):
    if not _ENABLED:
        return None
    with _LOCK:
        d = _MEM.get(k)
        return d.get(field) if d else None


def put(k, field, value):
    if not _ENABLED:
        return
    with _LOCK:
        _MEM.setdefault(k, {})[field] = value


def drop(k=None):
    """强制重搜：清空某首或全部快照。"""
    with _LOCK:
        if k is None:
            _MEM.clear()
        else:
            _MEM.pop(k, None)


def snapshot(k, items):
    """存一次稳定化后的原始结果；已有就返回已有（保证可复现）。"""
    old = get(k, "items")
    if old is not None:
        return old
    v = stable_items(items)
    put(k, "items", v)
    return v


def set_enabled(v):
    global _ENABLED
    _ENABLED = bool(v)
    if not v:
        drop()


def summary():
    with _LOCK:
        return "会话快照 %d 首（%s）" % (len(_MEM), "开" if _ENABLED else "关")
