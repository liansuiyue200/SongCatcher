#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""link_check.py · 链接统一带平台前缀 + 格式/可达性检测。

用户口径："搜索之后显示那个表格，只能显示的链接，前面加上是哪个平台的，
并且要检测一下"。所以所有对外展示/复制/落盘的链接都走 label()，
形如：【哔哩哔哩】https://…，再用 probe() 做一次轻量 HEAD/Range 探测。
"""
import re
import socket
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/122.0 Safari/537.36")

# 平台 id → 展示用短名（与 providers.PLATFORMS 对齐，但不强依赖它）
PLAT_LABEL = {
    "bilibili": "哔哩哔哩", "douyin": "抖音", "kuaishou": "快手",
    "weixin": "微信视频号", "netease": "网易云音乐", "qqmusic": "QQ音乐",
    "kugou": "酷狗音乐",
}


def label(pid, url, tag=""):
    """★ 链接前一律带平台名。tag 用于区分同一平台的多条（如 CDN1）。"""
    name = PLAT_LABEL.get(pid, pid or "未知平台")
    if tag:
        name = "%s·%s" % (name, tag)
    return "【%s】%s" % (name, url or "")


def plain(line):
    """从带前缀的一行里取出纯 URL（复制给下载器时用）。"""
    m = re.search(r"https?://\S+", line or "")
    return m.group(0) if m else ""


def valid(line):
    """格式检测：必须 https + 合法 netloc，且不是明显错误页。"""
    u = plain(line)
    if not u or len(u) > 4096:
        return False, "空或过长"
    try:
        p = urllib.parse.urlsplit(u)
        if p.scheme not in ("http", "https") or not p.netloc:
            return False, "不是完整 URL"
        if p.hostname and p.hostname.lower() in ("", "localhost", "127.0.0.1"):
            return False, "本地地址"
        return True, ""
    except Exception as exc:
        return False, str(exc)[:80]


def probe(line, timeout=3.0, referer=""):
    """轻量可达性检测：先 HEAD，服务器不支持就发 1 字节 Range GET。

    返回 (line, "可达"/"不可达"/"未知", 说明)。绝不下载整段音频：
    B 站 CDN 常拒绝 HEAD，用 Range 只取 1 字节即可判活。
    """
    ok, why = valid(line)
    if not ok:
        return line, "不可达", why
    u = plain(line)
    h = {"User-Agent": UA, "Range": "bytes=0-0"}
    if referer:
        h["Referer"] = referer
    for method in ("HEAD", "GET"):
        try:
            req = urllib.request.Request(u, headers=h, method=method)
            with urllib.request.urlopen(req, timeout=timeout) as r:
                code = getattr(r, "status", 0) or 0
                ctype = (r.headers.get("Content-Type") or "").lower()
                if method == "GET":
                    r.read(1)
                if code in (200, 206, 301, 302, 303, 307, 308):
                    if "text/html" in ctype and code == 200 and method == "GET":
                        return line, "未知", "返回 HTML（可能是错误页/需登录）"
                    return line, "可达", "HTTP %d" % code
                if code in (403, 412):
                    return line, "未知", "HTTP %d（防盗链/风控，浏览器里可能能开）" % code
                if code == 404:
                    return line, "不可达", "HTTP 404"
        except urllib.error.HTTPError as e:
            if e.code in (405, 501):
                continue          # HEAD 不被支持，换 Range GET
            if e.code in (403, 412):
                return line, "未知", "HTTP %d（防盗链/风控，浏览器里可能能开）" % e.code
            if e.code == 404:
                return line, "不可达", "HTTP 404"
            return line, "不可达", "HTTP %d" % e.code
        except (socket.timeout, urllib.error.URLError, OSError) as exc:
            # 记下具体原因（DNS失败/连接拒绝/超时…），两种方法都失败时
            # 让用户看到的是真实原因而不是一句笼统的"连不上"
            last = str(exc)[:70]
            continue
        except Exception as exc:
            return line, "未知", str(exc)[:70]
    return line, "不可达", last or "连不上/超时"


def probe_many(lines, cb=None, timeout=3.0, workers=6, referer=""):
    """并发检测一批带平台前缀的链接；cb(line, 状态, 说明) 在子线程回调。

    ★ referer 必须传：B 站 CDN 直链裸发 HEAD/Range 会 403/412，检测报
      "连不上"但下载其实是好的（下载带了 Referer）。带上了结果才有意义。
    """
    lines = list(lines)
    out = []
    from concurrent.futures import as_completed
    with ThreadPoolExecutor(max_workers=min(workers, max(1, len(lines)))) as ex:
        futs = {ex.submit(probe, ln, timeout, referer): ln for ln in lines}
        for fu in as_completed(futs):
            ln = futs[fu]
            try:
                r = fu.result()
            except Exception as exc:
                r = (ln, "未知", str(exc)[:70])
            out.append(r)
            if cb:
                try:
                    cb(*r)
                except Exception:
                    pass
    # 按调用方给的顺序返回，方便汇总
    order = {ln: i for i, ln in enumerate(lines)}
    out.sort(key=lambda x: order.get(x[0], 999))
    return out
