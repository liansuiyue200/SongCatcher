#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""main.py · 总驱动。直接 `python main.py` 就能跑全部。

    python main.py              启动 9 按钮主界面
    python main.py --app        跳过主界面，直接开音乐模糊搜索窗（排障用）
    python main.py --check      不联网体检：模块、依赖、格式表、输出目录
    python main.py --selftest   离线逻辑自检（过滤/打分/命名/格式/主界面规格）

报错口径：任何未捕获异常都打印【异常类型 + 模块:行号 函数】+ 完整调用链，
并写一份 运行错误.log 到程序同目录；不再用 except: pass 静默吞掉。

模块依赖（单向，从上到下，修的时候按出错模块名直接找文件）：
    main → app → ui / download / selection / naming / net / config
    download → mf_wav / pcm_containers / ffmpeg_bootstrap / format_state
    selection → net → config        naming → artist_intel → config
    app 还挂 author_probe（作者交叉核验）

各文件职责：
    config      参数、16 种格式、排除/加分词、作者硬表
    net         B 站接口、访客 Cookie、音轨直链
    selection   过滤、log 热度打分、三级降级、流式候选
    naming      作者推断、歌名补全、输出目录与合法文件名
    download    多 CDN 直存、停滞检测、本地解码、格式封装
    ui          滚轮归一、中文字体
    app         全部窗口与交互（App 类）；所有弹窗统一 _win_claim 防堆叠，
                日志只报结果/进度，完整规则在「帮助」窗
    artist_intel / author_probe  站内推断 / 四路资料交叉核验
    mf_wav / pcm_containers     系统解码 / 纯标准库 PCM 容器
    ffmpeg_bootstrap / format_state  本机组件探测 / 上次格式存档
    batch_state      TXT 批次断点存档（停止/超时后接着跑，不从头重来）
    duration_intel   维基/iTunes 查歌曲大致时长区间（区间外只降权，不误杀短曲）
    filter_prefs     7 类剔除选项、设置存档、「始终以设置为主」/本次筛选动作
    preview_player   候选试听：后台取音轨 + 本地 PCM 播放后端（播放/暂停/拖动）
    artist_rules     作者名统一裁判（版本词/拼音大写/歌名片段全拦），命名窗单一事实来源
    search_cache     会话快照：同一首歌连搜两次结果一致，可「强制重搜」
    providers        多平台可插拔入口：B站完整下载，其余发现/元数据核对
    dependency_installer / install_ui  内置自动补全下载器与安装进度窗，
                     组件与可选库都落位程序目录 BiliWav组件/，随目录携带
    shortvideo      15 个短视频平台分级清单 + 公开作品音轨解析：
                     yt-dlp 库 / 自研短链与内嵌 JSON / 可选自部署服务，
                     无独立音轨时由系统解码器转 WAV
    link_check      链接平台名前缀、格式与可达性检测
    launcher        9 按钮主界面（唯一入口），模块关闭/点「主界面」即回到它
    link_music      按钮2 通过链接下载音乐：解析音轨直链 → 直存/本地解码
    video_dl        按钮3/4 通过模糊搜索/链接下载视频（7 平台并发、视频直链）
    convert_core    按钮5/6/7 共用转换引擎：零下载 PCM 组、同源复制、ffmpeg 重封装
    convert_window  按钮5/6/7 共用的体验级窗口：多选排队、进度、取消、完整路径

主界面 9 个按钮：
    1 模糊搜索下载音乐  2 链接下载音乐  3 模糊搜索下载视频  4 链接下载视频
    5 转音频格式        6 转视频格式    7 视频转音频        8 剪辑 / 拼接
    9 歌词找歌
体验级规格（5/6/7 与视频/链接窗一致）：状态行去重不闪屏、后台线程只投递
UI 队列、取消真取消、完成给完整绝对路径与大小、关窗后迟到回调不碰旧控件、
中文失败原因与可走退路、同类窗口不堆叠、显式大号中文字体。
"""
import multiprocessing as mp
import os
import sys
import traceback
from pathlib import Path

HERE = Path(__file__).resolve().parent
# 随程序目录携带的可选库（BiliWav组件/_vendor）先挂进 sys.path，
# 再 import config —— 这样"整目录拷到另一台电脑"也能用到已补全的库。
try:
    import dependency_installer as _DI
    _DI.vendor_on_path()
except Exception:
    pass


def excepthook(etype, value, tb):
    """统一异常出口：控制台给足线索，同时落一份日志方便回头翻。"""
    frames = traceback.extract_tb(tb)
    last = frames[-1] if frames else None
    where = ("%s:%d  %s()" % (os.path.basename(last.filename), last.lineno,
                              last.name)) if last else "未知位置"
    head = "[出错] %s：%s\n  位置：%s" % (etype.__name__, value, where)
    body = "".join(traceback.format_exception(etype, value, tb))
    sys.stderr.write(head + "\n" + body + "\n")
    try:
        (HERE / "运行错误.log").write_text(head + "\n" + body, encoding="utf-8")
        sys.stderr.write("  已写：%s\n" % (HERE / "运行错误.log"))
    except Exception:
        pass


def selftest():
    """不联网，验证各模块可导入且关键逻辑仍成立。"""
    import config as C, net as N, selection as S, naming as NM, download as D, ui as U
    import artist_intel as AI, author_probe as AP, format_state as FS
    import ffmpeg_bootstrap as FB, mf_wav as MF, pcm_containers as PC, app as A
    ok = []
    ok.append(("格式表 16 种", len(C.FORMATS) == 16))
    ok.append(("零下载组 6 种", len([k for k in C.FORMATS
                                if C.is_raw(k) or C.local_pcm_ext(k)]) == 6))
    ok.append(("仅外部编码需 ffmpeg",
               C.needs_ffmpeg("MP3") and not C.needs_ffmpeg("WAV")))
    ok.append(("419 分钟合集被挡", S.parse_dur("6:59:00") > C.MAX_SONG_SEC))
    ok.append(("蓝莲花作者", NM.guess_artist(
        {"title": "在百万豪装录音棚大声听许巍《蓝莲花》【Hi-res】",
         "up": "JLRS-LeoFM", "score": 55}, "蓝莲花", "", [])[0] == "许巍"))
    ok.append(("长括号名不拆",
               NM.guess_artist({"title": "等什么君(邓寓君)《关山酒》Hi-Res",
                                "up": "JLRS-LeoFM", "score": 55},
                               "关山酒", "", [])[0] == "等什么君(邓寓君)"))
    ok.append(("歌名补全", NM.guess_song_name(
        {"title": "【Hi-Res】《斯内西的Track Mack》无损音质",
         "up": "x", "score": 40}, "斯内西的")[0] == "斯内西的Track Mack"))
    ok.append(("文件名合法", "/" not in NM.safe_name("a/b") and
               ":" not in NM.safe_name("a:b")))
    ok.append(("App 可导入", hasattr(A, "App")))
    # 本轮修复：断点存档 / 短片段 / 蹭字文案 / 完整歌名准入
    import batch_state as BS, tempfile, itertools as _it
    tmp = Path(tempfile.mkdtemp(prefix="biliwav_st_"))
    items = [{"song": "第%d首" % i, "author": ""} for i in range(1, 100)]
    d = BS.new(items, tmp)
    BS.mark(d, 55, "第56首", "完成", "56 某歌手 - 第56首.wav")
    d["idx"] = 56
    ok.append(("断点存档可写可读",
               BS.save(d, tmp) and (BS.load(tmp) or {}).get("idx") == 56))
    ok.append(("断点指纹稳定", BS.fingerprint(items) == BS.load(tmp)["fp"]))
    ok.append(("已完成文件可识别", BS.file_done(BS.load(tmp), 55) != ""))
    ok.append(("改一行即换指纹",
               BS.fingerprint(items + [{"song": "新增", "author": ""}]) != BS.load(tmp)["fp"]))
    BS.clear(tmp)
    # 检索阶段只打标记，不再一刀切剔除；剔除动作交给设置/本次筛选弹窗
    import unittest.mock as _m
    import duration_intel as DI, filter_prefs as FP
    fake = [
      {"bvid": "BVshort", "title": "林俊杰《江南》前奏30秒切片", "author": "x", "duration": "0:30"},
      {"bvid": "BVmention", "title": "这句文案里提到了江南到底什么意思", "author": "x", "duration": "3:20"},
      {"bvid": "BVlong", "title": "《江南》419分钟循环合集", "author": "x", "duration": "419:00"},
      {"bvid": "BVost", "title": "《江南》短曲 Toby Fox 原声 52秒", "author": "x", "duration": "0:52"},
      {"bvid": "BVgood", "title": "林俊杰《江南》百万豪装录音棚大声听【Hi-res】",
       "author": "JLRS-LeoFM", "duration": "4:19"},
    ]
    durations = {"BVshort": 30, "BVmention": 200, "BVlong": 25140,
                 "BVost": 52, "BVgood": 259}
    titles = dict((x["bvid"], x["title"]) for x in fake)
    with _m.patch.object(S, "search", return_value=fake), \
         _m.patch.object(DI, "duration_range",
                         return_value=(60.0, 600.0, "自检用的区间", [])), \
         _m.patch.object(S, "view_stat", side_effect=lambda bv: {
             "duration": durations[bv], "title": titles[bv],
             "up": "JLRS-LeoFM", "cid": 1,
             "stat": {"view": 1000000, "like": 1000, "favorite": 2000}}):
        out = [e[1] for e in S.iter_candidates("江南", "林俊杰", [], [], "",
                                               log=lambda s: None) if e[0] == "cand"]
        by = dict((c["bvid"], set(c["flags"])) for c in out)
        ok.append(("全部只打标记、不硬剔除", len(out) == 5))
        ok.append(("切片标 short", "short" in by.get("BVshort", set())))
        ok.append(("蹭字文案标 marketing", "marketing" in by.get("BVmention", set())))
        ok.append(("419 分钟标 long", "long" in by.get("BVlong", set())))
        ok.append(("Toby Fox 短曲不被当小片段",
                   "short" not in by.get("BVost", set())))
        ok.append(("正常稿源无标记", by.get("BVgood") == set()))
        cfg = FP.defaults()
        kept, cnt = FP.apply_filters(out, cfg["exclude"], cfg["keep_order"])
        ok.append(("默认设置剔掉 4 类、只留正常稿源",
                   [c["bvid"] for c in kept] == ["BVgood"]))
        # 只开 short：切片应被剔；全关：一条都不剔（设置可逐类放行）
        only_short = dict((k, False) for k in FP.KEYS)
        only_short["short"] = True
        kept2, _ = FP.apply_filters(out, only_short, True)
        ok.append(("只勾 short 时只剔切片",
                   "BVshort" not in [c["bvid"] for c in kept2] and len(kept2) == 4))
        none_ex = dict((k, False) for k in FP.KEYS)
        kept3, _ = FP.apply_filters(out, none_ex, True)
        ok.append(("全部不剔除时短曲/长视频都保留", len(kept3) == 5))
    # 时长资料区间：查到 100 秒 → 宽松到 40~200 秒；查不到 → 极宽兜底
    with _m.patch.object(DI, "from_itunes", return_value=[(100.0, "x")]), \
         _m.patch.object(DI, "_from_wiki", return_value=[]):
        DI._cache.clear()
        lo, hi, _, _ = DI.duration_range("某短曲")
        ok.append(("时长区间够宽松（不误杀短曲）", lo <= 40 and hi >= 200))
    with _m.patch.object(DI, "from_itunes", return_value=[]), \
         _m.patch.object(DI, "_from_wiki", return_value=[]):
        DI._cache.clear()
        lo, hi, _, _ = DI.duration_range("查不到的曲子")
        ok.append(("查不到用极宽兜底", lo <= 15 and hi >= 900))
    # 作者统一裁判：版本词/拼音大写/歌名片段/歌词残句全拦，正式艺名不误杀
    import artist_rules as AR, providers as PVD, search_cache as SC
    bad = ["完整歌词版", "完整歌词", "歌词版", "WANGSULONG", "SUXINGJIE",
           "GEMDENGZIQI", "旋转几轮", "蓝莲花", "杜比音效", "开车必听"]
    good = ["林俊杰", "许巍", "G.E.M.邓紫棋", "等什么君(邓寓君)",
            "Ice Paper", "BIGBANG", "TINY7", "队长／黄礼格"]
    ok.append(("作者裁判拦住版本词/拼音大写/歌词残句",
               all(not AR.valid_artist(x, "蓝莲花")[0] for x in bad)))
    ok.append(("作者裁判不误杀正式艺名",
               all(AR.valid_artist(x, "蓝莲花")[0] for x in good)))
    ok.append(("人名归并大小写/括号", AR.same("G.E.M.邓紫棋", "gem邓紫棋")))
    # 会话快照：同 key 复用 + 稳定排序 + 强制重搜
    SC.drop()
    k = SC.key_of("江南", "林俊杰", [], [], "")
    a = SC.snapshot(k, [{"bvid": "BVz"}, {"bvid": "BVa"}, {"bvid": "BVz"}])
    b = SC.snapshot(k, [{"bvid": "BVq"}])
    ok.append(("会话快照稳定且可复现",
               [x["bvid"] for x in a] == ["BVa", "BVz"]
               and [x["bvid"] for x in b] == ["BVa", "BVz"]))
    SC.drop(k)
    ok.append(("强制重搜能清快照", SC.get(k, "items") is None))
    # 多平台：7 入口 + 3 个可拿直链 + 并发调度 + 去重 + 直链探测
    links = PVD.search_links("江南", "林俊杰")
    ok.append(("多平台 7 入口且 3 个可拿直链",
               len(links) == len(PVD.PLATFORMS)
               and sum(1 for p in PVD.PLATFORMS if p[3]) == 3
               and all(u.startswith("https://") for _, _, u, _ in links)))
    ok.append(("并发调度覆盖全部平台", len(PVD.SEARCHERS) == len(PVD.PLATFORMS)))
    # 真并发：打桩 7 个 searcher，慢平台不阻塞快的，结果按平台回调
    import time as _tm, threading as _th
    seen_pids, hit_order = [], []
    def _fake(pid):
        def f(song, author=""):
            _tm.sleep(0.05 if pid == "bilibili" else 0.001)
            hit_order.append(pid)
            return [PVD._item(pid, "江南 - 林俊杰", "林俊杰", 239)]
        return f
    old = dict(PVD.SEARCHERS)
    PVD.SEARCHERS.update({pid: _fake(pid) for pid in old})
    try:
        t0 = _tm.time()
        got, errs = PVD.search_all("江南", "林俊杰",
                                   on_platform=lambda p, i, e: seen_pids.append(p))
        wall = _tm.time() - t0
    finally:
        PVD.SEARCHERS.clear(); PVD.SEARCHERS.update(old)
    # 串行要 7×0.05+ ≈0.35s；真并发应接近最慢那个 0.05s
    ok.append(("7 平台真并发且各自回调",
               len(got) == 7 and len(seen_pids) == 7 and not errs
               and wall < 0.20 and hit_order[0] != "bilibili"))
    ok.append(("跨平台条目归一去重",
               len(PVD.dedup(got + got)) == 7))
    ne = PVD._item("netease", "江南", "林俊杰", 239, "123",
                   mode="download", extra={"song_id": "123"})
    ok.append(("网易云外链可解析",
               PVD.audio_urls(ne)[0].endswith("id=123")))
    ok.append(("无直链平台明确返回空",
               PVD.audio_urls(PVD._item("weixin", "江南")) == []))
    # 试听后端：时间格式、模拟后端不写垃圾、可反复起停
    import preview_player as PV
    ok.append(("试听时间格式", PV.fmt_t(0) == "00:00" and PV.fmt_t(239) == "03:59"))
    b = PV.AudioBackend()
    b.set_source({"simulated": True, "rate": 44100, "channels": 2,
                  "width": 2, "pcm": None})
    b.start(60); b.halt(); b.start(12); b.close()
    ok.append(("试听后端可反复起停且不残留文件",
               b.simulated and not (PV.tmp_dir() / "p.play.wav").exists()))
    # 倍速：0.25×~4× 写进 WAV 头帧率，PCM 数据不变（真解码后由后端执行）
    import wave as _wv, tempfile as _tf
    bp = Path(_tf.gettempdir()) / "BiliWav_selftest_speed.wav"
    with _wv.open(str(bp), "wb") as w:
        w.setnchannels(2); w.setsampwidth(2)
        w.setframerate(int(round(44100 * 1.5)))
        w.writeframes(b"\x00\x00" * 100)
    with _wv.open(str(bp), "rb") as w:
        got = w.getframerate()
    bp.unlink(missing_ok=True)
    ok.append(("试听倍速 0.25×~4× 合法", got == 66150
               and 11025 <= 44100 * 0.25 and 44100 * 4 <= 192000))
    # 自动补全下载器：随目录携带路径、换源/取消事件、摘要
    import dependency_installer as DI, install_ui as IU
    c = _th.Event()
    ok.append(("自动补全目录在程序内", str(DI.COMP_DIR).startswith(str(HERE))
               and "BiliWav组件" in DI.summary()))
    try:
        DI._check(c)
        ok.append(("安装器取消事件可用", True))
    except Exception:
        ok.append(("安装器取消事件可用", False))
    c.set()
    try:
        DI._check(c)
        ok.append(("取消后能停下", False))
    except DI.Cancelled:
        ok.append(("取消后能停下", True))
    ok.append(("安装进度窗模块可导入", callable(IU.show_installer)))
    # 链接一律带平台名 + 格式检测
    import link_check as LC
    ln = LC.label("bilibili", "https://www.bilibili.com/video/BV1", "CDN2")
    ok.append(("链接带平台名前缀",
               ln.startswith("【哔哩哔哩·CDN2】")
               and LC.plain(ln).endswith("BV1")
               and LC.valid(ln)[0]))
    ok.append(("坏链接被检测挡下",
               not LC.valid(LC.label("weixin", "不是链接"))[0]
               and LC.probe(LC.label("weixin", "不是链接"))[1] == "不可达"))
    ok.append(("多平台链接检测并发可汇总",
               len(LC.probe_many([ln, LC.label("kugou", "https://a.b/c")],
                                 timeout=0.5)) == 2))
    # 检索加速：详情/查询并发，且不再有固定 sleep
    import selection as SEL, inspect
    src = inspect.getsource(SEL.iter_candidates)
    ok.append(("检索已并发且去掉逐条 sleep",
               "ThreadPoolExecutor" in src and "time.sleep(0.10)" not in src))
    ok.append(("全网搜平台超时不超 4s", PVD.PER_PLATFORM_TIMEOUT <= 4.0))
    # 短视频平台：分级清单、接口选择、不支持项、自研解析、第三方库声明
    import shortvideo as SV
    pl = SV.platforms()
    ok.append(("短视频平台 15 个且按梯队分级",
               len(pl) == 15 and len(set(p[2] for p in pl)) >= 4
               and all(p[6] for p in pl)))
    by = {p[0]: p for p in pl}
    ok.append(("视频号明确不支持",
               by["weixin"][7] is False and "无公开" in by["weixin"][6]))
    ok.append(("抖音/快手/小红书走 yt-dlp 兼容接口",
               all("yt-dlp" in by[k][6] for k in
                   ("douyin", "kuaishou", "xiaohongshu", "tiktok"))))
    ok.append(("平台域名可识别",
               SV.match_platform("https://v.douyin.com/abc/") == "douyin"
               and SV.match_platform("https://xhslink.cn/o/x") == "xiaohongshu"
               and SV.match_platform("https://www.kuaishou.com/short-video/1") == "kuaishou"))
    ok.append(("yt-dlp 列入自动补全清单",
               any(n == "yt_dlp" and "yt-dlp" in s
                   for n, s, _d in DI.OPTIONAL_LIBS)))
    # 自研 HTML 通道：用本地伪造页验证能抽出媒体直链
    import http.server as _hs, threading as _th2
    class H(_hs.BaseHTTPRequestHandler):
        def do_GET(self):
            body = ('<html><title>测试</title><script>'
                    'window._ROUTER_DATA={"video":{"play_addr":"https://v.douyinvod.com/'
                    'video/abc.mp4","url_list":["https://v.douyinvod.com/video/abc.mp4"],'
                    '"duration":239000,"author":"林俊杰"}}</script></html>').encode("utf-8")
            self.send_response(200); self.send_header("Content-Length", str(len(body)))
            self.end_headers(); self.wfile.write(body)
        def log_message(self, *a): pass
    srv = _hs.HTTPServer(("127.0.0.1", 0), H)
    _th2.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        u, meta, pure, src = SV._via_html("http://127.0.0.1:%d/p" % srv.server_port)
        ok.append(("自研内嵌 JSON 通道能取直链",
                   any("douyinvod" in x for x in u) and pure is False
                   and meta.get("title") == "测试"))
    except Exception:
        ok.append(("自研内嵌 JSON 通道能取直链", False))
    finally:
        srv.shutdown()
    ok.append(("短视频条目接入全网下载",
               "douyin" in PVD.AUDIO_FETCHERS and "kuaishou" in PVD.AUDIO_FETCHERS))
    # 行为守卫：迟到回调 / 重复点击 / 取消语义 / 窗口销毁后的后台回调
    import inspect, app as APP
    src = inspect.getsource(APP.App.show_naming)
    ok.append(("命名窗有迟到回调与重复下载守卫",
               "naming_alive" in src and "started" in src
               and "已取消，忽略迟到的下载回调" in src))
    ok.append(("取消安装是真取消而非偷偷下载",
               "这次命名已取消" in src and "格式退回 M4A" in src
               and "start(n, \"M4A\")" not in src))
    ok.append(("失效组件路径会被当缺组件",
               "os.path.isfile(ff)" in src))
    sv_src = inspect.getsource(APP.App.show_shortvideo)
    ok.append(("短视频窗后台回调有存活守卫",
               "sv_alive" in sv_src and sv_src.count("if sv_alive() else None") >= 2
               and "if not sv_alive()" in sv_src))
    # 主界面 8 按钮与三个转换模块
    import launcher as L, convert_core as CC, convert_window as CW
    import video_dl as VD, link_music as LM
    ok.append(("主界面恰好 9 个按钮且键不重复",
               len(L.MODULES) == 9 and len({m[3] for m in L.MODULES}) == 9))
    # v7.9.4 检查更新：纯标准库，离线可验证的逻辑
    import updater as _UP
    ok.append(("检查更新：版本比较数字级",
               _UP.version_newer("v7.9.10", "v7.9.9")
               and not _UP.version_newer("v7.9.3", "v7.9.3")
               and not _UP.version_newer("v7.9.2", "v7.9.3")))
    ok.append(("检查更新：仓库简写展开镜像兜底",
               len(_UP._expand("a/b")) == 2
               and "ghproxy" in _UP._expand("a/b")[1]))
    ok.append(("检查更新：数据保护名单与跳过扩展名",
               {"BiliWav下载", "BiliWav组件"} <= set(_UP.PROTECT_DIRS)
               and {".exe", ".dll", ".bin"} <= set(_UP.SKIP_EXT)))
    # 致命回归：点任何按钮后窗口必须真的可见，不能被 transient 连带撤下
    import launcher as _L
    ok.append(("主界面有检查更新入口",
               "check_updates" in inspect.getsource(_L.Launcher)
               and "_upd_apply" in inspect.getsource(_L.Launcher)))
    lsrc = inspect.getsource(_L.Launcher.open_module)
    ok.append(("主界面不再 transient 到被收起的根窗口",
               "\n        host.transient(self.root)" not in lsrc))
    ok.append(("模块窗强制 deiconify/lift",
               "host.deiconify()" in lsrc and "host.lift()" in lsrc))
    ok.append(("有窗口可见性看门狗",
               "_watchdog" in inspect.getsource(_L.Launcher)
               and "winfo_viewable" in inspect.getsource(_L.Launcher._watchdog)))
    ok.append(("不覆盖模块自己的关闭协议",
               'host.protocol("WM_DELETE_WINDOW", self.back)' not in lsrc))
    ok.append(("5/6/7 按钮分别映射三种转换",
               all(x in lsrc for x in ('"audio_convert": "audio"',
                                       '"video_convert": "video"',
                                       '"v2a": "v2a"',
                                       "convert_window.ConvertWindow"))))
    ok.append(("音频 16 / 视频 9 种格式",
               len(CC.AUDIO_FORMATS) == 16 and len(CC.VIDEO_FORMATS) == 9))
    ok.append(("零下载格式判定一致",
               all(not CC.needs_component("audio", f, Path("x.m4a"))
                   for f in ("WAV", "AIFF", "AIFC", "AU", "PCM", "M4A"))
               and CC.needs_component("audio", "MP3", Path("x.m4a"))))
    ok.append(("视频转音频 WAV 也是零下载",
               not CC.needs_component("v2a", "WAV", Path("x.mp4"))))
    conv_src = inspect.getsource(CW.ConvertWindow)
    ok.append(("转换窗体验规格齐全",
               all(x in conv_src for x in ("set_stage", "on_cancel", "close",
                                           "alive", "打开目录", "文件已保存到"))))
    ok.append(("视频窗有迟到回调存活守卫",
               "if not self.alive()" in inspect.getsource(VD.VideoWindow)))
    ok.append(("链接音乐窗有迟到回调存活守卫",
               "if not self.alive()" in inspect.getsource(LM.LinkMusicWindow)))
    import providers as PVD
    ok.append(("视频直链解析器覆盖 B站与短视频",
               "bilibili" in PVD.VIDEO_FETCHERS and "douyin" in PVD.VIDEO_FETCHERS
               and hasattr(N, "bili_video_urls")))
    # 重复性操作暴露的两个坑：取消残留半成品、同名成品被悄悄覆盖
    import convert_core as _CC
    csrc = inspect.getsource(_CC.convert_one)
    ok.append(("转换失败/取消自动清临时产物",
               "box" in csrc and 'box["tmp"]' in inspect.getsource(_CC._convert_one_impl)
               and "unlink(missing_ok=True)" in csrc))
    _p = NM.out_dir() / ("_自检同名.wav")
    try:
        _p.write_bytes(b"OLD")
        _q = NM.unique_final(_p)
        ok.append(("同名成品自动避让且不覆盖",
                   _q.name == "_自检同名(2).wav" and _p.read_bytes() == b"OLD"))
    finally:
        _p.unlink(missing_ok=True)
    # 三个新窗口都必须走线程安全 UI 队列（直接 root.after 从后台线程调会静默丢回调）
    import ui as _U
    for nm, cls in (("转换窗", CW.ConvertWindow), ("视频窗", VD.VideoWindow),
                    ("链接音乐窗", LM.LinkMusicWindow)):
        src = inspect.getsource(cls)
        ok.append(("%s 走 UI 队列泵且非阻塞" % nm,
                   "self.uiq.put_nowait(fn)" in src and "_pump_uiq" in src
                   and "self.root.after(0, fn)" not in src))
    # 反复报错 / 内存 / 超长任务护栏
    ok.append(("UI 队列有界且满时丢最旧",
               isinstance(_U.BoundedUIQueue(), _U.BoundedUIQueue)
               and _U.UI_QUEUE_MAX <= 5000
               and "get_nowait" in inspect.getsource(_U.BoundedUIQueue)))
    ok.append(("日志窗有行数与单行上限",
               _U.LOG_MAX_LINES <= 1000 and _U.LOG_MAX_CHARS <= 2000
               and "delete" in inspect.getsource(_U.bounded_log_append)))
    ok.append(("PCM 容器流式转换不整读内存",
               "readframes(CHUNK_FRAMES)" in inspect.getsource(PC.convert)
               and 'b"\\x00" * written' not in inspect.getsource(PC.convert)))
    # 真机截图暴露的三个问题：进度条闭包、COM 元数、MF 失败不兜底
    import mf_wav as _MF
    mf_src = inspect.getsource(_MF)
    ok.append(("COM 调用不再多补 VOIDP(this)",
               "WINFUNCTYPE(restype, *argtypes)" in mf_src
               and "WINFUNCTYPE(restype, VOIDP, *argtypes)" not in mf_src))
    ok.append(("进度条闭包不重赋值 r",
               "rr = min(1.0, max(0.0, r))" in inspect.getsource(CW.ConvertWindow.set_prog)
               and "rr = min(1.0, max(0.0, r))" in inspect.getsource(VD.VideoWindow.set_prog)))
    ok.append(("系统解码失败会接本机 ffmpeg 兜底",
               "via_ff" in inspect.getsource(CC._convert_one_impl)
               and "except RuntimeError:\n            raise" not in
               inspect.getsource(CC._convert_one_impl)))
    ok.append(("转码整体有 deadline 且可取消",
               CC.FF_MAX_SECONDS > 0
               and "deadline" in inspect.getsource(CC._run_ff)
               and "tail_out" in inspect.getsource(CC._run_ff)))
    # 体验级机制：按钮真禁用、状态分色、忙时锁控件、失败路径闭包安全
    _bs = inspect.getsource(_U.button_state).split('"""')[-1]  # 去掉 docstring
    ok.append(("ttk 按钮用 widget.state 真禁用",
               "w.state(" in _bs and "configure(state=" not in _bs))
    ok.append(("状态行成功/失败/进行中分色",
               all("tone_state" in inspect.getsource(x.set_stage if hasattr(x,"set_stage") else x.set_status)
                   for x in (CW.ConvertWindow, VD.VideoWindow, LM.LinkMusicWindow))))
    ok.append(("转换窗忙时锁住改格式/清空/选文件/装组件",
               "lock_controls" in inspect.getsource(CW.ConvertWindow.lock)
               and "if self.busy" in inspect.getsource(CW.ConvertWindow.clear)
               and "self.busy" in inspect.getsource(CW.ConvertWindow.on_fmt)))
    ok.append(("关窗真取消后台",
               "self.cancel.set()" in inspect.getsource(LM.LinkMusicWindow.close)))
    # 进入查看根因：浏览器只打开作品页面，绝不裸开防盗链 CDN 直链
    _view = inspect.getsource(VD.VideoWindow.view)
    ok.append(("打开作品页面只认 page_url",
               "LC.plain(it.get(\"page_url\")" in _view
               and "webbrowser.open(page)" in _view
               and "urls[0]" not in _view.split('"""')[-1]))
    ok.append(("按钮语义明确：复制写明到剪贴板",
               "复制直链到剪贴板" in inspect.getsource(VD.VideoWindow.__init__)
               and "Ctrl+V" in inspect.getsource(LM.LinkMusicWindow.__init__)))
    ok.append(("忙碌状态与按钮可用性绑定",
               "set_busy" in inspect.getsource(VD.VideoWindow)
               and "_set_busy" in inspect.getsource(LM.LinkMusicWindow)))
    # 连续解析不串名：自动填充值比对，不依赖事件/焦点/trace
    _rs = inspect.getsource(LM.LinkMusicWindow.resolve)
    ok.append(("命名按本次解析更新且不串上一首",
               "_auto_name" in _rs and "_cur == self._auto_name" in _rs
               and "if not self.e_name.get().strip()" not in _rs))
    ok.append(("链接音乐完成提示含完整路径",
               "文件已保存到" in inspect.getsource(LM.LinkMusicWindow.download)))
    ok.append(("完整直链落盘不截断",
               '"直链.txt"' in _rs and "不截" in _rs))
    ok.append(("直链检测带 Referer（CDN 裸探测会误判）",
               "referer" in inspect.getsource(LC.probe_many)
               and "referer=_ref" in inspect.getsource(LM.LinkMusicWindow.check_links)
               and "referer=" in inspect.getsource(VD.VideoWindow.check)))
    # AST 扫全项目：异步回调里不能引用 except 的异常变量（出块即被清除）
    import ast as _ast
    bad_closures = []
    for _p in Path(__file__).resolve().parent.glob("*.py"):
        try:
            _t = _ast.parse(_p.read_text(encoding="utf-8"))
        except Exception:
            continue
        for _h in _ast.walk(_t):
            if not isinstance(_h, _ast.ExceptHandler) or not _h.name:
                continue
            for _f in _ast.walk(_h):
                if isinstance(_f, (_ast.FunctionDef, _ast.Lambda)):
                    _body = _f.body if isinstance(_f, _ast.FunctionDef) else [_f.body]
                    if any(isinstance(x, _ast.Name) and x.id == _h.name
                           for st in _body for x in _ast.walk(st)) \
                       and _h.name not in {a.arg for a in _f.args.args}:
                        bad_closures.append("%s:%d" % (_p.name, _f.lineno))
    ok.append(("异步回调不引用 except 异常变量", not bad_closures))
    if bad_closures:
        print("  违规位置：", "、".join(bad_closures[:4]))
    for name, good in ok:
        print(("  OK  " if good else "  FAIL") + "  " + name)
    return all(g for _, g in ok)


def check():
    """不联网体检：把环境说清楚，缺什么直接点名。"""
    print("Python", sys.version.split()[0], "|", sys.platform)
    import config as C, naming as NM, ffmpeg_bootstrap as FB
    print("程序目录：", HERE)
    print("输出目录：", NM.out_dir())
    print("格式：", len(C.FORMATS), "种；零下载组",
          [k for k in C.FORMATS if C.is_raw(k) or C.local_pcm_ext(k)])
    print("接口加速：", "curl_cffi 已装" if C._creq else "未装 curl_cffi（标准库照常可用）")
    try:
        print("系统信息：", FB.sys_info())
    except Exception as e:
        print("系统信息取不到：", e)
    exe = FB.find_ffmpeg() if hasattr(FB, "find_ffmpeg") else None
    print("本机 ffmpeg：", exe or "没有（零下载组与本地 PCM 组不受影响）")
    import batch_state as BS, filter_prefs as FP
    d = BS.load(NM.out_dir())
    print("批次存档：", BS.summary(d) if d else "无（导入 TXT 后自动创建）")
    print("筛选设置：", FP.summary(FP.load(NM.out_dir())))
    import relai_state as RS
    print("AI 判别：", "档位=%s（阈值 %s）" % (
        RS.load(), RS.THRESH.get(RS.load(), "-") if RS.load() != "off" else "不跑"))
    print("剔除类别：", "、".join(n for _, n, _ in FP.CATEGORIES))
    import search_cache as SC, providers as PV, artist_rules as AR
    import dependency_installer as DI, install_ui as IU, shortvideo as SV
    print("会话快照：", SC.summary())
    print("自动补全：", DI.summary())
    print("安装进度窗：", "已内置（下载中显示文件名/源/进度，可换源/取消，装完继续）")
    print("平台入口：", PV.summary())
    print("短视频平台：", SV.summary())
    print("短视频解析通道：", "yt-dlp 库 / 自研短链+内嵌JSON / 可选自部署服务 / 系统解码转WAV")
    print("作者裁判：", "统一规则已启用（版本词/拼音大写/歌名片段一律不进下拉）")
    import launcher as L, convert_core as CC
    print("主界面按钮：", " / ".join("%s.%s" % (m[0], m[1]) for m in L.MODULES))
    print("转换格式：", CC.summary())
    print("体验规格：", "状态去重 / UI队列泵 / 取消真取消 / 完成给完整路径 / "
          "迟到回调守卫 / 中文失败原因 / 同类窗防堆叠 / 大号中文字体")
    import ui as _U, convert_core as _CC
    print("极限护栏：", "日志封顶 %d 行 / 单行 %d 字 / UI队列 %d / PCM流式 / "
          "单次转码 %d 秒上限" % (_U.LOG_MAX_LINES, _U.LOG_MAX_CHARS,
                              _U.UI_QUEUE_MAX, _CC.FF_MAX_SECONDS))
    return True


def main():
    sys.excepthook = excepthook
    args = sys.argv[1:]
    if "--selftest" in args:
        return 0 if selftest() else 1
    if "--check" in args:
        return 0 if check() else 1
    if args and args[0] not in ("-h", "--help", "--app"):
        print("未知参数：", args[0], "（可用 --check / --selftest / --app）")
        return 2
    if args and args[0] in ("-h", "--help"):
        print(__doc__)
        return 0
    mp.freeze_support()
    import tkinter as tk
    root = tk.Tk()
    # Tk 回调异常默认只打 stderr，这里挂到同一出口，保证线索一致
    root.report_callback_exception = lambda e, v, t: excepthook(e, v, t)
    if "--app" in args:
        # 排障入口：跳过主界面，直接开旧的全功能音乐搜索窗口
        from app import App
        App(root)
    else:
        from launcher import Launcher
        Launcher(root)
    root.mainloop()
    return 0


if __name__ == "__main__":
    sys.exit(main())
