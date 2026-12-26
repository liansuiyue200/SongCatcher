# -*- coding: utf-8 -*-
"""ffmpeg 自举：启动时检测系统版本/位数，自动下载对应构建，失败再引导浏览器。

设计原则（对应"不想老是报错"）：
  · 全程不抛异常给界面，失败只写一行中文日志 + 回调一次"打开浏览器下载"窗口
  · 已存在就直接用（同目录 / 打包目录 / PATH / imageio-ffmpeg），不联网、不打扰
  · 多 URL 轮换；下载到临时文件再落位，中途失败不留垃圾
  · 只用 Python 标准库：urllib + zipfile + subprocess

注意：zip 里 ffmpeg.exe 通常在 bin/ 下，解压时只取这一个文件，
不把整个 100MB 包摊开到用户目录。
"""
import os
import platform
import shutil
import struct
import subprocess
import sys
import urllib.request
import zipfile
from pathlib import Path

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/120.0 Safari/537.36")

# (直链, 文件名, 约 MB, 说明)。按位数分组，组内按顺序轮换。
SOURCES = {
    32: [
        ("https://github.com/sudo-nautilus/FFmpeg-Builds-Win32/releases/download/latest/"
         "ffmpeg-master-latest-win32-lgpl.zip",
         "ffmpeg-master-latest-win32-lgpl.zip", 83, "32 位 Windows 静态版（LGPL）"),
        ("https://github.com/sudo-nautilus/FFmpeg-Builds-Win32/releases/download/latest/"
         "ffmpeg-master-latest-win32-gpl.zip",
         "ffmpeg-master-latest-win32-gpl.zip", 93, "32 位 Windows 静态版（GPL）"),
        ("https://github.com/sudo-nautilus/FFmpeg-Builds-Win32/releases/download/latest/"
         "ffmpeg-n5.1-latest-win32-gpl-5.1.zip",
         "ffmpeg-n5.1-latest-win32-gpl-5.1.zip", 89, "32 位 Windows 5.1 版"),
    ],
    64: [
        ("https://www.gyan.dev/ffmpeg/builds/ffmpeg-release-essentials.zip",
         "ffmpeg-release-essentials.zip", 109, "64 位 Windows 官方 essentials 版"),
        ("https://github.com/GyanD/codexffmpeg/releases/download/9.0.2/"
         "ffmpeg-9.0.2-essentials_build.zip",
         "ffmpeg-9.0.2-essentials_build.zip", 104, "64 位 Windows 9.0.2 版（GitHub 镜像）"),
    ],
}

# 浏览器兜底打开的页面（不是直接下 zip，页面里能看到文件名和说明）
HELP_PAGES = {
    32: "https://github.com/sudo-nautilus/FFmpeg-Builds-Win32/releases/tag/latest",
    64: "https://www.gyan.dev/ffmpeg/builds/",
}

FALLBACK_PAGES = {
    32: "https://github.com/sudo-nautilus/FFmpeg-Builds-Win32/releases",
    64: "https://github.com/GyanD/codexffmpeg/releases",
}


def app_dir() -> Path:
    """EXE 所在目录（打包后）或 .py 所在目录（源码运行）。"""
    try:
        if getattr(sys, "frozen", False):
            return Path(sys.executable).resolve().parent
        return Path(__file__).resolve().parent
    except Exception:
        return Path.cwd()


def sys_info() -> dict:
    """检测 Windows 版本与系统/进程位数。"""
    proc_bits = struct.calcsize("P") * 8
    # 64 位进程 → 系统必然 64；32 位进程要看是否跑在 WOW64 下
    arch = os.environ.get("PROCESSOR_ARCHITECTURE", "").upper()
    arch_w = os.environ.get("PROCESSOR_ARCHITEW6432", "").upper()
    sys_bits = 64 if (proc_bits == 64 or "64" in arch or "64" in arch_w) else 32
    rel = platform.release() or ""
    if platform.system() != "Windows":
        win_ver = platform.system() + "（预览/非 Windows 环境）"
    else:
        try:
            win_ver = {"10": "Windows 10/11", "7": "Windows 7", "8": "Windows 8",
                       "8.1": "Windows 8.1", "11": "Windows 11"}.get(rel, "Windows " + rel)
        except Exception:
            win_ver = "Windows " + rel
    # 选ffmpeg位数：进程是32位就下32位（32位Win7只能跑32位），否则按系统位数
    want_bits = 32 if proc_bits == 32 else sys_bits
    return {"system": platform.system(), "win": win_ver, "release": rel,
            "proc_bits": proc_bits, "sys_bits": sys_bits, "want_bits": want_bits}


def _candidate_paths():
    d = app_dir()
    yield d / "ffmpeg.exe"
    # 内置安装器落位目录：整个程序目录拷走即携带，不必每台电脑重下
    yield d / "BiliWav组件" / "ffmpeg.exe"
    try:
        meipass = Path(getattr(sys, "_MEIPASS", ""))
        if str(meipass):
            yield meipass / "ffmpeg.exe"
    except Exception:
        pass
    w = shutil.which("ffmpeg")
    if w:
        yield Path(w)
    try:
        import imageio_ffmpeg
        yield Path(imageio_ffmpeg.get_ffmpeg_exe())
    except Exception:
        pass


def find_ffmpeg():
    """本地已有就返回路径，否则 None（不抛异常）。"""
    for p in _candidate_paths():
        try:
            if p and Path(p).is_file():
                return str(p)
        except Exception:
            continue
    return None


def _works(path: Path) -> bool:
    try:
        r = subprocess.run([str(path), "-version"], stdout=subprocess.PIPE,
                           stderr=subprocess.STDOUT, timeout=15)
        return r.returncode == 0 and b"ffmpeg version" in (r.stdout or b"")
    except Exception:
        return False


def _extract_ffmpeg(zip_path: Path, dest: Path) -> bool:
    """从 zip 里找出 bin/ffmpeg.exe（或任意层级的 ffmpeg.exe），只落位这一个文件。"""
    try:
        with zipfile.ZipFile(str(zip_path)) as z:
            names = [n for n in z.namelist()
                     if n.lower().endswith("/ffmpeg.exe") or n.lower() == "ffmpeg.exe"]
            if not names:
                return False
            names.sort(key=lambda n: (0 if "/bin/" in n.lower() else 1, len(n)))
            tmp = dest.with_suffix(".downloading.exe")
            with z.open(names[0]) as src, open(tmp, "wb") as fo:
                shutil.copyfileobj(src, fo, 1024 * 1024)
            if not _works(tmp):
                tmp.unlink(missing_ok=True)
                return False
            os.replace(tmp, dest)
            return True
    except Exception:
        return False


def _download(url: str, dest_zip: Path, log, timeout=90):
    """下载组件包，支持断点续传。

    外网慢/反复中断时不再从头重来：已下部分按 URL 绑定保存在 .part 里，
    重试用 Range 续；换了源才清掉重下（不同源的 zip 内容不同，不能混）。
    """
    marker = dest_zip.with_name(dest_zip.name + ".url")
    done = 0
    if marker.is_file() and dest_zip.is_file():
        try:
            if marker.read_text(encoding="utf-8", errors="replace").strip() == url:
                done = dest_zip.stat().st_size
            else:
                dest_zip.unlink(missing_ok=True)
        except Exception:
            done = 0
    try:
        marker.write_text(url, encoding="utf-8")
    except Exception:
        pass

    h = {"User-Agent": UA}
    if done:
        h["Range"] = "bytes=%d-" % done
        log("    断点续传：从 %d MB 继续" % (done // 1048576))
    req = urllib.request.Request(url, headers=h)
    with urllib.request.urlopen(req, timeout=timeout) as r:
        # 服务器不支持 Range 回 200，必须从头写
        if done and getattr(r, "status", 200) != 206:
            done = 0
            dest_zip.unlink(missing_ok=True)
        cr = r.headers.get("Content-Range") or ""
        total = done + int(r.headers.get("Content-Length") or 0)
        if "/" in cr:
            try:
                total = int(cr.rsplit("/", 1)[1])
            except (ValueError, IndexError):
                pass
        got, last = done, done
        mode = "ab" if done else "wb"
        with open(dest_zip, mode) as fo:
            while True:
                b = r.read(1024 * 256)
                if not b:
                    break
                fo.write(b)
                got += len(b)
                if got - last >= 8 * 1024 * 1024:
                    last = got
                    if total:
                        log("    下载组件… %d MB / %d MB" % (got // 1048576, total // 1048576))
                    else:
                        log("    下载组件… %d MB" % (got // 1048576))
    size = dest_zip.stat().st_size if dest_zip.is_file() else 0
    if total and size < total:
        raise RuntimeError("只下到 %.1f/%.1f MB，下次会从断点续" %
                           (size / 1048576.0, total / 1048576.0))
    return size


def _zip_sane(dest_zip: Path, want_mb: int, log) -> bool:
    """续传缓存的完整性检查：zip 字节数超过该源标称大小 1.6 倍即作废。

    背景：断点续传按 URL 绑定 .part + .url，若上次写坏的缓存残留
    （磁盘满/进程被杀在半截），续传会得到永远解不出 ffmpeg.exe 的包。
    判废后清掉缓存重下，不让用户陷进"下完→解压失败→再下→再失败"循环。
    """
    try:
        size = dest_zip.stat().st_size
    except OSError:
        return False
    if want_mb > 0 and size > want_mb * 1048576 * 1.6:
        log("    缓存包 %.0f MB 超过标称 %d MB，作废重下（上次可能没下完就断了）"
            % (size / 1048576.0, want_mb))
        return False
    return True

def ensure_ffmpeg(log, on_need_browser=None):
    """返回 (ffmpeg 路径或 None, info)。不抛异常。

    on_need_browser(info)：自动下载全部失败时回调一次，由界面弹"打开浏览器下载"窗口。
    """
    info = sys_info()
    info["dir"] = str(app_dir())
    info["sources"] = SOURCES.get(info["want_bits"], SOURCES[32])
    info["page"] = HELP_PAGES.get(info["want_bits"], HELP_PAGES[32])
    info["page2"] = FALLBACK_PAGES.get(info["want_bits"], FALLBACK_PAGES[32])
    info["dest"] = str(app_dir() / "ffmpeg.exe")

    got = find_ffmpeg()
    if got:
        info["state"] = "已就绪"
        log("    转码组件已就绪：%s" % got)
        return got, info

    log("    检测：%s（系统 %d 位 / 程序 %d 位），未找到转码组件" %
        (info["win"], info["sys_bits"], info["proc_bits"]))
    log("    准备自动获取 %d 位版本，下载到：%s" % (info["want_bits"], info["dest"]))

    dest = app_dir() / "ffmpeg.exe"
    dz = app_dir() / ".ffmpeg_download.zip"
    last_reason = ""
    for url, name, mb, desc in info["sources"]:
        log("    尝试下载：%s（%s，约 %d MB）" % (name, desc, mb))
        for retry in range(3):
            try:
                if not _zip_sane(dz, mb, log):
                    dz.unlink(missing_ok=True)   # 缓存作废：连 .url 一起清，防止再次续上坏包
                    dz.with_name(dz.name + ".url").unlink(missing_ok=True)
                _download(url, dz, log)   # 内部按 URL 带 Range 续传
                log("    下载完成，正在取出 ffmpeg.exe…")
                if _extract_ffmpeg(dz, dest):
                    dz.unlink(missing_ok=True)
                    dz.with_name(dz.name + ".url").unlink(missing_ok=True)
                    log("    ✓ 转码组件已放好，无需手动操作")
                    info["state"] = "自动下载成功"
                    return str(dest), info
                last_reason = "压缩包里没找到可用的 ffmpeg.exe"
                dz.unlink(missing_ok=True)   # 包本身坏了，无法再续
                break
            except Exception as exc:
                last_reason = str(exc)[:120]
                # 关键：保留 part + .url，下次迭代从断点续，不从头、不立刻换源
                if retry < 2:
                    log("    下载中断（%s），从断点重试 %d/3" % (last_reason, retry + 2))
        log("    这个地址不行（%s），换下一个" % (last_reason or "网络不通"))
        dz.unlink(missing_ok=True)   # 换源：不同 zip 不能混
        dz.with_name(dz.name + ".url").unlink(missing_ok=True)

    info["state"] = "需要浏览器手动下载"
    info["reason"] = last_reason
    log("    自动获取没成功，已弹出下载引导窗口（不会反复报错）")
    if on_need_browser:
        try:
            on_need_browser(info)
        except Exception:
            pass
    return None, info
