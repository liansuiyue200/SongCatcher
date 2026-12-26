#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""convert_core.py · 三个「转格式」按钮共用的转换引擎。

kind:
  audio     音频 → 音频（主界面按钮 5）
  video     视频 → 视频（按钮 6）
  v2a       视频 → 音频（按钮 7）

体验原则（与下载链路一致）：
  · 能零下载就零下载：PCM 容器由系统 Media Foundation 解 PCM + 标准库写头；
    M4A 同源直接复制；只有需要编码器/重封装时才用本机 ffmpeg.exe
  · 进度用 ffmpeg -progress pipe:1 的 out_time_us 回投，不刷英文噪音
  · 取消是真取消：terminate 进程、删 .part 临时文件，不留下半个坏文件
  · 失败一律中文原因 + 可走的退路，不抛英文堆栈给界面
"""
import os
import re
import shutil
import subprocess
import threading
import time
from pathlib import Path

import config as CFG
import pcm_containers as PC
import mf_wav as MF
import ffmpeg_bootstrap as FB
import naming as NM

AUDIO_FORMATS = list(CFG.FORMATS.keys())
# 视频容器：先试无损重封装（copy），容器不支持该编码时自动回退重编码
VIDEO_FORMATS = {
    "MP4":  (".mp4",  ["-c", "copy"]),
    "MKV":  (".mkv",  ["-c", "copy"]),
    "MOV":  (".mov",  ["-c", "copy"]),
    "AVI":  (".avi",  ["-c:v", "mpeg4", "-c:a", "mp3"]),
    "WebM": (".webm", ["-c:v", "libvpx-vp9", "-c:a", "libopus"]),
    "FLV":  (".flv",  ["-c", "copy"]),
    "TS":   (".ts",   ["-c", "copy"]),
    "WMV":  (".wmv",  ["-c:v", "wmv2", "-c:a", "wmav2"]),
    "MPG":  (".mpg",  ["-c:v", "mpeg2video", "-c:a", "mp2"]),
}
VIDEO_EXTS = {".mp4", ".mkv", ".mov", ".avi", ".webm", ".flv", ".ts",
              ".wmv", ".mpg", ".mpeg", ".m4v", ".3gp"}
AUDIO_EXTS = {".wav", ".m4a", ".mp3", ".flac", ".aac", ".ogg", ".opus",
              ".wma", ".aiff", ".aifc", ".au", ".pcm", ".alac.m4a",
              ".ac3", ".wv", ".mp2"}

FF_MAX_SECONDS = 1800     # 单次转码整体上限：400MB级大文件慢机也能转完
FALLBACK_VIDEO = ["-c:v", "libx264", "-preset", "veryfast", "-crf", "23",
                  "-c:a", "aac", "-b:a", "192k"]


def accept_exts(kind):
    return VIDEO_EXTS if kind in ("video", "v2a") else AUDIO_EXTS


def formats_of(kind):
    return list(VIDEO_FORMATS) if kind == "video" else AUDIO_FORMATS


def ext_of(kind, fmt):
    if kind == "video":
        return VIDEO_FORMATS[fmt][0]
    return "." + CFG.FORMATS[fmt][0]


def needs_component(kind, fmt, src):
    """这个组合要不要本机 ffmpeg.exe。"""
    if kind == "video":
        return True
    if CFG.local_pcm_ext(fmt):
        return False            # 系统解码 + 标准库写容器头
    if fmt == "M4A":
        return src.suffix.lower() not in (".m4a", ".mp4", ".alac.m4a")
    return True


def duration_hint(src):
    """从 ffmpeg -i 的 stderr 里取 Duration（秒）；取不到返回 0，进度条退化为不确定。"""
    ff = FB.find_ffmpeg() or ""
    if not ff or not os.path.isfile(ff):
        return 0
    try:
        p = subprocess.run([ff, "-hide_banner", "-i", str(src)],
                           stdout=subprocess.DEVNULL,
                           stderr=subprocess.PIPE, timeout=25)
        m = re.search(rb"Duration:\s*(\d+):(\d+):(\d+\.?\d*)", p.stderr)
        if m:
            return int(m.group(1)) * 3600 + int(m.group(2)) * 60 + float(m.group(3))
    except Exception:
        pass
    return 0


def _run_ff(ff, args, log, cancel, total, on_progress):
    """跑一次 ffmpeg：-progress 回投进度；cancel 到就 terminate。返回 (ok, 中文原因)。"""
    cmd = [ff, "-hide_banner", "-loglevel", "error", "-y",
           "-progress", "pipe:1", "-nostats"] + args
    try:
        proc = subprocess.Popen(cmd, stdout=subprocess.PIPE,
                                stderr=subprocess.PIPE, text=True,
                                errors="replace", bufsize=1)
    except Exception as exc:
        return False, "转码程序起不来：%s" % str(exc)[:120]
    import queue as _q
    err = []
    lines = _q.Queue(maxsize=2000)
    def tail_err():
        try:
            for line in proc.stderr:
                if len(err) < 12:
                    err.append(line.strip())
        except Exception:
            pass
    def tail_out():
        try:
            for line in proc.stdout:
                try: lines.put_nowait(line)
                except _q.Full: pass
        except Exception:
            pass
    threading.Thread(target=tail_err, daemon=True).start()
    threading.Thread(target=tail_out, daemon=True).start()
    cur = [0.0]

    def drain():
        # 只解析有界的进度行，不让超长输出把内存撑起来
        for _ in range(400):
            try: line = lines.get_nowait()
            except _q.Empty: return
            line = line.strip()
            if line.startswith("out_time_us=") or line.startswith("out_time_ms="):
                try:
                    v = float(line.split("=", 1)[1])
                    # ★ ffmpeg -progress 的 out_time_ms 实际也是微秒（历史遗留，
                    #   与 out_time_us 同值，官方文档写 microseconds）。
                    #   按毫秒换算会把进度放大 1000 倍：一转码进度条就冲到
                    #   99.5% 然后"卡住"（cur[0] 只增不减再也回不去），
                    #   完成前一秒都像死了。两种 key 统一按微秒换算。
                    sec = v / 1e6
                    cur[0] = max(cur[0], sec)
                    if total > 0:
                        on_progress(min(0.995, cur[0] / total))
                except (ValueError, IndexError):
                    pass

    # ★ 不能直接 `for line in proc.stdout`：ffmpeg 卡住不输出时那会永久阻塞，
    #   cancel 检查也永远轮不到。改成读线程 + 主线程按 deadline 轮询。
    deadline = time.time() + FF_MAX_SECONDS
    rc = None
    try:
        while True:
            if cancel.is_set():
                proc.terminate()
                try: proc.wait(timeout=5)
                except Exception:
                    try: proc.kill()
                    except Exception: pass
                return False, "已取消"
            if time.time() > deadline:
                try: proc.kill()
                except Exception: pass
                return False, ("单次转换超过 %d 秒已自动停下；文件太长可分段处理，"
                               "或改选 WAV/M4A 等零转码格式" % FF_MAX_SECONDS)
            drain()
            rc = proc.poll()
            if rc is not None:
                drain()
                break
            time.sleep(0.05)
        if rc is None:
            rc = proc.wait(timeout=10)
    except Exception as exc:
        try: proc.kill()
        except Exception: pass
        return False, "转码中断：%s" % str(exc)[:120]
    if cancel.is_set():
        return False, "已取消"
    if rc != 0:
        why = "；".join(x for x in err if x)[:600]
        if not why:
            why = "ffmpeg 没报具体原因（容器或编码可能不兼容）"
        return False, "转码没成功：%s（完整报错看程序目录 log/convert_errors.log）" % why
    on_progress(1.0)
    return True, ""


def _dump_convert_error(src, fmt, kind, exc):
    """转换失败详情落盘：界面只显示一行，完整现场写日志文件供排查。"""
    try:
        d = FB.app_dir() / "log"
        d.mkdir(parents=True, exist_ok=True)
        stamp = time.strftime("%Y-%m-%d %H:%M:%S")
        line = "[%s] 文件：%s\n  目标格式：%s（%s）\n  错误：%s\n\n" % (
            stamp, src, fmt, kind, str(exc))
        with open(d / "convert_errors.log", "a", encoding="utf-8") as fh:
            fh.write(line)
    except Exception:
        pass


def convert_one(src, fmt, kind, log, cancel=None, ff="", on_progress=None):
    """转一个文件，成功返回 (Path, 中文说明)。

    ★ 失败/取消一律清掉本次的临时产物：反复"开始→取消"不会在下载目录
    堆一堆 .转换中 / .中间.wav 的半成品。box 由实现回填本次用到的路径，
    只清自己的，不误删别的并发转换。
    """
    box = {}
    try:
        return _convert_one_impl(src, fmt, kind, log, cancel, ff, on_progress, box)
    except BaseException as exc:
        _dump_convert_error(src, fmt, kind, exc)
        if cancel is not None and cancel.is_set():
            time.sleep(0.15)   # 等 ffmpeg 子进程把最后一点写完再删
        for key in ("tmp", "mid"):
            q = box.get(key)
            if q is not None:
                try: Path(q).unlink(missing_ok=True)
                except Exception: pass
        raise


def _convert_one_impl(src, fmt, kind, log, cancel=None, ff="", on_progress=None,
                      box=None):
    """convert_one 的实现体；所有异常在这里收敛成中文。"""
    cancel = cancel or threading.Event()
    on_progress = on_progress or (lambda _r: None)
    src = Path(src)
    if not src.is_file():
        raise RuntimeError("源文件不存在：%s" % src.name)
    if cancel.is_set():
        raise RuntimeError("已取消")
    stem = NM.safe_name(src.stem)
    ext = ext_of(kind, fmt)
    out = NM.out_dir("转换")
    final = out / (stem + ext)
    # 输出目录里已有同名成品、且不是源文件本身：自动加 (2)(3)，绝不覆盖
    if final.exists() and final.resolve() != src.resolve():
        i = 2
        while (out / ("%s(%d)%s" % (stem, i, ext))).exists():
            i += 1
        final = out / ("%s(%d)%s" % (stem, i, ext))
        stem = final.stem
    tmp = out / (stem + ".转换中" + ext)
    tmp.unlink(missing_ok=True)
    if box is not None: box["tmp"] = tmp
    ff = ff or FB.find_ffmpeg() or ""
    if ff and not os.path.isfile(ff):
        ff = ""
    on_progress(0.0)

    def finish_check():
        if not tmp.is_file() or tmp.stat().st_size <= 0:
            tmp.unlink(missing_ok=True)
            raise RuntimeError("没生成有效文件（源可能没有对应音轨/视频流，或格式不兼容）")
        if cancel.is_set():
            tmp.unlink(missing_ok=True)
            raise RuntimeError("已取消")
        os.replace(tmp, final)
        return final

    # ① 零下载：PCM 容器（系统解码 + 标准库写头）
    if kind in ("audio", "v2a") and CFG.local_pcm_ext(fmt):
        if cancel.is_set():
            raise RuntimeError("已取消")
        wav = tmp if fmt == "WAV" else out / (stem + ".中间.wav")
        if box is not None and fmt != "WAV": box["mid"] = wav
        # ①a 系统解码器优先；失败不直接放弃，交给 ①b 本机 ffmpeg 兜底。
        #    原来 `except RuntimeError: raise` 会在 MF 一失败就整个抛出去，
        #    明明机器上有 ffmpeg.exe 也用不上（真机 WAV 转码失败即此）。
        reason = ""
        via_ff = False
        if MF.available():
            try:
                MF.to_wav(src, wav, log)
            except Exception as exc:
                reason = str(exc)[:140]
                wav.unlink(missing_ok=True)
        else:
            reason = "本机没有系统解码器（需 Windows 7+）"

        if reason and ff:
            ok, why = _run_ff(ff, ["-i", str(src), "-vn", "-ar", str(CFG.RATE),
                                   "-ac", "2", "-c:a", "pcm_s16le",
                                   "-f", "wav", str(wav)], log, cancel,
                             duration_hint(src), on_progress)
            if ok and wav.is_file() and wav.stat().st_size > 44:
                reason = ""
                via_ff = True
            else:
                reason = "系统解码没成（%s）；本机 ffmpeg 也没转出来（%s）" % (
                    reason, str(why)[:100])
                wav.unlink(missing_ok=True)
        if reason:
            raise RuntimeError("%s；可改用 M4A 直存或点「装转码组件」" % reason[:220])
        if fmt != "WAV":
            try:
                PC.convert(wav, fmt, tmp)
                wav.unlink(missing_ok=True)
            except Exception as exc:
                raise RuntimeError("写 %s 容器没成：%s" % (fmt, str(exc)[:120]))
        p = finish_check()
        if via_ff:
            return p, "本机 ffmpeg.exe 解码成 PCM 后写容器（未联网下载组件）"
        return p, "本地系统解码生成 PCM 容器（零下载组件）"

    # ② 同源 M4A 直接复制（不重编码、不损音质）
    if kind == "audio" and fmt == "M4A" and src.suffix.lower() in (".m4a", ".alac.m4a"):
        shutil.copyfile(src, tmp)
        p = finish_check()
        return p, "本来就是 M4A 原始音轨，直接复制（零重编码）"

    # ③ 其余都要本机 ffmpeg
    if not ff:
        raise RuntimeError("这个格式需要本机 ffmpeg.exe；组件可点「装转码组件」按需安装，"
                           "或改用 WAV / AIFF / M4A 等零下载格式")
    total = duration_hint(src)
    if kind == "video":
        args = ["-i", str(src)] + list(VIDEO_FORMATS[fmt][1]) + [str(tmp)]
        ok, why = _run_ff(ff, args, log, cancel, total, on_progress)
        if not ok and "copy" in VIDEO_FORMATS[fmt][1] and not cancel.is_set():
            tmp.unlink(missing_ok=True)
            log("    容器直接重封装不行，改成兼容重编码再试一次")
            args = ["-i", str(src)] + FALLBACK_VIDEO + [str(tmp)]
            ok, why = _run_ff(ff, args, log, cancel, total, on_progress)
        if not ok:
            raise RuntimeError(why)
    elif kind == "v2a" and fmt == "M4A":
        # 视频里通常是 AAC：无损抽出音轨，不重编码
        ok, why = _run_ff(ff, ["-i", str(src), "-vn", "-c:a", "copy", str(tmp)],
                          log, cancel, total, on_progress)
        if not ok and not cancel.is_set():
            tmp.unlink(missing_ok=True)
            ok, why = _run_ff(ff, ["-i", str(src), "-vn", "-c:a", "aac",
                                   "-b:a", "256k", str(tmp)],
                              log, cancel, total, on_progress)
        if not ok:
            raise RuntimeError(why)
    else:
        spec = CFG.FORMATS.get(fmt)
        if not spec:
            raise RuntimeError("不认识的格式：%s" % fmt)
        args = ["-i", str(src), "-vn"] + list(spec[1] or []) + [str(tmp)]
        ok, why = _run_ff(ff, args, log, cancel, total, on_progress)
        if not ok:
            raise RuntimeError(why)
    p = finish_check()
    return p, "由本机 ffmpeg.exe 转换（未联网下载任何组件）"


def summary():
    return "音频 %d 种 / 视频 %d 种；零下载组 %s" % (
        len(AUDIO_FORMATS), len(VIDEO_FORMATS),
        "、".join(k for k in AUDIO_FORMATS if CFG.is_raw(k) or CFG.local_pcm_ext(k)))
