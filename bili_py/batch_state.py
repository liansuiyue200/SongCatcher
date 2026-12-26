#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""batch_state.py · TXT 批次断点存档。

解决的问题：99 首下到 56 首（超时/异常/手点「停止批次」）后，
重新导入同一份 TXT 又从第 1 首弹窗重来。存档记「歌单指纹 + 下一首要弹的编号 +
每首状态」，下次直接接着跑，已生成成品的那首连窗都不弹。

存档放在输出目录（能看见、能删、能备份），纯标准库 JSON。
"""
import hashlib
import json
import time
from pathlib import Path

FILE_NAME = "批次存档.json"


def path_of(out_dir):
    return Path(out_dir) / FILE_NAME


def fingerprint(items):
    """歌单内容指纹：同样 99 行 → 同一个 fp；改一行就变，不会错接旧存档。"""
    blob = "\n".join("%s|%s" % (x.get("song", ""), x.get("author", ""))
                     for x in items)
    return hashlib.sha1(blob.encode("utf-8")).hexdigest()[:16]


def load(out_dir):
    try:
        p = path_of(out_dir)
        if not p.exists():
            return None
        d = json.loads(p.read_text(encoding="utf-8"))
        if not isinstance(d, dict) or not d.get("fp") or not isinstance(d.get("items"), list):
            return None
        return d
    except Exception:
        return None


def new(items, out_dir):
    return {"fp": fingerprint(items), "items": items, "idx": 0,
            "records": [], "updated": time.strftime("%Y-%m-%d %H:%M:%S"),
            "src": "TXT 歌单批次"}


def save(d, out_dir):
    """原子写：先 .tmp 再 replace，断电/中断不会写坏存档。"""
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


def mark(d, i, song, status, filename=""):
    """记一首的结局；重复编号覆盖旧记录。"""
    d["records"] = [r for r in d.get("records", []) if r.get("i") != i]
    d["records"].append({"i": i, "song": song, "status": status,
                         "file": filename, "at": time.strftime("%H:%M:%S")})


def file_done(d, i):
    """这首之前已成功生成过成品？返回文件名。"""
    for r in d.get("records", []):
        if r.get("i") == i and r.get("status") == "完成" and r.get("file"):
            return r["file"]
    return ""


def clear(out_dir):
    try:
        path_of(out_dir).unlink(missing_ok=True)
    except Exception:
        pass


def summary(d):
    """给弹窗用的一句话。"""
    if not d:
        return ""
    n = len(d.get("items", []))
    i = min(int(d.get("idx", 0)), n)
    rec = d.get("records", [])
    done = len([r for r in rec if r.get("status") == "完成"])
    bad = len([r for r in rec if r.get("status") in ("失败", "超时", "无候选")])
    tail = "｜已完成 %d 首，失败/超时 %d 首" % (done, bad)
    if i >= n:                       # 别显示「第 6/5 首」这种越界编号
        return "批次已跑完 %d/%d 首%s" % (n, n, tail)
    return "上次停在第 %d/%d 首%s" % (i + 1, n, tail)
