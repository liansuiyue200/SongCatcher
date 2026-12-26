#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""shortvideo.py · 短视频平台公开视频里的音频（第三方库 + 自研双通道）。

按 2026-12 的公开资料挑平台与接口，分级 = 流量/口碑综合：
  第一梯队：抖音、微信视频号、快手
  第二梯队：小红书、哔哩哔哩、西瓜视频、微博视频
  垂类/新兴：红果短剧、微视、皮皮虾、最右
  国际：TikTok、YouTube Shorts、Instagram Reels、Kwai

接口兼容策略（"选择兼容它们的接口"）：
  ① yt-dlp：1700+ 提取器，公开作品优先；pip 自动补全到程序目录，随目录携带。
     Python API 直接 extract_info(download=False) 只拿直链，不下载视频。
     有 bestaudio 音轨时**只下音频流**，无需 ffmpeg。
  ② 自研通道（标准库）：短链展开 → 网页内嵌 JSON（_ROUTER_DATA /
     __INITIAL_STATE__ / RENDER_DATA）抓 play_addr / url_list。只用于公开页，
     不碰登录、不绕风控、不算签名。
  ③ 可选自部署服务（Douyin_TikTok_Download_API 一类）：用户在
     BiliWav组件/sv_api.txt 填 base_url 才启用；端点用通用 /parse 探测。
  ④ 没有独立音频流时：下载含音轨的视频 → 系统 Media Foundation 解出 PCM
     写 WAV（已有 ffmpeg 则兜底），不需要外网组件。

明确不做的：微信视频号无公开 Web 检索/解析接口；私密/会员/已删除/
直播内容不解锁；签名算法不复刻（那属于绕过风控），失败就给搜索页。
"""
import html as _html
import json
import os
import re
import time
import urllib.parse
import urllib.request
from pathlib import Path

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/122.0 Safari/537.36")

# pid, 名称, 梯队, 规模, 口碑/特点, host 片段, 接口, 能否取音频, 备注
SV_PLATFORMS = [
    ("douyin", "抖音", "第一梯队", "DAU≈8.2亿 / MAU≈10.2亿", "口碑 8.7，流量与算法最强",
     ("douyin.com", "iesdouyin.com", "v.douyin.com", "douyinvod.com"),
     "yt-dlp:Douyin + 自研短链", True,
     "公开作品；需 a_bogus 时 yt-dlp 会自己处理，失败退回分享页"),
    ("weixin", "微信视频号", "第一梯队", "DAU≈6.7亿（增速第一）", "社交分发，中老年与私域强",
     ("channels.weixin.qq.com", "weixin.qq.com"),
     "无公开 Web 接口", False,
     "不支持：拾影等工具也明确排除视频号；不尝试绕登录"),
    ("kuaishou", "快手", "第一梯队", "DAU≈4.13亿 / MAU≈7.7亿", "口碑 9.3（榜内最高），下沉私域",
     ("kuaishou.com", "chenzhongtech.com", "kwcdn.com", "kscdn.com"),
     "yt-dlp:Kuaishou + 自研 _ROUTER_DATA", True,
     "公开作品；graphql 签名失效时退搜索页"),
    ("xiaohongshu", "小红书", "第二梯队", "MAU≈4.2亿", "种草与搜索心智强，消费力强",
     ("xiaohongshu.com", "xhslink.cn", "xhscdn.com"),
     "yt-dlp:XiaoHongShu + 自研短链", True,
     "视频笔记；图文笔记没有音轨"),
    ("bilibili", "哔哩哔哩", "第二梯队", "MAU≈3.8亿", "原创与 Z 世代，已有完整链路",
     ("bilibili.com", "b23.tv", "bilivideo.com"),
     "原生 DASH 直链", True, "主链路已支持，不走本模块"),
    ("xigua", "西瓜视频", "第二梯队", "中短视频，字节系", "影视解说/三农，口碑中等偏上",
     ("ixigua.com", "toutiao.com", "snssdk.com"),
     "yt-dlp + 自研短链", True, "公开中短视频"),
    ("weibo", "微博视频", "第二梯队", "微博 MAU≈4.84亿", "热点资讯/明星娱乐短视频",
     ("weibo.com", "weibo.cn", "sinaimg.cn", "miaopai.com"),
     "yt-dlp:Weibo", True, "公开微博里的视频"),
    ("hongguo", "红果免费短剧", "垂类/新兴", "MAU≈3.56亿（同比+79%）", "免会员无广告，口碑较好",
     ("hongguo.com", "readnovel.com", "novelquickapp.com"),
     "yt-dlp 未测 + 自研", None,
     "新兴平台，实测口径以当时为准；未测不等于不能用"),
    ("weishi", "微视", "垂类", "流量偏小", "腾讯系，中等",
     ("weishi.qq.com", "qq.com"), "yt-dlp generic", None, "整体流量偏小"),
    ("pipixia", "皮皮虾", "垂类", "年轻人社区", "泛搞笑，口碑中等",
     ("pipix.com", "pipixia.com"), "yt-dlp generic", None, "泛搞笑社区"),
    ("zuiyou", "最右", "垂类", "兴趣社区", "轻松幽默，口碑中等偏上",
     ("zuiyou.com", "xiaochuankeji.cn"), "yt-dlp generic", None, "短视频+图文社区"),
    ("tiktok", "TikTok", "国际", "全球 MAU≈19亿", "抖音国际版",
     ("tiktok.com", "tiktokv.com", "vm.tiktok.com"),
     "yt-dlp:TikTok", True, "公开视频；部分提取器上游标记不可用"),
    ("youtube", "YouTube Shorts", "国际", "MAU≈20亿+", "全球最大短视频之一",
     ("youtube.com", "youtu.be"), "yt-dlp:Youtube", True, "Shorts 与普通视频同提取器"),
    ("instagram", "Instagram Reels", "国际", "MAU≈20亿+", "Meta 系",
     ("instagram.com", "cdninstagram.com"), "yt-dlp:Instagram", True, "易限流，公开 Reels"),
    ("kwai", "Kwai", "国际", "快手国际版", "拉美/东南亚",
     ("kwai.com", "kwai.net"), "yt-dlp generic", None, "海外版快手"),
]
_BY_PID = {p[0]: p for p in SV_PLATFORMS}


def platforms():
    return list(SV_PLATFORMS)


def match_platform(url):
    """按 host / 短链域认平台；认不出返回 None（交给 yt-dlp generic）。"""
    u = (url or "").lower()
    m = re.search(r"https?://([^/\s]+)", u)
    host = m.group(1) if m else u
    for p in SV_PLATFORMS:
        for h in p[5]:
            if h in host:
                return p[0]
    return None


def expand(url, timeout=8):
    """短链展开：只跟随公开重定向，不登录、不执行脚本。"""
    try:
        req = urllib.request.Request(url, headers={"User-Agent": UA})
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.geturl()
    except Exception:
        return url


def _get_text(url, timeout=10):
    req = urllib.request.Request(url, headers={
        "User-Agent": UA, "Accept": "text/html,application/xhtml+xml,*/*"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read().decode("utf-8", "ignore")


# ====================== 通道 ①：yt-dlp（第三方库） ======================
def ytdlp_present():
    try:
        import yt_dlp  # noqa: F401
        return True
    except Exception:
        return False


def _via_ytdlp(url, log=None, timeout=25):
    """只提取直链，不下载。返回 (urls, meta, pure_audio, source)。"""
    from yt_dlp import YoutubeDL
    log = log or (lambda s: None)
    opts = {
        "quiet": True, "no_warnings": True, "noplaylist": True,
        "skip_download": True, "format": "bestaudio/ba/b",
        "socket_timeout": min(15, timeout), "retries": 1,
        "extractor_retries": 1, "fragment_retries": 1,
        "ignoreerrors": False, "noprogress": True,
    }
    with YoutubeDL(opts) as ydl:
        info = ydl.extract_info(url, download=False)
    if not info:
        raise RuntimeError("提取器没返回内容")
    if info.get("_type") == "playlist":
        ents = info.get("entries") or []
        info = next((e for e in ents if e), None) or {}
    if not info:
        raise RuntimeError("列表里没有可用条目")
    fmts = [f for f in (info.get("formats") or []) if f.get("url")]
    af = [f for f in fmts
          if str(f.get("vcodec", "none")) in ("none", "None", "")
          and str(f.get("acodec", "none")) not in ("none", "None", "")]
    af.sort(key=lambda f: -(float(f.get("abr") or f.get("tbr") or 0)))
    urls = [f["url"] for f in af[:6]]
    pure = bool(urls)
    if not urls:
        # 站点没有独立音频流：取含音轨的整体流，之后本地解 PCM
        bf = sorted(fmts, key=lambda f: -(float(f.get("tbr") or 0)))
        urls = [f["url"] for f in bf[:4]] or ([info["url"]] if info.get("url") else [])
    meta = {
        "title": info.get("title") or "",
        "uploader": info.get("uploader") or info.get("channel") or "",
        "duration": float(info.get("duration") or 0),
        "extractor": str(info.get("extractor") or info.get("ie_key") or "yt-dlp"),
        "headers": (af[0].get("http_headers") if af else {}) or {},
    }
    log("    yt-dlp 命中 %s：%s音轨 %d 条" %
        (meta["extractor"], "纯" if pure else "含", len(urls)))
    return urls, meta, pure, "yt-dlp（第三方库）·" + meta["extractor"]


# ====================== 通道 ②：自研 HTML/短链解析（标准库） ======================
_BAD_EXT = (".js", ".css", ".png", ".jpg", ".jpeg", ".webp", ".gif", ".svg",
            ".ico", ".woff", ".ttf", ".map")
_MEDIA_HINT = ("video", "aweme", "play", "media", "mp4", "m3u8", "vod",
               "tos-", "snssdk", "douyinvod", "xhscdn", "kwcdn", "kscdn")


def _via_html(url, log=None, timeout=10):
    """从公开作品页的内嵌 JSON 里找媒体直链；只算解析，不算签名绕过。"""
    log = log or (lambda s: None)
    txt = _get_text(url, timeout)
    txt = txt.replace("\\/", "/").replace("\\u002F", "/")
    found, seen = [], set()
    for u in re.findall(r"https?://[^\"'<>\s\\]+", txt):
        u = _html.unescape(u).rstrip("\\,;}]")
        low = u.lower().split("?")[0]
        if any(low.endswith(e) for e in _BAD_EXT):
            continue
        if not any(h in low for h in _MEDIA_HINT):
            continue
        if u in seen:
            continue
        seen.add(u)
        found.append(u)
        if len(found) >= 8:
            break
    title = ""
    m = re.search(r"<title[^>]*>(.*?)</title>", txt, re.S | re.I)
    if m:
        title = _html.unescape(re.sub(r"<[^>]+>", "", m.group(1))).strip()[:120]
    up = ""
    m = re.search(r'"(?:nickname|author|user_name|name)"\s*:\s*"([^"]{1,40})"', txt)
    if m:
        up = m.group(1)
    dur = 0.0
    m = re.search(r'"(?:duration|video_duration)"\s*:\s*(\d{3,7})', txt)
    if m:
        try:
            d = int(m.group(1))
            dur = d / 1000.0 if d > 10000 else float(d)
        except Exception:
            pass
    if not found:
        raise RuntimeError("公开页里没找到媒体直链（多半要登录或已触发风控）")
    return found, {"title": title, "uploader": up, "duration": dur,
                   "extractor": "自研 HTML", "headers": {}}, False, \
           "自研短链/内嵌 JSON 解析（纯标准库）"


# ====================== 通道 ③：可选自部署服务 ======================
def _api_base():
    try:
        import ffmpeg_bootstrap as FB
        p = FB.app_dir() / "BiliWav组件" / "sv_api.txt"
        if p.is_file():
            v = p.read_text(encoding="utf-8").strip().splitlines()[0].strip()
            return v.rstrip("/") if v.startswith("http") else ""
    except Exception:
        pass
    return os.environ.get("BILIWAV_SV_API", "").rstrip("/")


def _via_api(url, log=None, timeout=8):
    """用户自部署的公开解析服务（如 Douyin_TikTok_Download_API），通用 /parse 探测。"""
    base = _api_base()
    if not base:
        raise RuntimeError("未配置自部署服务")
    log = log or (lambda s: None)
    for ep in ("/api/parse", "/parse"):
        try:
            q = base + ep + "?" + urllib.parse.urlencode({"url": url})
            with urllib.request.urlopen(urllib.request.Request(
                    q, headers={"User-Agent": UA}), timeout=timeout) as r:
                d = json.loads(r.read().decode("utf-8", "ignore"))
            data = d.get("data") or d
            urls = []
            for k in ("url", "play_addr", "music", "audio", "urls", "url_list"):
                v = data.get(k) if isinstance(data, dict) else None
                if isinstance(v, str) and v.startswith("http"):
                    urls.append(v)
                elif isinstance(v, list):
                    urls += [x for x in v if isinstance(x, str) and x.startswith("http")]
            if urls:
                meta = {"title": str(data.get("title") or ""),
                        "uploader": str(data.get("author") or data.get("uploader") or ""),
                        "duration": float(data.get("duration") or 0),
                        "extractor": "自部署服务", "headers": {}}
                return urls[:6], meta, False, "自部署解析服务 " + ep
        except Exception:
            continue
    raise RuntimeError("自部署服务也没解析出来")


def resolve(url, pid=None, log=None, timeout=25, allow_html=True):
    """统一入口：短链展开 → 认平台 → 三条通道依次尝试。

    返回 dict：ok / pid / platform / title / uploader / duration / urls /
              pure_audio / source / page_url / note。不抛异常给界面。
    """
    log = log or (lambda s: None)
    url = (url or "").strip()
    if not url.startswith("http"):
        return {"ok": False, "note": "先粘贴一条完整的公开作品链接（含 https://）"}
    final = expand(url)
    pid = pid or match_platform(final) or match_platform(url) or "unknown"
    p = _BY_PID.get(pid)
    name = p[1] if p else "未知平台（yt-dlp generic）"
    can = p[7] if p else None
    if can is False:
        return {"ok": False, "pid": pid, "platform": name, "page_url": final,
                "note": p[8] if p else ""}
    errs = []
    strategies = []
    if ytdlp_present():
        strategies.append(("yt-dlp", lambda: _via_ytdlp(final, log, timeout)))
    if _api_base():
        strategies.append(("自部署服务", lambda: _via_api(final, log)))
    if allow_html:
        strategies.append(("自研 HTML", lambda: _via_html(final, log)))
    for label, fn in strategies:
        try:
            urls, meta, pure, src = fn()
            if urls:
                return {"ok": True, "pid": pid, "platform": name,
                        "title": meta.get("title", ""), "uploader": meta.get("uploader", ""),
                        "duration": meta.get("duration", 0), "urls": urls,
                        "pure_audio": pure, "source": src, "page_url": final,
                        "headers": meta.get("headers") or {},
                        "note": ("有独立音轨，直接下音频" if pure else
                                 "没独立音轨：下含音轨的视频后本地解成 WAV")}
        except Exception as exc:
            errs.append("%s：%s" % (label, str(exc)[:110]))
            log("    %s 没成：%s" % (label, str(exc)[:110]))
    return {"ok": False, "pid": pid, "platform": name, "page_url": final,
            "note": "；".join(errs) or "没有可用解析通道（可先点「装解析库」）"}


# ====================== 落盘 ======================
def _ext_of(url, pure):
    low = (url or "").lower().split("?")[0]
    for e in ("m4a", "mp3", "webm", "opus", "aac", "mp4", "flv"):
        if low.endswith("." + e):
            return e
    return "m4a" if pure else "mp4"


def download(res, name, log, cancel=None, ffmpeg="", prog=None):
    """把解析结果存成音频文件。返回 (Path, 说明)。

    · 有独立音轨 → 直存原始音轨（无需 ffmpeg）
    · 只有含音轨的视频 → 系统 Media Foundation 解 PCM 写 WAV，
      已有 ffmpeg 兜底；都不行则保留视频并明说，不假装是纯音频。
    """
    import download as D, naming as NM, mf_wav as MF, subprocess
    urls = res.get("urls") or []
    if not urls:
        raise RuntimeError("没有可用直链")
    ext = _ext_of(urls[0], res.get("pure_audio"))
    out = NM.out_dir("音乐")
    stem = NM.safe_name(name)
    final = NM.unique_final(out / ("%s.%s" % (stem, ext)), log)
    tmp = out / ("%s.tmp.%s" % (stem, ext))
    p = D.download_raw(urls, final, tmp, "", log, cancel,
                       referer=res.get("page_url", ""), prog=prog)
    if res.get("pure_audio"):
        return p, "原始音轨直存（%s），无需转码组件" % ext
    # 含音轨视频 → 本地解 WAV
    wav = out / ("%s.wav" % stem)
    try:
        if MF.available():
            MF.to_wav(p, wav, log)
        elif ffmpeg:
            subprocess.run([ffmpeg, "-y", "-i", str(p), "-vn",
                            "-c:a", "pcm_s16le", "-ar", "44100", "-ac", "2", str(wav)],
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                           timeout=180, check=True)
        else:
            return p, ("这个平台只给含音轨的视频流，本机也没有解码组件；"
                       "已保存 %s，可用浏览器/播放器听，或装组件后再转 WAV" % p.name)
        if wav.is_file() and wav.stat().st_size > 44:
            try:
                p.unlink(missing_ok=True)
            except Exception:
                pass
            return wav, "含音轨视频 → 本地系统解码转 WAV（零外网组件）"
    except Exception as exc:
        log("    本地解码没成：%s" % str(exc)[:120])
    return p, ("本地解码没成，已保留含音轨的 %s，不会塞给你一个坏音频" % p.name)


def audio_urls(it):
    """给 providers.AUDIO_FETCHERS 用：从全网搜条目解析短视频音频直链。"""
    u = (it.get("extra") or {}).get("sv_url") or it.get("page_url") or ""
    if not u or not u.startswith("http"):
        return []
    try:
        r = resolve(u, pid=it.get("pid"), timeout=15, allow_html=True)
        return r["urls"] if r.get("ok") and r.get("pure_audio") else []
    except Exception:
        return []


def summary():
    tiers = {}
    for p in SV_PLATFORMS:
        tiers[p[2]] = tiers.get(p[2], 0) + 1
    return ("%d 个短视频/视频平台（%s）｜yt-dlp：%s"
            % (len(SV_PLATFORMS),
               "、".join("%s %d" % (k, v) for k, v in tiers.items()),
               "已就绪" if ytdlp_present() else "待自动补全"))
