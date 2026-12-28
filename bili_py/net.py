#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""net.py · B 站接口层：访客 Cookie、搜索、详情、音轨直链解析。

所有 HTTP 都走标准库 urllib（curl_cffi 可选加速），不依赖 yt-dlp。
接口失败抛 RuntimeError 并带 URL 线索，不静默吞异常。
"""
import json
import urllib.parse
import urllib.request

from config import MAX_CDN, UA, _creq, COOKIE_STRING

def bili_url(bvid: str) -> str:
    return "https://www.bilibili.com/video/" + bvid


def bootstrap_cookies():
    global COOKIE_STRING
    if COOKIE_STRING:
        return
    try:
        if _creq:
            raw = _creq.get("https://www.bilibili.com/", impersonate="chrome",
                            timeout=12).headers.get("set-cookie", "")
        else:
            req = urllib.request.Request("https://www.bilibili.com/", headers={"User-Agent": UA})
            with urllib.request.urlopen(req, timeout=12) as r:
                raw = "; ".join(r.headers.get_all("Set-Cookie") or [])
        got = [p.split(";")[0].strip() for p in raw.split(",") if "buvid" in p.lower()]
        if got:
            COOKIE_STRING = "; ".join(got)
    except Exception:
        pass


def bili_get(url: str):
    headers = {"User-Agent": UA, "Referer": "https://www.bilibili.com/",
               "Accept": "application/json, text/plain, */*"}
    if COOKIE_STRING:
        headers["Cookie"] = COOKIE_STRING
    try:
        if _creq:
            return json.loads(_creq.get(url, headers=headers,
                                        impersonate="chrome", timeout=15).text)
        with urllib.request.urlopen(urllib.request.Request(url, headers=headers), timeout=15) as r:
            return json.loads(r.read().decode("utf-8"))
    except Exception as exc:
        raise RuntimeError("接口失败：%s" % str(exc)[:120])


def search(keyword: str) -> list:
    q = urllib.parse.quote(keyword)
    d = bili_get("https://api.bilibili.com/x/web-interface/search/type"
                 "?search_type=video&keyword=" + q + "&page=1")
    if not d or d.get("code") != 0:
        return []
    return (d.get("data") or {}).get("result") or []


def view_stat(bvid: str):
    d = bili_get("https://api.bilibili.com/x/web-interface/view?bvid=" + bvid)
    if not d or d.get("code") != 0:
        return None
    x = d.get("data") or {}
    return {"title": x.get("title", ""), "up": (x.get("owner") or {}).get("name", ""),
            "stat": x.get("stat") or {}, "duration": x.get("duration", 0),
            "cid": x.get("cid", 0)}


def bili_audio_urls(bvid: str, cid: int = 0) -> list:
    """直接走 B 站 playurl 接口拿 DASH 纯音轨直链，不依赖 yt-dlp。

    与安卓端 Downloader.resolveAudioUrls 同口径：dash.audio[0].baseUrl 为主，
    backupUrl 作备用 CDN；按 host 去重后最多 MAX_CDN 条。
    老视频没有 dash 时退回 durl[0].url（音画混合，ffmpeg -vn 会丢掉视频）。
    """
    if not cid:
        d = bili_get("https://api.bilibili.com/x/web-interface/view?bvid=" + bvid)
        cid = ((d or {}).get("data") or {}).get("cid", 0) if d else 0
    if not cid:
        return []
    u = ("https://api.bilibili.com/x/player/playurl?bvid=" + bvid
         + "&cid=" + str(cid) + "&qn=16&fnval=16&fnver=0&fourk=0")
    data = (bili_get(u) or {}).get("data") or {}

    urls, hosts = [], set()

    def add(x):
        if not x:
            return
        try:
            h = urllib.parse.urlsplit(x).netloc
        except Exception:
            return
        if h and h not in hosts:
            hosts.add(h)
            urls.append(x)

    dash = data.get("dash") or {}
    audio = dash.get("audio") or []
    if audio:
        # 按码率降序，优先高码率那条音轨
        audio = sorted(audio, key=lambda a: -(a.get("bandwidth") or 0))
        a = audio[0]
        add(a.get("baseUrl") or a.get("base_url"))
        bak = a.get("backupUrl") or a.get("backup_url") or []
        if isinstance(bak, str):
            bak = [bak]
        for b in bak:
            add(b)
    if not urls:
        durl = data.get("durl") or []
        if durl:
            add((durl[0] or {}).get("url"))
    return urls[:MAX_CDN]


def bili_video_urls(bvid: str, cid: int = 0) -> list:
    """B 站 DASH 视频流直链（按钮 3「通过模糊搜索下载视频」用）。

    与 bili_audio_urls 同口径：dash.video 按带宽降序取第一条，
    baseUrl 为主、backupUrl 作备用 CDN；无 dash 时退回 durl 的音画混合流。
    注意 DASH 视频流不含音频，单独存成 mp4 是"无声画面"，界面会写明。
    """
    import urllib.parse
    if not cid:
        d = bili_get("https://api.bilibili.com/x/web-interface/view?bvid=" + bvid)
        cid = ((d or {}).get("data") or {}).get("cid", 0) if d else 0
    if not cid:
        return []
    u = ("https://api.bilibili.com/x/player/playurl?bvid=" + bvid
         + "&cid=" + str(cid) + "&qn=64&fnval=16&fnver=0&fourk=0")
    data = (bili_get(u) or {}).get("data") or {}
    urls, hosts = [], set()
    def add(x):
        if not x:
            return
        try:
            h = urllib.parse.urlsplit(x).netloc
        except Exception:
            return
        if h and h not in hosts:
            hosts.add(h)
            urls.append(x)
    dash = data.get("dash") or {}
    video = dash.get("video") or []
    if video:
        video = sorted(video, key=lambda v: -(v.get("bandwidth") or 0))
        v = video[0]
        add(v.get("baseUrl") or v.get("base_url"))
        bak = v.get("backupUrl") or v.get("backup_url") or []
        if isinstance(bak, str):
            bak = [bak]
        for b in bak:
            add(b)
    if not urls:
        for d in (data.get("durl") or [])[:3]:
            add((d or {}).get("url"))
    return urls[:MAX_CDN] if "MAX_CDN" in globals() else urls[:8]




def bili_play_dash(bvid: str, cid: int = 0, qn: int = 64) -> dict:
    """B 站 playurl 的 DASH 流信息（v7.8 视频双流下载用）。
    返回 {"video": [url,...], "audio": [url,...], "mixed": [url,...]}：
      · video：DASH 纯视频流（按带宽降序，baseUrl+backupUrl，host 去重）
      · audio：DASH 纯音轨（按码率降序，同上；老视频可能为空）
      · mixed：无 dash 时的 durl 音画混合流（本身有声，直接下即可，不用合流）
    与 bili_video_urls / bili_audio_urls 同口径，一次请求同时拿两路流：
    下载时二次请求不仅慢，直链有时效还可能换 CDN，合流用必须同批直链。
    """
    import urllib.parse
    if not cid:
        d = bili_get("https://api.bilibili.com/x/web-interface/view?bvid=" + bvid)
        cid = ((d or {}).get("data") or {}).get("cid", 0) if d else 0
    if not cid:
        return {"video": [], "audio": [], "mixed": []}
    u = ("https://api.bilibili.com/x/player/playurl?bvid=" + bvid
         + "&cid=" + str(cid) + "&qn=" + str(qn) + "&fnval=16&fnver=0&fourk=0")
    data = (bili_get(u) or {}).get("data") or {}

    def add(urls, hosts, x):
        if not x:
            return
        try:
            h = urllib.parse.urlsplit(x).netloc
        except Exception:
            return
        if h and h not in hosts:
            hosts.add(h)
            urls.append(x)

    out = {"video": [], "audio": [], "mixed": []}
    hosts = set()
    dash = data.get("dash") or {}
    vs = dash.get("video") or []
    if vs:
        vs = sorted(vs, key=lambda v: -(v.get("bandwidth") or 0))
        v = vs[0]
        add(out["video"], hosts, v.get("baseUrl") or v.get("base_url"))
        bak = v.get("backupUrl") or v.get("backup_url") or []
        if isinstance(bak, str):
            bak = [bak]
        for b in bak:
            add(out["video"], hosts, b)
    hosts2 = set()
    au = dash.get("audio") or []
    if au:
        au = sorted(au, key=lambda a: -(a.get("bandwidth") or 0))
        a = au[0]
        add(out["audio"], hosts2, a.get("baseUrl") or a.get("base_url"))
        bak = a.get("backupUrl") or a.get("backup_url") or []
        if isinstance(bak, str):
            bak = [bak]
        for b in bak:
            add(out["audio"], hosts2, b)
    if not out["video"]:
        for d in (data.get("durl") or [])[:3]:
            add(out["mixed"], hosts2, (d or {}).get("url"))
    return out


def view_pages(bvid: str) -> list:
    """取 B 站视频的分P 列表（合集/多P 视频）。

    返回 [{page, cid, part, duration}, ...]（page 从 1 起）。单P 视频返回
    1 个元素；请求失败返回 []（调用方按"没有分P 信息"降级）。
    修复背景：此前 bili_audio_urls 默认拿 view 接口的 cid——它永远是
    第 1P，多P 合集点下载只会下第一首，且无任何提示。
    """
    try:
        d = bili_get("https://api.bilibili.com/x/web-interface/view?bvid=" + bvid)
        pages = ((d or {}).get("data") or {}).get("pages") or []
        out = []
        for p in pages:
            try:
                out.append({"page": int(p.get("page") or 0),
                            "cid": int(p.get("cid") or 0),
                            "part": str(p.get("part") or ("P%d" % (p.get("page") or 1))),
                            "duration": float(p.get("duration") or 0)})
            except Exception:
                continue
        return out
    except Exception:
        return []


def player_vod(bvid: str, cid: int) -> dict:
    """取 B 站 播放信息（含章节高能条目 viewPoints）。

    章节 viewPoints 每项含 from/to（秒）与 content（章节名）；可以此做
    「按章节剪切」。接口不可用/无章节时返回空 dict，调用方自行降级。
    """
    try:
        u = ("https://api.bilibili.com/x/player/wbi/v2?bvid=" + bvid
             + "&cid=" + str(cid))
        d = bili_get(u)
        data = (d or {}).get("data") or {}
        vp = data.get("view_points") or []
        if not vp:
            return {}
        segs = []
        for x in vp:
            try:
                segs.append({"from": float(x.get("from") or 0),
                             "to": float(x.get("to") or 0),
                             "name": str(x.get("content") or "").strip()})
            except Exception:
                continue
        return {"segments": [s for s in segs if s["to"] > s["from"]]}
    except Exception:
        return {}
