#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""naming.py · 作者推断、歌名补全、输出目录与合法文件名。

作者推断主路径交给 artist_intel；本模块负责硬表兜底与落盘命名。
"""
import re
from pathlib import Path

import artist_intel as AI
import artist_rules as AR
import ffmpeg_bootstrap as FB
from config import KNOWN_ARTISTS, SONG_ARTIST
from selection import clean_title, norm

def guess_artist(cand: dict, song: str, manual: str = "", cands=None) -> tuple:
    """返回 (作者, 来源说明, 候选列表[(名,置信度,说明)])。

    主路径是 artist_intel 的通用推断：从**本次全部候选标题**里按跨 UP 共现、
    位置特征、文案黑名单现场学人名，清单外的歌也能推；硬表只作先验加分。
    返回 (作者, 来源说明, 候选列表) —— 候选列表给命名窗的下拉核对用。
    """
    pool = cands or [cand]
    ranked = AI.infer(pool, song, manual, priors=KNOWN_ARTISTS, top=5)
    # 统一裁判兜底：绝不让「蓝莲花 - 蓝莲花」「完整歌词版 - xx」这类名字出现
    ranked = [r for r in ranked if AR.valid_artist(r[0], song)[0]]

    if manual.strip():
        return manual.strip(), "手动指定", ranked

    title = clean_title(cand.get("title", ""))
    up = cand.get("up", "") or ""
    blob = norm(title) + "|" + norm(up)
    for a in KNOWN_ARTISTS:
        if norm(a) and norm(a) in blob:
            return a, "标题/UP 命中（已知歌手）", ranked or [(a, 95, "已知歌手")]

    if ranked and ranked[0][1] >= 40:
        name, conf, _ = ranked[0]
        return name, "智能推断（置信度 %d%%）" % conf, ranked

    v = SONG_ARTIST.get(song.strip())
    if isinstance(v, str) and v:
        return v, "歌名映射", ranked
    if ranked:
        name, conf, _ = ranked[0]
        return name, "智能推断·低置信（%d%%，请核对）" % conf, ranked
    return "未知作者", "未识别（可在下面直接改）", []


def guess_song_name(cand: dict, song: str) -> tuple:
    """从入选稿源标题里补全用户没写全的歌名。

    例：用户只写「斯内西的」，标题是「Track Mack《斯内西的Track Mack》」
    → 补全为「斯内西的Track Mack」。补全后 AI._song_conflict 就能正确
    把「Track Mack」判定为歌名片段而不是作者，命名也不会停在残缺歌名。
    返回 (歌名, 是否补全)。
    """
    raw = clean_title(cand.get("title", ""))
    key = norm(song)
    best = song
    for m in re.finditer(r"[《【]([^》】]{1,60})[》】]", raw):
        s = m.group(1).strip()
        # 剥掉版本/音质后缀，别把【Hi-res】之类塞进歌名
        s = re.sub(r"(?i)(hi-?res|无损音质|无损|完整版|官方MV|4K60FPS|4K|"
                   r"动态歌词|杜比音效|纯享版|歌词版|重置|修复版)$", "", s).strip(" -_·")
        if not s or len(s) > 50:
            continue
        n = norm(s)
        if key and (key in n or n in key) and len(n) > len(key) and len(n) > len(norm(best)):
            best = s
    return best, best != song


def out_dir(kind="") -> Path:
    """输出根目录（kind 为空）或分类子目录：BiliWav下载/音乐、/视频、/转换、/剪辑。

    根目录原行为不变：EXE/.py 旁建「BiliWav下载」，不可写回退到
    用户下载文件夹；传 kind 时在根目录下建并返回分类子目录——
    一个窗只存一类东西，找文件不用在一堆混在一起的文件里翻。
    """
    name = "BiliWav下载"
    cands = [FB.app_dir() / name,
             Path.home() / "Downloads" / name,
             Path.home() / name]
    root = Path.cwd() / name
    for d in cands:
        try:
            d.mkdir(parents=True, exist_ok=True)
            probe = d / ".write_test"
            probe.write_bytes(b"ok")
            probe.unlink(missing_ok=True)
            root = d
            break
        except Exception:
            continue
    if kind == "":
        return root
    sub = root / kind
    try:
        sub.mkdir(parents=True, exist_ok=True)
    except Exception:
        pass
    return sub


def safe_name(s: str) -> str:
    return re.sub(r'[\\/:*?"<>|\r\n]', "_", s).rstrip(" .") or "未命名"


def unique_final(path, log=None):
    """同名成品已存在 → 自动加 (2)(3)，绝不覆盖旧文件。

    反复下载/转换同一首时不会把上一次的成果悄悄顶掉；断点续传用的是
    tmp/part 文件，不受这里影响。log 给一句中文说明让用户知道存哪了。
    """
    from pathlib import Path
    p = Path(path)
    if not p.exists():
        return p
    i = 2
    stem, suf = p.stem, p.suffix
    while p.with_name("%s(%d)%s" % (stem, i, suf)).exists():
        i += 1
    q = p.with_name("%s(%d)%s" % (stem, i, suf))
    if log:
        try: log("    已有同名成品，本次存为：%s" % q.name)
        except Exception: pass
    return q
