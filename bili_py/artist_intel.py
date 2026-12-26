# -*- coding: utf-8 -*-
"""通用作者推断：不依赖"歌名→歌手"硬表，从本次搜到的候选里现场学。

思路（B 站搬运号的标题其实很有规律）：
  林俊杰《修炼爱情》百万豪装录音棚大声听
  【Hi-Res无损音质】｜《于是》- 郑润泽 -'歌词'
  G.E.M.邓紫棋《倒数》百万豪装录音棚大声听
  《指纹》杜宣达～旋转几轮 变成我们
同一首歌的不同稿源里，真正歌手名会**跨多个不同 UP 反复出现**，而搬运号
（JLRS-LeoFM / VV音乐局 / 索性自挂东南枝）只出现在自己那条的 UP 字段里。
所以：抽人名样式片段 → 按「跨 UP 共现次数 + 位置 + 文案黑名单」打分 → 排序。

硬表/KNOWN_ARTISTS 只作为**先验加分**，不再是唯一来源，清单外的歌也能推。
"""
import re
from collections import defaultdict
import artist_rules as AR

# 搬运文案 / 明显不是人名的碎片
NOISE = [
    "在百万豪装录音棚大声听", "百万豪装录音棚大声听", "在百万录音棚里听",
    "录音棚大声听", "录音棚", "百万录音棚", "无损音质", "无损", "音质",
    "hi-res", "hires", "hi-res无损", "动态歌词", "歌词", "杜比音效", "杜比",
    "官方mv", "官方", "完整版", "纯享版", "歌词纯享", "日推歌单", "每日音乐",
    "宝藏歌曲推荐", "推荐", "歌单", "小时", "循环", "倍速", "升调", "降调",
    "4k", "60fps", "4k60fps", "1080p", "修复版", "重置", "高清", "mv",
    "现场", "演唱会", "live", "经典", "神级", "蹦迪", "全场", "舞台",
    "光遇", "sky", "游戏", "钢琴", "琴谱", "翻弹", "演奏", "架子鼓", "动态谱",
    "翻唱", "cover", "伴奏", "教学", "一招", "教你", "唱法", "燃脂舞", "暴汗",
    "开车必听", "车载", "必听", "狂飙", "串烧", "连唱", "punk", "version",
    "改编", "我们", "希望", "光明", "未来", "回忆", "全部", "小心", "收集",
    # 营销/热词（这些最容易被"跨 UP 共现"顶成 96%，其实根本不是人名）
    "最近超火", "超火", "最近", "爆火", "全网", "网络", "热门", "热歌", "榜一",
    "抖音", "快手", "破防", "封神", "绝了", "爷青回", "单曲", "一首", "循环播放",
    "开车必听", "宝藏歌曲", "日推", "必听", "听了", "同款", "合集", "无损音质纯享",
]
# 像搬运号 / 机构名的后缀（命中就降权，不是硬排除）
ORG_SUFFIX = ["音乐局", "音乐馆", "音乐机", "音乐社", "工作室", "音乐", "馆", "局",
              "社", "团", "频道", "official", "fm", "studio", "lab", "tv"]
# 人名样式：放宽到 20 汉字 / 24 字符英文艺人名，兼容「Wiz_H张子豪」
# 「Ice Paper」「Suki刘舒妤」「G.E.M.邓紫棋」这类中英混合与空格名。
# 之前限定 2–4 汉字，长名会被剁成两段，只剩其中一段甚至完全错位。
SEG = re.compile(r"[\u4e00-\u9fa5]{2,20}|[A-Za-z][A-Za-z0-9._／/·' \-]{1,23}")
# 括号名整体（如「等什么君(邓寓君)」）：先作为**一个**候选扣出来，
# 再把这段从正文里抹掉，避免括号内外被抽成两个名字。
PAREN_NAME = re.compile(
    r"([\u4e00-\u9fa5A-Za-z0-9._·' \-]{2,14})\s*[（(]([^）)]{1,20})[）)]")
# 括号里明显是版本/文案标注时，不算人名补充
PAREN_NOISE = re.compile(
    r"hi-?res|无损|音质|完整版|官方|mv|4k|1080|歌词|纯享|重置|修复|"
    r"live|现场|版|伴奏|cover|动态谱|杜比|收藏|推荐|合集|loop|循环", re.I)
BRACKET = re.compile(r"【[^】]*】|\[[^\]]*\]")
QUOTE = re.compile(r"[《【][^》】]*[》】]")


def _norm(s):
    return re.sub(r"\s+", "", (s or "")).lower()


def _strip_parens(s):
    """比较用：去掉括号补充，只留主名，免得「歌手(本名)」躲过歌名冲突判断。"""
    return _norm(re.sub(r"[（(][^）)]*[）)]", "", s or "")).strip(" ._-·|、")


def _song_conflict(name, song):
    """作者不可能是歌名本身 / 歌名的核心片段。

    这是「蓝莲花 - 蓝莲花」「最近超火 - 阿嬷」那类荒谬命名的根因防线：
    搬运标题里歌名跨多个 UP 反复出现，共现打分甚至比真歌手还高。
    """
    n, s = _strip_parens(name), _strip_parens(song)
    if not s or len(s) < 2 or len(n) < 2:
        return False
    if n == s or n in s or s in n:
        return True
    # 「蓝莲花(完整版)」「蓝莲花 4K」这类歌名变体：取前 2 字比较
    core = re.split(r"[（(\[【\-—]", s)[0][:4]
    return len(core) >= 2 and (core in n or n in core)


def _is_noise(name, song=""):
    if _norm(name) and not AR.valid_artist(name, song)[0]:
        return True
    n = _norm(name)
    if not n or len(n) < 2:
        return True
    if any(w in n for w in NOISE):
        return True
    if any(n.endswith(w) for w in ORG_SUFFIX) and len(n) > 3:
        return True
    if _song_conflict(name, song):
        return True
    return False


def adjacent_names(t, song):
    """直接抓紧邻《歌名》的人名，不受 QUOTE 剥书名号影响。

    QUOTE 会把「《在百万豪装录音棚大声听许巍《蓝莲花》」整段吃掉（因为
    [^》】]* 允许含《），导致真歌手"许巍"从清洗后的正文里消失，只剩歌名
    或营销词被当成候选。所以先剥搬运文案，再取书名号前后紧邻的 2–4 字。
    """
    if not song:
        return []
    s = re.escape(song[:6])
    m = re.search(s, t)
    if not m:
        return []
    lo, hi = max(0, m.start() - 25), min(len(t), m.end() + 25)
    win = t[lo:hi]
    # 引号里通常是歌词残句（-'我自关山点酒'），先整段丢掉，
    # 否则会被「《歌》- 人名」规则当成歌手名
    win = re.sub(r"['\"‘’“”][^'\"‘’“”]*['\"‘’“”]", "", win)
    out = {}
    # 长名/括号名优先整体扣出，再从窗口抹掉，避免相邻片段又抽一次
    for mm in PAREN_NAME.finditer(win):
        main, extra = mm.group(1).strip(" ._-·|、"), mm.group(2).strip()
        if PAREN_NOISE.search(extra):
            continue
        whole = "%s(%s)" % (main, extra)
        if not _is_noise(main, song) and not _song_conflict(whole, song):
            out[whole] = max(out.get(whole, 0), 6.0)
    win = PAREN_NAME.sub("", win)
    for w in NOISE:
        win = re.sub(re.escape(w), "", win, flags=re.I)
    # 长名放宽到 20 字 / 24 字符，含 · 空格 - 等艺人名常见字符
    NAME = r"[\u4e00-\u9fa5A-Za-z0-9._／/·'\-]{2,20}"
    # 「（剥掉文案后）许巍《蓝莲花」→ 紧邻《 前的人名
    for mm in re.finditer(r"(" + NAME + r")\s*[《【]", win):
        nm = mm.group(1).strip(" ._-·|、")
        if not _is_noise(nm, song) and not _song_conflict(nm, song):
            out[nm] = 6.0
    # 「《蓝莲花》- 许巍」「蓝莲花 - 许巍」：分隔符前必须是书名号/歌名，
    # 且不含 ~～（搬运号常用波浪号接歌词，如「《指纹》杜宣达～旋转几轮」，
    # 否则"旋转几轮"会被当成歌手顶到第一名）
    for mm in re.finditer(r"[》】]\s*[-—－:：|｜]\s*(" + NAME + r")", win):
        nm = mm.group(1).strip(" ._-·|、")
        if not _is_noise(nm, song) and not _song_conflict(nm, song):
            out[nm] = max(out.get(nm, 0), 6.0)
    for mm in re.finditer(s + r"[》】]?\s*[-—－:：|｜]\s*(" + NAME + r")", win):
        nm = mm.group(1).strip(" ._-·|、")
        if not _is_noise(nm, song) and not _song_conflict(nm, song):
            out[nm] = max(out.get(nm, 0), 6.0)
    return [(k, v) for k, v in out.items() if not _is_noise(k, song)]


def extract_names(title, song=""):
    """从一条标题里抽可能的人名片段，返回 [(name, 位置权重)]。"""
    t = title or ""
    # 位置特征先记下来，再剥文案
    pos = {}
    s6 = re.escape((song or "")[:6])
    if s6:
        for m in re.finditer(r"([\u4e00-\u9fa5A-Za-z0-9._／/]{2,10})\s*[《【]\s*" + s6, t):
            pos[_norm(m.group(1))] = max(pos.get(_norm(m.group(1)), 0), 3.0)  # 「歌手《歌》」
        for m in re.finditer(r"[》】]\s*[-—－~～|]\s*([\u4e00-\u9fa5A-Za-z0-9._／/]{2,10})", t):
            pos[_norm(m.group(1))] = max(pos.get(_norm(m.group(1)), 0), 3.0)  # 「《歌》- 歌手」
        for m in re.finditer(s6 + r"[》】]?\s*[-—－~～|]?\s*([\u4e00-\u9fa5]{2,4})", t):
            pos[_norm(m.group(1))] = max(pos.get(_norm(m.group(1)), 0), 2.0)

    cleaned = BRACKET.sub(" ", QUOTE.sub(" ", t))
    # 单/双引号里通常是歌词残句，整段丢掉，免得被当成人名候选
    cleaned = re.sub(r"['\"‘’“”][^'\"‘’“”]*['\"‘’“”]", " ", cleaned)
    out = {}
    # ① 括号名：整体算一个人名，绝不拆成「主名」+「(补充)」两段。
    #    像「等什么君(邓寓君)」这种长的、带括号的艺人名，之前会被
    #    2–4 汉字规则切碎；这里先扣出来并抹掉原文，后面就不会再抽一次。
    for m in PAREN_NAME.finditer(cleaned):
        main, extra = m.group(1).strip(" ._-·|、"), m.group(2).strip()
        if PAREN_NOISE.search(extra):
            continue
        whole = "%s(%s)" % (main, extra)
        if not _is_noise(main, song) and not _song_conflict(whole, song):
            out[whole] = max(out.get(whole, 0), 6.0)
    cleaned = PAREN_NAME.sub(" ", cleaned)
    for w in NOISE:
        cleaned = re.sub(re.escape(w), " ", cleaned, flags=re.I)
    # 紧邻《歌名》的人名优先级最高，且不依赖清洗后的正文
    for name, w in adjacent_names(t, song):
        out[name] = max(out.get(name, 0), w)
    for m in SEG.finditer(cleaned):
        name = m.group(0).strip(" ._-·|、")
        n = _norm(name)
        if not n or _is_noise(name, song):
            continue
        if n.isdigit():
            continue
        # 位置权重命中（可能片段与正文略有差异，用包含关系兜一下）
        w = 1.0
        for k, v in pos.items():
            if k == n or (len(k) >= 2 and (k in n or n in k)):
                w = max(w, v)
        out[name] = max(out.get(name, 0), w)
    return list(out.items())


def infer(cands, song, manual="", priors=(), top=5):
    """返回 [(作者, 置信度0~100, 说明)]，降序。

    cands: fetch_candidates 的候选列表（含 title / up / score）
    priors: 已知歌手名集合，命中给先验加分（不强制）
    """
    if manual.strip():
        return [(manual.strip(), 100, "手动指定")]

    stats = defaultdict(lambda: {"ups": set(), "titles": 0, "pos": 0.0,
                                 "heat": 0.0, "up_hit": 0})
    all_ups = set()
    for c in cands:
        up = _norm(c.get("up", ""))
        if up:
            all_ups.add(up)
        for name, w in extract_names(c.get("title", ""), song):
            s = stats[name]
            s["titles"] += 1
            if up:
                s["ups"].add(up)
            s["pos"] += w
            s["heat"] += float(c.get("score") or 0)
            if up and _norm(name) in up:
                s["up_hit"] += 1   # 只在自己 UP 名里出现 → 像搬运号

    pset = {_norm(p) for p in priors if p}
    out = []
    for name, s in stats.items():
        # 二次防线：任何路径冒出来的"歌名当作者"都不进候选下拉
        if _song_conflict(name, song):
            continue
        n = _norm(name)
        nu = len(s["ups"])
        # 核心：跨不同 UP 共现次数。1 个 UP 且只在标题出现一次 → 很弱
        score = 18.0 + 22.0 * min(nu, 4) + 6.0 * min(s["titles"], 4)
        score += 4.0 * s["pos"]
        if nu >= 2:
            score += 10.0                    # 跨号复现是歌手名最强信号
        if s["up_hit"] and nu <= 1:
            score -= 18.0                    # 疑似搬运号自称
        if any(p == n or (len(p) >= 2 and (p in n or n in p)) for p in pset):
            score += 16.0                    # 定稿清单先验（只是加分）
        if nu == 1 and s["titles"] == 1 and s["pos"] < 2:
            score -= 12.0
        # 歌词残句特征：含高频虚词、或长度 3+ 且不成词。
        # 放宽 SEG 到 20 字后，长歌词片段（"可是难过的却不是"）会混进来，
        # 这类 ≥6 字且含多个虚词的直接判为歌词，不进作者候选。
        func = sum(n.count(ch) for ch in "的了我在是就都还把让被又再很更也才")
        if len(n) >= 6 and func >= 2:
            continue
        if func and len(n) >= 3:
            score -= 14.0
        # 英文艺人名更容易是歌手（Ice Paper / BIGBANG / G.E.M.）
        if re.fullmatch(r"[A-Za-z][A-Za-z0-9._ ]{1,14}", name):
            score += 5.0
        conf = max(5, min(96, int(score)))
        why = "跨 %d 个稿源/UP 共现" % nu if nu >= 2 else ("标题位置特征" if s["pos"] >= 2 else "单条标题")
        if any(p == n or (len(p) >= 2 and (p in n or n in p)) for p in pset):
            why += "·已知歌手"
        out.append((name, conf, why))
    out.sort(key=lambda x: (-x[1], -len(x[0]), x[0]))
    # 同名合并（大小写/空格差异）
    seen, res = set(), []
    for name, conf, why in out:
        ok, _ = AR.valid_artist(name, song)
        if not ok:
            continue
        k = _norm(name)
        if k in seen:
            continue
        seen.add(k)
        res.append((name, conf, why))
        if len(res) >= top:
            break
    return res
