# -*- coding: utf-8 -*-
"""只记一件事：上一次选的输出格式。

下次打开命名窗时默认用它；换格式立刻写回（哪怕取消下载也记住）。
不存歌名/关键词/作者/命名，不存下载历史。

文件位置优先级：程序同目录 → 输出目录（EXE 放在 Program Files 时也能写）。
写失败就静默跳过，绝不影响主流程。
"""
import json
import os
import sys
from pathlib import Path

FILE = "BiliWav上次格式.json"
KEY = "last_format"


def _paths(app_dir, out_dir):
    seen, out = set(), []
    for d in (app_dir, out_dir):
        try:
            p = Path(d) / FILE
            if str(p) not in seen:
                seen.add(str(p))
                out.append(p)
        except Exception:
            pass
    return out


def load(valid, app_dir=None, out_dir=None, log=None, kind=None):
    """返回上次格式；无效/不存在则回落 'M4A'。

    kind（audio/video/v2a）分档记忆：先查该操作自己的键，没有再回落
    全局键——三种转换窗互不串台（体验不一致修复：转音频选的 MP3 不该
    影响抽音轨窗口的默认 M4A）。
    """
    log = log or (lambda s: None)
    if app_dir is None:
        app_dir = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent))
    if out_dir is None:
        out_dir = Path.home() / "Downloads" / "BiliWav下载"
    keys = ([KEY + "_" + kind] if kind else []) + [KEY]
    for p in _paths(app_dir, out_dir):
        try:
            if not p.is_file():
                continue
            d = json.loads(p.read_text(encoding="utf-8"))
            for k in keys:
                v = str(d.get(k, "")).strip().upper()
                if v in valid:
                    log("    沿用上次格式：%s%s" % (v, ("（%s）" % kind) if kind else ""))
                    return v
            v = str(d.get(KEY, "")).strip().upper()
            if v:
                log("    上次格式 %s 已不在支持列表，回落默认" % v)
        except Exception:
            pass
    return "M4A"
def save(fmt, valid, app_dir=None, out_dir=None, kind=None):
    """切换格式时调用；只写这个文件，不动别的。kind 分档同时更新全局。"""
    if fmt not in valid:
        return False
    if app_dir is None:
        app_dir = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent))
    if out_dir is None:
        out_dir = Path.home() / "Downloads" / "BiliWav下载"
    for p in _paths(app_dir, out_dir):
        try:
            p.parent.mkdir(parents=True, exist_ok=True)
            data = {}
            try:
                if p.is_file():
                    data = json.loads(p.read_text(encoding="utf-8")) or {}
            except Exception:
                data = {}
            data[KEY] = fmt
            if kind:
                data[KEY + "_" + kind] = fmt
            tmp = p.with_suffix(".tmp")
            tmp.write_text(json.dumps(data, ensure_ascii=False),
                           encoding="utf-8")
            os.replace(tmp, p)
            return True
        except Exception:
            continue
    return False
