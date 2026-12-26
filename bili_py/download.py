#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""download.py · 多 CDN 直存、停滞检测、本地 PCM 解码与格式封装。

零下载组（M4A/WAV/AIFF/AIFC/AU/PCM）不碰 ffmpeg；
其余格式只在**本机已有** ffmpeg.exe 时转本地临时文件，绝不联网自举。
"""
import os
import subprocess
import time
import urllib.parse
import urllib.request
from pathlib import Path

import ffmpeg_bootstrap as FB
import mf_wav as MF
import pcm_containers as PC
from config import (COOKIE_STRING, DEFAULT_FORMAT, FORMATS, NODE_TIMEOUT,
                    PCM_FF_ARGS, STALL_TIMEOUT, UA, is_raw, local_pcm_ext,
                    mode_of, needs_ffmpeg)
from net import bili_audio_urls
from naming import out_dir, safe_name, unique_final

def download_raw(urls: list, final: Path, tmp: Path, bvid: str, log, cancel=None,
                 referer: str = "", prog=None) -> Path:
    """M4A 原始音轨直存：只用标准库，不碰 ffmpeg。

    针对「卡在某阶段永远下不完」做的加固：
      · read 超时 = STALL_TIMEOUT：连接挂起 18 秒没任何字节就抛，判为卡死换节点
      · 每节点独立时限 NODE_TIMEOUT，避免 8 个慢节点 × 180s 看起来像死机
      · Range 断点续传：同一节点中断后从已下字节继续，不从头重来
      · 取消标志 cancel：UI 的「取消本次下载」可立即中止
      · 校验 m4a 的 ftyp 头，防止把 403 错误页当音频存下来
    """
    hdrs = {"User-Agent": UA,
            "Referer": referer or ("https://www.bilibili.com/video/" + bvid)}
    if COOKIE_STRING:
        hdrs["Cookie"] = COOKIE_STRING

    def canceled():
        return bool(cancel and cancel.is_set())

    for i, u in enumerate(urls, 1):
        if canceled():
            raise RuntimeError("已取消本次下载")
        host = urllib.parse.urlsplit(u).netloc
        part = tmp.with_name(tmp.name + ".cdn%d" % i)
        log("    尝试 CDN %d/%d  %s" % (i, len(urls), host))
        node_t0 = time.time()
        for attempt in range(3):
            if canceled():
                raise RuntimeError("已取消本次下载")
            done = part.stat().st_size if part.is_file() else 0
            h = dict(hdrs)
            if done:
                h["Range"] = "bytes=%d-" % done
                log("    断点续传：从 %.1f MB 继续（第 %d 次）" % (done / 1048576.0, attempt + 1))
            try:
                req = urllib.request.Request(u, headers=h)
                # 关键：timeout 就是「无数据」超时，read 阻塞超过它就抛，
                # 不会一直挂在某个 CDN 上
                with urllib.request.urlopen(req, timeout=STALL_TIMEOUT) as r:
                    if done and getattr(r, "status", 200) != 206:
                        done = 0
                        part.unlink(missing_ok=True)
                    mode = "ab" if done else "wb"
                    cr = r.headers.get("Content-Range") or ""
                    total = None
                    if "/" in cr:
                        try:
                            total = int(cr.rsplit("/", 1)[1])
                        except (ValueError, IndexError):
                            pass
                    if total is None:
                        try:
                            cl = int(r.headers.get("Content-Length") or 0)
                            total = (done + cl) if getattr(r, "status", 200) == 206 else (cl or None)
                        except ValueError:
                            pass
                        if prog:
                            try:
                                prog(1.0, final.stat().st_size,
                                     final.stat().st_size)
                            except Exception:
                                pass
                    got, last = done, time.time()
                    with open(part, mode) as fo:
                        while True:
                            if canceled():
                                raise RuntimeError("已取消本次下载")
                            b = r.read(65536)
                            if not b:
                                break
                            fo.write(b)
                            got += len(b)
                            now = time.time()
                            # last 只在真正打印时更新；原来每行都赋值成 now，
                            # 差值恒为 0，进度日志其实一次都不会打出来
                            if now - last >= 4:
                                log("    ↓ %.2f MB%s" % (got / 1048576.0,
                                    (" / %.2f MB" % (total / 1048576.0)) if total else ""))
                                last = now
                            # 进度条回调：未知总大小时退化为 0（UI 自行显示未知态）
                            if prog and total:
                                try:
                                    prog(min(1.0, max(0.0, got / float(total))))
                                except Exception:
                                    pass
                            if time.time() - node_t0 > NODE_TIMEOUT:
                                raise RuntimeError("本节点耗时过长，换下一个 CDN")
                size = part.stat().st_size
                if size <= 0:
                    raise RuntimeError("空文件")
                with open(part, "rb") as fo:
                    head = fo.read(16)
                suf = final.suffix.lower()
                if suf in (".mp3", ".mp2"):
                    # MP3：ID3 标签或 MPEG 帧同步头（FF FB / FF F3 / FF F2）
                    ok = head.startswith(b"ID3") or (
                        len(head) >= 2 and head[0] == 0xFF and (head[1] & 0xE0) == 0xE0)
                elif suf in (".m4a", ".aac", ".alac.m4a", ".mp4"):
                    ok = b"ftyp" in head
                else:
                    ok = len(head) >= 4
                if not ok:
                    raise RuntimeError("拿到的不是音频（可能被 403 拦截或是版权空链）")
                if total and size < total:
                    raise RuntimeError("未下完整（%.1f/%.1f MB），下次从断点续" %
                                       (size / 1048576.0, total / 1048576.0))
                os.replace(part, final)
                return final
            except Exception as exc:
                if canceled():
                    raise RuntimeError("已取消本次下载")
                log("    节点中断：%s" % str(exc)[:90])
                if attempt < 2:
                    continue
        part.unlink(missing_ok=True)
    raise RuntimeError("所有 CDN 都没下完整；可重试、可点「查看直链」用别的下载器下，或稍后再点一次（已下的部分会续传）")


def _decode_worker(src, dst, q):
    """子进程入口：只跑系统解码器。必须放在模块顶层（spawn 要能 import）。"""
    try:
        import mf_wav as _mf
        _mf.to_wav(src, dst)
        q.put(("ok", ""))
    except BaseException as exc:
        q.put(("err", str(exc)[:200]))


def try_local_decode(src, dst, log):
    """返回空串=成功，否则返回中文失败原因。

    系统解码器是 ctypes 直调 COM vtable，万一某个索引/结构体对不上会直接
    段错误（不是 Python 异常）。所以放进独立子进程：崩了也只崩子进程，
    主窗口不会跟着没，后面还能用 ffmpeg 兜底。
    """
    if not MF.available():
        return "本机没有系统解码器（需 Windows 7+）"
    try:
        import multiprocessing as mp
        ctx = mp.get_context("spawn")
        q = ctx.Queue()
        p = ctx.Process(target=_decode_worker, args=(str(src), str(dst), q))
        p.start()
        p.join(120)
        if p.is_alive():
            p.terminate(); p.join(3)
            return "系统解码超时（120 秒）"
        if p.exitcode != 0:
            return "系统解码进程异常退出（code %s）" % p.exitcode
        try:
            status, msg = q.get(timeout=2)
        except Exception:
            return "系统解码没有返回结果"
        return "" if status == "ok" else (msg or "系统解码失败")
    except Exception as exc:
        return "系统解码启动失败：%s" % str(exc)[:100]


def download_encoded(urls, final: Path, tmp: Path, bvid: str, fmt: str,
                     log, cancel=None, ffmpeg: str = "", prog=None) -> Path:
    """所有非直存格式的统一入口：先落本地音轨，再本地编码。

    三级顺序（ffmpeg 只作"本机已有"的兜底，绝不触发官网下载）：
      ① 自研标准库下载器落本地 m4a（停滞检测/断点续传/取消）
      ② 本地 PCM 组（WAV/AIFF/AIFC/AU/PCM）：系统自带解码器出 WAV，
         再用标准库 pcm_containers 封装成目标容器 —— 纯本地、零下载
      ③ 若本机**已经有** ffmpeg.exe，拿它把本地临时 m4a 转成目标格式
         （PCM 组用 PCM_FF_ARGS，其他格式用 FORMATS 里的编码参数）
    全失败才给中文提示并建议 M4A 直存 / 查看直链。
    """
    lp = local_pcm_ext(fmt)
    src = tmp.with_name(tmp.name + ".src.m4a")
    s_tmp = tmp.with_name(tmp.name + ".src.tmp.m4a")
    wav_tmp = tmp.with_name(tmp.name + ".decode.wav")
    # 暂存名必须带目标扩展名：ffmpeg 靠它推断容器（.tmp 会报"找不到合适的输出格式"）
    staged = tmp.with_name(tmp.name + ".out." + FORMATS[fmt][0])
    for p in (src, wav_tmp, staged):
        p.unlink(missing_ok=True)

    # ① 落本地音轨
    download_raw(urls, src, s_tmp, bvid, log, cancel, prog=prog)
    reason = ""
    try:
        # ② 本地 PCM 组：系统解码 + 标准库容器封装
        if lp:
            reason = try_local_decode(src, wav_tmp, log)
            if not reason:
                try:
                    PC.convert(wav_tmp, lp, staged)
                    os.replace(staged, final)
                    return final
                except Exception as exc:
                    reason = "本地容器封装失败：%s" % str(exc)[:100]

        # ③ 本机已有 ffmpeg 兜底（只读本地临时文件，不联网、不弹安装窗）
        ff = ffmpeg or FB.find_ffmpeg() or ""
        if ff:
            args = PCM_FF_ARGS.get(lp) if lp else mode_of(fmt)
            cmd = ([ff, "-hide_banner", "-loglevel", "error", "-y",
                    "-i", str(src), "-vn", "-ac", "2"]
                   + list(args or []) + ["-map_metadata", "-1", str(staged)])
            try:
                r = subprocess.run(cmd, timeout=300,
                                   stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
                if r.returncode == 0 and staged.is_file() and staged.stat().st_size > 0:
                    os.replace(staged, final)
                    return final
                detail = (r.stderr or b"").decode("utf-8", "replace").strip()[:100]
                reason += "；ffmpeg 也失败(code %s) %s" % (r.returncode, detail)
            except Exception as exc:
                reason += "；ffmpeg 异常 %s" % str(exc)[:80]
        else:
            reason += "；本机也没有 ffmpeg.exe"
        raise RuntimeError("%s 没成功：%s；可改用 M4A 或「查看直链」"
                           % (fmt, reason[:220]))
    finally:
        for p in (src, wav_tmp, staged):
            p.unlink(missing_ok=True)


def download_audio(cand: dict, filename: str, fmt: str, log, ffmpeg: str = "",
                   cancel=None, prog=None) -> Path:
    """按命名窗口给出的文件名与格式输出；多 CDN 轮换，失败抛异常。

    filename 不含扩展名；fmt 取 FORMATS 的键（16 种）。
    全程只用标准库 + 系统解码器 / 本机已有 ffmpeg，不再 import yt_dlp。
    """
    bvid = cand["bvid"]
    ext, enc = FORMATS.get(fmt, FORMATS[DEFAULT_FORMAT])
    final = unique_final(out_dir("音乐") / ("%s.%s" % (safe_name(filename), ext)), log)
    tmp = out_dir() / ("%s.tmp.%s" % (safe_name(filename), ext))

    urls = []
    try:
        urls = bili_audio_urls(bvid, cand.get("cid", 0))
        log("    解析到 %d 条不同 CDN 的音轨直链" % len(urls))
    except Exception as exc:
        log("    解析失败：%s" % str(exc)[:150])
    if not urls:
        raise RuntimeError("拿不到音轨直链：可能是 412/登录限制，把浏览器 Cookie 串填进 COOKIE_STRING 后重试")

    # ★ 零依赖降级主路径：M4A 就是原生音轨，原样直存，不需要 ffmpeg / 不下载组件
    if is_raw(fmt):
        return download_raw(urls, final, tmp, bvid, log, cancel, prog=prog)

    # ★ 其余 15 种格式统一走：本地 PCM / 系统解码优先 → 已有 ffmpeg 兜底
    #   不在这里查 ffmpeg：零下载组成功时完全不碰它
    return download_encoded(urls, final, tmp, bvid, fmt, log, cancel,
                            ffmpeg, prog=prog)
