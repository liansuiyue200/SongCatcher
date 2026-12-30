#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""updater.py · 检查更新（v7.9.4 新增）。
主界面「检查更新」→ 后台拉更新源 → 有新版弹窗（版本号 + 更新内容逐条）
→ 用户确认后自动下载新包、校验、替换程序文件（下载目录/组件/模型等
数据一律不动），完成后可选一键重启进新版。

更新源配置（三级，取到即用）：
  1. 环境变量 BiliWav_UPDATE_URL
  2. 程序目录 update.conf —— 第一行非空文本
  3. 内置 DEFAULT_SOURCE

源写法两种：
  · GitHub 仓库简写： yourname/biliwav
    → 自动指向该仓库 main 分支的 biliwav_update.json（带镜像兜底）
  · JSON 直链（任何能直下 JSON 的 URL）

biliwav_update.json 格式（UTF-8）：
{
  "version": "v7.9.5",               // 最新版本号
  "notes":  ["修了…", "加了…"],       // 更新内容，逐条展示给用户
  "zip":    "https://…/bili_py_v7.9.5.zip",  // 整目录包直链
  "sha256": "…"                      // 可选：下载后强校验
}
"""
import json
import os
import re
import shutil
import tempfile
import urllib.request
import zipfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
CONF = HERE / "update.conf"
DEFAULT_SOURCE = ""          # 未发布仓库前留空；发布后填 "用户名/仓库名"
MIRROR = "https://mirror.ghproxy.com/"
# 数据资产保护名单：自动更新绝不覆盖这些（用户数据 / 大模型 / 组件缓存）
PROTECT_DIRS = {"BiliWav下载", "BiliWav组件", "BiliWav输出", "singasr/models"}
SKIP_EXT = {".exe", ".dll", ".so", ".bin", ".part", ".zip", ""}  # 引擎运行中会被锁，统一跳过

def _expand(raw: str) -> list:
    """把用户配置的一行源展开为候选 URL 列表（直连在前，镜像兜底在后）。"""
    raw = (raw or "").strip()
    if not raw:
        return []
    if re.fullmatch(r"[\w.-]+/[\w.-]+", raw):  # owner/repo 简写
        base = ("https://raw.githubusercontent.com/%s/main/biliwav_update.json" % raw)
        return [base, MIRROR + base]
    return [raw]

def _source_urls() -> list:
    raw = os.environ.get("BiliWav_UPDATE_URL", "").strip()
    if not raw and CONF.exists():
        try:
            lines = CONF.read_text(encoding="utf-8", errors="ignore").splitlines()
            raw = next((ln.strip() for ln in lines if ln.strip()), "")
        except Exception:
            raw = ""
    if not raw:
        raw = DEFAULT_SOURCE
    return _expand(raw)

def _vkey(s: str) -> tuple:
    """'v7.9.10' → (7, 9, 10)，数字段按数值比（7.9.9 < 7.9.10）。"""
    out = []
    for seg in re.split(r"[._-]", str(s).strip().lstrip("vV")):
        if seg.isdigit():
            out.append(int(seg))
        elif seg:
            out.append(seg)
    return tuple(out)

def version_newer(remote: str, local: str) -> bool:
    """remote 是否比 local 新；解析不了时退化为字符串不同即算新。"""
    try:
        return _vkey(remote) > _vkey(local)
    except Exception:
        return str(remote) != str(local)

def check_sync(timeout: float = 10) -> dict:
    """拉取更新源并比对版本（联网，建议放后台线程跑）。永不抛异常。"""
    try:
        import version
        local = version.APP_VERSION
    except Exception:
        local = ""
    urls = _source_urls()
    if not urls:
        return {"ok": False, "has_new": False, "meta": None,
                "msg": "未配置更新源：程序目录新建 update.conf，第一行写 GitHub 仓库（如 yourname/biliwav），或直接写 JSON 直链"}
    meta, err = None, ""
    for u in urls:
        try:
            req = urllib.request.Request(u, headers={"User-Agent": "BiliWav"})
            with urllib.request.urlopen(req, timeout=timeout) as r:
                meta = json.loads(r.read().decode("utf-8"))
            break
        except Exception as e:
            err = repr(e)
    if not isinstance(meta, dict):
        return {"ok": False, "has_new": False, "meta": None,
                "msg": "更新源拉取失败：%s" % err[:160]}
    rv = str(meta.get("version", "")).strip()
    if not rv:
        return {"ok": False, "has_new": False, "meta": meta,
                "msg": "更新源里没有 version 字段（源配置有误）"}
    notes = [str(x) for x in (meta.get("notes") or []) if str(x).strip()]
    return {"ok": True, "meta": meta, "notes": notes, "local": local,
            "has_new": version_newer(rv, local) if local else True,
            "msg": "最新 %s · 本机 %s" % (rv, local or "未知")}

def sha256_of(path) -> str:
    import hashlib
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for b in iter(lambda: f.read(1 << 20), b""):
            h.update(b)
    return h.hexdigest()

def download_zip(url: str, dest, progress=None, timeout: float = 60) -> Path:
    """分块下载（带 Content-Length 进度），直连失败自动换镜像前缀。"""
    last_err = None
    for u in (url, MIRROR + url):
        try:
            req = urllib.request.Request(u, headers={"User-Agent": "BiliWav"})
            with urllib.request.urlopen(req, timeout=timeout) as r, open(dest, "wb") as f:
                total = int(r.headers.get("Content-Length", 0) or 0)
                done = 0
                while True:
                    chunk = r.read(1 << 16)
                    if not chunk:
                        break
                    f.write(chunk)
                    done += len(chunk)
                    if progress and total:
                        progress(min(100, done * 100 // total))
            return Path(dest)
        except Exception as e:
            last_err = e
    raise RuntimeError("下载失败：%r" % (last_err,))

def apply_update(zip_path, log=None) -> str:
    """把新包里的程序文件覆盖到本目录（保护名单与运行中引擎除外）。"""
    log = log or (lambda s: None)
    tmp = Path(tempfile.mkdtemp(prefix="biliwav_upd_"))
    try:
        with zipfile.ZipFile(zip_path) as z:
            names = z.namelist()
            z.extractall(tmp)
        src_root = tmp / "bili_py" if any(n.startswith("bili_py/") for n in names) else tmp
        if not (src_root / "main.py").exists():
            raise RuntimeError("包内没有 main.py，不是有效的 BiliWav 包")
        n = 0
        for p in sorted(src_root.rglob("*")):
            if not p.is_file():
                continue
            rel = p.relative_to(src_root)
            parts = rel.parts
            if not parts or parts[0] in PROTECT_DIRS:
                continue
            if parts[0] == "singasr" and len(parts) > 1 and parts[1] == "models":
                continue
            if any(seg == "__pycache__" for seg in parts):
                continue
            if p.suffix.lower() in SKIP_EXT:
                continue
            dst = HERE / rel
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(p, dst)
            n += 1
        return "已更新 %d 个程序文件（数据目录未动）" % n
    finally:
        shutil.rmtree(tmp, ignore_errors=True)

if __name__ == "__main__":
    r = check_sync()
    print(r.get("msg") or r.get("msg"))
    for x in r.get("notes") or []:
        print("·", x)
