# -*- coding: utf-8 -*-
"""本地 WAV 转码：调用 Windows 系统自带的 Media Foundation 解码 AAC → PCM。

为什么这样就是"本地化、零下载"：
  · Windows 7/8/10/11 系统里自带 mfplat.dll / mfreadwrite.dll 和 AAC 解码器（MFT），
    也就是 Windows Media Player 能播 m4a 的那个解码器。
  · 这里用 ctypes 直接调系统 DLL 的 COM 接口，不需要 ffmpeg.exe、不需要 pip 包、
    不需要从龟速官网下载任何东西、不需要配环境变量；换一台 Windows 电脑照样能跑。
  · 配合 download_raw() 的"先把音轨下到本地临时 m4a"，全程只用 Python 标准库 + 系统 API。

流程：
  MFStartup → MFCreateSourceReaderFromURL(本地 m4a)
  → 只选第一条音频流 → 请求输出 PCM（16bit）
  → GetCurrentMediaType 读回真实 采样率/声道/位深
  → ReadSample 循环拿 IMFSample 里的 PCM 字节，用标准库 wave 写 WAV
  → Release / MFShutdown

失败不硬扛：任何一步失败都抛中文原因，调用方会退回 M4A 直存或"查看直链"，
绝不卡住、绝不弹外网下载。

验证边界（要如实说）：ctypes 直调 COM vtable 的索引是按 MF 头文件顺序推定的，
云端是 Linux、没法真机跑一遍；vtable 对不上时可能直接段错误而非 Python 异常。
所以调用方 `try_local_decode()` 把它放进独立子进程，并准备了"本机已有
ffmpeg.exe 兜底 → M4A 直存 → 查看直链"三级退路，崩也只崩子进程。
"""
import ctypes
import sys
import wave
from pathlib import Path

WIN = sys.platform.startswith("win")
# Linux 上没有 WINFUNCTYPE，用 CFUNCTYPE 兜底只是为了能 import / 做语法与结构检查
WINFUNCTYPE = getattr(ctypes, "WINFUNCTYPE", ctypes.CFUNCTYPE)
HRESULT = ctypes.c_long
VOIDP = ctypes.c_void_p
DWORD = ctypes.c_uint32
BOOL = ctypes.c_int


class GUID(ctypes.Structure):
    _fields_ = [("Data1", ctypes.c_uint32),
                ("Data2", ctypes.c_uint16),
                ("Data3", ctypes.c_uint16),
                ("Data4", ctypes.c_ubyte * 8)]


def _g(s):
    """把 '48eba18e-f8c9-4687-bf11-0a74c9f96a8f' 做成 GUID 结构体。"""
    s = s.strip("{}")
    a, b, c, rest = s.split("-", 3)
    e = rest.replace("-", "")
    g = GUID()
    g.Data1 = int(a, 16)
    g.Data2 = int(b, 16)
    g.Data3 = int(c, 16)
    for i in range(8):
        g.Data4[i] = int(e[i * 2:i * 2 + 2], 16)
    return g


# ── Media Foundation 常量 ──
MF_MT_MAJOR_TYPE = _g("48eba18e-f8c9-4687-bf11-0a74c9f96a8f")
MF_MT_SUBTYPE = _g("f7e34c9a-42e8-4714-b74b-cb29d72c35e5")
MFMediaType_Audio = _g("73647561-0000-0010-8000-00aa00389b71")
MFAudioFormat_PCM = _g("00000001-0000-0010-8000-00aa00389b71")
MF_MT_AUDIO_SAMPLES_PER_SECOND = _g("5faeeae7-0290-4c47-9aa0-a0937118b1ce")
MF_MT_AUDIO_NUM_CHANNELS = _g("37e48bf5-645e-4c5b-89de-ada9e29b696a")
MF_MT_AUDIO_BITS_PER_SAMPLE = _g("f2deb57f-40fa-4764-aa33-ed4f2d1ff669")

MF_VERSION = 0x00020070          # (MF_SDK_VERSION<<16) | MF_API_VERSION
MFSTARTUP_FULL = 0
MF_SOURCE_READER_ALL_STREAMS = 0xFFFFFFFE
MF_SOURCE_READER_FIRST_AUDIO_STREAM = 0xFFFFFFFD
MF_SOURCE_READERF_ENDOFSTREAM = 0x00000002

MAX_PCM_BYTES = 400 * 1024 * 1024   # 400MB ≈ 40 分钟 44.1k/16bit 双声道，防异常文件
MAX_SAMPLES = 200000                # 防止解码器异常时无限循环


def available():
    """本机是否具备零依赖的本地 WAV 解码能力。"""
    if not WIN:
        return False
    try:
        ctypes.WinDLL("mfplat.dll")
        ctypes.WinDLL("mfreadwrite.dll")
        return True
    except Exception:
        return False


def describe():
    return "Windows 系统自带 Media Foundation AAC 解码器（本地，零下载）" if available() \
        else "本机无系统解码器（可用 M4A 直存 / 查看直链）"


# ── COM vtable 调用工具 ──
def _fn(obj, idx, restype, *argtypes):
    """取 COM 接口 vtable 的第 idx 个方法；第一个参数始终是 this。"""
    tbl = ctypes.cast(obj, ctypes.POINTER(ctypes.POINTER(VOIDP))).contents
    # argtypes 由调用方给全（第一项必须是 this 的 VOIDP）；这里不再补一个
    # VOIDP，否则 ctypes 会要求比实际调用多一个参数，COM 方法一律调不起来。
    proto = WINFUNCTYPE(restype, *argtypes)
    return proto(tbl[idx])


def _hr(code, what):
    if code and code < 0:
        raise RuntimeError("%s 失败（HRESULT 0x%08X）" % (what, code & 0xFFFFFFFF))
    return code


def _release(obj):
    if obj:
        try:
            _fn(obj, 2, HRESULT, VOIDP)(obj)      # IUnknown::Release
        except Exception:
            pass


def to_wav(src, dst, log=None):
    """把本地 m4a/mp4/aac 音轨解码成 WAV。只用系统 DLL + 标准库。"""
    log = log or (lambda s: None)
    if not available():
        raise RuntimeError("本机没有可用的系统解码器（需要 Windows 7 及以上）；"
                           "可改用 M4A 直存或「查看直链」")
    src = Path(src)
    dst = Path(dst)
    if not src.is_file() or src.stat().st_size == 0:
        raise RuntimeError("源音轨文件为空或不存在")

    mfplat = ctypes.WinDLL("mfplat.dll")
    mfread = ctypes.WinDLL("mfreadwrite.dll")
    mfplat.MFStartup.argtypes = [ctypes.c_ulong, DWORD]
    mfplat.MFStartup.restype = HRESULT
    mfplat.MFShutdown.restype = HRESULT
    mfplat.MFCreateMediaType.argtypes = [ctypes.POINTER(VOIDP)]
    mfplat.MFCreateMediaType.restype = HRESULT
    mfread.MFCreateSourceReaderFromURL.argtypes = [ctypes.c_wchar_p, VOIDP, ctypes.POINTER(VOIDP)]
    mfread.MFCreateSourceReaderFromURL.restype = HRESULT

    _hr(mfplat.MFStartup(MF_VERSION, MFSTARTUP_FULL), "初始化 Media Foundation")
    reader = media_type = actual = sample = buf = None
    w = None
    try:
        reader = VOIDP()
        _hr(mfread.MFCreateSourceReaderFromURL(str(src.resolve()), None,
                                               ctypes.byref(reader)),
            "打开本地音轨")
        # IMFSourceReader vtable: 3=SetStreamSelection 4=SetCurrentMediaType
        # 6=ReadSample 其他见注释
        sel = _fn(reader, 3, HRESULT, VOIDP, DWORD, BOOL)
        _hr(sel(reader, MF_SOURCE_READER_ALL_STREAMS, 0), "关闭全部流")
        _hr(sel(reader, MF_SOURCE_READER_FIRST_AUDIO_STREAM, 1), "选中音频流")

        media_type = VOIDP()
        _hr(mfplat.MFCreateMediaType(ctypes.byref(media_type)), "创建媒体类型")
        # IMFAttributes vtable: 21=SetUINT32 24=SetGUID 7=GetUINT32
        sg = _fn(media_type, 24, HRESULT, VOIDP, ctypes.POINTER(GUID), ctypes.POINTER(GUID))
        _hr(sg(media_type, ctypes.byref(MF_MT_MAJOR_TYPE),
               ctypes.byref(MFMediaType_Audio)), "设音频主类型")
        _hr(sg(media_type, ctypes.byref(MF_MT_SUBTYPE),
               ctypes.byref(MFAudioFormat_PCM)), "设 PCM 子类型")
        su = _fn(media_type, 21, HRESULT, VOIDP, ctypes.POINTER(GUID), ctypes.c_uint32)
        _hr(su(media_type, ctypes.byref(MF_MT_AUDIO_BITS_PER_SAMPLE), 16), "设 16bit")

        smt = _fn(reader, 4, HRESULT, VOIDP, DWORD, VOIDP, VOIDP)
        _hr(smt(reader, MF_SOURCE_READER_FIRST_AUDIO_STREAM, None, media_type),
            "请求 PCM 输出")

        # GetCurrentMediaType = vtable[10]（IMFSourceReader: 0-2 IUnknown,
        # 3 SetStreamSelection, 4 SetCurrentMediaType, 5 SetCurrentPosition,
        # 6 ReadSample, 7 Flush, 8 GetServiceForStream, 9 GetPresentationAttribute,
        # 10 GetCurrentMediaType）
        actual = VOIDP()
        _hr(_fn(reader, 10, HRESULT, VOIDP, DWORD, ctypes.POINTER(VOIDP))(
            reader, MF_SOURCE_READER_FIRST_AUDIO_STREAM, ctypes.byref(actual)),
            "读取实际输出格式")
        gu = _fn(actual, 7, HRESULT, VOIDP, ctypes.POINTER(GUID), ctypes.POINTER(ctypes.c_uint32))
        rate, ch, bits = ctypes.c_uint32(44100), ctypes.c_uint32(2), ctypes.c_uint32(16)
        for key, box in ((MF_MT_AUDIO_SAMPLES_PER_SECOND, rate),
                         (MF_MT_AUDIO_NUM_CHANNELS, ch),
                         (MF_MT_AUDIO_BITS_PER_SAMPLE, bits)):
            try:
                _hr(gu(actual, ctypes.byref(key), ctypes.byref(box)), "读格式")
            except RuntimeError:
                pass   # 用默认值继续，不因为单个属性读不到就放弃
        rate, ch, bits = int(rate.value), int(ch.value), int(bits.value)
        if rate <= 0 or ch <= 0 or bits not in (8, 16, 24, 32):
            rate, ch, bits = 44100, 2, 16
        log("    系统解码器输出：%d Hz / %d 声道 / %d bit PCM" % (rate, ch, bits))

        w = wave.open(str(dst), "wb")
        w.setnchannels(ch)
        w.setsampwidth(bits // 8)
        w.setframerate(rate)

        read = _fn(reader, 6, HRESULT, VOIDP, DWORD, DWORD,
                   ctypes.POINTER(DWORD), ctypes.POINTER(DWORD),
                   ctypes.POINTER(ctypes.c_longlong), ctypes.POINTER(VOIDP))
        idx, flags, ts = DWORD(0), DWORD(0), ctypes.c_longlong(0)
        total, count = 0, 0
        while count < MAX_SAMPLES:
            sample = VOIDP()
            _hr(read(reader, MF_SOURCE_READER_FIRST_AUDIO_STREAM, 0,
                     ctypes.byref(idx), ctypes.byref(flags),
                     ctypes.byref(ts), ctypes.byref(sample)), "读取音频样本")
            if flags.value & MF_SOURCE_READERF_ENDOFSTREAM:
                _release(sample); sample = None
                break
            if not sample:
                count += 1
                continue
            # IMFSample::ConvertToContiguousBuffer = vtable[41]
            buf = VOIDP()
            _hr(_fn(sample, 41, HRESULT, VOIDP, ctypes.POINTER(VOIDP))(
                sample, ctypes.byref(buf)), "取样本缓冲")
            # IMFMediaBuffer: 3=Lock 4=Unlock
            ptr, maxlen, curlen = VOIDP(), DWORD(0), DWORD(0)
            _hr(_fn(buf, 3, HRESULT, VOIDP, ctypes.POINTER(VOIDP),
                    ctypes.POINTER(DWORD), ctypes.POINTER(DWORD))(
                buf, ctypes.byref(ptr), ctypes.byref(maxlen), ctypes.byref(curlen)),
                "锁定缓冲")
            if ptr and curlen.value:
                chunk = ctypes.string_at(ptr, curlen.value)
                w.writeframesraw(chunk)
                total += len(chunk)
            _fn(buf, 4, HRESULT, VOIDP)(buf)
            _release(buf); buf = None
            _release(sample); sample = None
            count += 1
            if total > MAX_PCM_BYTES:
                raise RuntimeError("解码数据异常过大，已中止")
        w.close()
        w = None
        if dst.stat().st_size <= 44 or total == 0:
            dst.unlink(missing_ok=True)
            raise RuntimeError("系统解码器没吐出音频数据（可能是音轨容器不被支持）")
        log("    ✓ 本地解码完成  %.1f MB WAV" % (dst.stat().st_size / 1048576.0))
        return dst
    except Exception as exc:
        try:
            if w:
                w.close()
        except Exception:
            pass
        dst.unlink(missing_ok=True)
        raise RuntimeError("本地 WAV 解码没成功：%s；可改用 M4A 直存或「查看直链」"
                           % str(exc)[:140])
    finally:
        for p in (buf, sample, actual, media_type, reader):
            _release(p)
        try:
            mfplat.MFShutdown()
        except Exception:
            pass
