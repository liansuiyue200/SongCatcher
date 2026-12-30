#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""preview_player.py · 候选试听：后台准备音轨 + 本地播放后端。

零外网组件：直链解析 → 标准库下载到本地临时 m4a → 系统 Media Foundation
解码成 PCM（本机已有 ffmpeg.exe 时兜底）→ 标准库 wave 读出 PCM 帧。
Windows 上用 winsound 异步播放「从某秒起」的切片实现播放/暂停/拖动，
不装任何第三方库、不触发组件自举、不往输出目录写垃圾。

非 Windows（或本机实在没有解码器）时走 simulated=True：不出声，
进度条由单调时钟驱动，界面交互完全可测，并明确标注是演示进度。
"""
import os
import subprocess
import tempfile
import wave
from pathlib import Path

import download as D
import ffmpeg_bootstrap as FB
import mf_wav as MF
from net import bili_audio_urls

_WINSOUND = None
try:
    import winsound as _WINSOUND           # Windows 标准库，异步 WAV 播放
except Exception:
    pass


def tmp_dir():
    d = Path(tempfile.gettempdir()) / "BiliWav试听"
    d.mkdir(parents=True, exist_ok=True)
    return d


def fmt_t(sec):
    sec = max(0, int(sec or 0))
    return "%02d:%02d" % (sec // 60, sec % 60)


def prepare(cand, done, log=None):
    """后台线程调用：把一个候选变成可试听的 PCM 信息，done(info, err) 回调。

    info: title/up/bvid/total/rate/channels/width/pcm/simulated/note
    """
    say = log or (lambda s: None)
    bv = cand.get("bvid", "")
    d = tmp_dir()
    src, tmp, wavp = d / "p.src.m4a", d / "p.src.tmp.m4a", d / "p.wav"
    for p in (src, tmp, wavp):
        try:
            p.unlink(missing_ok=True)
        except Exception:
            pass
    base = {"title": cand.get("title", ""), "up": cand.get("up", ""),
            "bvid": bv, "total": 0.0, "rate": 44100, "channels": 2,
            "width": 2, "pcm": None, "simulated": True,
            "note": ""}
    try:
        urls = bili_audio_urls(bv, cand.get("cid", 0))
        if not urls:
            raise RuntimeError("拿不到音轨直链（可能是 412/登录限制）")
        # 静默下载：试听不往日志区刷 CDN 过程
        D.download_raw(urls, src, tmp, bv, lambda s: None)
        got = None
        if MF.available():
            try:
                MF.to_wav(src, wavp)
                got = "Windows 系统解码"
            except Exception as e:
                say("    试听解码：系统解码没成功（%s），试本机已有组件" % str(e)[:80])
        if got is None:
            ff = FB.find_ffmpeg() or ""
            if ff:
                r = subprocess.run([ff, "-hide_banner", "-loglevel", "error", "-y",
                                    "-i", str(src), "-vn", "-ac", "2", "-ar", "44100",
                                    "-f", "wav", str(wavp)],
                                   timeout=300, stdout=subprocess.DEVNULL,
                                   stderr=subprocess.PIPE)
                if r.returncode == 0 and wavp.is_file():
                    got = "本机已有组件"
        if got and _WINSOUND:
            with wave.open(str(wavp), "rb") as w:
                rate, ch, width, frames = (w.getframerate(), w.getnchannels(),
                                           w.getsampwidth(), w.getnframes())
                pcm = w.readframes(frames)
            base.update(rate=rate, channels=ch, width=width, pcm=pcm,
                        total=frames / float(rate or 1), simulated=False,
                        note="%s，可直接播放" % got)
        else:
            base["total"] = float(cand.get("duration") or 239)
            # v7.9.2b：不再武断归因"没装组件"——MF/ffmpeg 双失败也可能是音轨源坏了
            # （412/403 风控页、半截文件）。文案只描述事实 + 给下一步，不误导去装组件。
            base["note"] = ("这段音频解码没成功（系统解码与本机组件都失败，可能是"
                            "音轨源问题）；进度条为演示，可直接下载成品或点「查看直链」")
    except Exception as exc:
        base["total"] = float(cand.get("duration") or 239)
        base["note"] = "试听音轨没取到（%s）；进度条为演示，可用「查看直链」" % str(exc)[:90]
    finally:
        for p in (src, tmp, wavp, d / "p.play.wav"):
            try:
                p.unlink(missing_ok=True)
            except Exception:
                pass
    done(base, None)


class AudioBackend:
    """把 PCM 从 offset 秒起播出去；暂停/拖动都靠重写切片实现。

    winsound 只能"播放一个 WAV 文件"，不支持 seek，所以每次起播把
    pcm[offset:] 写成一个临时 WAV 再 SND_ASYNC；停止用 SND_PURGE。
    """
    def __init__(self):
        self.pcm = b""
        self.rate = 44100
        self.channels = 2
        self.width = 2
        self.simulated = True
        self._out = tmp_dir() / "p.play.wav"

    def set_source(self, info):
        self.halt()
        self.simulated = bool(info.get("simulated", True))
        self.rate = int(info.get("rate") or 44100)
        self.channels = int(info.get("channels") or 2)
        self.width = int(info.get("width") or 2)
        self.pcm = info.get("pcm") or b""

    def start(self, offset, speed=1.0):
        """从 offset 秒、按 speed 倍速播出去（调用方负责计时状态）。

        零依赖变速：winsound 按 WAV 头里的 nSamplesPerSec 播放，PCM 数据
        不变、只把头里的采样率乘 speed → 播放耗时变为原来的 1/speed，
        音调随之升高（磁带快放式）。0.25×~4× 都在合法帧率范围内：
        44100×0.25=11025、×4=176400，Windows 与标准库 wave 都接受。
        试听只是"先听一下稿源对不对"，不必做保音调的 WSOLA 重采样。
        """
        if self.simulated or not _WINSOUND:
            return
        frame = max(0, int(offset * self.rate))
        off = frame * self.channels * self.width
        data = self.pcm[off:]
        if not data:
            return
        try:
            with wave.open(str(self._out), "wb") as w:
                w.setnchannels(self.channels)
                w.setsampwidth(self.width)
                w.setframerate(max(1, int(round(self.rate * float(speed)))))
                w.writeframes(data)
            _WINSOUND.PlaySound(str(self._out),
                                _WINSOUND.SND_FILENAME | _WINSOUND.SND_ASYNC)
        except Exception:
            pass

    def halt(self):
        if _WINSOUND:
            try:
                _WINSOUND.PlaySound(None, _WINSOUND.SND_PURGE)
            except Exception:
                pass

    def close(self):
        self.halt()
        self.pcm = b""
        try:
            self._out.unlink(missing_ok=True)
        except Exception:
            pass
