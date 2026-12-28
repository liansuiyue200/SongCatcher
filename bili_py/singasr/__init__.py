# -*- coding: utf-8 -*-
"""singasr — 音频唱词/语音识别（whisper.cpp 引擎 + 纯标准库包装）。

    from singasr import asr
    r = asr.transcribe("song.mp3")   # -> {"text","srt","txt","segments"}
命令行：python -m singasr.asr 文件 --model base
首次运行自动按需下载引擎（Windows 预编译）与模型（hf-mirror 优先）。

注意：本包 __init__ 刻意不 import asr（避免 -m singasr.asr 的 runpy
双重导入警告），用到时 `from singasr import asr` 会自动触发子模块加载。
"""
__all__ = ["asr", "engine"]


def __getattr__(name):  # lazy: from singasr import asr / engine
    if name in ("asr", "engine"):
        import importlib
        mod = importlib.import_module("." + name, __name__)
        globals()[name] = mod
        return mod
    raise AttributeError(name)