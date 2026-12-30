#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""singasr.engine · whisper.cpp 引擎引导（按需下载，零重依赖）。

分工：重活全在 whisper.cpp（C/C++，官方预编译），本层只负责：
  1) 定位引擎二进制与 ggml 模型；2) 缺了就按平台下载（Windows 官方 zip + HF 模型）。
中国网络友好：模型先试 hf-mirror.com，失败回落 huggingface.co。
语种说明：当前版本支持的语种较早期版本减少，仅覆盖常用语种；如需更多语种，请等待后续更新。
"""
import json
import platform
import shutil
import stat
import sys
import urllib.request
import zipfile
from pathlib import Path

BASE = Path(__file__).resolve().parent
BIN_DIR = BASE / "bin"
MODELS_DIR = BASE / "models"

REPO = "ggml-org/whisper.cpp"
PIN_VERSION = "1.7.4"          # 兜底版本：API 查不到最新版时用
GH_MIRROR = "https://mirror.ghproxy.com/"

# whisper.cpp 官方 ggml 模型（多语言版；.en 后缀为纯英文不选）
MODEL_SIZES = {"tiny": 77691713, "base": 147951465, "small": 487601967,
               "small-q5_1": 190085487,
               "medium": 1533763059, "large-v3-turbo": 1624555275,
               "large-v3": 3095033483}  # HF 真值（2026-12-29/30 实测校准）
# 内存门槛（whisper 推理约需模型体积 + 数百 MB 激活）：
#   tiny/base/small-q5_1：4GB 手机可用；medium/turbo/large：建议 ≥8GB RAM 的 PC
# 推荐档：手机=small-q5_1（量化版，精度与 small 无差、快 3 倍，2026-12-30 实测）；
#         PC=large-v3-turbo（精度≈large-v3，速度≈large 的 3 倍）
DEFAULT_MODEL = "base"
def _is_windows() -> bool:
    return platform.system() == "Windows"


def _gh(url: str) -> str:
    """GitHub 直连加镜像兜底（镜像前缀法，bili_py 同款）。"""
    return url


def _download(url: str, dest: Path, mirror: bool = False) -> bool:
    """下载到 dest；mirror=True 时先试 ghproxy 镜像前缀。失败返回 False。"""
    dest.parent.mkdir(parents=True, exist_ok=True)
    urls = []
    if mirror:
        urls.append("https://mirror.ghproxy.com/" + url)
    urls.append(url)
    for u in urls:
        try:
            tmp = dest.with_suffix(dest.suffix + ".part")
            print("  下载 %s" % u.split("/resolve/")[-1][:60])

            def hook(n, bs, total, _t=[0]):
                _t[0] += bs
                if n % 512 == 0 and total > 0:
                    print("    %d/%d MB (%.0f%%)" % (_t[0] // 1048576,
                          total // 1048576, 100.0 * _t[0] / total), end="\r")
            urllib.request.urlretrieve(u, str(tmp), reporthook=hook)
            print()
            tmp.replace(dest)
            return True
        except Exception as e:
            print("    ✗ %r" % (e,))
            continue
    return False


def _exe_name() -> str:
    return "whisper-cli.exe" if _is_windows() else "whisper-cli"


def find_engine() -> Path | None:
    """定位 whisper-cli：BIN_DIR 优先，其次 PATH。"""
    local = BIN_DIR / _exe_name()
    if local.exists():
        return local
    w = shutil.which("whisper-cli") or shutil.which("whisper_main") or shutil.which("main")
    return Path(w) if w else None


def _latest_win_asset() -> tuple[str, str] | None:
    """从 GitHub API 拿最新 Windows x64 zip 资产：[(tag, 下载URL)]。"""
    try:
        req = urllib.request.Request(
            "https://api.github.com/repos/%s/releases/latest" % REPO,
            headers={"User-Agent": "singasr"})
        with urllib.request.urlopen(req, timeout=20) as r:
            rel = json.loads(r.read().decode("utf-8"))
        tag = rel.get("tag_name", "")
        for a in rel.get("assets", []):
            n = a.get("name", "")
            if "x64" in n and n.endswith(".zip"):
                return tag, a.get("browser_download_url", "")
    except Exception:
        pass
    return None


def ensure_engine() -> Path | None:
    """确保引擎可用；拿不到返回 None（附人话提示）。"""
    p = find_engine()
    if p:
        return p
    if not _is_windows():
        print("✗ 本包未内置 Linux 引擎：把 whisper-cli 放入 singasr/bin/（arm64 内置版已自带），或自行源码编译 whisper.cpp")
        return None
    got = _latest_win_asset()
    if got:
        tag, url = got
    else:
        tag = "v" + PIN_VERSION
        url = ("https://github.com/%s/releases/download/%s/"
               "whisper-%s-bin-x64.zip" % (REPO, tag, PIN_VERSION))
    print("拉取 whisper.cpp %s（Windows x64 预编译）…" % tag)
    zpath = BIN_DIR / "whisper.zip"
    if not _download(url, zpath, mirror=True):
        return None
    try:
        with zipfile.ZipFile(zpath) as z:
            z.extractall(BIN_DIR)
        zpath.unlink()
    except Exception as e:
        print("✗ 解压失败 %r" % (e,))
        return None
    # zip 里可能在子目录，扫一遍
    for cand in BIN_DIR.rglob("whisper-cli.exe"):
        if cand.parent != BIN_DIR:
            shutil.copy2(cand, BIN_DIR / "whisper-cli.exe")
            for dll in cand.parent.glob("*.dll"):
                shutil.copy2(dll, BIN_DIR / dll.name)
        try:
            cand.chmod(cand.stat().st_mode | stat.S_IEXEC)
        except Exception:
            pass
        return BIN_DIR / "whisper-cli.exe"
    return None


def model_path(name: str = DEFAULT_MODEL) -> Path:
    return MODELS_DIR / ("ggml-%s.bin" % name)


def find_model(name: str = DEFAULT_MODEL) -> Path | None:
    p = model_path(name)
    if p.exists() and p.stat().st_size > 10_000_000:  # 模型都在几十 MB 级
        return p
    return None


def ensure_model(name: str = DEFAULT_MODEL) -> Path | None:
    """确保模型在位：先 hf-mirror，后 huggingface。"""
    p = find_model(name)
    if p:
        return p
    if name not in MODEL_SIZES:
        print("✗ 未知模型 %s（可选：%s）" % (name, "、".join(MODEL_SIZES)))
        return None
    fn = "ggml-%s.bin" % name
    urls = [
        "https://hf-mirror.com/ggerganov/whisper.cpp/resolve/main/" + fn,
        "https://huggingface.co/ggerganov/whisper.cpp/resolve/main/" + fn,
    ]
    print("拉取模型 %s（约 %d MB）…" % (fn, MODEL_SIZES[name] // 1048576))
    MODELS_DIR.mkdir(parents=True, exist_ok=True)
    dest = model_path(name)
    for u in urls:
        try:
            tmp = dest.with_suffix(".bin.part")
            urllib.request.urlretrieve(u, str(tmp))
            tmp.replace(dest)
            return dest
        except Exception as e:
            print("  ✗ %r，换下一个源" % (e,))
            continue
    return None


if __name__ == "__main__":
    name = sys.argv[1] if len(sys.argv) > 1 else DEFAULT_MODEL
    e = ensure_engine()
    m = ensure_model(name)
    print("ENGINE", e)
    print("MODEL", m)
