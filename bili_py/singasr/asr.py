#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""singasr.asr · 音频唱词/语音转文字主入口。

用法（库）：
    from singasr import asr
    r = asr.transcribe("song.mp3")            # 自动引导引擎+模型，返回 dict
    r["text"]   -> 全文
    r["srt"]    -> SRT 字幕路径（带时间戳）
    r["segments"] -> [{start,end,text}, ...]

用法（命令行）：
    python -m singasr.asr 某视频.mp4
    python -m singasr.asr 某音频.m4a --model small --srt --txt
    python -m singasr.asr --setup tiny          # 只装引擎+模型，不转写

音频都先经 ffmpeg 抽成 16kHz 单声道 wav 再喂 whisper（歌词场景比视频原轨准）。
"""
import argparse
import json
import os
import shutil
import subprocess
import sys
import urllib.request
import zipfile
from pathlib import Path

from . import engine


def _ensure_linux_libs():
    """Linux（arm64 内置版）：启动引擎前把包内 bin/ 挂进 LD_LIBRARY_PATH。

    whisper-cli 二进制可能带构建机的 RUNPATH（如 /tmp/...），用户机上不存在
    会导致 .so 加载失败；LD_LIBRARY_PATH 优先级高于 RUNPATH，故导入本模块时
    统一注入，对 Windows / 纯源码编译用户均无害。
    """
    if sys.platform.startswith("linux"):
        os.environ["LD_LIBRARY_PATH"] = str(engine.BIN_DIR) + ":" + \
            os.environ.get("LD_LIBRARY_PATH", "")


_ensure_linux_libs()

TMP_WAV = "singasr_16k.wav"


# ---------------------------------------------------------------- ffmpeg
def find_ffmpeg() -> Path | None:
    """ffmpeg 定位：PATH → BiliWav 组件目录（复用转码功能已装的）→ 引擎 bin/ → 报告缺失。"""
    w = shutil.which("ffmpeg")
    if w:
        return Path(w)
    for d in (engine.BASE.parent / "BiliWav组件", engine.BIN_DIR):
        cand = d / ("ffmpeg.exe" if engine._is_windows() else "ffmpeg")
        if cand.exists():
            return cand
    return None


def ensure_ffmpeg() -> Path | None:
    """按需拉 ffmpeg（Windows 静态 essentials 包，走 ghproxy 镜像兜底）。"""
    p = find_ffmpeg()
    if p:
        return p
    if not engine._is_windows():
        print("✗ 未找到 ffmpeg：请 apt/brew 安装，或放入 singasr/bin/")
        return None
    print("拉取 ffmpeg（Windows x64 静态版）…")
    url = ("https://github.com/GyanD/codexffmpeg/releases/download/7.1/"
           "ffmpeg-7.1-essentials_build.zip")
    zpath = engine.BIN_DIR / "ffmpeg.zip"
    if not engine._download(url, zpath, mirror=True):
        return None
    try:
        with zipfile.ZipFile(zpath) as z:
            for n in z.namelist():
                if n.endswith(("/ffmpeg.exe", "/ffprobe.exe")):
                    z.extract(n, engine.BIN_DIR)
        zpath.unlink()
        for cand in engine.BIN_DIR.rglob("ffmpeg.exe"):
            shutil.copy2(cand, engine.BIN_DIR / "ffmpeg.exe")
            return engine.BIN_DIR / "ffmpeg.exe"
    except Exception as e:
        print("✗ ffmpeg 解压失败 %r" % (e,))
    return None


# ---------------------------------------------------------------- 核心
def to_wav16k(src: Path, work_dir: Path) -> Path | None:
    """任意音视频 → 16kHz 单声道 pcm wav（whisper 标准输入）。"""
    ff = ensure_ffmpeg()
    if not ff:
        return None
    out = work_dir / TMP_WAV
    cmd = [str(ff), "-y", "-hide_banner", "-loglevel", "error",
           "-i", str(src), "-ar", "16000", "-ac", "1",
           "-c:a", "pcm_s16le", str(out)]
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=600)
        if r.returncode != 0 or not out.exists():
            print("✗ ffmpeg 解码失败：%s" % (r.stderr or "").strip()[:200])
            return None
    except Exception as e:
        print("✗ ffmpeg 异常 %r" % (e,))
        return None
    return out


def transcribe(src: str | Path, model: str = engine.DEFAULT_MODEL,
               lang: str = "zh", want_srt: bool = True, want_txt: bool = True,
               keep_wav: bool = False, timeout: int = 3600,
               log=None) -> dict | None:
    """转写主流程。返回 None=失败（原因打印）；否则：

    {"text": 全文, "srt": Path|None, "txt": Path|None,
     "segments": [{"start": 秒, "end": 秒, "text": str}, ...]}
    """
    log = log or print
    src = Path(src)
    if not src.exists():
        log("✗ 文件不存在：%s" % src)
        return None
    exe = engine.ensure_engine()
    if not exe:
        log("✗ 引擎不可用（见上方提示）")
        return None
    mpath = engine.ensure_model(model)
    if not mpath:
        log("✗ 模型不可用（见上方提示）")
        return None
    work = src.parent
    wav = to_wav16k(src, work)
    if not wav:
        return None
    of = work / src.stem                      # 输出前缀：与源文件同名
    cmd = [str(exe), "-m", str(mpath), "-f", str(wav), "-l", lang]
    if want_srt:
        cmd.append("-osrt")
    if want_txt:
        cmd.append("-otxt")
    cmd += ["-of", str(of), "-pp",
            "-bs", "1"]            # 贪心解码：beam search 在 arm64 手机 CPU 上慢 10 倍+
    # 线程数不覆盖：whisper 默认值在这台 arm64 上最快（实测 -t 6 超配反而慢 2 倍）
    log("  转写中（%s 模型，贪心解码；中文歌词可能带繁体/同音字，属正常）…" % model)
    try:
        r = subprocess.run(cmd, capture_output=True, text=True,
                           timeout=timeout, cwd=str(work))
    except subprocess.TimeoutExpired:
        log("✗ 转写超时（%ds），可加大 --timeout 或换 tiny 模型" % timeout)
        _cleanup(wav, keep_wav)
        return None
    _cleanup(wav, keep_wav)
    srt_p = of.with_suffix(".srt") if want_srt else None
    txt_p = of.with_suffix(".txt") if want_txt else None
    text = txt_p.read_text(encoding="utf-8", errors="replace").strip() if txt_p and txt_p.exists() else ""
    if not text and not (srt_p and srt_p.exists()):
        log("✗ 转写无输出：%s" % (r.stderr or "").strip()[:200])
        return None
    segs = _parse_srt(srt_p) if srt_p and srt_p.exists() else []
    return {"text": text, "srt": srt_p, "txt": txt_p, "segments": segs}


def _cleanup(wav: Path, keep: bool):
    try:
        if not keep and wav.exists():
            wav.unlink()
    except Exception:
        pass


def _parse_srt(p: Path) -> list:
    """SRT → [{start,end,text}]（秒为浮点）。"""
    def t2s(ts: str) -> float:
        h, m, rest = ts.split(":")
        s, ms = rest.split(",")
        return int(h) * 3600 + int(m) * 60 + int(s) + int(ms) / 1000.0
    segs, cur = [], {}
    for raw in p.read_text(encoding="utf-8", errors="replace").splitlines():
        line = raw.strip()
        if "-->" in line:
            a, b = line.split("-->")
            cur = {"start": t2s(a.strip()), "end": t2s(b.strip()), "text": ""}
        elif line and line.isdigit() is False and cur:
            cur["text"] = (cur["text"] + " " + line).strip()
        elif not line and cur:
            if cur.get("text"):
                segs.append(cur)
            cur = {}
    if cur and cur.get("text"):
        segs.append(cur)
    return segs


# ---------------------------------------------------------------- CLI
def main(argv=None) -> int:
    ap = argparse.ArgumentParser(
        description="singasr · 音频唱词/语音转文字（whisper.cpp 引擎）")
    ap.add_argument("files", nargs="*", help="音频/视频文件（可多个）")
    ap.add_argument("--model", default=engine.DEFAULT_MODEL,
                    choices=list(engine.MODEL_SIZES),
                    help="模型：tiny最快/base均衡/small最准（默认 base）")
    ap.add_argument("--lang", default="zh", help="语言代码（默认 zh）")
    ap.add_argument("--txt", action="store_true", help="只要纯文本（不生成 srt）")
    ap.add_argument("--setup", action="store_true",
                    help="只下载引擎+模型，不转写")
    ap.add_argument("--timeout", type=int, default=3600)
    args = ap.parse_args(argv)

    if args.setup:
        e = engine.ensure_engine()
        m = engine.ensure_model(args.model)
        print("ENGINE:", e)
        print("MODEL:", m)
        return 0 if (e and m) else 2

    if not args.files:
        ap.print_help()
        return 1
    bad = 0
    for f in args.files:
        print("▶ %s" % f)
        r = transcribe(f, model=args.model, lang=args.lang,
                       want_srt=not args.txt, want_txt=True,
                       timeout=args.timeout)
        if r is None:
            bad += 1
            continue
        print("  ── 唱词/文本预览 ──")
        print((r["text"] or "(空)")[:400])
        print("  SRT: %s" % (r["srt"] or "-"))
        print("  TXT: %s" % (r["txt"] or "-"))
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())