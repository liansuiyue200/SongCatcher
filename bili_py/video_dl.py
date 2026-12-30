#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""video_dl.py · 主界面按钮 3/4：通过模糊搜索下载视频 / 通过链接下载视频。

复用现成部件，不另起一套：
  providers.search_all   7 平台真并发、独立超时、去重
  link_check             带平台名的链接列 + 格式/可达性检测
  shortvideo.resolve     yt-dlp / 自研短链与内嵌 JSON 通道取视频直链
  download.download_raw  多 CDN 轮换、停滞检测、断点续传、取消、ftyp 头校验

体验规格：状态行内容去重、后台线程 + post 回主线程、取消真取消、
完成给完整绝对路径与大小、关窗后迟到回调不碰旧控件、不刷英文堆栈。
"""
import os
import re
import sys
import time
import threading
import tkinter as tk
from tkinter import ttk, scrolledtext, font as tkfont, filedialog

import providers as PV
import link_check as LC
import shortvideo as SV
import subprocess

import download as D
import naming as NM
import version as _V
import ffmpeg_bootstrap as FB
import convert_core as CC
from ui import (bind_wheel, pick_ui_font, pick_ui_font_bold, bounded_log_append,
                scrollable_frame,
                BoundedUIQueue, tone_state, button_state, lock_controls,
                fit_to_screen, DownloadMeter)


class VideoWindow:
    def __init__(self, root, mode="search", home_cb=None):
        self.root, self.mode, self.home_cb = root, mode, home_cb
        self.ui = pick_ui_font(root)
        self.ui_bold = pick_ui_font_bold(root)
        self.items = []
        self.res = None
        self.set_busy(False)
        self.cancel = threading.Event()
        self._status = ""
        title = ("通过模糊搜索下载视频" if mode == "search" else
                 "通过链接下载视频")
        self._base_title = title   # 搜索中会把进度写进标题，完了要恢复
        root.title("%s · BiliWav " % title + _V.APP_VERSION)
        root.geometry("1080x740+120+20")
        root.minsize(900, 620)
        f = scrollable_frame(root)
        _pad = ttk.Frame(f, padding=16)
        _pad.pack(fill="both", expand=True)
        f = _pad
        ttk.Label(f, text=title, font=self.ui_bold).pack(anchor="w")
        ttk.Label(f, text=("歌名/关键词 + 可选作者 → 7 个平台同时搜索，谁先回来谁先列；"
                          "能拿到视频直链的才能下载。")
                  if mode == "search" else
                  "贴公开作品/分享链接 → 解析视频直链 → 断点续传下载成文件。",
                  foreground="#777", wraplength=1000, font=self.ui).pack(anchor="w", pady=(2, 10))
        self.stage = tk.StringVar(value="就绪")
        self._status = self.stage.get()   # 首帧就参与去重，避免启动时无谓重绘
        self._tone = [self.stage.get(), "#0a6"]   # 首帧就参与去重
        self.stage_lab = ttk.Label(f, textvariable=self.stage, foreground="#0a6",
                                   wraplength=1000, font=self.ui)
        self.stage_lab.pack(anchor="w")

        inp = ttk.Frame(f)
        inp.pack(fill="x", pady=(10, 6))
        if mode == "search":
            ttk.Label(inp, text="关键词/歌名", font=self.ui).pack(side="left")
            self.e_q = tk.Entry(inp, width=28, font=self.ui)
            self.e_q.pack(side="left", padx=6)
            ttk.Label(inp, text="作者（可选）", font=self.ui).pack(side="left", padx=(10, 0))
            self.e_a = tk.Entry(inp, width=18, font=self.ui)
            self.e_a.pack(side="left", padx=6)
            ttk.Button(inp, text="开始搜索", command=self.search).pack(side="left", padx=10)
            ttk.Button(inp, text="取消", command=self.on_cancel).pack(side="left")
        else:
            ttk.Label(inp, text="链接", font=self.ui).pack(side="left")
            self.e_url = tk.Entry(inp, width=64, font=self.ui)
            self.e_url.pack(side="left", padx=6, fill="x", expand=True)
            ttk.Button(inp, text="解析", command=self.resolve).pack(side="left", padx=8)
            ttk.Button(inp, text="取消", command=self.on_cancel).pack(side="left")

        body = ttk.Frame(f)
        body.pack(fill="both", expand=True, pady=(4, 6))
        cols = ("平台", "标题", "作者", "时长", "N集", "链接（带平台名）", "检测", "可下")
        self.tv = ttk.Treeview(body, columns=cols, show="headings", height=10,
                               selectmode="extended")
        sb = ttk.Scrollbar(body, orient="vertical", command=self.tv.yview)
        self.tv.configure(yscrollcommand=sb.set)
        for c, w in zip(cols, (100, 300, 110, 64, 46, 320, 84, 64)):
            self.tv.heading(c, text=c)
            self.tv.column(c, width=w, anchor="w")
        self.tv.pack(side="left", fill="both", expand=True)
        sb.pack(side="right", fill="y")
        bind_wheel(self.tv, self.tv)
        bind_wheel(sb, self.tv)
        self.tv.bind("<<TreeviewSelect>>", lambda _e: self.on_select())

        # v7.9.2：删除裸 pbar——它和 DownloadMeter 的进度条是上下两条重复进度
        # 条（用户反馈"两个进度条同时显示"）。保留信息全的 DownloadMeter。
        self.dl_meter = DownloadMeter(f, self.ui)
        self.dl_meter.frame.pack(fill="x")
        self.pct = tk.StringVar(value="")
        ttk.Label(f, textvariable=self.pct, foreground="#a60", font=self.ui).pack(anchor="e")
        self.box = scrolledtext.ScrolledText(f, height=7, wrap="word",
                                             font=self.ui, spacing1=3,
                                             spacing3=3, padx=8, pady=6)
        self.box.pack(fill="x", pady=(4, 8))

        # 按钮说明：把每个按钮到底干什么写清楚，别让人靠猜（复制≠粘贴、
        # 打开作品页面≠打开 CDN 直链、检测≠下载）。
        ttk.Label(f, text=(
            "按钮说明：下载选中＝取直链下成文件｜复制直链到剪贴板＝复制后去别处 Ctrl+V 粘贴｜"
            "检测可达性＝只探测不下载｜打开作品页面＝浏览器看作品页（不是直链）｜"
            "导出链接清单＝写成 txt｜打开目录＝看已下载文件"),
            foreground="#999", wraplength=1000, font=self.ui).pack(
                side="bottom", anchor="w", before=self.box, pady=(0, 4))
        # 按钮分组（竖线分隔）：下载｜直链相关｜作品页｜导出与目录——
        # 底部锚定：缩窗时按钮行始终可见（配合主体滚动容器不再被裁掉）。
        bar = ttk.Frame(f.master._sf_host)
        bar.pack(side="bottom", fill="x", before=f.master._sf_canvas)   # 操作栏钉在滚动区外：缩窗后按钮永远可见
        ttk.Separator(f.master._sf_host).pack(side="bottom", fill="x", before=f.master._sf_canvas)
        self.b_download = ttk.Button(bar, text="下载选中", command=self.download)
        self.b_download.pack(side="left")
        self.b_audio = ttk.Button(bar, text="下载为音频(B站)", command=self.download_audio)
        self.b_audio.pack(side="left", padx=6)
        ttk.Separator(bar, orient="vertical").pack(side="left", fill="y", padx=6)
        self.b_copy = ttk.Button(bar, text="复制直链到剪贴板", command=self.copy)
        self.b_copy.pack(side="left", padx=6)
        self.b_check = ttk.Button(bar, text="检测可达性", command=self.check)
        self.b_check.pack(side="left", padx=6)
        ttk.Separator(bar, orient="vertical").pack(side="left", fill="y", padx=6)
        self.b_view = ttk.Button(bar, text="打开作品页面", command=self.view)
        self.b_view.pack(side="left", padx=6)
        ttk.Separator(bar, orient="vertical").pack(side="left", fill="y", padx=6)
        self.b_export = ttk.Button(bar, text="导出链接清单", command=self.export)
        self.b_export.pack(side="left", padx=6)
        self.b_out = ttk.Button(bar, text="打开目录", command=self.open_out)
        self.b_out.pack(side="left", padx=6)
        # 「完成后动作」：下载完成后浮现——GO 按下拉目标跳（转格式/去剪辑），
        # 成品自动带入目标窗；不再"想剪一下还得自己记路径回主界面重选"。
        self._last_out = None
        self.cb_after = ttk.Combobox(bar, width=13, state="readonly",
                                     values=("转成其他格式", "去剪辑/拼接"))
        self.cb_after.current(0)
        self.b_conv = ttk.Button(bar, text="GO →",
                                 command=lambda: self._go_convert(
                                     "trim" if self.cb_after.get() == "去剪辑/拼接" else None))
        self.b_trim = ttk.Button(bar, text="去剪辑 →", command=self._go_trim)
        try:
            self.b_conv.state(["disabled"])
            self.b_trim.state(["disabled"])
        except Exception:
            pass
        self.b_conv.pack_forget()
        self.b_trim.pack_forget()
        self.cb_after.pack_forget()
        if home_cb:
            ttk.Button(bar, text="主界面", command=home_cb).pack(side="right", padx=6)
        ttk.Button(bar, text="关闭", command=self.close).pack(side="right", padx=6)
        for c in inp.winfo_children():
            if isinstance(c, ttk.Button) and c.cget("text") in ("开始搜索", "解析"):
                self.b_search = c
        root.protocol("WM_DELETE_WINDOW", self.close)
        self.uiq = BoundedUIQueue()
        self._pump_uiq()
        self.say("输出目录：%s" % NM.out_dir("视频"))
        self.say("平台：%s" % PV.summary())
        # 小屏适配：位置/尺寸钳进屏幕（写死的 +120+20 在小屏会把下缘顶出屏）
        fit_to_screen(root)

    # ---------- 体验基础 ----------
    def set_busy(self, v):
        """忙与按钮可用性绑定：进行中把会起第二个任务/抢状态行的按钮变灰，
        取消/关闭/复制/打开页面/打开目录始终可点。用户看按钮就知道现在能干什么。
        """
        self.busy = v
        # 构造早期这几个按钮还没建出来，用 getattr 兜住
        # b_conv（转成其他格式）不参与忙碌锁：平时隐藏，完成后常亮可点
        lock_controls(v, *(getattr(self, n, None) for n in
                           ("b_search", "b_download", "b_check", "b_export", "b_trim", "cb_after")))

    def alive(self):
        try:
            return bool(self.root.winfo_exists())
        except Exception:
            return False

    def post(self, fn):
        """后台线程只投递到队列；主线程泵负责执行（Tk 不是线程安全的）。"""
        try:
            self.uiq.put_nowait(fn)
        except Exception:
            pass

    def _pump_uiq(self):
        try:
            handled = False
            for _ in range(60):
                fn = self.uiq.get_nowait()
                try:
                    fn()
                except Exception as exc:
                    try:
                        self.say("界面回调没成：%s：%s" % (type(exc).__name__, str(exc)[:120]))
                    except Exception:
                        pass
                handled = True
        except __import__("queue").Empty:
            pass
        except Exception:
            pass
        try:
            if self.alive():
                self.root.after(60 if handled else 120, self._pump_uiq)
        except Exception:
            pass

    def set_stage(self, s, tone="ok"):
        """内容+色调双去重：成功绿、进行中蓝、警示橙、失败红。"""
        if not self.alive():
            return
        self._status = str(s)
        tone_state(self.stage_lab, self.stage, s, tone, self._tone)

    def _ding(self):
        """v7.9.2b：下载完成的提示音（三短响），长下载切走时能听见回头。
        静默失败：没声音环境/非 Windows 都不炸，也不刷日志。"""
        try:
            if sys.platform == "win32":
                import winsound
                for _ in range(3):
                    winsound.Beep(1568, 110)
                    time.sleep(0.09)
        except Exception:
            pass

    def say(self, s):
        # 连续相同的行只记一次（连点按钮不会把日志刷成一片同样的话）
        if str(s) == getattr(self, "_last_line", None):
            return
        self._last_line = str(s)
        def ui():
            bounded_log_append(self.box, s)
        if threading.current_thread() is threading.main_thread():
            ui()
        else:
            self.post(ui)

    def set_prog(self, r):
        def ui():
            if not self.alive():
                return
            rr = min(1.0, max(0.0, r))   # 不能给闭包变量 r 赋值，否则读 r 时未绑定
            try:
                self.dl_meter._ui(rr, getattr(self, "_dl_got", 0),
                                  getattr(self, "_dl_total", None),
                                  getattr(self, "_dl_speed", 0.0))
            except Exception:
                pass
            self.pct.set("%.0f%%" % (rr * 100) if 0 < rr < 1 else
                         ("完成 100%" if rr >= 1 else ""))
        self.post(ui)

    def set_prog2(self, r, got=0.0, total=None):
        """进度三参数版：把 got/total 缓存给文本行，速率在窗口侧算。"""
        self._dl_got, self._dl_total = got, total
        now = time.time()
        prev = getattr(self, "_dl_pt", None)
        pg = getattr(self, "_dl_pg", None)
        if prev and pg is not None and now > prev and got > pg:
            self._dl_speed = (got - pg) / (now - prev)
        self._dl_pt, self._dl_pg = now, got
        self.set_prog(r)

    def on_cancel(self):
        if not self.busy:
            self.set_stage("当前没有正在进行的任务")
            return
        self.cancel.set()
        self.set_stage("正在取消…已下部分保留，下次可从断点续", "warn")
        self.say("已请求取消")

    def close(self):
        self.cancel.set()
        try:
            self.root.destroy()
        except Exception:
            pass

    def open_out(self):
        try:
            os.startfile(str(NM.out_dir("视频")))
        except Exception:
            self.set_stage("输出目录：%s" % NM.out_dir("视频"))

    # ---------- 下载后一键转格式 ----------
    def _go_convert(self, key=None):
        """带成品跳转换窗：key=None=按成品类型自动选（音频→转音频，其余→抽音轨/转视频）。
        v7.9.2：队列/合集把整队成品一起带走，不再只带最后下的那一个。"""
        outs = [x for x in (getattr(self, "_q_outs", None) or [])
                if __import__("pathlib").Path(str(x)).is_file()]
        p = self._last_out
        if p and __import__("pathlib").Path(str(p)).is_file() and str(p) not in [str(x) for x in outs]:
            outs.append(p)
        if not outs:
            self.set_stage("没有可转换的成品（先下载一次）", "warn")
            return
        p = outs[-1] if len(outs) > 1 else outs[0]
        ext = __import__("pathlib").Path(str(p)).suffix.lower().lstrip(".")
        if key is None:
            if ext in ("mp3", "m4a", "aac", "flac", "ogg", "opus", "wav", "wma", "aiff"):
                key = "audio_convert"
            else:
                key = "v2a" if self.mode == "link" else "video_convert"
        try:
            import launcher as _L
            L = _L.current_launcher()
            if L is not None:
                L.pending_files = [str(x) for x in outs]
                L.root.after(0, lambda: L.open_module(key, with_files=True))
                return
        except Exception:
            pass
        # 独立运行（无 launcher）：退回提示，不打断当前窗口
        self.set_stage("成品在：%s（去主界面选「%s」即可）"
                       % (p, "转音频格式" if key == "audio_convert"
                          else ("视频转音频" if key == "v2a" else "转视频格式")), "warn")

    def _go_trim(self):
        """带成品跳「剪辑/拼接」：剪切、拼接、B站章节检测都在那边做。"""
        p = self._last_out
        if not p or not __import__("pathlib").Path(str(p)).is_file():
            self.set_stage("没有可处理的成品（先下载一次）", "warn")
            return
        try:
            import launcher as _L
            L = _L.current_launcher()
            if L is not None:
                L.pending_files = [str(p)]
                L.root.after(0, lambda: L.open_module("trim", with_files=True))
                return
        except Exception:
            pass
        self.set_stage("成品在：%s（去主界面选「剪辑 / 拼接」即可）" % p, "warn")
    def _arm_convert(self, p):
        """下载成功后点亮「完成后动作」组：GO（按下拉目标）+ 去剪辑。"""
        self._last_out = p
        try:   # ★ v7.9.2：整队成品收集（队列/合集完成后 GO 全部带去转换）
            _sp = str(p)
            outs = getattr(self, "_q_outs", None)
            if outs is None:
                outs = self._q_outs = []
            if _sp not in [str(x) for x in outs]:
                outs.append(_sp)
        except Exception:
            pass
        try:
            for b in (self.b_conv, self.b_trim):
                b.state(["!disabled"])
                b.pack_forget()
            self.cb_after.pack_forget()
            self.cb_after.pack(side="left", padx=(6, 2))
            self.b_conv.pack(side="left", padx=2)
            self.b_trim.pack(side="left", padx=2)
            for w in (self.cb_after, self.b_conv, self.b_trim):
                w.lift()
        except Exception:
            pass
        try:   # 状态行给成品文件名预览
            self.set_stage("✓ 成品：%s（GO=按下拉动作，去剪辑=直接剪切/拼接）"
                           % __import__("pathlib").Path(str(p)).name)
        except Exception:
            pass

    # ---------- 搜索 / 解析 ----------
    def search(self):
        if self.busy:
            return
        q = self.e_q.get().strip()
        if not q:
            self.set_stage("先填一个关键词或歌名")
            return
        self.set_busy(True)
        self.cancel = threading.Event()
        self.items = []
        for i in self.tv.get_children():
            self.tv.delete(i)
        self.set_stage("🔎 正在同时搜索 7 个平台（各自独立超时）…", "busy")
        self.say("─" * 44)
        extra = self.e_a.get().strip()   # 主线程取值：tk 变量不能在工作线程里读
        self.say("搜索：%s %s" % (q, extra))
        def on_platform(pid, items, err):
            def ui():
                if not self.alive():
                    return
                for it in items:
                    self.items.append(it)
                    self.tv.insert("", "end", iid="%s:%s" % (pid, it["item_id"]),
                                   values=self.row(it))
                self.set_stage("正在同时搜索… 已列出 %d 条（可提前点选）" % len(self.items), "busy")
                # 任务栏/标题栏也跟着动：切到别的窗口也能瞄到搜索进度
                try:
                    self.root.title("[%d 条] 搜索中… · %s" % (len(self.items), self._base_title))
                except Exception:
                    pass
            self.post(ui)
        def work():
            try:
                all_items, errs = PV.search_all(q, extra,
                                                log=lambda s: self.post(lambda: self.say(s)),
                                                cancel=self.cancel,
                                                on_platform=on_platform)
                def ui():
                    if not self.alive():
                        return
                    self.set_busy(False)
                    try:
                        self.root.title("%s · BiliWav " % self._base_title + _V.APP_VERSION)
                    except Exception:
                        pass
                    self.items = all_items
                    for i in self.tv.get_children():
                        self.tv.delete(i)
                    for it in all_items:
                        self.tv.insert("", "end",
                                       iid="%s:%s" % (it["pid"], it["item_id"]),
                                       values=self.row(it))
                    if all_items:
                        self.tv.selection_set(self.tv.get_children()[0])
                        self.set_stage("✓ 全部搜完：7 个平台 / %d 条结果，选一条点「下载选中」"
                                       % len(all_items))
                    else:
                        self.tv.insert("", "end", iid="__none__",
                                       values=("⚠", "一个都没搜到：换个词或点「通过链接下载视频」",
                                               "", "", "", "", "", ""))
                        self.set_stage("⚠ 0 个候选：换个词，或改用「通过链接下载视频」", "err")
                        self.say("⚠ 一个都没搜到")
                    self._lyric_queue_search_done()
                    if errs:
                        self.say("部分平台没响应：" + "、".join(
                            "%s %s" % (PV._NAME.get(k, k), v) for k, v in errs.items()))
                    self.set_prog(1.0)
                    self.dl_meter.finish()
                self.post(ui)
            except Exception as exc:
                _msg = str(exc)[:160]   # except 的 exc 出块即被清除
                def ui():
                    if not self.alive():
                        return
                    self.set_busy(False)
                    try:
                        self.root.title("%s · BiliWav " % self._base_title + _V.APP_VERSION)
                    except Exception:
                        pass
                    self.set_stage("搜索没完成：%s" % _msg[:120], "err")
                    self.say("搜索没完成：" + _msg)
                    self._lyric_queue_search_done()
                self.post(ui)
        threading.Thread(target=work, daemon=True).start()

    def row(self, it):
        # 可下性亮牌：平台差异直接给用户看，不再"点了才知道下不动"
        if it.get("urls"):
            ok = "✓ 直链"
        elif it["pid"] in PV.VIDEO_FETCHERS:
            ok = "✓ 可解析"
        else:
            ok = "仅页面"
        pages = int((it.get("extra") or {}).get("pages") or 0)
        return (it["platform"], (it["title"] or "")[:60], it["author"],
                ("%d:%02d" % (int(it["duration"]) // 60, int(it["duration"]) % 60))
                if it["duration"] else "-",
                str(pages) if pages > 1 else "-",
                LC.label(it["pid"], it["page_url"], "页面"), "未检测", ok)

    def resolve(self):
        if self.busy:
            return
        t = self.e_url.get()
        # v7.9.2：兼容从别的窗复制来的【平台·标签】行、多行混合文本、BV 号
        # URL 终止符：空白 + CJK 表意 + CJK 标点（。，）+ 全角形式（！（）～）
        _ustop = r"\s\u4e00-\u9fff\u3000-\u303f\uff00-\uffef\"'"
        u = LC.plain(t) or ""
        if u:
            # v7.9.2b：提取出的 URL 在尾部中文（标点/汉字）处截断，防"链接后跟说明文字"污染
            _m = re.match(r"https?://[^" + _ustop + r"]+", u)
            u = _m.group(0) if _m else ""
        if not u:
            m = re.search(r"https?://[^" + _ustop + r"]+", t or "")
            u = m.group(0) if m else ""
        if not u:
            mbv = re.search(r"BV[0-9A-Za-z]{10}", t or "")
            if mbv:
                u = "https://www.bilibili.com/video/" + mbv.group(0)
        if not u.startswith("http"):
            self.set_stage("没认出链接：粘带 https:// 的作品链接即可，含 BV 号的文本也行", "warn")
            self.say("没认出链接，原文前 80 字：%s" % (t or "")[:80])
            return
        # ★ v7.9.2：B 站 CDN 直链不用解析，直接下（从音轨直链窗复制来的就为这个）
        _cdn = ("bilivideo.com", "upos-", "akamaized.net")
        if any(c in u for c in _cdn):
            self.set_busy(True)
            self.cancel = threading.Event()
            self._download_urls({"pid": "bilibili", "platform": "哔哩哔哩",
                                 "title": "CDN直链", "page_url": "https://www.bilibili.com/",
                                 "urls": [u]}, [u])
            return
        self.set_busy(True)
        self.cancel = threading.Event()
        self.set_stage("正在解析视频链接…", "busy")
        self.say("─" * 44)
        self.say("解析：" + u)
        def work():
            try:
                r = SV.resolve(u, log=lambda s: self.post(lambda: self.say(s)), timeout=25)
            except Exception as exc:
                r = {"ok": False, "note": str(exc)[:160]}
            def ui():
                if not self.alive():
                    return          # 关窗后解析才回来：不碰旧控件
                self.set_busy(False)
                self.res = r
                for i in self.tv.get_children():
                    self.tv.delete(i)
                if r.get("ok"):
                    self.tv.insert("", "end", iid="link:1", values=(
                        r["platform"], (r["title"] or "无标题")[:70],
                        r["uploader"], "-",
                        LC.label(r["pid"], r["urls"][0], "直链1"),
                        "已解析 %d 条" % len(r["urls"])))
                    self.tv.selection_set("link:1")
                    self.set_stage("✓ 解析完成：%d 条视频直链，点「下载选中」或「复制直链到剪贴板」"
                                   % len(r["urls"]))
                    for i, x in enumerate(r["urls"], 1):
                        self.say(LC.label(r["pid"], x, "直链%d" % i))
                else:
                    _n = (r.get("note") or "") or "全部解析通道失败"
                    self.tv.insert("", "end", iid="__none__",
                                   values=("⚠", "没解析出来：%s" % _n[:70],
                                           "", "", "", ""))
                    self.set_stage("⚠ 没解析出来（原因见日志）：可点「打开作品页面」用浏览器打开", "err")
                    self.say("没解析出来：" + _n)
                    if "【" in (t or ""):
                        self.say("提示：粘贴内容里有多行直链，一次粘一条更容易成")
            self.post(ui)
        threading.Thread(target=work, daemon=True).start()

    # ---------- 选中 / 下载 ----------
    def on_select(self):
        pass

    def cur(self):
        s = self.tv.selection()
        if not s or s[0].startswith("__"):
            return None
        iid = s[0]
        if iid.startswith("link:") and self.res and self.res.get("ok"):
            r = self.res
            return {"pid": r["pid"], "platform": r["platform"],
                    "title": r["title"], "page_url": r.get("page_url", ""),
                    "urls": r["urls"]}
        for it in self.items:
            if "%s:%s" % (it["pid"], it["item_id"]) == iid:
                return it
        return None

    def cur_lines(self):
        it = self.cur()
        if not it:
            return []
        if it.get("urls"):
            return [LC.label(it["pid"], u, "直链%d" % i)
                    for i, u in enumerate(it["urls"], 1)]
        if it.get("page_url"):
            return [LC.label(it["pid"], it["page_url"], "页面")]
        return []

    def items_map(self, iid):
        """iid → 条目字典（多选批量检测用）；找不到返回 None。"""
        pid, _, item_id = str(iid).partition(":")
        for it in self.items:
            if it["pid"] == pid and str(it.get("item_id", "")) == item_id:
                return it
        return None

    def copy(self):
        lines = self.cur_lines()
        if not lines:
            self.set_stage("先选中一条结果")
            return
        try:
            self.root.clipboard_clear()
            self.root.clipboard_append("\n".join(lines))
            self.root.update()
            self.set_stage("已复制 %d 条到剪贴板：去浏览器/下载器里按 Ctrl+V 粘贴" % len(lines))
            self.say("已复制 %d 条带平台名的直链到剪贴板（本按钮只复制，不会粘贴到这里）"
                     % len(lines))
        except Exception:
            pass

    def check(self):
        # 多选批量检测：用户多选了几条，就测几条（旧单条行为保留）。
        # 单条时查当前项的直链；多选时按行取，逐行写回「检测」列。
        sel = self.tv.selection()
        if len(sel) > 1:
            pairs = []   # (iid, [链接行])
            for iid in sel:
                if iid == "__none__":
                    continue
                it = self.items_map(iid)
                if it:
                    ls = [LC.label(it["pid"], u, "直链%d" % i)
                          for i, u in enumerate(it.get("urls") or [], 1)]
                    if not ls and it.get("page_url"):
                        ls = [LC.label(it["pid"], it["page_url"], "页面")]
                    if ls:
                        pairs.append((iid, ls))
            if not pairs:
                self.set_stage("所选条目都没有可检测的链接", "warn")
                return
            n = sum(len(ls) for _i, ls in pairs)
            self.set_stage("正在批量检测 %d 条（%d 个链接）…" % (len(pairs), n), "busy")
            button_state(self.b_check, False)   # 检测中别再排第二条探测线程
            def work2():
                try:
                    res = LC.probe_many(
                        [ln for _i, ls in pairs for ln in ls], timeout=3.0)
                except Exception as exc:
                    _msg = str(exc)[:120]
                    self.post(lambda: self.set_stage("批量检测没完成：%s" % _msg, "err"))
                    return
                m = dict(res)   # line -> (状态, 说明)
                def ui2():
                    if not self.alive():
                        return
                    self.set_busy(self.busy)
                    good = sum(1 for _l, s, _w in res if s == "可达")
                    unk = sum(1 for _x, s, _w in res if s == "未知")
                    bad = n - good - unk
                    self.set_stage("✓ 批量检测完成：%d 可达 / %d 待确认 / %d 连不上"
                                   % (good, unk, bad))
                    for iid, ls in pairs:
                        st = "可达" if all(
                            m.get(ln, ("未知", ""))[0] == "可达" for ln in ls) else (
                            "连不上" if all(
                                m.get(ln, ("未知", ""))[0] == "不可达" for ln in ls)
                            else "待确认")
                        try:
                            self.tv.set(iid, "检测", st)
                        except Exception:
                                                       pass
                    self.say("批量检测结果：" + "、".join(
                        "%s %s" % (s, w) for _l, s, w in res))
                self.post(ui2)
            threading.Thread(target=work2, daemon=True).start()
            return
        lines = self.cur_lines()
        if not lines:
            self.set_stage("先选中一条结果")
            return
        self.set_stage("正在检测 %d 条链接的格式与可达性…" % len(lines), "busy")
        button_state(self.b_check, False)   # 检测中别再排第二条探测线程
        _cur = self.cur()
        _ref = (_cur.get("page_url") or "") if _cur else ""
        def work():
            res = LC.probe_many(lines, timeout=3.0, referer=_ref)
            def ui():
                if not self.alive():
                    return
                self.set_busy(self.busy)    # 按主任务状态恢复按钮，不盲目解禁
                good = sum(1 for _l, st, _w in res if st == "可达")
                self.set_stage("✓ 检测完成：%d 可达 / %d 待确认 / %d 连不上"
                               % (good, sum(1 for _l, s, _w in res if s == "未知"),
                                  sum(1 for _l, s, _w in res if s == "不可达")))
                self.say("检测结果：" + "、".join("%s %s" % (st, why) for _l, st, why in res))
                sel = self.tv.selection()
                if sel:
                    try:
                        self.tv.set(sel[0], "检测", res[0][1] if res else "?")
                    except Exception:
                        pass
            self.post(ui)
        threading.Thread(target=work, daemon=True).start()

    def export(self):
        lines = []
        for it in self.items:
            lines.append(LC.label(it["pid"], it["page_url"], "页面"))
        if not lines and self.res:
            lines = self.cur_lines()
        if not lines:
            self.set_stage("还没有可导出的链接")
            return
        p = NM.out_dir("视频") / "视频链接清单.txt"
        p.write_text("\n".join(lines) + "\n", encoding="utf-8")
        self.say("已导出：%s（%d 条，带平台名）" % (p, len(lines)))
        self.set_stage("已导出 %d 条链接到 %s" % (len(lines), p))

    def view(self):
        """「打开作品页面」＝用浏览器看人能看的那一页，不是 CDN 直链。

        ★ 旧 bug：这里优先取 urls[0]（带签名的 CDN 直链）。下载能成功是因为
          download_raw 带了 Referer + UA + 多节点轮换；浏览器裸开同一条直链
          会被防盗链/签名校验拦下，正是用户看到的"访问到了错误的链接"。
          所以只认 page_url；连页面地址都没有时明确说明，绝不硬开直链。
        """
        it = self.cur()
        if not it:
            self.set_stage("先选中一条结果")
            return
        import webbrowser
        page = LC.plain(it.get("page_url") or "")
        if page:
            webbrowser.open(page)
            self.set_stage("已在浏览器打开作品页面：%s" % page[:90], "ok")
            self.say("打开的是作品页面，不是 CDN 直链（直链要带防盗链信息才能下）")
            return
        # 只有直链、没有页面地址：说清原因 + 给能走通的路，不制造"错误链接"
        self.set_stage("这条没有作品页面地址：浏览器直接开 CDN 直链会被防盗链拦下，"
                       "请点「复制直链到剪贴板」交给下载器", "warn")
        self.say("只有 CDN 直链，没有可打开的页面地址；直链已列在日志里")
        for i, u in enumerate(it.get("urls") or [], 1):
            self.say(LC.label(it["pid"], u, "直链%d" % i))

    def download_audio(self):
        """★ v7.9.2：把选中的 B 站视频直接下成音频（纯音轨直存，免转码零等待）。
        单选 = 走分P选择窗挑集（支持全选）；多选 = 整队逐集直存。"""
        if self.busy:
            return
        self._q_audio_want = True
        try:
            self.download()
        finally:
            self._q_audio_want = False

    def download(self):
        if self.busy:
            return
        # ★ 多选下载：Ctrl/Shift 可选多条，按顺序排队逐个下（单选行为不变）
        sels = [s for s in self.tv.selection() if not s.startswith("__")]
        if len(sels) > 1:
            items = []
            for iid in sels:
                if iid.startswith("link:") and self.res and self.res.get("ok"):
                    r = self.res
                    items.append({"pid": r["pid"], "platform": r["platform"],
                                  "title": r["title"],
                                  "page_url": r.get("page_url", ""),
                                  "urls": r["urls"]})
                else:
                    for it in self.items:
                        if "%s:%s" % (it["pid"], it["item_id"]) == iid:
                            items.append(it)
                            break
            items = [x for x in items if x]
            if len(items) > 1:
                self._download_queue(items)
                return
        it = self.cur()
        if not it:
            self.set_stage("先选中一条结果（可按住 Ctrl 选多条一起下）")
            return
        urls = list(it.get("urls") or [])
        if not urls:
            iid = self.tv.selection()[0] if self.tv.selection() else ""
            # 全网搜条目：用可插拔解析器取视频直链，拿不到就明说
            pid = it["pid"]
            fn = PV.VIDEO_FETCHERS.get(pid)
            self._no_direct = getattr(self, "_no_direct", None)
            if fn:
                # ★ 合集/多P 修复：B 站条目先查分P。老逻辑拿 view 接口的
                #   默认 cid 永远是第 1P——合集点下载只下第一首且无提示。
                if pid == "bilibili":
                    bv = (it.get("extra") or {}).get("bvid") or it.get("item_id") or ""
                    if bv.startswith("BV") and not it.get("_page_cid"):
                        self.set_busy(True)
                        self.cancel = threading.Event()
                        self.set_stage("正在查看分P信息：%s" % it["platform"], "busy")

                        def wpages(bv=bv, it=it):
                            try:
                                import net as _net
                                return _net.view_pages(bv)
                            except Exception:
                                return []
                        def after_pages(pages):
                            if not self.alive():
                                return
                            self.set_busy(False)
                            if pages and len(pages) > 1:
                                self._pick_page(it, pages)
                            else:
                                self._fetch_and_download(it, fn)
                        self._bg(wpages, after_pages)
                        return
                self._fetch_and_download(it, fn)
                return
            if self._no_direct != iid:
                self._no_direct = iid
                self.set_stage("这个平台只给页面链接，拿不到视频直链：点「打开作品页面」用浏览器打开，"
                               "或复制直链交给别的下载器")
                self.say("仅发现，无视频直链：" + it["platform"])
            return
        self._download_urls(it, urls)

    def _bg(self, fn, on_done):
        """后台跑 fn，主线程回调 on_done(返回值)；窗口销毁后静默。"""
        def work():
            try:
                r = fn()
            except Exception:
                r = None
            self.post(lambda: on_done(r) if self.alive() else None)
        threading.Thread(target=work, daemon=True).start()

    def _fetch_and_download(self, it, fn):
        """取视频直链并进入下载（原 download() 的直链获取分支）。"""
        self.set_busy(True)
        self.cancel = threading.Event()
        self.set_stage("正在从 %s 取视频直链…" % it["platform"], "busy")
        def work():
            try:
                got = fn(it) or []
            except Exception:
                got = []
            self.post(lambda: self._got_urls(it, got))
        threading.Thread(target=work, daemon=True).start()

    def _pick_page(self, it, pages):
        """合集/多P 下载窗：支持多选分P + 打包方式。
        选一集：直接下载（与旧行为一致）。
        选多集：排队逐集下载，选「合并成一个文件」时下完自动 concat 成合集合集。
        """
        if self.busy:
            return
        top = tk.Toplevel(self.root)
        top.title("选择分P · %s" % (it.get("title") or "")[:40])
        top.geometry("640x520+200+110")
        top.transient(self.root)
        try:
            fit_to_screen(top)   # v7.9.2：小屏钳屏
        except Exception:
            pass
        top.grab_set()
        ttk.Label(top, text="这个作品是合集/多P（共 %d 集）。可只选一集，或按住 Ctrl 选多集："
                  % len(pages), font=self.ui).pack(anchor="w", padx=12, pady=(12, 4))
        body = ttk.Frame(top)
        body.pack(fill="both", expand=True, padx=12)
        cols = ("idx", "part", "dur")
        tv = ttk.Treeview(body, columns=cols, show="headings", height=13,
                          selectmode="extended")
        for c, w, t in (("idx", 52, "序号"), ("part", 380, "分P 标题"),
                        ("dur", 90, "时长")):
            tv.heading(c, text=t)
            tv.column(c, width=w, anchor="w")
        bar2 = ttk.Frame(top)
        bar2.pack(side="bottom", fill="x", padx=12, pady=(0, 4))
        ttk.Button(bar2, text="全选/全不选",
                   command=lambda: _pick_all(tv)).pack(side="left")
        ttk.Label(bar2, text="（200 集合集一键全勾，不用再 Ctrl 点到手废）",
                  foreground="#999").pack(side="left", padx=8)
        tv.pack(side="left", fill="both", expand=True)
        sb = ttk.Scrollbar(body, orient="vertical", command=tv.yview)
        tv.configure(yscrollcommand=sb.set)
        sb.pack(side="right", fill="y")
        for p in pages:
            d = int(p.get("duration") or 0)
            tv.insert("", "end", iid=str(p.get("cid")),
                      values=(p.get("page"), (p.get("part") or "")[:48],
                              "%d:%02d" % (d // 60, d % 60) if d else "-"))
        bind_wheel(tv, tv)

        grp = ttk.Frame(top)
        grp.pack(fill="x", padx=12, pady=(4, 0))
        mode = tk.StringVar(value="separate")
        ttk.Radiobutton(grp, text="分开存放（每集一个文件）", value="separate",
                        variable=mode).pack(side="left", padx=(0, 14))
        ttk.Radiobutton(grp, text="合并成一个文件（多集才算）", value="merge",
                        variable=mode).pack(side="left")

        def _pick_all(tvv=tv):
            allkids = tvv.get_children("")
            if not allkids:
                return
            turn_off = set(tvv.selection()) >= set(allkids)
            if turn_off:
                tvv.selection_remove(allkids)
            else:
                tvv.selection_set(allkids)
        def go(_e=None):
            sel = tv.selection()
            if not sel:
                self.set_stage("先选至少一集")
                return
            top.destroy()
            cids = [int(x) for x in sel]
            by_cid = {int(p.get("cid") or 0): p for p in pages}
            base = (it.get("title") or "未命名").split(" [合集")[0]
            if len(cids) == 1:
                cid = cids[0]
                it["_page_cid"] = cid
                it["_base_title"] = base
                p1 = by_cid.get(cid) or {}
                it["title"] = "%s P%d %s" % (base, p1.get("page", "?"),
                                              (p1.get("part") or "P?")[:24])
                self.say("已选分P：P%s %s（按该集的 cid 精确下载）"
                         % (p1.get("page", "?"), (p1.get("part") or "")[:30]))
                self._fetch_and_download(it, PV.VIDEO_FETCHERS.get(it["pid"]))
                return
            want_merge = (mode.get() == "merge")
            todo = []
            for cid in cids:
                p1 = by_cid.get(cid) or {}
                sub = dict(it)
                sub["_page_cid"] = cid
                sub["_base_title"] = base
                sub["_part_page"] = p1.get("page", "?")
                sub["_part_name"] = p1.get("part") or "P?"
                sub["_merge_group"] = (base if want_merge else "")
                sub["_q_audio"] = bool(getattr(self, "_q_audio_want", False))
                sub["title"] = "%s P%d %s" % (base, p1.get("page", "?"),
                                               (p1.get("part") or "P?")[:24])
                todo.append(sub)
            self.say("合集多选：已选 %d 集%s" % (len(todo),
                     "（下完合并成一个文件）" if want_merge else ""))
            self.set_stage("合集下载：已选 %d 集，排队开始…" % len(todo), "busy")
            self._download_queue(todo)

        tv.bind("<Double-1>", go)
        bar = ttk.Frame(top)
        bar.pack(side="bottom", pady=8)
        ttk.Button(bar, text="下载选中", command=go).pack(side="left", padx=6)
        ttk.Button(bar, text="取消", command=top.destroy).pack(side="left", padx=6)

    def _merge_register(self, group, path):
        """合集合并池：每集下完登记，全部到齐自动 concat 成一个文件。
        用户选「合并成一个文件」时，多集分别下载（断点续传/单集重试都成立），
        收齐后本地 concat 拼接——重编码浪费一小时、转码器抽风等坑都不踩。
        """
        st = getattr(self, "_merge", None)
        if st is None:
            st = self._merge = {}
        lst = st.setdefault(group, [])
        lst.append(path)
        lst.sort(key=lambda p: p.name)   # 按文件名（P1/P2…）排序保证集序
        self.say("合并池：已到 %d 集（%s）" % (len(lst), path.name))
        mp = getattr(self, "_merge_expect", None)
        if mp is None:
            self._merge_expect = mp = {}
        mp.setdefault(group, 0)
        mp[group] = max(mp[group], len(lst))   # 实际预期由集合完成为准（见 _q 完成钩子）
        self._merge_try(group)

    def _merge_try(self, group):
        """预期到齐则执行 concat；不足则等待（由 _download_queue 完成钩子触发重试）。
        互斥：同一组合并已在跑时直接跳过（显式触发与队列完成钩子可能撞车）。
        """
        run = getattr(self, "_merge_running", None)
        if run is None:
            run = self._merge_running = set()
        if group in run:
            return False   # 同组已在合并，跳过重复触发
        st = getattr(self, "_merge", None) or {}
        lst = st.get(group) or []
        want = (getattr(self, "_merge_want", None) or {}).get(group, 0)
        if not want or len(lst) < want:
            return False
        out = NM.unique_final(
            NM.out_dir("视频") / ("%s（合集合集）.mp4" % NM.safe_name(group)[:80]),
            lambda t: self.say(t.strip()))
        ff = FB.find_ffmpeg()
        if not ff:
            self.set_stage("合集 %d 集已下完；本机没有 ffmpeg，无法合并——分开的文件都在输出目录"
                           % len(lst), "warn")
            self.say("未合并：没有 ffmpeg，各集文件保留")
            st.pop(group, None)
            return True
        self.set_stage("正在合并 %d 集 → %s…" % (len(lst), out.name), "busy")
        self.say("开始合并：%s 等 %d 集 → %s" % (lst[0].name, len(lst), out.name))
        def work():
            ok, msg = False, ""
            try:
                lsttxt = "\n".join("file '%s'" % str(x).replace("'", "'\\\\''")
                                    for x in lst)
                import tempfile
                with tempfile.NamedTemporaryFile("w", suffix=".txt",
                                                 delete=False, encoding="utf-8") as f:
                    f.write(lsttxt)
                    listp = f.name
                try:
                    r = subprocess.run(
                        [ff, "-hide_banner", "-f", "concat", "-safe", "0",
                         "-i", listp, "-c", "copy", "-y", str(out)],
                        stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, timeout=1800)
                    ok = (r.returncode == 0 and out.is_file() and out.stat().st_size > 0)
                    if not ok:
                        msg = (r.stderr or b"").decode("utf-8", "ignore")[-200:]
                finally:
                    try:
                        os.unlink(listp)
                    except OSError:
                        pass
            except Exception as exc:
                msg = str(exc)[:160]
            def ui():
                if not self.alive():
                    return
                self.set_busy(False)
                if ok:
                    mb = out.stat().st_size / 1048576.0
                    self._ding()
                    self.say("✓ 合集合集已生成：%s（%.1f MB，%d 集）" % (out.name, mb, len(lst)))
                    self.set_stage("✓ 合集合集：%s（%.1f MB）→ 输出目录" % (out.name, mb))
                    self._arm_convert(out)
                    for x in lst:
                        try:
                            x.unlink()   # 合并成功后清分P文件，不占双份空间
                            self.say("已清理分P：%s" % x.name)
                        except OSError:
                            pass
                    st.pop(group, None)
                    run.discard(group)
                else:
                    self.set_stage("合并失败：%s；分P文件都保留，可手动转格式处理" % (msg or "未知原因"),
                                   "err")
                    self.say("合并失败：" + msg)
                    self.say("分P文件已保留，可在转换窗处理")
                    st.pop(group, None)
                run.discard(group)
            self.post(ui)
        run.add(group)
        threading.Thread(target=work, daemon=True).start()
        return True

    def _lyric_queue_search_done(self):
        """歌词找歌（v7.8）：一次自动搜索结束的回调（成功/失败都到这）。
        由最近的歌词窗决定要不要推进队列；没有歌词窗就是空操作。
        """
        try:
            from lyric_search import LyricSearchWindow
            w = getattr(LyricSearchWindow, "_last", None)
        except Exception:
            w = None
        if w is None:
            return
        try:
            if w.alive():
                w.root.after(120, w.on_vsearch_done)
                return
        except Exception:
            pass
        try:
            LyricSearchWindow._last = None
        except Exception:
            pass

    def _lyric_probe_links(self):
        """歌词找歌「探链接」（v7.8）：对当前结果逐条试 VIDEO_FETCHERS，
        拿到直链的行在「可下」列亮「✓ 直链」并写回 item；全程后台线程不下载。
        """
        if self.busy:
            self.set_stage("正忙着（下载/解析中），探链接等一下再点")
            return
        if not self.items:
            self.set_stage("先搜索出结果再探链接")
            return
        items = list(self.items)
        self.set_stage("后台探测 %d 条结果的直链…（不下载）" % len(items), "busy")
        def work():
            for it in items:
                if self.cancel.is_set():
                    return
                fn = PV.VIDEO_FETCHERS.get(it.get("pid"))
                if not fn:
                    continue
                try:
                    got = fn(it) or []
                except Exception:
                    got = []
                if got:
                    it["urls"] = [u for u in got if u.startswith("http")]
            def ui():
                if not self.alive():
                    return
                n = 0
                for it in items:
                    if not it.get("urls"):
                        continue
                    n += 1
                    key = "%s:%s" % (it["pid"], it["item_id"])
                    try:
                        if self.tv.exists(key):
                            vals = list(self.tv.item(key, "values"))
                            vals[7] = "✓ 直链"
                            self.tv.item(key, values=vals)
                    except Exception:
                        pass
                if n:
                    self.set_stage("✓ 探完：%d 条拿到直链（已亮「✓ 直链」）。选完点「下载选中」"
                                   % n)
                else:
                    self.set_stage("✓ 探完：没拿到直链，可「打开作品页面」用浏览器下")
                self.say("探链接完成：%d/%d 条可直下" % (n, len(items)))
            self.post(ui)
        threading.Thread(target=work, daemon=True).start()

    def _chain_after_item(self):
        """单条下载收尾后的队列推进钩子：非队列模式是空操作。"""
        cb = getattr(self, "_q_after", None)
        self._q_after = None
        if cb and self.alive():
            try:
                self.root.after(150, cb)
            except Exception:
                pass

    def download_one(self, it):
        """下载单条（供队列调用）：已有直链直接下，没有先按平台取直链。

        队列模式下 B 站合集不弹分P选择窗（逐条交互会打断排队），
        自动按第 1P 下载；想选集请单独选中那一条再点下载。
        """
        urls = list(it.get("urls") or [])
        if not urls and it.get("_q_audio") and it.get("pid") == "bilibili":
            # 音频合集队列：直接拿纯音轨直链（不转码，最快）
            try:
                import net as _na
                bv = (it.get("extra") or {}).get("bvid") or it.get("item_id") or ""
                urls = _na.bili_audio_urls(bv, int(it.get("_page_cid") or 0))
            except Exception:
                urls = []
        if urls:
            self._download_urls(it, urls)
            return
        fn = PV.VIDEO_FETCHERS.get(it.get("pid"))
        if not fn:
            raise RuntimeError("%s 没有可下载的视频直链" % it.get("platform"))
        # ★ v7.9.2 队列模式合集修复：自动取分P插队展开，不再只会下第 1P，
        #   也不打断外层队列（一次勾 2 个合集时第 2 个不丢）。音频队列=音轨直存。
        if it.get("pid") == "bilibili" and not it.get("_page_cid"):
            bv = (it.get("extra") or {}).get("bvid") or it.get("item_id") or ""
            if bv.startswith("BV"):
                self.set_busy(True)
                self.cancel = threading.Event()
                self.set_stage("正在查看分P信息：%s" % it.get("platform"), "busy")
                def _wq(bv=bv):
                    try:
                        import net as _nq
                        return _nq.view_pages(bv)
                    except Exception:
                        return []
                def _aq(pages, it=it, fn=fn):
                    if not self.alive():
                        return
                    pages = [q1 for q1 in (pages or []) if int(q1.get("cid") or 0) > 0]
                    if len(pages) <= 1:
                        self._fetch_and_download(it, fn)   # 单P：照旧走直链
                        return
                    base = (it.get("title") or "未命名").split(" [合集")[0]
                    want_audio = bool(getattr(self, "_q_audio_want", False))
                    todo = []
                    for q1 in pages:
                        sub = dict(it)
                        sub["_page_cid"] = int(q1.get("cid") or 0)
                        sub["_base_title"] = base
                        sub["_part_page"] = q1.get("page", "?")
                        sub["_part_name"] = q1.get("part") or "P?"
                        sub["_q_audio"] = want_audio
                        sub["title"] = "%s P%d %s" % (base, q1.get("page", "?"),
                                                      (q1.get("part") or "P?")[:24])
                        todo.append(sub)
                    q = getattr(self, "_q", None)
                    if q:   # ★ 插队：塞回当前队列剩余段，外层 pump 继续
                        q["items"][q["idx"]:q["idx"]] = todo
                        q["n"] += len(todo)
                        self.say("合集展开：%d 集 → 插入队列（还剩 %d 个待下）"
                                 % (len(todo), q["n"] - q["idx"]))
                    else:
                        self.say("合集自动全队列：%d 集（%s）" %
                                 (len(todo), "音轨直存" if want_audio else "视频流"))
                        self._download_queue(todo)
                self._bg(_wq, _aq)
                return
        self._fetch_and_download(it, fn)

    def _download_queue(self, items):
        """多选排队下载：逐条走既有单条流程，每条完成/失败后自动下一条。

        与音乐搜索的批次同思路：[i/n] 状态、单条失败不挡后面的、
        取消停整队（已下保留）。
        """
        n = len(items)
        self._q = {"items": list(items), "idx": 0, "n": n,
                   "ok": 0, "fail": 0, "mb": 0.0}   # 汇总：成功/失败/总大小
        # 合集合并：本次队列里的合并组按 group 记预期集数（同组多集一次选齐）
        gw = getattr(self, "_merge_want", None)
        if gw is None:
            gw = self._merge_want = {}
        for _it in items:
            g = _it.get("_merge_group")
            if g:
                gw[g] = gw.get(g, 0) + 1

        def pump():
            q = getattr(self, "_q", None)
            if not q or not self.alive():
                return
            if self.cancel.is_set():
                self.set_stage("已取消队列｜完成 %d/%d（已下的保留）"
                               % (q["idx"], q["n"]), "warn")
                self.say("队列已取消，完成 %d/%d" % (q["idx"], q["n"]))
                self._q = None
                return
            if q["idx"] >= q["n"]:
                self._ding()   # v7.9.2b：队列结束提示音（成功/带失败都响，唤回注意）
                if q["fail"]:
                    self.set_stage("队列结束：成功 %d / 失败 %d ｜ 共 %.1f MB → %s"
                                   % (q["ok"], q["fail"], q["mb"], NM.out_dir("视频")), "warn")
                else:
                    self.set_stage("✓ 队列完成：成功 %d / 失败 %d ｜ 共 %.1f MB → %s"
                                   % (q["ok"], q["fail"], q["mb"], NM.out_dir("视频")))
                self.say("队列全部结束：成功 %d、失败 %d，共 %.1f MB" % (q["ok"], q["fail"], q["mb"]))
                # 合集：全部集数到齐就触发合并；有失败则明确说少了谁
                for g, want in list((getattr(self, "_merge_want", None) or {}).items()):
                    if want <= 0:
                        continue
                    got = len((getattr(self, "_merge", None) or {}).get(g) or [])
                    if got >= want:
                        self._merge_try(g)
                    elif q["fail"]:
                        self.say("合集「%s」：还差 %d 集没下成功，暂不合并（失败的可单独重试）"
                                 % (g[:30], want - got))
                self._q = None
                return
            it = q["items"][q["idx"]]
            q["idx"] += 1
            self.set_stage("[第 %d/%d 个] %s：%s"
                           % (q["idx"], q["n"], it["platform"],
                              (it.get("title") or "")[:40]), "busy")
            self.say("[第 %d/%d 个] 开始：%s ｜ %s"
                     % (q["idx"], q["n"], it["platform"],
                        (it.get("title") or "")[:50]))
            # 挂一次性完成回调：该条收尾后拉下一条
            self._q_after = pump
            try:
                self.download_one(it)
            except Exception as exc:
                self.say("第 %d 条起不来：%s" % (q["idx"], str(exc)[:80]))
                root_after = None
                try:
                    root_after = self.root.after(120, pump)
                except Exception:
                    pass

        pump()

    def _got_urls(self, it, urls):
        self.set_busy(False)
        if not self.alive():
            return
        # ★ v7.9.2 音频模式：拿到的若是视频流，改取纯音轨直链（B 站 DASH 天生分轨）
        if urls and it.get("pid") == "bilibili" and (
                it.get("_q_audio") or getattr(self, "_q_audio_want", False)):
            try:
                import net as _na
                _bv = (it.get("extra") or {}).get("bvid") or it.get("item_id") or ""
                _au = _na.bili_audio_urls(_bv, int(it.get("_page_cid") or 0))
            except Exception:
                _au = []
            if _au:
                it = dict(it)
                it["_q_audio"] = True
                urls = _au
                self.say("音频模式：已改取纯音轨直链（%d 条 CDN）" % len(urls))
        if urls:
            self._download_urls(it, urls)
        else:
            self.set_stage("没拿到视频直链：可「打开作品页面」或复制页面链接给别的下载器")
            self.say("没拿到视频直链：" + it["platform"])

    def _download_urls(self, it, urls):
        if self.busy:
            return
        self.set_busy(True)
        self.cancel = threading.Event()
        stem = NM.safe_name((it.get("title") or "未命名")[:60])
        if it.get("_part_page"):   # 合集分P：文件名带 P 序号，多集不互相覆盖
            stem = NM.safe_name("%s P%s" % ((it.get("_base_title") or it.get("title") or "合集")[:60],
                                            it["_part_page"]))
        ext = ".mp4"
        for u in urls:
            low = u.lower().split("?")[0]
            for e in (".mp3", ".m4a", ".aac", ".flac", ".mp4", ".flv", ".webm"):
                if low.endswith(e):
                    ext = e
                    break
        # ── v7.8 双流下载（修「50 个视频全部无声」）─────────────────
        # 根因：B 站 DASH 视频流天生不含音轨，旧版只下视频流存成 mp4，
        # 用户拼接/转音频后才发现"无任何流"。现在 B 站条目一律取
        # 视频+音轨两路直链并发下载，下完用 ffmpeg -c copy 合流成有声
        # mp4；拿不到音轨的老视频退回 durl 音画混合流（本身有声）。
        is_bili = (it.get("pid") == "bilibili")
        # ★ v7.9.2 音频队列：直接单流存音轨，不取视频流、不合流（免转码零等待）
        if is_bili and it.get("_q_audio"):
            final = NM.unique_final(NM.out_dir("音频") / (stem + ext),
                                    lambda t: self.say(t.strip()))
            tmp = NM.out_dir("音频") / (stem + ".下载中" + ext)
            self.set_stage("↓ 正在下载音轨：%s（%d 个节点）" % (stem, len(urls)), "busy")
            self.say("开始下载音轨：%s ｜ %d 条直链" % (it["platform"], len(urls)))
            def work_au(urls=urls, final=final, tmp=tmp, it=it):
                try:
                    p = D.download_raw(urls, final, tmp, "",
                                       lambda s: self.post(lambda: self.say(s)),
                                       self.cancel, referer=it.get("page_url", ""),
                                       prog=lambda r, *a: self.set_prog2(r, *a))
                    mb = p.stat().st_size / 1048576.0
                    def ui_au(p=p, mb=mb):
                        if not self.alive():
                            return
                        self.set_busy(False)
                        self.set_prog(1.0)
                        self.dl_meter.finish()
                        self._ding()
                        self.say("✓ 音频已保存：%s" % p.name)
                        self.say("✓ 文件已保存到：%s" % p)
                        self.say("✓ 大小 %.1f MB｜点「打开目录」可直接查看" % mb)
                        self.set_stage("✓ 已完成 %s（%.1f MB）→ %s"
                                       % (p.name, mb, NM.out_dir("音频")))
                        self._arm_convert(p)
                        q = getattr(self, "_q", None)
                        if q:
                            q["ok"] += 1
                            q["mb"] += mb
                        self._chain_after_item()
                    self.post(ui_au)
                except Exception as exc:
                    _msg = str(exc)[:160]
                    def ui_au2(_msg=_msg):
                        if not self.alive():
                            return
                        self.set_busy(False)
                        self.set_prog(0.0)
                        self.dl_meter.finish()
                        self.set_stage("音轨下载失败：%s" % _msg[:110], "err")
                        self.say("音轨下载失败：" + _msg)
                        q = getattr(self, "_q", None)
                        if q and not self.cancel.is_set():
                            q["fail"] += 1
                        self._chain_after_item()
                    self.post(ui_au2)
            threading.Thread(target=work_au, daemon=True).start()
            return
        _vd = _au = []
        _mixed = []
        if is_bili:
            try:
                import net as _net
                _bv = (it.get("extra") or {}).get("bvid") or it.get("item_id") or ""
                _cid = int(it.get("_page_cid") or 0)
                if _bv.startswith("BV"):
                    _dash = _net.bili_play_dash(_bv, _cid)
                    _vd, _au, _mixed = (_dash.get("video") or [],
                                        _dash.get("audio") or [],
                                        _dash.get("mixed") or [])
            except Exception:
                _vd = _au = _mixed = []
        if _mixed and not _vd:
            urls = _mixed          # 老视频：durl 音画混合流，直接下就有声
        if _vd and not _au:
            _au = []               # DASH 只有视频流没音轨（罕见）：按无声下载并明示
        if is_bili and _vd and _au:
            return self._download_dual(it, _vd, _au, stem, ext)
        # ── 以下为非 B 站平台 / 兜底单流路径（原逻辑不变）─────────
        final = NM.unique_final(NM.out_dir("视频") / (stem + ext),
                                lambda t: self.say(t.strip()))
        tmp = NM.out_dir("视频") / (stem + ".下载中" + ext)
        if is_bili and _vd and not _au:
            self.say("⚠ 该视频只有纯视频流、没拿到独立音轨：下出来是无声画面")
        self.set_stage("↓ 正在下载视频：%s（%d 个节点可轮换）" % (stem, len(urls)), "busy")
        self.say("开始下载：%s ｜ %d 条直链" % (it["platform"], len(urls)))
        def work():
            try:
                p = D.download_raw(urls, final, tmp, "",
                                   lambda s: self.post(lambda: self.say(s)),
                                   self.cancel, referer=it.get("page_url", ""),
                                   prog=lambda r, *a: self.set_prog2(r, *a))
                mb = p.stat().st_size / 1048576.0
                def ui():
                    if not self.alive():
                        return
                    self.set_busy(False)
                    self.set_prog(1.0)
                    self.dl_meter.finish()
                    self._ding()
                    self.say("✓ 已完成：%s" % p.name)
                    self.say("✓ 文件已保存到：%s" % p)
                    self.say("✓ 大小 %.1f MB｜点「打开目录」可直接查看" % mb)
                    self.set_stage("✓ 已完成 %s（%.1f MB）→ %s" % (p.name, mb, NM.out_dir("视频")))
                    # 完成即点亮「转成其他格式」：视频成品可直接抽音频/换容器
                    if it.get("_merge_group"):
                        self._merge_register(it["_merge_group"], p)
                    else:
                        self._arm_convert(p)
                    q = getattr(self, "_q", None)
                    if q:
                        q["ok"] += 1
                        q["mb"] += mb
                    self._chain_after_item()   # 队列模式：拉起下一条（非队列空操作）
                self.post(ui)
            except Exception as exc:
                _msg = str(exc)[:160]   # except 的 exc 出块即被清除
                def ui():
                    if not self.alive():
                        return
                    self.set_busy(False)
                    self.set_prog(0.0)   # 失败/取消别把进度条留在半截
                    self.dl_meter.finish()
                    if self.cancel.is_set():
                        self.set_stage("已取消下载（已下部分保留，下次可从断点续）", "warn")
                        self.say("已取消，已下部分保留可续传")
                    else:
                        self.set_stage("这首下载失败：%s；可「复制直链到剪贴板」交给别的下载器"
                                       % _msg[:110], "err")
                        self.say("下载失败：" + _msg)
                    q = getattr(self, "_q", None)
                    if q and not self.cancel.is_set():
                        q["fail"] += 1
                    self._chain_after_item()   # 队列模式：失败/取消也推进队列（取消会被 pump 拦停）
                self.post(ui)
        threading.Thread(target=work, daemon=True).start()

    def _download_dual(self, it, vurls, aurls, stem, ext):
        """B 站双流下载（v7.8）：视频流+音轨并发下，完事 ffmpeg -c copy 合流。
        进度条 = 两路已下字节 / 两路总大小；取消立停并清临时；合流失败时
        保留视频流文件并给中文原因（可手动转格式补救）。
        """
        od = NM.out_dir("视频")
        final = NM.unique_final(od / (stem + ".mp4"), lambda t: self.say(t.strip()))
        tmp_v = od / (stem + ".下载中.视频流.mp4")
        tmp_a = od / (stem + ".下载中.音轨.m4a")
        self.set_stage("↓ 双流下载：%s（视频流+音轨，下完自动合流）" % stem, "busy")
        self.say("开始下载：%s ｜ B站 DASH 双流（%d 视频节点 + %d 音轨节点）"
                 % (it["platform"], len(vurls), len(aurls)))
        st = {"got": 0, "total": 0, "vd": None, "au": None, "err": None}
        def work():
            def down(urls, tmp, tag):
                def prog(r, *a):
                    pass
                return D.download_raw(urls, tmp, tmp, "",
                                      lambda s: self.post(lambda: self.say(s)),
                                      self.cancel, referer=it.get("page_url", ""),
                                      prog=prog)
            try:
                # 两路并发：DASH 音轨通常很小，先完成的等另一路
                box = {}
                def run(tag, urls, tmp):
                    try:
                        box[tag] = down(urls, tmp, tag)
                    except Exception as e:
                        box[tag + "_err"] = str(e)
                t1 = threading.Thread(target=run, args=("vd", vurls, tmp_v), daemon=True)
                t2 = threading.Thread(target=run, args=("au", aurls, tmp_a), daemon=True)
                t1.start(); t2.start()
                # 进度泵：两路文件大小之和（无总数时退化未知态）
                while (t1.is_alive() or t2.is_alive()):
                    if self.cancel.is_set():
                        return
                    try:
                        g = ((tmp_v.stat().st_size if tmp_v.is_file() else 0)
                             + (tmp_a.stat().st_size if tmp_a.is_file() else 0))
                        self.post(lambda g=g: self.set_prog2(min(0.97, g / 4.0e6) if g < 4.0e6 else 0.97, g, 0))
                    except Exception:
                        pass
                    t1.join(timeout=0.8)
                t2.join(timeout=0.8)
                if self.cancel.is_set():
                    raise RuntimeError("已取消本次下载")
                if "vd_err" in box:
                    raise RuntimeError("视频流没下完整：" + box["vd_err"][:110])
                if "au_err" in box:
                    raise RuntimeError("音轨没下完整：" + box["au_err"][:110])
                pv, pa = box.get("vd"), box.get("au")
                if not pv or not pa:
                    raise RuntimeError("双流有一个没下下来")
                st["vd"], st["au"] = pv, pa
                self.post(lambda: self.set_stage("⧗ 正在合流（-c copy 秒级）…", "busy"))
                ff = CC.FB.find_ffmpeg() or ""
                if not ff:
                    raise RuntimeError("没找到 ffmpeg，合不了流；视频流已单独保存（无声画面）。"
                                       "到「转音频格式」窗点「获取组件」装一次即可。")
                ok, why = CC.mux_streams(pv, pa, final, ff=ff, cancel=self.cancel,
                                         on_progress=lambda r: self.post(
                                             lambda r=r: self.set_prog2(r)))
                if not ok:
                    raise RuntimeError(why or "合流失败")
                try:
                    pv.unlink(missing_ok=True); pa.unlink(missing_ok=True)
                except Exception:
                    pass
                mb = final.stat().st_size / 1048576.0
                def ui():
                    if not self.alive():
                        return
                    self.set_busy(False)
                    self.set_prog(1.0)
                    self.dl_meter.finish()
                    self.say("✓ 已完成（含音轨）：%s" % final.name)
                    self.say("✓ 文件已保存到：%s" % final)
                    self.say("✓ 大小 %.1f MB｜双流已合流，转音频/剪辑都正常" % mb)
                    self.set_stage("✓ 已完成 %s（%.1f MB，有声）→ %s"
                                   % (final.name, mb, NM.out_dir("视频")))
                    if it.get("_merge_group"):
                        self._merge_register(it["_merge_group"], final)
                    else:
                        self._arm_convert(final)
                    q = getattr(self, "_q", None)
                    if q:
                        q["ok"] += 1
                        q["mb"] += mb
                    self._chain_after_item()
                self.post(ui)
            except Exception as exc:
                _msg = str(exc)[:160]
                try:
                    tmp_v.unlink(missing_ok=True); tmp_a.unlink(missing_ok=True)
                except Exception:
                    pass
                def ui():
                    if not self.alive():
                        return
                    self.set_busy(False)
                    self.set_prog(0.0)
                    self.dl_meter.finish()
                    if self.cancel.is_set():
                        self.set_stage("已取消下载（已下部分保留，下次可从断点续）", "warn")
                        self.say("已取消，已下部分保留可续传")
                    else:
                        self.set_stage("双流下载失败：%s" % _msg[:110], "err")
                        self.say("下载失败：" + _msg)
                    q = getattr(self, "_q", None)
                    if q and not self.cancel.is_set():
                        q["fail"] += 1
                    self._chain_after_item()
                self.post(ui)
        threading.Thread(target=work, daemon=True).start()
