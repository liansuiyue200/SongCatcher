#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""duration_intel.py · 查这首歌"大概该有多长"，给一个宽松合理区间。

起因：把「短于 75 秒直接剔除」一刀切，会误杀本来就短的正式曲目
（Toby Fox / Undertale 公开 OST 里大量 30~70 秒的曲子）。
改为：先去百科/发行资料查实际时长，得到区间；**区间内正常，
区间外只大幅降权 + 打标记，绝不直接剔除**；查不到就用很宽的兜底区间。

四路来源，全部标准库 urllib、短超时、失败静默、不弹窗、不阻塞主流程：
  ① iTunes Search API 的 trackTimeMillis（正式发行信息，最准）
  ② 中文维基摘要里的「时长 / 歌曲长度 / 3:49 / X分Y秒」
  ③ 英文维基摘要里的 "Length" / "3:49"
  ④ 兜底：查不到 → (15, 900) 极宽区间，几乎不冤枉任何正式曲目

区间按"更大致一点"放宽：下限 ×0.4（最少 15 秒），上限 ×2.0（最多 900 秒）。
"""
import json
import re
import urllib.parse
import urllib.request

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/122.0 Safari/537.36")

# 「3:49」「03:49」→ 229 秒；「3分49秒」→ 229 秒
MMSS = re.compile(r"\b(\d{1,2}):([0-5]\d)\b")
CN_LEN = re.compile(r"(\d{1,2})\s*分\s*(\d{1,2})\s*秒")
LEN_HINT = re.compile(r"(?:时长|歌曲长度|长度|发表时间|length|duration|running\s*time)", re.I)

_cache = {}


def _get(url, timeout=4):
    h = {"User-Agent": UA, "Accept": "application/json, text/plain, */*"}
    with urllib.request.urlopen(urllib.request.Request(url, headers=h),
                                timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8", "ignore"))


def _norm(s):
    return re.sub(r"[\s\-_·、，,。.！!？?【】\[\]（）()《》\"']", "", s or "").lower()


def _track_match(key, track):
    t = _norm(track)
    if not key or not t:
        return False
    return key in t or t in key or (len(key) >= 4 and key[:4] in t)


def from_itunes(song):
    """正式发行时长（毫秒→秒），歌名要对得上才收。"""
    key = _norm(song)
    if len(key) < 2:
        return []
    out = []
    for country in ("us", "cn"):
        try:
            u = ("https://itunes.apple.com/search?term=" + urllib.parse.quote(song) +
                 "&entity=song&limit=15&country=" + country)
            d = _get(u)
            for r in (d.get("results") or [])[:15]:
                ms = int(r.get("trackTimeMillis") or 0)
                if 15000 <= ms <= 900000 and _track_match(key, r.get("trackName", "")):
                    out.append((ms / 1000.0, "iTunes发行时长"))
            if out:
                break
        except KeyboardInterrupt:
            raise
        except Exception:
            continue
    return out


def _from_wiki(song, lang):
    host = "zh.wikipedia.org" if lang == "zh" else "en.wikipedia.org"
    q = song + (" 歌曲" if lang == "zh" else " song")
    try:
        u = ("https://%s/w/api.php?action=query&list=search&srsearch=%s"
             "&srlimit=3&format=json" % (host, urllib.parse.quote(q)))
        d = _get(u)
        titles = [x.get("title", "") for x in
                  (((d or {}).get("query") or {}).get("search") or [])]
        if not titles:
            return []
        u2 = ("https://%s/w/api.php?action=query&prop=extracts&exintro=1"
              "&explaintext=1&titles=%s&format=json"
              % (host, urllib.parse.quote("|".join(titles))))
        d2 = _get(u2)
        vals = []
        for pg in (((d2 or {}).get("query") or {}).get("pages") or {}).values():
            txt = (pg.get("extract") or "")[:2500]
            for seg in re.split(r"[。；\n.!?]", txt):
                if not LEN_HINT.search(seg) and not MMSS.search(seg) and not CN_LEN.search(seg):
                    continue
                for m in MMSS.finditer(seg):
                    v = int(m.group(1)) * 60 + int(m.group(2))
                    if 15 <= v <= 900:
                        vals.append((float(v), "维基时长(%s)" % lang))
                for m in CN_LEN.finditer(seg):
                    v = int(m.group(1)) * 60 + int(m.group(2))
                    if 15 <= v <= 900:
                        vals.append((float(v), "维基时长(%s)" % lang))
        return vals[:6]
    except KeyboardInterrupt:
        raise
    except Exception:
        return []


def duration_range(song, log=None):
    """返回 (lo, hi, 说明, 命中值列表)；查不到给极宽兜底，绝不硬猜窄区间。

    区间是"更大致一点"的：实测值 ×0.4 ~ ×2.0，再夹到 [15, 900]。
    """
    say = log or (lambda s: None)
    key = _norm(song)
    if key in _cache:
        return _cache[key]
    vals = []
    for fn in (from_itunes,
               lambda s: _from_wiki(s, "zh"),
               lambda s: _from_wiki(s, "en")):
        try:
            vals += fn(song)
        except KeyboardInterrupt:
            raise
        except Exception:
            pass
    # 其它平台公开时长（网易云/酷狗）：中文网络歌曲在 iTunes/维基常查不到，
    # 这路补上后区间才不会动不动退化成极宽兜底
    try:
        import providers as PV
        _arts, durs = PV.metadata(song)
        vals += [(d, "平台时长") for d in durs]
    except KeyboardInterrupt:
        raise
    except Exception:
        pass
    if vals:
        nums = [v for v, _ in vals]
        lo = max(15.0, min(nums) * 0.4)
        hi = min(900.0, max(nums) * 2.0)
        if hi - lo < 30:                 # 太窄就再放宽一点，避免误伤
            lo, hi = max(15.0, lo - 20), min(900.0, hi + 30)
        info = "查到 %d 条时长资料：%s → 合理区间 %d~%d 秒" % (
            len(vals), "/".join("%d秒" % v for v, _ in vals[:4]), int(lo), int(hi))
    else:
        lo, hi = 15.0, 900.0
        info = "百科/发行资料没查到时长 → 用极宽兜底 15~900 秒（不冤枉短曲）"
    r = (lo, hi, info, vals)
    _cache[key] = r
    say("    时长资料：%s" % info)
    return r
