#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""dependency_installer.py · 内置"自动补全下载程序"。

用户口径：不必死守纯标准库，可以用外置库 / 外置组件，但 Python 里要提前
准备好自动补全下载程序，并且下载时弹界面写清楚在干什么。

两条补全任务，共用一套 cancel / 换源 / 进度回调：
  ① 可选 Python 库（curl_cffi）：装进 **程序目录** 的 BiliWav组件/_vendor，
     整目录拷走即携带，不必每台电脑重新 pip。用 sys.executable -m pip，
     先 ensurepip 兜底（用户环境里 pip 不在 PATH 也能用）。
  ② ffmpeg.exe：按需下载 → 解压 → 落位到 **程序目录** 的 BiliWav组件/，
     同样是"内置到程序目录、随目录携带"，不是每台电脑单独准备。
     平替口径不变：M4A 直存 / WAV 等 PCM 容器根本不触发这一步。

回调 on_progress(stage, done, total, source, note)，全部走 UI 队列回主线程。
"""
import os
import subprocess
import sys
import threading
import time
import urllib.parse
import urllib.request
import zipfile
from pathlib import Path

import ffmpeg_bootstrap as FB

COMP_DIR = FB.app_dir() / "BiliWav组件"
VENDOR = COMP_DIR / "_vendor"
FF_EXE = COMP_DIR / "ffmpeg.exe"

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/122.0 Safari/537.36")

# 可选库：只声明真正用得上的，缺了也能跑（net.py 自动回退 urllib）
OPTIONAL_LIBS = [
    ("curl_cffi", "curl_cffi>=0.7", "B站请求伪装浏览器 TLS 指纹，减少 412 拦截"),
    ("yt_dlp", "yt-dlp[default]>=2025.1",
     "1700+ 站点提取器：抖音/快手/小红书/TikTok/微博等公开作品的音轨直链"),
]
PIP_SOURCES = [
    ("PyPI 官方", "https://pypi.org/simple"),
    ("清华镜像", "https://pypi.tuna.tsinghua.edu.cn/simple"),
    ("阿里云镜像", "https://mirrors.aliyun.com/pypi/simple"),
    ("腾讯云镜像", "https://mirrors.cloud.tencent.com/pypi/simple"),
]


class Cancelled(Exception):
    pass


class SwitchSource(Exception):
    """用户点了「取一个」：当前源放弃，换下一个重试。"""


def vendor_on_path():
    """把随程序携带的库目录挂进 sys.path（main 启动时调一次）。"""
    try:
        VENDOR.mkdir(parents=True, exist_ok=True)
        p = str(VENDOR)
        if p not in sys.path:
            sys.path.insert(0, p)
        return True
    except Exception:
        return False


def lib_present(name):
    try:
        __import__(name)
        return True
    except Exception:
        return False


def emit(cb, stage, done=0, total=0, source="", note=""):
    if cb:
        try:
            cb(stage, done, total, source, note)
        except Exception:
            pass


def _check(cancel):
    if cancel and cancel.is_set():
        raise Cancelled()


def install_lib(name, spec, cb=None, cancel=None, switch=None, sources=None,
                allow_ensurepip=True):
    """装一个可选库到 VENDOR。返回 True/False（取消或全失败都不抛给界面）。"""
    if lib_present(name):
        emit(cb, "✓ %s 已就绪，无需下载" % name, 1, 1, note="程序目录已携带")
        return True
    VENDOR.mkdir(parents=True, exist_ok=True)
    srcs = list(sources or PIP_SOURCES)
    idx = [0]
    while idx[0] < len(srcs):
        _check(cancel)
        label, url = srcs[idx[0]]
        emit(cb, "正在补全可选库：%s" % name, 0, 0, label, spec)
        cmd = [sys.executable, "-m", "pip", "install", "--disable-pip-version-check",
               "--no-warn-script-location", "--target", str(VENDOR),
               "-i", url, spec]
        try:
            r = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                               timeout=240, text=True, encoding="utf-8", errors="ignore")
            tail = (r.stdout or "").strip().splitlines()[-3:]
            if r.returncode == 0 and lib_present(name):
                emit(cb, "✓ %s 已装进程序目录，以后整目录拷走即可用" % name,
                     1, 1, label, "；".join(tail)[:160])
                return True
            emit(cb, "这个源没装成，换下一个", 0, 0, label,
                 "；".join(tail)[:160])
        except subprocess.TimeoutExpired:
            emit(cb, "这个源超时，换下一个", 0, 0, label)
        except Cancelled:
            raise
        except Exception as exc:
            emit(cb, "这个源出错，换下一个", 0, 0, label, str(exc)[:120])
        idx[0] += 1
        if switch and switch.is_set():
            switch.clear()
            idx[0] = max(0, idx[0] - 1) if idx[0] >= len(srcs) else idx[0]
    # ensurepip 兜底（pip 不在 PATH / 根本没装 pip 的机器），只重试一次
    if allow_ensurepip:
        try:
            subprocess.run([sys.executable, "-m", "ensurepip", "--upgrade"],
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=120)
            return install_lib(name, spec, cb, cancel, None, PIP_SOURCES[:1],
                               allow_ensurepip=False)
        except Cancelled:
            raise
        except Exception:
            pass
    emit(cb, "可选库没补上，不影响使用：程序会自动走标准库", 0, 0, "", "零依赖降级")
    return False


def ffmpeg_sources():
    bits = FB.sys_info().get("want_bits", 64)
    return list(FB.SOURCES.get(bits, [])), bits


def download_ffmpeg(cb=None, cancel=None, switch=None, sources=None):
    """多源轮换 + 断点续传 + 只落位 ffmpeg.exe 一个文件。

    返回 (路径, 是否新下载)；全部失败返回 (None, False)，由界面决定降级，
    绝不把英文异常抛给用户。
    """
    if FF_EXE.is_file() and FB._works(FF_EXE):
        emit(cb, "✓ 本机已携带组件，无需下载", 1, 1, "程序目录", str(FF_EXE))
        return str(FF_EXE), False
    srcs, bits = (sources, FB.sys_info().get("want_bits", 64)) if sources else ffmpeg_sources()
    COMP_DIR.mkdir(parents=True, exist_ok=True)
    part = COMP_DIR / "ffmpeg.zip.part"
    i = 0
    while i < len(srcs):
        _check(cancel)
        url, fname, mb, desc = srcs[i]
        label = urllib.parse.urlsplit(url).netloc or ("源 %d" % (i + 1))
        total = int(mb * 1048576)
        emit(cb, "正在下载：%s" % fname, 0, total, label,
             "%s ｜ 约 %d MB ｜ 第 %d/%d 个源" % (desc, mb, i + 1, len(srcs)))
        done = part.stat().st_size if part.is_file() else 0
        head = {"User-Agent": UA}
        if done:
            head["Range"] = "bytes=%d-" % done
        switched = False
        try:
            req = urllib.request.Request(url, headers=head)
            with urllib.request.urlopen(req, timeout=25) as r, open(part, "ab" if done else "wb") as fo:
                t0, last = time.time(), done
                while True:
                    _check(cancel)
                    if switch and switch.is_set():
                        switch.clear()
                        switched = True
                        emit(cb, "按你的选择，取下一个源", done, total, label, "换源")
                        break
                    buf = r.read(262144)
                    if not buf:
                        break
                    fo.write(buf)
                    done += len(buf)
                    if time.time() - t0 > 0.3:
                        emit(cb, "正在下载：%s" % fname, done, total, label,
                             "已下 %.1f MB / 约 %d MB · %.1f MB/s" %
                             (done / 1048576.0, mb, (done - last) / 1048576.0 / max(.3, time.time() - t0)))
                        t0, last = time.time(), done
            if switched:
                i += 1
                continue
            emit(cb, "下载完成，正在校验并取出 ffmpeg.exe", done, total, label, "只取一个文件")
            if not zipfile.is_zipfile(str(part)):
                raise RuntimeError("下载到的不是完整压缩包（可能被中断或改成错误页）")
            dst = COMP_DIR / "ffmpeg.exe"
            if FB._extract_ffmpeg(part, dst) and FB._works(dst):
                try:
                    part.unlink(missing_ok=True)
                except Exception:
                    pass
                emit(cb, "✓ 已装进程序目录，可随整个目录拷到别的电脑，不需重下",
                     1, 1, label, str(dst))
                return str(dst), True
            raise RuntimeError("包里没找到能用的 ffmpeg.exe")
        except Cancelled:
            raise
        except Exception as exc:
            emit(cb, "这个源没成，换下一个", done, total, label, str(exc)[:130])
            try:
                part.unlink(missing_ok=True)   # 换源不续坏包
            except Exception:
                pass
            i += 1
    emit(cb, "组件没装成，可以改用 M4A 原始音轨或「查看直链」", 0, 0, "", "零依赖降级")
    return None, False


def component_dir_text():
    return str(COMP_DIR)


def summary():
    have = [n for n, _s, _d in OPTIONAL_LIBS if lib_present(n)]
    return ("组件目录：%s ｜ 可选库已就绪：%s ｜ ffmpeg：%s"
            % (COMP_DIR, "、".join(have) or "无（标准库模式可正常运行）",
               "已携带" if FF_EXE.is_file() else "按需获取"))
