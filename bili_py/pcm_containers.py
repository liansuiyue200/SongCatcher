# -*- coding: utf-8 -*-
"""纯标准库 PCM 容器封装：把一份 WAV 变成更多音频格式，零下载。

本地系统解码器（Media Foundation）或已有 ffmpeg 吐出来的都是 PCM。
既然已经拿到 PCM，容器头完全可以自己写 —— 不需要任何编码器、不需要
pip 包、不需要 ffmpeg。这比"为每种格式去找一个外部编码器"可靠得多。

支持（全部只靠 struct / wave / 标准库）：
  WAV   RIFF/WAVE   小端 PCM
  AIFF  FORM/AIFF   大端 PCM，80-bit extended 采样率
  AIFC  FORM/AIFC   sowt 小端 PCM（AIFF-C 的无压缩变体）
  AU    .snd        Sun/NeXT 大端 PCM
  PCM   无头裸 PCM  小端（播放器需手填采样率/声道/位深）

★ 全程分块流式：绝不把整个 WAV 读进内存。长视频抽音轨、超长曲目转格式时
  内存峰值恒为一个块（默认 256 KB），不会因源文件太大而 OOM。
用法：convert(wav_path, ext, dst) → 返回 dst
"""
import math
import struct
import wave
from pathlib import Path

SUPPORTED = ("wav", "aiff", "aifc", "au", "pcm")
CHUNK_FRAMES = 65536          # 每块帧数；单块字节 = 帧数 × 声道 × 样本宽度
U32_MAX = 0xFFFFFFFF


def _to_be(data, width):
    """小端 PCM 转大端：按样本宽度逐块反转。"""
    if width <= 1:
        return data
    ba = bytearray(data)
    for i in range(0, len(ba) - width + 1, width):
        ba[i:i + width] = ba[i:i + width][::-1]
    return bytes(ba)


def _ext80(rate):
    """IEEE 754 80-bit extended float（AIFF 的采样率字段）。"""
    if rate <= 0:
        return b"\x00" * 10
    exp = int(math.floor(math.log2(rate)))
    m = rate / float(2 ** exp)
    sig = int(round(m * (1 << 63)))        # 显式整数位 + 63 位小数
    if sig >= (1 << 64):
        sig >>= 1
        exp += 1
    return struct.pack(">HQ", (exp + 16383) & 0x7FFF, sig)


def _chunk(cid, data):
    """IFF chunk：4 字 ID + 大端长度 + 数据 + 奇长补 0。"""
    out = cid + struct.pack(">I", len(data)) + data
    if len(out) & 1:
        out += b"\x00"
    return out


def _copy_file(src, dst):
    """WAV→WAV 或裸 PCM 的流式复制。"""
    import shutil
    if src.resolve() == dst.resolve():
        return dst
    with open(str(src), "rb") as fi, open(str(dst), "wb") as fo:
        shutil.copyfileobj(fi, fo, length=CHUNK_FRAMES)
    return dst


def _u32(v, what):
    if v > U32_MAX:
        raise RuntimeError("%s 超过 4GB，这个容器装不下，请改存 WAV 或分段处理" % what)
    return struct.pack(">I", v)


def convert(wav_path, ext, dst):
    """把本地 WAV 转成 ext 指定容器；分块流式，返回 dst。"""
    ext = (ext or "wav").lower().lstrip(".")
    if ext not in SUPPORTED:
        raise RuntimeError("不支持的本地容器：%s" % ext)
    src, dst = Path(wav_path), Path(dst)
    with wave.open(str(src), "rb") as w:
        ch, sw, rate, n = (w.getnchannels(), w.getsampwidth(),
                           w.getframerate(), w.getnframes())
        if n <= 0:
            raise RuntimeError("源 WAV 没有 PCM 数据")
        if ch <= 0 or sw <= 0 or rate <= 0:
            raise RuntimeError("源 WAV 头信息不合法")
        data_bytes = n * ch * sw
        bits = sw * 8
        big_endian = ext in ("aiff", "au")     # AIFC 用 sowt（小端）

        with open(str(dst), "wb") as fo:
            if ext == "wav":
                if src.resolve() == dst.resolve():
                    return dst
                fo.close()
                return _copy_file(src, dst)

            if ext == "pcm":
                while True:
                    b = w.readframes(CHUNK_FRAMES)
                    if not b:
                        break
                    fo.write(b)
                return dst

            # ---- 先写占位头，逐块写数据，最后回填长度 ----
            form_pos = ssnd_pos = 0
            if ext in ("aiff", "aifc"):
                comm = struct.pack(">hIh", ch, n, bits) + _ext80(rate)
                form_type = b"AIFF" if ext == "aiff" else b"AIFC"
                if ext == "aifc":
                    comm += b"sowt" + b"\x00\x00"   # 小端未压缩 + 空 pstring
                comm_chunk = _chunk(b"COMM", comm)
                fo.write(b"FORM")
                form_pos = fo.tell()
                fo.write(b"\x00\x00\x00\x00")      # FORM 长度占位
                fo.write(form_type)
                fo.write(comm_chunk)
                fo.write(b"SSND")
                ssnd_pos = fo.tell()
                fo.write(b"\x00\x00\x00\x00")      # SSND 长度占位
                fo.write(struct.pack(">II", 0, 0))  # offset / block size
            elif ext == "au":
                enc = {1: 2, 2: 3, 3: 4, 4: 5}.get(sw, 3)
                fo.write(b".snd")
                fo.write(struct.pack(">IIIII", 24, 0, enc, rate, ch))
                ssnd_pos = 8                       # .snd 里 data size 字段偏移
            else:
                raise RuntimeError("未实现的容器：%s" % ext)

            written = 0
            while True:
                b = w.readframes(CHUNK_FRAMES)
                if not b:
                    break
                fo.write(_to_be(b, sw) if big_endian else b)
                written += len(b)
            # IFF chunk 奇长补 0（不计入 SSND 长度，但计入 FORM 长度）
            pad = b"\x00" if (written & 1) and ext in ("aiff", "aifc") else b""
            if pad:
                fo.write(pad)
            if written != data_bytes:
                fo.close()
                dst.unlink(missing_ok=True)
                raise RuntimeError("源 WAV 读取不完整（%d/%d 字节）" % (written, data_bytes))
            end = fo.tell()

            if ext in ("aiff", "aifc"):
                # 长度直接算，绝不为了算长度去 b"\\x00"*written 分配整份数据的副本
                # chunk = cid(4) + size(4) + offset/block(8) + data + 奇长补位
                ssnd_chunk_len = 16 + written + len(pad)
                fo.seek(form_pos)
                fo.write(_u32(4 + len(comm_chunk) + ssnd_chunk_len, "FORM 数据"))
                fo.seek(ssnd_pos)
                fo.write(_u32(8 + written, "SSND 数据"))
            elif ext == "au":
                fo.seek(ssnd_pos)
                fo.write(_u32(written, "AU 数据"))
            fo.seek(end)
    # 防御：任何原因没写出有效文件都别留下坏成品
    if not dst.is_file() or dst.stat().st_size <= 0:
        dst.unlink(missing_ok=True)
        raise RuntimeError("写 %s 容器没成" % ext)
    return dst


def note(ext):
    return {
        "wav":  "RIFF/WAVE 小端 PCM",
        "aiff": "FORM/AIFF 大端 PCM（苹果无损容器）",
        "aifc": "FORM/AIFC sowt 小端 PCM（未压缩）",
        "au":   "Sun/NeXT .snd 大端 PCM",
        "pcm":  "无头裸 PCM（播放器需手填参数）",
    }.get(ext, "")
