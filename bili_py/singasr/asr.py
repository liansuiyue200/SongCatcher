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
import re
import shutil
import subprocess
import sys
import urllib.request
import zipfile
from pathlib import Path

from . import engine

# --- BiliWav 保留段：Linux 引擎库路径注入（隔壁仓库版没有，arm64 内置包必需） ---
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
    """ffmpeg 定位：PATH → 引擎 bin/ → 报告缺失。"""
    w = shutil.which("ffmpeg")
    if w:
        return Path(w)
    cand = engine.BIN_DIR / ("ffmpeg.exe" if engine._is_windows() else "ffmpeg")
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


def _extract_lang(stderr: str) -> str | None:
    """whisper stderr → 检测到的语言码（'zh'/'en'/'ja'...）。"""
    m = re.search(r"auto-detected language:\s*(\S+?)\s*\(p", stderr)
    return m.group(1) if m else None


def transcribe(src: str | Path, model: str = engine.DEFAULT_MODEL,
               lang: str = "auto", want_srt: bool = True, want_txt: bool = True,
               want_lrc: bool = True, keep_wav: bool = False, timeout: int = 3600,
               log=None) -> dict | None:
    """转写主流程。返回 None=失败（原因打印）；否则：
    {"text": 全文, "srt": Path|None, "txt": Path|None, "lrc": Path|None,
     "lang": 检测到的语言码|None,   # lang="auto" 时 whisper 自动检测（本版支持常用语种，较早期版本减少；更多语种待后续更新恢复）
     "segments": [{"start": 秒, "end": 秒, "text": str}, ...]}
    说明：lrc = 音乐播放器歌词文件（[mm:ss.xx]逐行，与音频同名同目录即可被
         主流播放器自动加载）；txt = 纯歌词；srt = 视频字幕。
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
    if want_lrc:
        cmd.append("-olrc")
    cmd += ["-of", str(of), "-pp",
            "-bs", "1"]            # 贪心解码：beam search 在 arm64 手机 CPU 上慢 10 倍+
    # 线程数不覆盖：whisper 默认值在这台 arm64 上最快（实测 -t 6 超配反而慢 2 倍）
    log("  转写中（%s 模型，语言=%s）…" % (model, lang))
    try:
        r = subprocess.run(cmd, capture_output=True, text=True,
                           timeout=timeout, cwd=str(work))
    except subprocess.TimeoutExpired:
        log("✗ 转写超时（%ds），可加大 --timeout 或换 tiny 模型" % timeout)
        _cleanup(wav, keep_wav)
        return None
    detected = _extract_lang(r.stderr or "")
    _cleanup(wav, keep_wav)
    srt_p = of.with_suffix(".srt") if want_srt else None
    txt_p = of.with_suffix(".txt") if want_txt else None
    lrc_p = of.with_suffix(".lrc") if want_lrc else None
    text = txt_p.read_text(encoding="utf-8", errors="replace").strip() if txt_p and txt_p.exists() else ""
    if (not text and not (srt_p and srt_p.exists())
            and not (lrc_p and lrc_p.exists())):
        log("✗ 转写无输出：%s" % (r.stderr or "").strip()[:200])
        return None
    segs = _parse_srt(srt_p) if srt_p and srt_p.exists() else []
    if not segs and lrc_p and lrc_p.exists():
        segs = _parse_lrc(lrc_p)
    return {"text": text, "srt": srt_p, "txt": txt_p, "lrc": lrc_p,
            "lang": detected, "segments": segs}


def detect_language(src: str | Path, model: str = engine.DEFAULT_MODEL,
                    timeout: int = 300, log=None) -> str | None:
    """检测音频语言（秒级）。返回 whisper 语言码（'zh'/'en'/'ja'...），失败 None。"""
    log = log or print
    src = Path(src)
    exe = engine.ensure_engine()
    mpath = engine.ensure_model(model)
    if not (exe and mpath and src.exists()):
        return None
    wav = to_wav16k(src, src.parent)
    if not wav:
        return None
    try:
        r = subprocess.run([str(exe), "-m", str(mpath), "-f", str(wav),
                            "-l", "auto", "-dl"],
                           capture_output=True, text=True,
                           timeout=timeout, cwd=str(src.parent))
        m = re.search(r"auto-detected language:\s*(\S+?)\s*\(p", r.stderr or "")
        return m.group(1) if m else None
    except Exception:
        return None
    finally:
        _cleanup(wav, False)


def _slice_audio(src: Path, ffmpeg: Path, work: Path, seconds: int):
    """把音频切成 N 秒的小段 wav（用 ffmpeg segment，静音处可能不齐但歌词场景够用）。"""
    import math
    probe = subprocess.run(
        [str(ffmpeg), "-i", str(src), "-f", "null", "-"],
        capture_output=True, text=True, timeout=120)
    m = re.search(r"Duration:\s*(\d+):(\d+):(\d+\.?\d*)", probe.stderr or "")
    if not m:
        return None
    dur = int(m.group(1)) * 3600 + int(m.group(2)) * 60 + float(m.group(3))
    n = max(1, math.ceil(dur / seconds))
    chunks = []
    for i in range(n):
        p = work / ("_chunk%03d.wav" % i)
        cmd = [str(ffmpeg), "-y", "-ss", str(i * seconds), "-t", str(seconds),
               "-i", str(src), "-ac", "1", "-ar", "16000", str(p)]
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=120)
        if p.exists() and p.stat().st_size > 1000:
            chunks.append(p)
    return (chunks, dur) if chunks else None


def transcribe_stream(src: str | Path, model: str = engine.DEFAULT_MODEL,
                      lang: str = "auto", chunk_sec: int = 30, on_chunk=None,
                      timeout: int = 3600, log=None) -> dict | None:
    """「时时输出」形态：长音频切片流水线，转完一段吐一段。
    on_chunk(i, total, segs) 回调：每段完成即触发（做 UI 实时刷新用）。
    返回与 transcribe() 同构的结果（segments 跨全片）。"""
    log = log or print
    src = Path(src)
    if not src.exists():
        log("✗ 文件不存在：%s" % src)
        return None
    exe = engine.ensure_engine()
    mpath = engine.ensure_model(model)
    if not (exe and mpath):
        log("✗ 引擎/模型不可用")
        return None
    ff = ensure_ffmpeg()
    if not ff:
        return None
    work = src.parent
    chunks, dur = _slice_audio(src, ff, work, chunk_sec)
    log("  共 %d 段（每段 %ds，总长 %.0fs）——先听完先出字" % (len(chunks), chunk_sec, dur))
    all_segs, texts = [], []
    detected_lang = None
    for i, c in enumerate(chunks):
        of = work / c.stem
        # 不加 -np：stderr 里的 auto-detected language 行要用来报语言
        cmd = [str(exe), "-m", str(mpath), "-f", str(c), "-l", lang,
               "-osrt", "-of", str(of), "-bs", "1"]
        try:
            r = subprocess.run(cmd, capture_output=True, text=True,
                               timeout=timeout, cwd=str(work))
        except subprocess.TimeoutExpired:
            log("  ⚠ 第 %d 段超时跳过" % (i + 1))
            continue
        if lang == "auto" and detected_lang is None:
            detected_lang = _extract_lang(r.stderr or "")  # 取第一段检测结果（最 representative）
        srt_p = of.with_suffix(".srt")
        segs = _parse_srt(srt_p) if srt_p.exists() else []
        # 时间轴平移回全片坐标
        for s in segs:
            s["start"] += i * chunk_sec
            s["end"] += i * chunk_sec
        all_segs.extend(segs)
        texts.append(" ".join(s["text"] for s in segs))
        log("  [%d/%d] +%d 句：%s" % (i + 1, len(chunks), len(segs),
                                       (" ".join(s["text"] for s in segs))[:40]))
        if on_chunk:
            try:
                on_chunk(i, len(chunks), segs)
            except Exception:
                pass
    for c in chunks:
        try:
            c.unlink()
        except Exception:
            pass
    if not all_segs:
        log("✗ 全部片段无输出")
        return None
    # 流水线结束：落 LRC（播放器歌词）+ TXT（纯歌词）双文件
    lrc_p = src.with_suffix(".lrc")
    txt_p = src.with_suffix(".txt")
    try:
        lrc_p.write_text(_segs_to_lrc(all_segs), encoding="utf-8")
        txt_p.write_text("\n".join(s["text"] for s in all_segs if s["text"]),
                         encoding="utf-8")
        log("  LRC: %s" % lrc_p)
        log("  TXT: %s" % txt_p)
    except Exception as e:
        log("  ⚠ 歌词文件写出失败：%r" % (e,))
        lrc_p = txt_p = None
    return {"text": "\n".join(t for t in texts if t.strip()),
            "srt": None, "txt": txt_p, "lrc": lrc_p, "lang": detected_lang,
            "segments": all_segs}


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


def _parse_lrc(p: Path) -> list:
    """LRC → [{start,end,text}]（秒为浮点）。用于无 srt 时的 segments 兜底。"""
    segs = []
    for raw in p.read_text(encoding="utf-8", errors="replace").splitlines():
        m = re.match(r"\[(\d+):(\d+(?:\.\d+)?)\](.*)", raw.strip())
        if m:
            start = int(m.group(1)) * 60 + float(m.group(2))
            text = m.group(3).strip()
            if text:
                segs.append({"start": start, "end": start, "text": text})
    for i in range(len(segs) - 1):          # 用下一行起点补 end
        segs[i]["end"] = segs[i + 1]["start"]
    if segs:
        segs[-1]["end"] = segs[-1]["start"] + 3.0
    return segs


def _segs_to_lrc(segs: list) -> str:
    """segments → LRC 文本（[mm:ss.xx]歌词），主流音乐播放器通用。"""
    lines = ["[ti:singasr 自动转写]"]
    for s in segs:
        t = s["start"]
        lines.append("[%02d:%05.2f]%s" % (int(t // 60), t % 60, (s["text"] or "").strip()))
    return "\n".join(lines) + "\n"

# ---------------------------------------------------------------- CLI
def main(argv=None) -> int:
    ap = argparse.ArgumentParser(
        description="singasr · 音频唱词/语音转文字（whisper.cpp 引擎）")
    ap.add_argument("files", nargs="*", help="音频/视频文件（可多个）")
    ap.add_argument("--model", default=engine.DEFAULT_MODEL,
                    choices=list(engine.MODEL_SIZES),
                    help="模型：tiny最快/base均衡/small最准（默认 base）")
    ap.add_argument("--lang", default="auto",
                    help="语言代码（auto=自动检测；本版语种较早期版本减少，更多语种待后续更新恢复；默认 auto）")
    ap.add_argument("--txt", action="store_true", help="只要纯文本（不生成 srt）")
    ap.add_argument("--no-lrc", action="store_true",
                    help="不生成 LRC 歌词文件（默认生成，音乐播放器通用）")
    ap.add_argument("--stream", action="store_true",
                    help="流水线模式：切片转写，转完一段吐一段（长音频先用）")
    ap.add_argument("--chunk", type=int, default=30,
                    help="流水线模式每段秒数（默认 30）")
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
        if args.stream:
            r = transcribe_stream(f, model=args.model, lang=args.lang,
                                  chunk_sec=args.chunk, timeout=args.timeout)
        else:
            r = transcribe(f, model=args.model, lang=args.lang,
                           want_srt=not args.txt, want_txt=True,
                           want_lrc=not args.no_lrc,
                           timeout=args.timeout)
        if r is None:
            bad += 1
            continue
        if r.get("lang"):
            print("  语言: %s（自动检测）" % r["lang"])
        print("  ── 唱词/文本预览 ──")
        print((r["text"] or "(空)")[:400])
        if r.get("lrc"):
            print("  LRC: %s" % r["lrc"])
        if r.get("txt"):
            print("  TXT: %s" % r["txt"])
        if r.get("srt"):
            print("  SRT: %s" % r["srt"])
        if r.get("segments"):
            print("  segments: %d 句" % len(r["segments"]))
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())