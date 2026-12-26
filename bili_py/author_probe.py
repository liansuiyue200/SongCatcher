# -*- coding: utf-8 -*-
"""作者交叉核验：没填必选作者时，开搜顺手扒一遍，拿"真实作者"来对账。

用户的顾虑很实在：只靠 B 站搬运标题做多数投票，万一这批稿源集体把
"作词/营销词/歌名片段"当歌手，就会**一致地错**。所以加一路独立来源：

  ① B 站视频简介 + 标签（view.desc / view/detail/tag）  ← "顺手扒哔哩"
  ② B 站候选标题多数投票（artist_intel.infer）          ← 站内共识
  ③ iTunes Search API 的 artistName（正式发行信息）      ← 外部真值
  ④ 中文维基摘要里的「演唱/歌手/由…演唱」              ← 外部旁证

四路归一化投票 → consensus / external / internal / conflict / verified。
只在 **must_author 为空** 时调用；全程标准库 urllib、短超时、失败静默，
不新增依赖、不碰 ffmpeg、不弹窗、不阻塞主流程（由检索线程调用）。

设计原则：**只作为证据，不硬塞**。跟站内多数一致就抬置信度；
冲突就把两边都摆进候选下拉 + 橙色提示，最终仍由用户拍板。
"""
import json
import re
import urllib.parse
import urllib.request
from collections import defaultdict
import artist_rules as AR
import providers as PV

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36")

# 各路证据权重：正式发行信息最可信，站内标题最容易被搬运文案带偏
W_ITUNES, W_WIKI, W_DESC, W_TITLES = 3.0, 2.0, 2.0, 2.0

# 这些不是"歌手"字段，明确排除（关山酒那种把作词括号名当作者的问题）
NOT_ARTIST_FIELD = re.compile(r"作词|作曲|编曲|制作|填词|谱曲|混音|录音|出品|发行|版权")
ARTIST_FIELD = re.compile(
    r"(?:原唱|歌手|演唱者?|主唱|vocal|artist|vocalist)\s*[:：是为]?\s*"
    r"([\u4e00-\u9fa5A-Za-z0-9._／/·'（）()\- ]{2,28})", re.I)
NAME_TAIL = " ._-·|、,，;；:：'\"“”‘’()"


def _norm(s):
    return re.sub(r"\s+", "", (s or "")).lower().strip("·-_.")


def _clean(s):
    return (s or "").strip(NAME_TAIL).strip()


def _get_json(url, timeout=4, headers=None):
    h = {"User-Agent": UA, "Accept": "application/json, text/plain, */*"}
    if headers:
        h.update(headers)
    with urllib.request.urlopen(urllib.request.Request(url, headers=h),
                                timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8", "ignore"))


def _same(a, b):
    """人名归并：带括号补充的长名与主名视为同一人。"""
    x, y = _norm(a), _norm(b)
    if not x or not y:
        return False
    if x == y:
        return True
    # 去括号补充后比较
    sx = re.sub(r"[（(][^）)]*[）)]", "", x)
    sy = re.sub(r"[（(][^）)]*[）)]", "", y)
    if sx and sy and (sx == sy):
        return True
    # 短名是长名前缀（G.E.M. / G.E.M.邓紫棋），至少 2 字
    return len(sx) >= 2 and len(sy) >= 2 and (sx in sy or sy in sx)


# ====================== ① B 站简介 / 标签 ======================
def from_bilibili(cands, bili_get=None, limit=2, log=None):
    """从入选稿源的简介与标签里抓「原唱/歌手/演唱」字段。"""
    out = []
    if not bili_get or not cands:
        return out
    for c in cands[:limit]:
        bv = c.get("bvid", "")
        if not bv:
            continue
        try:
            d = bili_get("https://api.bilibili.com/x/web-interface/view?bvid=" + bv)
            desc = ((d or {}).get("data") or {}).get("desc", "") or ""
        except Exception:
            desc = ""
        blob = desc
        try:
            t = bili_get("https://api.bilibili.com/x/web-interface/view/detail/tag?bvid=" + bv)
            tags = [x.get("tag_name", "") for x in ((t or {}).get("data") or []) if isinstance(x, dict)]
            blob += "\n" + " ".join(tags)
        except Exception:
            pass
        for seg in re.split(r"[\r\n|｜、,，;；]", blob):
            if NOT_ARTIST_FIELD.search(seg):
                continue
            for m in ARTIST_FIELD.finditer(seg):
                nm = _clean(m.group(1))
                nm = re.split(r"\s{2,}|[|｜]", nm)[0].strip(NAME_TAIL)
                if 2 <= len(_norm(nm)) <= 24:
                    out.append((nm, "B站简介/标签"))
        # 标签里裸着的歌手名，由后面投票与外部源对齐再采纳，不单独硬猜
    return out


# ====================== ② 站内标题多数 ======================
def from_titles(cands, song, infer=None, log=None):
    """复用 artist_intel.infer 的跨 UP 共现打分，取前 2 名当站内证据。"""
    if not infer or not cands:
        return []
    try:
        ranked = infer(cands, song, "", priors=(), top=3)
    except Exception:
        return []
    return [(nm, "B站标题多数") for nm, cf, _ in ranked[:2] if cf >= 45]


# ====================== ③ iTunes 正式发行信息 ======================
def from_itunes(song, log=None):
    out = []
    key = _norm(song)
    if not key or len(key) < 2:
        return out
    for country in ("cn", "us"):
        try:
            u = ("https://itunes.apple.com/search?term=" + urllib.parse.quote(song) +
                 "&entity=song&limit=12&country=" + country)
            d = _get_json(u, timeout=4)
            for r in (d.get("results") or [])[:12]:
                track = _norm(r.get("trackName", ""))
                artist = _clean(r.get("artistName", ""))
                # 歌名要对得上，别把同名专辑里别的曲目歌手算进来
                if not artist or not track:
                    continue
                if key in track or track in key or (len(key) >= 4 and key[:4] in track):
                    out.append((artist, "iTunes发行信息"))
            if out:
                break
        except Exception:
            continue
    return out


# ====================== ④ 中文维基摘要 ======================
WIKI_SING = re.compile(
    r"(?:由|是)\s*([\u4e00-\u9fa5A-Za-z0-9._·'（）()\- ]{2,24})\s*"
    r"(?:演唱|主唱|所演唱|翻唱)", re.I)


def from_wikipedia(song, log=None):
    out = []
    try:
        u = ("https://zh.wikipedia.org/w/api.php?action=query&list=search"
             "&srsearch=" + urllib.parse.quote(song + " 歌曲") +
             "&srlimit=3&format=json")
        d = _get_json(u, timeout=4)
        titles = [x.get("title", "") for x in
                  (((d or {}).get("query") or {}).get("search") or [])]
        if not titles:
            return out
        u2 = ("https://zh.wikipedia.org/w/api.php?action=query&prop=extracts"
              "&exintro=1&explaintext=1&titles=" + urllib.parse.quote("|".join(titles)) +
              "&format=json")
        d2 = _get_json(u2, timeout=4)
        for pg in (((d2 or {}).get("query") or {}).get("pages") or {}).values():
            txt = (pg.get("extract") or "")[:1200]
            for seg in re.split(r"[。；\n]", txt):
                if NOT_ARTIST_FIELD.search(seg):
                    continue
                for m in ARTIST_FIELD.finditer(seg):
                    nm = _clean(m.group(1))
                    if 2 <= len(_norm(nm)) <= 24:
                        out.append((nm, "维基摘要"))
                for m in WIKI_SING.finditer(seg):
                    nm = _clean(m.group(1))
                    if 2 <= len(_norm(nm)) <= 24:
                        out.append((nm, "维基摘要"))
    except Exception:
        pass
    return out


# ====================== ⑤ 其它平台公开元数据 ======================
def from_platforms(song, log=None):
    """网易云/酷狗公开检索的正式歌手信息：B 站稿源集体错标时的独立真值。"""
    arts, _durs = PV.metadata(song)
    return [(nm, src) for nm, src in arts]


def _merge(names, weight, votes, provenance):
    """把一路里的多个名字并入投票表，同名/括号长名归并。"""
    local = defaultdict(float)
    for nm, src in names:
        nm = _clean(nm)
        if not nm or len(_norm(nm)) < 2:
            continue
        # ★ 统一裁判：简介/标签/维基/iTunes 抓来的"完整歌词版"、
        #   全大写拼音串之类，一律不许进投票表，更不许进命名窗下拉
        if not AR.valid_artist(nm)[0]:
            continue
        local[nm] += 1.0
        provenance.setdefault(src, set()).add(nm)
    for nm, cnt in local.items():
        hit = None
        for k in votes:
            if _same(k, nm):
                hit = k
                break
        if hit is None:
            votes[nm] = 0.0
            hit = nm
        elif len(_norm(nm)) > len(_norm(hit)):   # 保留更完整的长名
            votes[nm] = votes.pop(hit)
            hit = nm
        votes[hit] += weight * min(cnt, 3.0) / 3.0 * 2.0


def probe(song, cands=None, bili_get=None, infer=None, log=None):
    """四路证据汇总。任何一路失败都不影响其他路，也不抛异常。

    返回 dict：
      consensus  : 投票最高的作者（可能为 ""）
      external   : 外部资料（iTunes/维基）多数
      internal   : 站内（标题/简介标签）多数
      verified   : 内外一致且至少 2 个独立来源
      conflict   : 内外都有但不一致
      votes      : [(作者, 分数, [来源...])] 降序
      note       : 一行中文结论，直接写日志/显示在界面
    """
    say = log or (lambda s: None)
    res = {"consensus": "", "external": "", "internal": "",
           "verified": False, "conflict": False, "votes": [], "note": ""}
    if not song or not song.strip():
        return res
    cands = cands or []
    votes, prov = {}, defaultdict(set)
    ext_names, int_names = [], []

    desc = from_bilibili(cands, bili_get=bili_get, log=say)
    titles = from_titles(cands, song, infer=infer, log=say)
    itunes = from_itunes(song, log=say)
    wiki = from_wikipedia(song, log=say)
    platforms = from_platforms(song, log=say)

    _merge(desc, W_DESC, votes, prov)          # 站内
    _merge(titles, W_TITLES, votes, prov)      # 站内
    _merge(itunes, W_ITUNES, votes, prov)      # 外部
    _merge(wiki, W_WIKI, votes, prov)          # 外部
    _merge(platforms, 2.5, votes, prov)        # 外部·其它平台发行信息
    int_names = desc + titles
    ext_names = itunes + wiki + platforms

    def _top(names):
        tmp = {}
        _merge(names, 1.0, tmp, defaultdict(set))
        return max(tmp, key=tmp.get) if tmp else ""

    res["internal"] = _top(int_names)
    res["external"] = _top(ext_names)

    ranked = []
    for nm, sc in votes.items():
        srcs = sorted(s for s, ns in prov.items() if any(_same(x, nm) for x in ns))
        ranked.append((nm, round(sc, 2), srcs))
    ranked.sort(key=lambda x: (-x[1], -len(x[0]), x[0]))
    res["votes"] = ranked
    if ranked:
        res["consensus"] = ranked[0][0]

    e, i = res["external"], res["internal"]
    src_count = len({s for _, _, ss in ranked[:1] for s in ss})
    if e and i and _same(e, i):
        res["verified"] = True
        res["note"] = "已交叉核对：B站站内多数与正式发行资料一致（%s）" % (e or i)
    elif e and i and not _same(e, i):
        res["conflict"] = True
        res["note"] = "⚠ 资料打架：正式发行资料是「%s」，B站站内多数是「%s」，请从候选里挑或手填" % (e, i)
    elif e:
        res["note"] = "外部资料补上了作者「%s」（站内没推出来），本次用它做默认，仍可改" % e
    elif i:
        res["note"] = "只拿到站内共识「%s」，外部资料这次没查到，建议瞄一眼" % i
    else:
        res["note"] = "四路都没查到作者，沿用原有推断 / 可手填"
    res["source_count"] = src_count
    # 日志只留一句结论；逐条投票明细留在 res["votes"] 里给界面用，不刷屏
    say("    作者核验：%s" % res["note"])
    return res
