#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""filter_prefs.py · 筛选类别定义、设置存档、以及"按设置/本次弹窗"的剔除动作。

界面交互口径（app.py 调用）：
  设置窗口里逐类勾选「要剔除哪几类」；勾「始终以设置为主」后，
  每次搜完直接按设置剔除、不再弹筛选窗。
  没勾「始终以设置为主」→ 搜完在候选窗上叠一个「本次筛选」多选窗：
    确认 = 按所选类别剔除；取消 = 本次不做任何筛选。

所有类别都是**对最终候选池的软标记**，不再在检索阶段一刀切剔除；
短曲（Undertale / Toby Fox 那类）只有"标题带片段词"才会被标成小片段。
"""
import json
import time
from pathlib import Path

FILE_NAME = "筛选设置.json"

# (key, 显示名, 说明)
CATEGORIES = [
    ("long",      "超长合集 / 循环",   "超过 15 分钟、419 分钟那种合集/歌单"),
    ("short",     "歌曲小片段 / 切片", "标题带「切片/片段/预告/前奏/截取」且很短，不是靠时长一刀切"),
    ("off_range", "时长偏离资料区间", "维基/iTunes 查到的合理区间之外，大幅降权后可剔除"),
    ("live",      "现场 / 演唱会",     "现场、live、演唱会、音乐节、蹦迪、连唱"),
    ("game",      "游戏曲 / 器乐",     "光遇、游戏内、钢琴曲、琴谱、动态谱、纯音乐"),
    ("deriv",     "翻唱 / 改编 / 串烧", "翻唱、cover、DJ版、remix、改编、串烧、二创"),
    ("marketing", "营销 / 蹭字文案",   "开车必听、燃脂舞、文案里提到这几个字、解说切片"),
    ("ai_bad",    "AI 判不相关",       "本地 AI 判别：伴奏/翻唱/铃声/蹭词文案（软标记，可关）"),
]
KEYS = [k for k, _, _ in CATEGORIES]
LABEL = dict((k, n) for k, n, _ in CATEGORIES)
DESC = dict((k, d) for k, _, d in CATEGORIES)


def path_of(out_dir):
    return Path(out_dir) / FILE_NAME


def defaults():
    # v7.9.2b：ai_bad（本地AI判别）默认【不剔除】——判别模型会误杀（如《一点》类短歌名
    # 混入宽泛负词），默认只打标记让人在候选窗里自己看，确信好用了再手动勾上。
    _ex = dict((k, True) for k in KEYS)
    _ex["ai_bad"] = False
    return {"exclude": _ex,
            "always": False, "keep_order": True,
            "updated": time.strftime("%Y-%m-%d %H:%M:%S")}


def load(out_dir):
    try:
        p = path_of(out_dir)
        if not p.exists():
            return defaults()
        d = json.loads(p.read_text(encoding="utf-8"))
        base = defaults()
        ex = d.get("exclude") or {}
        # 缺键回退跟 defaults()（ai_bad 缺省 = 不剔除），不再一刀切 True
        base["exclude"] = dict((k, bool(ex.get(k, base["exclude"][k]))) for k in KEYS)
        base["always"] = bool(d.get("always", False))
        base["keep_order"] = bool(d.get("keep_order", True))
        return base
    except Exception:
        return defaults()


def save(d, out_dir):
    """原子写，断电/中断不会写坏设置。"""
    try:
        p = path_of(out_dir)
        p.parent.mkdir(parents=True, exist_ok=True)
        d["updated"] = time.strftime("%Y-%m-%d %H:%M:%S")
        t = p.with_suffix(".json.tmp")
        t.write_text(json.dumps(d, ensure_ascii=False, indent=1), encoding="utf-8")
        t.replace(p)
        return True
    except Exception:
        return False


def apply_filters(cands, exclude, keep_order=True):
    """按类别剔除；返回 (新列表, 各类剔除数)。

    keep_order=True  → 保留原顺序（只删行），不重排
    keep_order=False → 剔除后重新按分数降序
    """
    ex = exclude or {}
    out, cnt = [], dict((k, 0) for k in KEYS)
    for c in cands:
        flags = set(c.get("flags") or [])
        hit = [k for k in KEYS if ex.get(k, False) and k in flags]
        if hit:
            for k in hit:
                cnt[k] += 1
            continue
        out.append(c)
    if not keep_order:
        out.sort(key=lambda c: -c.get("score", 0))
    return out, cnt


def summary(d):
    if not d:
        return ""
    off = [LABEL[k] for k in KEYS if not d["exclude"].get(k, True)]
    return ("始终以设置为主：%s｜不剔除：%s"
            % ("是" if d["always"] else "否", "、".join(off) if off else "无（全部剔除）"))
