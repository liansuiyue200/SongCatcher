#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""selection.py · 候选筛选、热度打分、三级降级与流式选版。

产出 ("phase"/"cand"/"done") 事件流，主界面搜到一个就显示一个。
"""
import html
import math
import re
import time
from concurrent.futures import ThreadPoolExecutor

from config import (BAD_DERIV, BAD_EXTRA, BAD_GAME_INST, BAD_LIVE,
                    BAD_MENTION, BAD_WORDS, CANDIDATES, DERIVATIVE_HINTS,
                    HARD_MIN_SONG_SEC, LONG_SONG_SEC, MAX_SONG_SEC,
                    MIN_SONG_SEC, OUT_RANGE_PEN, SHORT_CLIP_WORDS,
                    SHORT_FLAG_PEN, STUDIO_GOOD)
from net import search, view_stat
import duration_intel as DI
import search_cache as SC
# relai：本地歌曲相关性判别 AI（v7.6 接入，训练方交付，纯标准库）。
# 单例延迟加载：weights 损坏/缺失时退回空模型（只剩规则层），绝不抛到主流程。
import relai_state
_RELAI_MODEL = None


def _relai_model():
    global _RELAI_MODEL
    if _RELAI_MODEL is None:
        try:
            from relai import RelevanceModel
            import os as _os
            _w = _os.path.join(_os.path.dirname(
                _os.path.abspath(__file__)), "relai", "weights.json")
            _RELAI_MODEL = RelevanceModel.load(_w)
        except Exception:
            _RELAI_MODEL = False      # False = 加载失败，用空模型兜底
    if _RELAI_MODEL is False:
        try:
            from relai import RelevanceModel as _RM
            return _RM()
        except Exception:
            return None
    return _RELAI_MODEL

_T2S_CACHE = False
def _t2s_map():
    """繁→简映射（复用 relai 高频字表，防御式加载；失败=None 原样返回）。"""
    global _T2S_CACHE
    if _T2S_CACHE is False:
        try:
            from relai.core import _T2S as _M
            _T2S_CACHE = _M
        except Exception:
            _T2S_CACHE = None
    return _T2S_CACHE

# 增补表（v7.9.4b）：relai 表偏唱词用字，这里补人名/歌名/UP名高频繁体字。
_SUPP_PAIRS = (
    "倫伦", "傑杰", "鄧邓", "陳陈", "楊杨", "孫孙", "謝谢", "黃黄",
    "劉刘", "蕭萧", "鄭郑", "馮冯", "呂吕", "溫温", "盧卢", "韓韩",
    "趙赵", "羅罗", "蔣蒋", "龔龚", "聶聂", "賈贾", "輯辑", "萬万",
    "週周", "場场", "觀观", "歡欢", "變变", "靈灵", "臺台", "灣湾",
    "兩两", "讚赞", "熱热", "東东", "聯联", "歐欧", "蘇苏", "藝艺",
    "術术", "專专", "鬧闹", "鳳凤", "險险", "讀读", "講讲", "護护",
    "環环", "蘭兰", "寶宝", "燦灿", "爛烂", "維维", "納纳", "蘋苹",
    "職职", "嚴严", "賽赛", "績绩", "償偿", "擔担", "據据", "擬拟",
)
_SUPP = str.maketrans("".join(p[0] for p in _SUPP_PAIRS),
                      "".join(p[1] for p in _SUPP_PAIRS))

def norm(s: str) -> str:
    t = s or ""
    _m = _t2s_map()
    if _m:
        t = t.translate(_m)
    t = t.translate(_SUPP)
    return re.sub(r"[\s\-_·、，,。.！!？?【】\[\]（）()《》\"']", "", t).lower()


def clean_title(s: str) -> str:
    return html.unescape(re.sub(r"<[^>]+>", "", s or "")).strip()


def hit_words(low: str, nlow: str, words: list) -> bool:
    return any(w in low or w in nlow for w in words)


def score_of(stat: dict) -> float:
    def g(k):
        return math.log10(max(0, int(stat.get(k, 0) or 0)) + 1)
    return (3.0 * g("view") + 2.5 * g("favorite") + 2.5 * g("like")
            + 1.0 * g("coin") + 0.5 * g("share") + 0.3 * g("reply"))


def parse_dur(v):
    """B 站搜索结果 duration 是 'mm:ss' 或 'h:mm:ss' 字符串；也兼容秒数。"""
    if not v:
        return 0
    if isinstance(v, (int, float)):
        return int(v)
    try:
        parts = [int(x) for x in str(v).strip().split(":")]
        if len(parts) == 2:
            return parts[0] * 60 + parts[1]
        if len(parts) == 3:
            return parts[0] * 3600 + parts[1] * 60 + parts[2]
    except (ValueError, IndexError):
        pass
    return 0


def iter_candidates(song, author, must_kw, opt_kw, opt_author="",
                    log=None, canceled=None):
    """流式产出：("phase", 说明) / ("cand", 候选) / ("done", 最终列表, 路径)。

    每解析出一条合规候选就 yield 出来，界面可以"搜到一个放一个"，
    没搜完也能选；最后再按 必选→可选→评分 三级降级给出最终池。
    canceled 是一个 threading.Event，提前选中确认后让它停下。
    """
    log = log or (lambda s: None)
    canceled = canceled or (lambda: False)
    # AI 判别档位：off 连判别都不跑（恒放行）；环境变量 RELAI_LEVEL 已在
    # relai_state.load() 内置最高优先级（排障/测试覆盖用）。
    _ai_level = relai_state.load()
    _ai_thresh = relai_state.THRESH.get(_ai_level, 0.30)
    _ai_model = _relai_model() if _ai_level != "off" else None
    # 先查这首歌"大概该有多长"：维基/发行资料给出宽松合理区间。
    # 区间内正常，区间外只大幅降权 + 打标记，绝不直接剔除（短曲不会被误杀）。
    # 时长资料也按歌名缓存：iTunes/维基/平台这 5 路联网每次重查最拖速度
    dk = SC.key_of(song, "", (), (), "", ("duration",))
    dsnap = SC.get(dk, "range")
    if dsnap is None:
        dsnap = DI.duration_range(song, log)
        SC.put(dk, "range", dsnap)
    dur_lo, dur_hi, dur_info, _ = dsnap
    # 会话快照：同一首歌连续搜两次必须完全一致
    ck = SC.key_of(song, author, must_kw, opt_kw, opt_author)
    cached_raw = SC.get(ck, "items")
    cached_done = SC.get(ck, "done")
    queries = []
    hint_author = author or opt_author
    if hint_author:
        queries.append("%s %s 录音室 Hi-Res" % (hint_author, song))
        queries.append("%s %s 无损音质" % (hint_author, song))
    queries.append("%s Hi-Res 无损" % song)
    queries.append(song)
    if cached_raw is not None:
        raw = list(cached_raw)
        yield ("phase", "复用本次会话快照（%d 条），结果与上次搜索一致" % len(raw))
    else:
        # ★ 4 组查询并发：以前串行 4×(搜索接口 15s) 是"联机搜索很慢"的主因。
        #   结果按查询顺序合并，再交给 snapshot 稳定排序，连搜一致性不受影响。
        yield ("phase", "同时搜 %d 组：%s" % (len(queries), queries[0]))
        def one(q):
            try:
                return search(q) or []
            except Exception:
                return []
        got = []
        with ThreadPoolExecutor(max_workers=min(4, len(queries))) as ex:
            for r in ex.map(one, queries):
                got.append(r)
        if canceled():
            return
        raw, seen = [], set()
        for r in got:                       # 按 queries 顺序合并，确定性
            for it in r:
                bv = it.get("bvid")
                if bv and bv not in seen:
                    seen.add(bv)
                    raw.append(it)
        raw = SC.snapshot(ck, raw)   # 稳定排序 + 锁定，之后不再随接口抖动
    yield ("phase", "搜到 %d 条原始结果，正在逐条核对标题与时长…" % len(raw))
    mk = [norm(x) for x in must_kw if x.strip()]
    ok = [norm(x) for x in opt_kw if x.strip()]
    if opt_author.strip():
        ok.append(norm(opt_author))
    na = norm(author)
    pools = {"必选": [], "可选": [], "评分": []}
    # 歌名准入：标题必须真的出现这首歌的**完整歌名**（长歌名最多取 12 字，
    # 不再只取前 4 字 —— 前 4 字正是"文案里刚巧提到这几个字"混进来的根因）。
    # 剥掉括号补充（此去半生(花开花谢)）与常见版本后缀。
    nsong = norm(re.sub(r"[（(][^）)]*[）)]", "", song))
    song_key = nsong[:12] if len(nsong) > 12 else nsong
    drop_nosong = 0
    flag_cnt = dict((k, 0) for k in
                    ("long", "short", "off_range", "live", "game", "deriv", "marketing", "ai_bad"))

    # ★ 详情核对并发：以前逐条 view_stat 串行 + 每条 sleep 0.1s，30 条就是
    #   30 个 15s 超时窗口叠在一起。这里先并发拿回统计，主循环仍按 raw 顺序
    #   处理（保序 = 结果可复现），流式 yield 的节奏不变。
    batch = raw[:CANDIDATES + 10]
    # 作者保底（v7.9.4）：用户已确认「就是这个歌手」，但候选批按 bvid 序截断，
    # 真唱版可能在线外 → 把截断线外「标题含歌名 + 标题/UP 含作者」的条目追加
    # 进批（上限 10，保序 = 不破坏会话快照确定性）。
    if na:
        _in = {x.get("bvid") for x in batch}
        _extra = []
        for it in raw[CANDIDATES + 10:]:
            bv2 = it.get("bvid")
            if not bv2 or bv2 in _in:
                continue
            nlt = norm(clean_title(it.get("title", "")))
            nut = norm(it.get("author", ""))
            if song_key and song_key in nlt and (na in nlt or na in nut):
                _extra.append(it)
                if len(_extra) >= 10:
                    break
        if _extra:
            batch = batch + _extra
            log("    作者保底：截断线外 %d 条含「%s」的稿源已加入候选批"
                % (len(_extra), author or opt_author))
    stat_map = {}
    def _stat_of(it):
        bv = it.get("bvid")
        vk = SC.key_of(bv or "", "", (), (), "", ("view",))
        cached = SC.get(vk, "view")
        if cached is not None:
            return bv, cached
        try:
            st = view_stat(bv)
        except Exception:
            return bv, None
        if st:
            SC.put(vk, "view", st)   # 会话内详情缓存：二次搜索同稿源零网络
        return bv, st
    if batch:
        yield ("phase", "同时核对 %d 条的详情与时长…" % len(batch))
        with ThreadPoolExecutor(max_workers=min(8, len(batch))) as ex:
            for bv, st in ex.map(_stat_of, batch):
                stat_map[bv] = st

    for idx, it in enumerate(batch, 1):
        if canceled():
            return
        bv, title = it.get("bvid"), clean_title(it.get("title", ""))
        if not bv:
            continue
        low, nlow, nup = title.lower(), norm(title), norm(it.get("author", ""))
        rough = parse_dur(it.get("duration"))
        # ① 歌名准入（搜索准入，不属于"可关闭的剔除选项"）：
        #    挡掉"专门带着歌手去搜"回来的、标题里根本没这首歌的长尾
        if song_key and song_key not in nlow:
            drop_nosong += 1
            continue
        # ② 必须像"这首歌的音轨"而不是"文案里提到这几个字"：
        #    歌名出现在《》/【】/[] 里（搬运稿源标准写法），或紧贴标题开头。
        #    可疑的只打 marketing 标记，是否剔除交给设置/本次筛选弹窗。
        bracketed = bool(re.search(r"[《【\[][^》】\]]*%s" % re.escape(song_key), title))
        near_head = nlow.find(song_key) <= 14
        flags = set()
        # ④ AI 相关性判别（v7.6）：query=歌名 × 标题 × UP主 交互特征 + 三层
        #    硬规则兜底。只打 ai_bad 软标记，剔不剔交给既有设置/本次筛选。
        if _ai_model is not None:
            try:
                _r = _ai_model.predict(song, title, it.get("author", ""))
                if not _r.get("relevant", True):
                    _bad = True
                    if _r.get("via") == "model":
                        _bad = float(_r.get("prob", 1.0)) < _ai_thresh
                else:
                    _bad = False
                if _bad:
                    flags.add("ai_bad")
            except Exception:
                pass        # 判别器任何异常都不挡候选（放行）
        if not bracketed and (not near_head or hit_words(low, nlow, BAD_MENTION)):
            flags.add("marketing")
        # ③ 其余类别一律"打标记"，不再一刀切剔除
        if hit_words(low, nlow, BAD_LIVE):
            flags.add("live")
        if hit_words(low, nlow, BAD_GAME_INST):
            flags.add("game")
        if hit_words(low, nlow, BAD_DERIV):
            flags.add("deriv")
        if hit_words(low, nlow, BAD_MENTION) or hit_words(low, nlow, BAD_EXTRA):
            flags.add("marketing")
        # 小片段：必须"短 + 标题带片段词"双条件，单看时长绝不标记
        if rough and rough < HARD_MIN_SONG_SEC and hit_words(low, nlow, SHORT_CLIP_WORDS):
            flags.add("short")
        st = stat_map.get(bv)
        if not st:
            continue
        dur = int(st["duration"] or 0)
        if dur > MAX_SONG_SEC or (rough and rough > MAX_SONG_SEC):
            flags.add("long")
        if dur and (dur < dur_lo or dur > dur_hi):
            flags.add("off_range")
        if dur and dur < HARD_MIN_SONG_SEC and hit_words(low, nlow, SHORT_CLIP_WORDS):
            flags.add("short")
        if dur > MAX_SONG_SEC:
            log("    ⚠ 标记超长合集：%d 分 %s" % (dur // 60, clean_title(st["title"])[:34]))
        heat = score_of(st["stat"])
        good = hit_words(low, nlow, STUDIO_GOOD)
        artist_hit = 2.0 if (na and (na in nlow or na in nup)) else 0.0
        deriv = -4.0 if hit_words(low, nlow, DERIVATIVE_HINTS) else 0.0
        opt_hit = any(w in nlow or w in nup for w in ok) if ok else False
        boost = artist_hit + (2.0 if good else 0.0) + deriv + (1.5 if opt_hit else 0.0)
        long_pen = 0.0
        if dur > LONG_SONG_SEC:
            long_pen, boost = -8.0, boost - 8.0     # 10 分钟以上强降权
        elif 0 < dur < MIN_SONG_SEC:
            long_pen, boost = -3.0, boost - 3.0     # 短曲只轻降权（OST 本来就短）
        if "off_range" in flags:
            boost += OUT_RANGE_PEN                   # 区间外大幅降权，但不剔除
        if "short" in flags:
            boost += SHORT_FLAG_PEN
        for f in flags:
            flag_cnt[f] = flag_cnt.get(f, 0) + 1
        tier = "A" if (good and artist_hit > 0) else ("B" if artist_hit > 0 else "C")
        cand = {"bvid": bv, "title": st["title"], "up": st["up"],
                "score": round(heat + boost, 2), "heat": round(heat, 2),
                "boost": round(boost, 2), "tier": tier, "duration": dur,
                "stat": st["stat"], "good": good, "verified": artist_hit > 0,
                "cid": st.get("cid", 0), "long": long_pen < 0,
                "flags": sorted(flags)}

        # 必选池只在确实填了必选约束（关键词或作者）时才存在
        has_must = bool(mk) or bool(na)
        must_ok = has_must and all(w in nlow for w in mk) and (
            not na or na in nlow or na in nup)
        if must_ok:
            pools["必选"].append(cand)
        # 可选池：填了可选词/作者，且命中任一
        if ok and (opt_hit or (na and (na in nlow or na in nup))):
            pools["可选"].append(cand)
        pools["评分"].append(cand)
        # 进度文案每 5 条 / 最后一条才发，免得逐条刷状态行导致窗口不停重绘
        if idx % 5 == 0 or idx == len(batch):
            yield ("phase", "已核对 %d/%d 条，找到 %d 个合规稿源" %
                   (idx, len(batch), len(pools["评分"])))
        yield ("cand", cand)
        # 不再固定 sleep 0.1s：详情已并发取回，流式插入由 UI 队列自己节流

    log("    检索准入：标题不含歌名 %d 条已剔；其余只打标记 → %s"
        % (drop_nosong, "、".join("%s %d" % (k, v) for k, v in flag_cnt.items() if v)))
    log("    是否剔除交给「设置 / 本次筛选」；%s" % dur_info)
    if cached_done is not None:
        log("    复用上次的最终池，保证两次搜索结果一致")
        yield ("done", cached_done[0], cached_done[1])
        return
    def stable_pool(p):
        # 同分时按 bvid 定序，杜绝字典/接口顺序造成的漂移
        return sorted(p, key=lambda c: (-c["score"], c["bvid"]))
    for name in ("必选", "可选", "评分"):
        if not pools[name]:
            continue
        pool = pools[name]
        # 纯评分路径（无限制条件）：只留分数高于平均分的，省掉长尾
        if name == "评分" and len(pool) > 1:
            mean = sum(c["score"] for c in pool) / float(len(pool))
            hi = [c for c in pool if c["score"] > mean]
            if hi:   # 极端情况下至少保留最高分那条
                pool = hi
        final = stable_pool(pool)
        SC.put(ck, "done", (final, name))
        yield ("done", final, name)
        return
    SC.put(ck, "done", ([], "评分"))
    yield ("done", [], "评分")


def fetch_candidates(song, author, must_kw, opt_kw, opt_author="", log=None):
    """兼容包装：一次性拿到 (最终候选列表, 路径名)。界面已改用 iter_candidates 流式版。"""
    final, path = [], "评分"
    for ev in iter_candidates(song, author, must_kw, opt_kw, opt_author, log):
        if ev[0] == "done":
            final, path = ev[1], ev[2]
    return final, path
