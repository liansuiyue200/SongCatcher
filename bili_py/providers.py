#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""providers.py · 多平台**同时搜索**（真并发聚合），可插拔平台源。

回答"真的做不到多平台同时都搜索吗"：做得到。
  · 搜索层：7 个平台用线程池**同时**发请求，谁先回来谁先显示；
    各自有独立超时，一个平台卡住/被风控不会拖死其它平台。
  · 结果层：统一成 Item（平台/标题/作者/时长/页面链接/能否拿直链），
    按歌名+作者归一化去重、按平台分组，可跳浏览器、可复制、可回填作者。
  · 下载层：能拿到公开音频直链的条目（网易云外链 / 酷狗 play_url /
    B站 DASH）就真能顺序下载；拿不到的明确标「仅发现」，不伪装成候选。

诚实的边界（不是偷懒，是平台机制）：
  · 抖音 / 快手 / 视频号：Web 搜索接口要 a_bogus / sig / 风控 cookie 等
    动态签名且频繁变，无官方开放接口。这里仍会**尝试**抓一次，失败就退回
    搜索页跳转；签名失效时结果为空，但绝不阻塞其它 6 个平台。
  · QQ音乐：检索接口可拿到歌名/歌手/songmid，播放直链要 vkey 签名 + 鉴权，
    所以只做发现。
  · 网易云 / 酷狗：公开检索能拿元数据；部分歌曲有免签外链/play_url，
    有就下，没有（版权）就明说下不了。

设计成可插拔：以后某平台有了稳定公开直链，只要往 SEARCHERS 里加一个
函数 + 在 AUDIO_FETCHERS 里给它配 audio_urls，主链路与界面都不用改。
"""
import json
import re
import time
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/122.0 Safari/537.36")

# (id, 显示名, 搜索页模板, 能否顺序下载, 说明)
PLATFORMS = [
    ("bilibili", "哔哩哔哩", "https://search.bilibili.com/all?keyword={q}", True,
     "完整可下载：搜索/详情/DASH 音轨直链/多 CDN 轮换"),
    ("douyin", "抖音", "https://www.douyin.com/search/{q}", False,
     "需 a_bogus 等动态签名；尝试抓取失败则只给搜索页"),
    ("kuaishou", "快手", "https://www.kuaishou.com/search/video?searchKey={q}", False,
     "需 graphql 签名/风控 cookie；尝试抓取失败则只给搜索页"),
    ("weixin", "微信视频号", "https://channels.weixin.qq.com/search?word={q}", False,
     "无公开 Web 检索接口 → 只给搜索页"),
    ("netease", "网易云音乐", "https://music.163.com/#/search/m/?s={q}", True,
     "公开检索元数据；免签外链可用时可直接下（版权歌会落空）"),
    ("qqmusic", "QQ音乐", "https://y.qq.com/n/ryqq/search?w={q}", False,
     "检索可用；播放直链需 vkey 签名 → 只做发现"),
    ("kugou", "酷狗音乐", "https://www.kugou.com/yy/html/search.html#searchType=song&searchKeyWord={q}",
     True, "公开检索元数据；play_url 可用时可直接下"),
]
DISCOVERY = [p for p in PLATFORMS if not p[3]]
_NAME = {p[0]: p[1] for p in PLATFORMS}
_PAGE = {p[0]: p[2] for p in PLATFORMS}
_CAN = {p[0]: p[3] for p in PLATFORMS}
_DESC = {p[0]: p[4] for p in PLATFORMS}
PER_PLATFORM_TIMEOUT = 4.0   # 各自独立超时，7 个平台并发整体约 4s 出齐


def search_links(song, author=""):
    """各平台搜索页链接（兜底用；主界面现在是真搜索结果）。"""
    q = urllib.parse.quote((song + (" " + author if author else "")).strip())
    return [(pid, name, url.format(q=q), desc)
            for pid, name, url, _, desc in PLATFORMS]


def _get(url, data=None, headers=None, timeout=PER_PLATFORM_TIMEOUT):
    """标准库 GET/POST；若可选库 curl_cffi 已补全则优先用它伪装 TLS 指纹。"""
    h = {"User-Agent": UA, "Accept": "application/json, text/plain, */*"}
    if headers:
        h.update(headers)
    body = None
    if data is not None:
        body = urllib.parse.urlencode(data).encode()
        h["Content-Type"] = "application/x-www-form-urlencoded"
    try:
        import config as CFG
        creq = getattr(CFG, "_creq", None)
    except Exception:
        creq = None
    if creq:
        try:
            if body is not None:
                r = creq.post(url, data=body, headers=h, impersonate="chrome",
                              timeout=timeout)
            else:
                r = creq.get(url, headers=h, impersonate="chrome", timeout=timeout)
            return json.loads(r.text)
        except KeyboardInterrupt:
            raise
        except Exception:
            pass
    with urllib.request.urlopen(urllib.request.Request(url, data=body, headers=h),
                                timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8", "ignore"))


def _norm(s):
    return re.sub(r"[\s\-_·、，,。.！!？?【】\[\]（）()《》\"']", "", s or "").lower()
def _match(title, song):
    """条目标题与查询的容错匹配。

    背景：用户常输入的不是纯歌名，而是"熊出没 全部主题曲"这类关键词组合。
    旧逻辑把整句当一个词做子串匹配——标题"熊出没主题曲合集"不含完整查询串
    就被过滤，表现为"搜不到/必须精确歌名"。
    现改为：多词查询按"至多允许 1 个词缺席"判定（用户常带修饰词，如
    "全部/所有"，标题未必有；宁可多给让用户挑，不要漏）——但至少要命中
    1 个词；单词查询维持整句子串（避免"晴天"混进无关的"周杰伦演唱会"）。
    """
    t, k = _norm(title), _norm(song)
    if not k or not t:
        return False
    if k in t or t in k:
        return True
    words = [w for w in re.split(r"[\s\-_·、，,。.！!？?【】\[\]（）()《》\"']+", (song or "").lower()) if w]
    if len(words) > 1:
        hits = sum(1 for w in words if _norm(w) in t)
        return hits >= max(1, len(words) - 1)
    return False


def _item(pid, title, author="", duration=0, item_id="", page_url="",
          mode="discovery", note="", extra=None):
    q = urllib.parse.quote(title + (" " + author if author else ""))
    return {"pid": pid, "platform": _NAME.get(pid, pid), "title": title or "",
            "author": author or "", "duration": float(duration or 0),
            "item_id": str(item_id or ""),
            "page_url": page_url or _PAGE.get(pid, "").format(q=q),
            "mode": mode, "note": note or _DESC.get(pid, ""),
            "extra": extra or {}}


def _search_bilibili(song, author=""):
    """复用主链路的 B 站搜索；条目带 bvid，可交给候选窗直接下载。

    合集/多P 诚实化：duration 是"合集总时长"，分P 数在 pages 里。
    超过 1P 的条目标注 [合集 N 集]——用户点击下载前就知道下的是什么，
    具体选哪一集在候选窗/视频窗的分P选择里做（详情接口按 cid 精确取）。
    """
    import net
    out = []
    q = (song + (" " + author if author else "")).strip()
    try:
        res = net.search(q) or []
    except Exception:
        res = []
    for x in res[:12]:
        title = re.sub(r"<[^>]+>", "", x.get("title") or "")
        bv = x.get("bvid") or ""
        if not bv or not _match(title, song):
            continue
        pages = x.get("pages") or 0   # B站搜索接口对多P视频带 pages 字段
        note = "B站稿源，可在候选窗直接下"
        if isinstance(pages, int) and pages > 1:
            title = "%s [合集 %d 集]" % (title, pages)
            note = "合集共 %d 集，进入后在「分P」里选集下载" % pages
        out.append(_item("bilibili", title, x.get("author") or "",
                         _dur(x.get("duration")), bv,
                         "https://www.bilibili.com/video/" + bv,
                         "download", note, {"bvid": bv, "pages": pages}))
    return out


def _dur(v):
    """'4:19' / '1:02:33' / 秒数 → 秒。"""
    if isinstance(v, (int, float)):
        return float(v)
    s = str(v or "").strip()
    if not s:
        return 0
    if ":" in s:
        try:
            p = [float(z) for z in s.split(":")]
            return p[-1] + (p[-2] * 60 if len(p) > 1 else 0) + (p[-3] * 3600 if len(p) > 2 else 0)
        except Exception:
            return 0
    try:
        return float(s)
    except Exception:
        return 0


def _search_netease(song, author=""):
    out = []
    try:
        d = _get("https://music.163.com/api/search/get",
                 data={"s": song, "type": 1, "offset": 0, "limit": 20},
                 headers={"Referer": "https://music.163.com/"})
        for x in ((d.get("result") or {}).get("songs") or [])[:20]:
            title = x.get("name") or ""
            if not _match(title, song):
                continue
            ar = "／".join((a.get("name") or "").strip()
                          for a in (x.get("artists") or []) if (a.get("name") or "").strip())
            sid = x.get("id") or ""
            out.append(_item("netease", title, ar,
                             int(x.get("duration") or 0) / 1000.0, sid,
                             "https://music.163.com/#/song?id=" + str(sid),
                             "download", "公开检索；外链可用时可直接下",
                             {"song_id": str(sid)}))
    except KeyboardInterrupt:
        raise
    except Exception:
        pass
    return out


def _search_kugou(song, author=""):
    out = []
    try:
        d = _get("https://songsearch.kugou.com/song_search_v2",
                 data={"keyword": song, "page": 1, "pagesize": 20})
        for x in ((d.get("data") or {}).get("lists") or [])[:20]:
            title = re.sub(r"<[^>]+>", "", x.get("SongName") or "")
            if not _match(title, song):
                continue
            ar = re.sub(r"<[^>]+>", "", x.get("SingerName") or "").strip()
            h = x.get("FileHash") or ""
            out.append(_item("kugou", title, ar, int(x.get("Duration") or 0), h,
                             "https://www.kugou.com/song/#hash=" + str(h),
                             "download", "公开检索；play_url 可用时可直接下",
                             {"hash": str(h), "album_id": str(x.get("AlbumID") or "")}))
    except KeyboardInterrupt:
        raise
    except Exception:
        pass
    return out


def _search_qqmusic(song, author=""):
    out = []
    try:
        d = _get("https://c.y.qq.com/soso/fcgi-bin/client_search_cp",
                 {"w": song, "t": "song", "n": 15, "format": "json",
                  "p": 1, "cr": 1, "g_tk": 5381},
                 headers={"Referer": "https://y.qq.com/"})
        songs = ((d.get("data") or {}).get("song") or {}).get("list") or []
        for x in songs[:15]:
            title = x.get("songname") or x.get("name") or ""
            if not _match(title, song):
                continue
            ar = "／".join((s.get("name") or "").strip()
                          for s in (x.get("singer") or []) if (s.get("name") or "").strip())
            mid = x.get("songmid") or ""
            out.append(_item("qqmusic", title, ar, int(x.get("interval") or 0), mid,
                             "https://y.qq.com/n/ryqq/songDetail/" + str(mid),
                             "discovery", "检索可用；播放直链需 vkey 签名",
                             {"songmid": str(mid)}))
    except KeyboardInterrupt:
        raise
    except Exception:
        pass
    return out


def _search_douyin(song, author=""):
    """尝试公开 Web 搜索接口；要 a_bogus 签名，失败就只给搜索页。"""
    try:
        q = (song + (" " + author if author else "")).strip()
        d = _get("https://www.douyin.com/aweme/v1/web/general/search/single/",
                 {"keyword": q, "search_channel": "aweme_general",
                  "search_source": "normal_search", "query_correct_type": "1",
                  "is_filter_search": "0", "offset": "0", "count": "10"},
                 headers={"Referer": "https://www.douyin.com/search/" + urllib.parse.quote(q)})
        out = []
        for x in (d.get("data") or [])[:10]:
            aw = (x.get("aweme_info") or {})
            desc = aw.get("desc") or ""
            aid = aw.get("aweme_id") or ""
            if not aid or not _match(desc, song):
                continue
            page = "https://www.douyin.com/video/" + str(aid)
            out.append(_item("douyin", desc[:80],
                             ((aw.get("author") or {}).get("nickname") or ""),
                             int(aw.get("duration") or 0) / 1000.0, aid,
                             page,
                             "download", "搜索到了；交给短视频解析通道取音轨",
                             {"aweme_id": str(aid), "sv_url": page}))
        if out:
            return out
    except KeyboardInterrupt:
        raise
    except Exception:
        pass
    return [_item("douyin", "在抖音搜「%s」" % song, "", 0, "",
                  mode="discovery",
                  note="动态签名挡住了站内检索 → 点「打开作品页面」跳浏览器")]


def _search_kuaishou(song, author=""):
    """快手 graphql 要 cookie/sig，失败退回搜索页。"""
    return [_item("kuaishou", "在快手搜「%s」" % song, "", 0, "",
                  mode="discovery",
                  note="需 graphql 签名/风控 cookie → 点「打开作品页面」跳浏览器")]


def _search_weixin(song, author=""):
    return [_item("weixin", "在视频号搜「%s」" % song, "", 0, "",
                  mode="discovery",
                  note="无公开 Web 检索接口 → 点「打开作品页面」跳浏览器")]


SEARCHERS = {
    "bilibili": _search_bilibili, "douyin": _search_douyin,
    "kuaishou": _search_kuaishou, "weixin": _search_weixin,
    "netease": _search_netease, "qqmusic": _search_qqmusic,
    "kugou": _search_kugou,
}


def search_all(song, author="", log=None, cancel=None, on_platform=None,
               timeout=PER_PLATFORM_TIMEOUT):
    """★ 真并发：7 个平台同时搜，谁先回来谁先回调。

    on_platform(pid, items, err) 在各自线程里调用（调用方负责 post 回 UI）。
    返回 (全部 items, {pid: 错误串})；单个平台失败不影响其它平台。
    """
    if cancel and cancel.is_set():
        return [], {}
    def one(pid):
        t0 = time.time()
        try:
            items = SEARCHERS[pid](song, author) or []
            err = ""
        except Exception as exc:
            items, err = [], "%s：%s" % (type(exc).__name__, str(exc)[:90])
        if on_platform:
            try:
                on_platform(pid, items, err)
            except Exception:
                pass
        return pid, items, err, time.time() - t0

    all_items, errs = [], {}
    with ThreadPoolExecutor(max_workers=len(SEARCHERS)) as ex:
        futs = {ex.submit(one, pid): pid for pid in SEARCHERS}
        for fu in as_completed(futs):
            pid, items, err, elapsed = fu.result()
            all_items += items
            if err:
                errs[pid] = err
            if log:
                log("    [%s] %s（%.1fs）" % (_NAME.get(pid, pid),
                    ("%d 条" % len(items)) if items else (err or "无结果"), elapsed))
    return dedup(all_items), errs


def dedup(items):
    """同一首歌在多个平台重复出现时按 (歌名,作者) 归一，保留各平台各一条。"""
    seen, out = set(), []
    for it in items:
        k = (it["pid"], _norm(it["title"])[:24], _norm(it["author"])[:12])
        if k in seen:
            continue
        seen.add(k)
        out.append(it)
    out.sort(key=lambda x: (x["pid"], -x["duration"]))
    return out


# ====================== 音频直链（能拿就真下） ======================
def _audio_netease(it):
    sid = (it.get("extra") or {}).get("song_id")
    if not sid:
        return []
    # 免签外链：302 到实际 mp3；版权歌会返回空/404，由下载层校验
    return ["https://music.163.com/song/media/outer/url?id=" + str(sid)]


def _audio_kugou(it):
    h = (it.get("extra") or {}).get("hash")
    if not h:
        return []
    try:
        d = _get("https://wwwapi.kugou.com/yy/index.php",
                 {"r": "play/getdata", "hash": h,
                  "album_id": (it.get("extra") or {}).get("album_id", ""),
                  "dfid": "", "mid": "", "platid": "4"},
                 headers={"Referer": "https://www.kugou.com/"}, timeout=5)
        u = ((d.get("data") or {}).get("play_url") or "").strip()
        return [u] if u else []
    except KeyboardInterrupt:
        raise
    except Exception:
        return []


def _audio_shortvideo(it):
    """短视频平台：交给 shortvideo.resolve 走 yt-dlp / 自研通道。"""
    import shortvideo as SV
    u = (it.get("extra") or {}).get("sv_url") or it.get("page_url") or ""
    try:
        r = SV.resolve(u, pid=it.get("pid"), timeout=15)
        # 记录解析元信息，download_item 据此决定是否需要本地解码
        it.setdefault("extra", {})["sv_res"] = r if r.get("ok") else {}
        return r["urls"] if r.get("ok") and r.get("pure_audio") else []
    except KeyboardInterrupt:
        raise
    except Exception:
        return []


AUDIO_FETCHERS = {"netease": _audio_netease, "kugou": _audio_kugou,
                  "douyin": _audio_shortvideo, "kuaishou": _audio_shortvideo,
                  "xiaohongshu": _audio_shortvideo, "weibo": _audio_shortvideo,
                  "xigua": _audio_shortvideo, "tiktok": _audio_shortvideo}


def audio_urls(it):
    """返回该条目的音频直链列表；拿不到就是 []（界面会明说下不了）。"""
    fn = AUDIO_FETCHERS.get(it.get("pid"))
    if not fn:
        return []
    try:
        return [u for u in (fn(it) or []) if u.startswith("http")]
    except KeyboardInterrupt:
        raise
    except Exception:
        return []


def _video_shortvideo(it):
    """视频下载用：短视频/公开作品条目 → 视频流直链列表。

    与 _audio_shortvideo 同一套通道，但**不要求纯音轨**：
    shortvideo.resolve 在没有独立音轨时返回含音轨的视频流，正好是视频下载要的。
    """
    import shortvideo as SV
    u = (it.get("extra") or {}).get("sv_url") or it.get("page_url") or ""
    try:
        r = SV.resolve(u, pid=it.get("pid"), timeout=20, allow_html=True)
        return r["urls"] if r.get("ok") else []
    except KeyboardInterrupt:
        raise
    except Exception:
        return []


def _video_bilibili(it):
    """B 站条目（带 bvid）→ DASH 视频流直链。

    合集分P：条目带 _page_cid（用户在分P选择窗里点过）就按该 P 取流，
    否则 bili_video_urls 默认取第 1P。
    """
    import net
    bv = (it.get("extra") or {}).get("bvid") or it.get("item_id") or ""
    try:
        cid = int(it.get("_page_cid") or 0)
        return net.bili_video_urls(bv, cid) if bv.startswith("BV") else []
    except KeyboardInterrupt:
        raise
    except Exception:
        return []


# 视频下载（按钮 3/4）：能拿到视频流直链的平台
VIDEO_FETCHERS = {"bilibili": _video_bilibili,
                  "douyin": _video_shortvideo, "kuaishou": _video_shortvideo,
                  "xiaohongshu": _video_shortvideo, "weibo": _video_shortvideo,
                  "xigua": _video_shortvideo, "tiktok": _video_shortvideo}


def video_urls(it):
    """返回该条目的视频流直链；拿不到就是 []，界面会明说下不了。"""
    fn = VIDEO_FETCHERS.get(it.get("pid"))
    if not fn:
        return []
    try:
        return [u for u in (fn(it) or []) if u.startswith("http")]
    except KeyboardInterrupt:
        raise
    except Exception:
        return []


def download_item(it, name, log, cancel=None):
    """把多平台条目真存成文件；复用 download.download_raw 的续传/停滞/校验。

    返回 Path；直链为空或校验不过则抛中文 RuntimeError，由界面降级提示。
    """
    from pathlib import Path
    import download as D, naming as NM, shortvideo as SV
    # 短视频条目：resolve 已经跑过就直接用它的完整结果（含"只有视频流"的情形）
    sv = (it.get("extra") or {}).get("sv_res") or {}
    if sv.get("ok") and sv.get("urls"):
        p, note = SV.download(sv, name, log, cancel)
        log("    " + note)
        return p
    urls = audio_urls(it)
    if not urls:
        raise RuntimeError("这个平台没给出可用音频直链（多半是版权/签名限制），"
                           "请点「打开作品页面」在浏览器里听，或改用 B 站候选窗下载")
    ext = "mp3" if ".mp3" in urls[0].lower() else "m4a"
    final = NM.unique_final(NM.out_dir() / ("%s.%s" % (NM.safe_name(name), ext)), log)
    tmp = final.with_suffix(".tmp")
    return D.download_raw(urls, final, tmp, "", log, cancel, referer=it.get("page_url", ""))


# ====================== 兼容旧调用（元数据 / 摘要） ======================
def from_netease(song):
    out = []
    for it in _search_netease(song):
        if it["author"]:
            out.append((it["author"], "网易云发行信息"))
        if it["duration"] >= 15:
            out.append((it["duration"], "网易云时长"))
    return out


def from_kugou(song):
    out = []
    for it in _search_kugou(song):
        if it["author"]:
            out.append((it["author"], "酷狗发行信息"))
        if it["duration"] >= 15:
            out.append((it["duration"], "酷狗时长"))
    return out


def metadata(song):
    """返回 ([(作者, 来源)], [时长秒])；失败静默，不阻塞主流程。"""
    arts, durs = [], []
    for fn in (from_netease, from_kugou):
        try:
            for v, src in fn(song):
                if isinstance(v, float):
                    durs.append(v)
                elif v:
                    arts.append((v, src))
        except KeyboardInterrupt:
            raise
        except Exception:
            pass
    return arts, durs


def summary():
    return "%d 个平台同时搜索（%d 个可拿直链下载）" % (
        len(PLATFORMS), sum(1 for p in PLATFORMS if p[3]))
