#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""artist_rules.py · 作者名"能不能当作者"的唯一裁判。

之前三条路径各自判断（artist_intel 的 NOISE、author_probe 的正则、命名窗的
votes 合并），结果从简介/标签里抓到「完整歌词版」「WANGSULONG」这类词，
能绕过防线直接进下拉，甚至把下拉第一项和作者框写成两个不同来源 ——
用户看到的"作者太诡异了""下滑栏跟前面标识的名字完全不一样"就是这么来的。

现在所有入口（站内推断 / 简介标签 / 维基 / iTunes / 命名窗下拉 / 手动填）
统一过 valid_artist()，并且命名窗只允许一个事实来源。
"""
import re

# 版本 / 音质 / 文案后缀：这些是"歌的修饰"，不是人
VERSION_WORDS = [
    "完整歌词版", "完整歌词", "歌词版", "动态歌词", "纯享版", "歌词纯享",
    "官方原版", "官方版", "原版", "完整版", "重置版", "修复版", "高清版",
    "现场版", "live版", "dj版", "remix", "punk", "version", "伴奏版",
    "hi-res", "hires", "无损", "音质", "杜比", "全景声", "4k", "60fps",
    "1080p", "mv", "官方mv", "mv版", "完整", "歌词", "字幕", "滚动歌词",
    "纯音乐", " instrumental", "试听版", "片段", "切片", "预告", "前奏",
    "升级版", "加长版", "循环版", "一小时", "倍速", "0.8x", "1.2x",
]
# 明显不是人名的营销/平台/栏目词
MARKETING = [
    "最近超火", "超火", "爆火", "全网", "抖音", "快手", "小红书", "b站",
    "热门", "热歌", "榜一", "爷青回", "单曲", "循环播放", "开车必听", "车载",
    "宝藏歌曲", "日推", "必听", "听了", "同款", "合集", "歌单", "每日音乐",
    "推荐", "破防", "封神", "神级", "经典", "一招", "教你", "唱法", "教学",
    "燃脂舞", "暴汗", "光遇", "游戏", "钢琴曲", "琴谱", "动态谱", "架子鼓",
    "指弹", "翻弹", "演奏", "串烧", "连唱", "翻唱", "cover", "改编",
    "百万豪装录音棚", "录音棚", "工作室", "音乐局", "音乐馆", "音乐机",
    "音乐社", "频道", "official", "studio", "lab", "fm", "tv",
]
# 作词/作曲/制作字段：关山酒那种"作词括号名"坑
CREDIT_WORDS = ["作词", "作曲", "编曲", "制作", "填词", "谱曲", "混音",
                "录音", "出品", "发行", "版权", "演唱者：", "原唱："]
# 中文歌词高频虚词：长串含多个就是歌词残句不是人名
FUNC_CHARS = "的了我在是就都还把让被又再很更也才你他她它们这那有没说看"
# 确实是全大写拉丁艺名的例外（不能当拼音串误杀）
CAPS_ARTIST_OK = {"BIGBANG", "GEM", "EXO", "TFBOYS", "AKB48", "NCT",
                  "BLACKPINK", "SNSD", "TVXQ", "SNH48", "BEYOND", "IU"}
# 搬运标题里紧跟在歌手名后的歌词残句特征
LYRIC_FRAGMENT = ["旋转几轮", "变成我们", "深刻的指纹", "我们之间的回忆",
                  "全部都小心地收集", "可是难过的却不是", "哦爱情来的太快",
                  "恨你恨着你", "重新出发吗", "当路灯断了电"]

_BAD = [w.lower() for w in VERSION_WORDS + MARKETING + CREDIT_WORDS]
_ORG_SUFFIX = ["音乐局", "音乐馆", "音乐机", "音乐社", "工作室", "音乐",
               "馆", "局", "社", "团", "频道", "official", "fm",
               "studio", "lab", "tv"]


def norm(s):
    return re.sub(r"[\s\-_·、，,。.！!？?【】\[\]（）()《》\"':：|｜/／]", "",
                  (s or "").lower())


def strip_parens(s):
    return norm(re.sub(r"[（(][^）)]*[）)]", "", s or "")).strip(" ._-·|、")


def is_pinyin_caps(s):
    """纯大写拉丁串：拼音全大写 / 被翻译成英文大写的怪词。

    用户明确点名过："下滑栏选择的词用拼音组成的词，拼音全部大写…
    被翻译成英语，结果这边还不能被识别"。这类串既和中文名归并不上，
    又常被 SEG 当成英文艺人名加分，必须单独挡掉。
    例外：BIGBANG / GEM / TINY7 这类**短**且像正式艺名的允许，
    但长度 ≥9 且无空格的全大写串一律拒绝。
    """
    t = (s or "").strip()
    if t.upper() in CAPS_ARTIST_OK:
        return False
    if not re.fullmatch(r"[A-Za-z0-9._]+", t):
        return False
    letters = re.sub(r"[^A-Za-z]", "", t)
    if len(letters) < 6:
        return False
    if letters.isupper() and len(letters) >= 9:
        return True
    # 全大写且含连续 4 个以上辅音簇，多半是拼音串（BIGBANG 只有 2 连）
    if letters.isupper() and re.search(r"[BCDFGHJKLMNPQRSTVWXYZ]{4,}", letters):
        return True
    return False


def valid_artist(name, song="", allow_weak=False):
    """统一裁判：返回 (是否合法, 原因)。所有作者入口都调这个。"""
    t = (name or "").strip(" ._-·|、,，:：'\"“”‘’")
    n = norm(t)
    if len(n) < 2:
        return False, "太短"
    if n in ("未知作者", "未知", "unknown", "none", "null"):
        return False, "未识别"
    for w in _BAD:
        if w and w in n:
            return False, "含版本/文案词「%s」" % w
    if any(norm(w) in n for w in LYRIC_FRAGMENT):
        return False, "是歌词残句"
    # 「旋转几轮 / 唱了几遍」这类短歌词片段：含量词且不在已知歌手表
    if re.search(r"[几一二三四五六七八九十百千万]?[轮遍次句声段]", n) and len(n) <= 6:
        return False, "像歌词片段"
    if any(n.endswith(w) for w in _ORG_SUFFIX) and len(n) > 3:
        return False, "像机构/搬运号"
    if is_pinyin_caps(t):
        return False, "拼音/英文全大写串"
    s = strip_parens(song)
    sn = strip_parens(t)
    if s and len(s) >= 2 and len(sn) >= 2:
        if sn == s or sn in s or s in sn:
            return False, "是歌名本身"
        core = re.split(r"[（(\[【\-—]", s)[0][:4]
        if len(core) >= 2 and (core in sn or sn in core):
            return False, "是歌名片段"
    # 歌词残句：≥6 字且含多个虚词
    func = sum(n.count(ch) for ch in FUNC_CHARS)
    if len(n) >= 6 and func >= 2:
        return False, "像歌词残句"
    if func and 3 <= len(n) < 8 and not allow_weak:
        return False, "像歌词虚词串"
    return True, ""


def clean(name, song=""):
    """不合法返回 ""；合法返回去掉首尾脏字符的原名（保留中文/英文原貌）。"""
    ok, _ = valid_artist(name, song)
    return (name or "").strip(" ._-·|、,，:：'\"“”‘’") if ok else ""


def same(a, b):
    """人名归并：括号补充、大小写、空格差异视为同一人。"""
    x, y = norm(a), norm(b)
    if not x or not y:
        return False
    if x == y:
        return True
    sx = re.sub(r"[（(][^）)]*[）)]", "", x)
    sy = re.sub(r"[（(][^）)]*[）)]", "", y)
    if sx and sy and sx == sy:
        return True
    return len(sx) >= 2 and len(sy) >= 2 and (sx in sy or sy in sx)
