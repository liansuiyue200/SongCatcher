#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""link_music.py · 主界面按钮 2「通过链接下载音乐」。

把 shortvideo.py 那一份（15 个平台分级 + 公开作品音轨解析）封装成
一个独立窗口：贴链接 → 解析音轨直链 → 原始音轨直存 / 本地解码成 WAV。

复用现成部件，不重复造轮子：
  shortvideo.resolve/download      yt-dlp / 自研短链与内嵌 JSON / 自部署服务
  link_check                      带平台名的直链 + 格式/可达性检测
  dependency_installer/install_ui 解析库自动补全（弹窗写清在装什么）
  download.download_raw           多 CDN 轮换、停滞检测、断点续传、取消
"""
import re
import threading
import tkinter as tk
from tkinter import ttk, scrolledtext, font as tkfont

import version as _V
import link_check as LC
import shortvideo as SV
import dependency_installer as DI
import install_ui as IU
import ffmpeg_bootstrap as FB
from ui import (bind_wheel, pick_ui_font, pick_ui_font_bold, bounded_log_append,
                scrollable_frame,
                BoundedUIQueue, tone_state, lock_controls, fit_to_screen,
                DownloadMeter)


class LinkMusicWindow:
    def __init__(self, root, home_cb=None):
        self.root = root
        self.home_cb = home_cb
        self.ui = pick_ui_font(root)
        self.ui_bold = pick_ui_font_bold(root)
        self.state = {"res": None, "busy": False}
        self.cancel = threading.Event()
        self._inst_win = None
        root.title("通过链接下载音乐 · BiliWav " + _V.APP_VERSION)
        root.geometry("940x700+160+40")
        root.minsize(820, 600)
        f = scrollable_frame(root)
        _pad = ttk.Frame(f, padding=16)
        _pad.pack(fill="both", expand=True)
        f = _pad
        ttk.Label(f, text="通过链接下载音乐", font=self.ui).pack(anchor="w")
        ttk.Label(f, text="贴公开作品/分享链接（可带文案，会自动抽出 URL）→ 解析出音轨直链下载。"
                  "有独立音轨就直存；只有含音轨的视频流则本地解码成 WAV。",
                  foreground="#777", wraplength=900, font=self.ui).pack(anchor="w", pady=(2, 10))
        self.stvar = tk.StringVar(value=SV.summary())
        self._tone = [self.stvar.get(), "#0a6"]   # 首帧就参与去重
        self.stage_lab = ttk.Label(f, textvariable=self.stvar, foreground="#0a6",
                                   wraplength=900, font=self.ui)
        self.stage_lab.pack(anchor="w")
        # 第十一轮：真实下载进度条（解析不显示，下载时才有内容）
        self.dl_meter = DownloadMeter(f, self.ui)
        self.dl_meter.frame.pack(fill="x", pady=(4, 0))
        _orig_set_status = self.set_status

        def set_status(s, tone="ok"):
            if str(s).startswith("✓"):
                self.dl_meter.finish()
            return _orig_set_status(s, tone)

        self.set_status = set_status

        inp = ttk.Frame(f)
        inp.pack(fill="x", pady=(10, 4))
        ttk.Label(inp, text="链接", font=self.ui).pack(side="left")
        self.e_url = tk.Entry(inp, width=58, font=self.ui)
        self.e_url.pack(side="left", padx=6, fill="x", expand=True)
        ttk.Label(inp, text="命名", font=self.ui).pack(side="left", padx=(10, 0))
        self.e_name = tk.Entry(inp, width=24, font=self.ui)
        self.e_name.pack(side="left", padx=6)
        # ★ 串名根因：解析成功会自动把标题填进「命名」框，第二次解析时框里
        #   还留着上一首的名字，旧代码 `if not e_name.get().strip()` 就不更新，
        #   于是第二首被存成第一首的名字 + (2)。
        #   这里记下"程序上次填进去的值"：框里还是它 → 随新解析更新；
        #   用户改过（含粘贴/输入法/清空）→ 尊重用户。纯值比对，不绑事件、
        #   不依赖焦点、不碰控件状态，中文输入法组字也不受影响。
        self._auto_name = None

        self.uiq = BoundedUIQueue()
        self._pump_uiq()
        self.result = tk.StringVar(value="（还没解析）")
        ttk.Label(f, textvariable=self.result, foreground="#a60",
                  wraplength=900, font=self.ui).pack(anchor="w", pady=(4, 2))
        # 小屏适配：位置/尺寸钳进屏幕（写死的 +160+40 在小屏会把下缘顶出屏）
        fit_to_screen(root)
        self.box = scrolledtext.ScrolledText(f, height=11, wrap="word",
                                             font=self.ui, spacing1=3,
                                             spacing3=3, padx=8, pady=6)
        self.box.pack(fill="both", expand=True, pady=(0, 8))
        self.box.configure(state="disabled")

        ttk.Label(f, text=(
            "按钮说明：解析＝只解析不下载｜解析并下载＝解析完自动下｜下载音频＝用已解析的直链下｜"
            "复制直链到剪贴板＝复制后去别处 Ctrl+V 粘贴｜检测直链可达性＝只探测不下载｜"
            "装解析库＝补 yt-dlp｜取消＝停下本次任务（已下部分保留）"),
            foreground="#999", wraplength=900, font=self.ui).pack(
                side="bottom", anchor="w", before=self.box, pady=(0, 4))
        # 按钮分组：解析与下载（含存为格式）｜直链相关｜辅助——底部锚定。
        bar = ttk.Frame(f.master._sf_host)
        bar.pack(side="bottom", fill="x", before=f.master._sf_canvas)   # 操作栏钉在滚动区外：缩窗后按钮永远可见
        ttk.Separator(f.master._sf_host).pack(side="bottom", fill="x", before=f.master._sf_canvas)
        self.b_resolve = ttk.Button(bar, text="解析", command=self.resolve)
        self.b_resolve.pack(side="left")
        self.b_parse_dl = ttk.Button(bar, text="解析并下载", command=self.parse_then_download)
        self.b_parse_dl.pack(side="left", padx=4)
        self.b_download = ttk.Button(bar, text="下载音频", command=self.download)
        self.b_download.pack(side="left", padx=4)
        # 「存为」：下载时就选好最终格式（默认=存原始；选 MP3/WAV 等则
        # 下载完自动转出），不再"下完永远是 m4a，想要 mp3 还得再跑一趟转换窗"。
        self.cb_fmt = ttk.Combobox(bar, width=12, state="readonly",
                                   values=("存原始格式", "转出 M4A", "转出 MP3",
                                           "转出 WAV", "转出 FLAC"))
        self.cb_fmt.current(0)
        self.cb_fmt.pack(side="left", padx=4)
        ttk.Separator(bar, orient="vertical").pack(side="left", fill="y", padx=6)
        self.b_copy = ttk.Button(bar, text="复制直链到剪贴板", command=self.copy_links)
        self.b_copy.pack(side="left", padx=4)
        ttk.Separator(bar, orient="vertical").pack(side="left", fill="y", padx=6)
        self.b_check = ttk.Button(bar, text="检测直链可达性", command=self.check_links)
        self.b_check.pack(side="left", padx=4)
        self.b_lib = ttk.Button(bar, text="装解析库", command=self.ensure_lib)
        self.b_lib.pack(side="left", padx=4)
        ttk.Button(bar, text="取消", command=self.on_cancel).pack(side="left", padx=4)
        # 「转成其他格式」：下载完成后浮现，一键带着成品跳到转换窗
        # （避免"下载→换格式"要自己记路径、回主界面、重选文件四步手工）。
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
            ttk.Button(bar, text="主界面", command=home_cb).pack(side="right", padx=4)
        ttk.Button(bar, text="关闭", command=self.close).pack(side="right", padx=4)
        # 点 X 也走同一条路：先取消后台再销毁，别让下载线程在关窗后继续跑
        root.protocol("WM_DELETE_WINDOW", self.close)

    # ---------- 基础 ----------
    def _set_busy(self, v):
        """忙与按钮可用性绑定：进行中把会起第二个任务的按钮变灰。"""
        self.state["busy"] = v
        lock_controls(v, *(getattr(self, n, None) for n in
                           ("b_resolve", "b_parse_dl", "b_download", "b_check", "b_lib", "b_trim", "cb_after", "cb_fmt")))

    def alive(self):
        try:
            return bool(self.root.winfo_exists())
        except Exception:
            return False

    def say(self, s):
        # 连续相同的行只记一次（连点按钮不会把日志刷成一片同样的话）
        if str(s) == getattr(self, "_last_line", None):
            return
        self._last_line = str(s)
        def ui():
            bounded_log_append(self.box, s)
        # 后台线程（解析/下载/检测）一律走 UI 队列，不直接碰 Tk 控件
        if threading.current_thread() is threading.main_thread():
            ui()
        else:
            self.post(ui)

    def set_status(self, s, tone="ok"):
        if not self.alive():
            return
        self._status = str(s)
        tone_state(self.stage_lab, self.stvar, s, tone, self._tone)

    def close(self):
        """关窗 = 先取消后台下载/解析再销毁；与视频窗/转换窗同规格。"""
        self.cancel.set()
        try:
            self.root.grab_release()
        except Exception:
            pass
        try:
            self.root.destroy()
        except Exception:
            pass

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

    def url(self):
        t = self.e_url.get()
        m = re.search(r"https?://[^\s\u4e00-\u9fff]+", t or "")
        return m.group(0) if m else (t or "").strip()

    def on_cancel(self):
        self.cancel.set()
        # 不在这里立刻把 busy 置 False：否则取消还没生效就能再点解析/下载，
        # 防重失效、两个后台线程同时跑。等各自的完成回调收尾再解锁。
        if self.alive():
            self.set_status("正在取消…已下部分保留可续传", "warn")

    # ---------- 解析 ----------
    def resolve(self, after=None):
        u = self.url()
        if not u.startswith("http"):
            self.result.set("先粘贴一条公开作品链接（含 https://）")
            return
        if self.state["busy"]:
            return
        self._set_busy(True)
        self.cancel = threading.Event()
        self.set_status("正在解析：%s" % u[:100])
        self.say("─" * 44)
        self.say("解析：" + u)

        def work():
            try:
                r = SV.resolve(u, log=lambda s: self.post(lambda: self.say(s)), timeout=25)
            except Exception as exc:
                r = {"ok": False, "note": str(exc)[:160]}
            def ui():
                if not self.alive():
                    return          # 窗口关了：后台迟到回调不碰旧控件
                self._set_busy(False)
                if self.cancel.is_set():
                    self.set_status("已取消解析（已下部分保留可续传）", "warn")
                    return
                self.state["res"] = r
                if r.get("ok"):
                    self.result.set("✓ %s ｜ %s ｜ %d 条直链"
                                    % (r["platform"], (r["title"] or "无标题")[:48],
                                       len(r["urls"])))
                    self.say("%s ｜ %s ｜ 时长 %s"
                             % (r["platform"], (r["title"] or "")[:80],
                                fmt(r.get("duration"))))
                    self.say("音频：%s ｜ 通道：%s"
                             % ("独立音轨，直存" if r["pure_audio"]
                                else "无独立音轨，本地解码成 WAV", r["source"]))
                    for i, x in enumerate(r["urls"], 1):
                        self.say(LC.label(r["pid"], x, "直链%d" % i))
                    # 日志单行会被截到 600 字，完整直链另存一份，随时能拿走
                    import naming as _NM
                    try:
                        _p = _NM.out_dir("音乐") / "直链.txt"
                        _p.write_text(
                            "# %s ｜ %s\n# %s\n" %
                            (r["platform"], (r["title"] or "")[:80], u)
                            + "\n".join(LC.label(r["pid"], x, "直链%d" % i)
                                          for i, x in enumerate(r["urls"], 1)) + "\n",
                            encoding="utf-8")
                        self.say("完整直链已写入：%s（日志里过长会截断，这份不截）" % _p)
                    except Exception:
                        pass
                    self.set_status("✓ 解析完成，可复制直链、检测或直接下载音频")
                    # 框里仍是程序上次自动填的值（或空）→ 按本次标题更新；
                    # 用户改过就不动。不用事件/trace，IME 安全。
                    _cur = self.e_name.get()
                    _can_fill = (self._auto_name is None or _cur == self._auto_name)
                    if _can_fill and r.get("title"):
                        t = re.sub(r"[\\/:*?\"<>|]", "_", r["title"])[:60]
                        self.e_name.delete(0, "end")
                        self.e_name.insert(0, t)
                        self._auto_name = t
                        self.say("命名已按本次标题更新：%s（想自定义可直接改「命名」框）" % t)
                else:
                    self.result.set("没解析出来：%s" % (r.get("note") or "")[:130])
                    self.say("没解析出来：" + (r.get("note") or ""))
                    self.set_status("没解析出来：可点「装解析库」，或直接用自研通道重试")
                if after:
                    after(r)
            self.post(ui)
        threading.Thread(target=work, daemon=True).start()

    # install_ui 需要的宿主接口（与 convert_window 同规格，避免另造一套）
    def log(self, s):
        self.say(s)

    def _win_claim(self, key):
        w = self._inst_win
        if w is not None:
            try:
                if w.winfo_exists():
                    w.lift()
                    return False
            except Exception:
                pass
        return True

    def _win_reg(self, key, top):
        try:
            fit_to_screen(top)   # v7.9.2：小屏钳屏与全模块一致
        except Exception:
            pass
        self._inst_win = top

    def _sync_grab(self, prefer=None):
        pass

    def ensure_lib(self, after=None):
        if SV.ytdlp_present():
            if after:
                after()
            return
        self.say("解析库 yt-dlp 未就绪，正在自动补全到程序目录…")
        IU.show_installer(
            self, "lib:yt_dlp",
            on_done=lambda _p: (DI.vendor_on_path(), self.say("yt-dlp 已就绪"),
                                after() if after else None),
            on_cancel=lambda: (self.say("已取消装库，改用自研通道解析"),
                               after() if after else None))

    def parse_then_download(self):
        self.ensure_lib(after=lambda: self.resolve(
            lambda r: self.post(self.download) if r.get("ok") else None))

    # ---------- 下载后一键转格式 ----------
    def _auto_convert_if_wanted(self, p):
        """「存为」选了具体格式：下载完成后台转出（不再多跑一趟转换窗）。"""
        want = ""
        try:
            want = (self.cb_fmt.get() or "").replace("转出 ", "")
        except Exception:
            return
        if not want or want == "存原始格式":
            return
        if p.suffix.lower().lstrip(".") == want.lower():
            return   # 已是目标格式
        import convert_core as CC
        ff = FB.find_ffmpeg() or ""
        def work():
            try:
                out, why = CC.convert_one(p, want, "audio",
                                          lambda s2: self.post(lambda: self.say(s2)),
                                          self.cancel, ff)
            except Exception as exc:
                _m = str(exc)[:120]
                self.post(lambda: self.say("自动转出失败：%s（原始文件保留）" % _m))
                return
            def ui():
                if not self.alive():
                    return
                if out:
                    self.say("✓ 已转出：%s（在 音乐 文件夹）" % out.name)
                    self.set_status("✓ 已转出 %s ｜ 原始文件也保留" % out.name, "ok")
                else:
                    self.say("自动转出没成：%s（原始文件保留，可去转换窗手动转）" % (why or "未知"))
            self.post(ui)
        self.set_status("正在转出 %s…" % want, "busy")
        self.say("按「存为」设置自动转出：%s → %s" % (p.name, want))
        threading.Thread(target=work, daemon=True).start()

    def _go_convert(self, key=None):
        """带成品跳目标窗：key=None=「转音频格式」（链接音乐成品都是音频）。"""
        p = self._last_out
        if not p or not __import__("pathlib").Path(str(p)).is_file():
            self.result.set("没有可转换的成品（先下载一次）")
            return
        if key is None:
            key = "audio_convert"
        try:
            import launcher as _L
            L = _L.current_launcher()
            if L is not None:
                L.pending_files = [str(p)]
                L.root.after(0, lambda: L.open_module(key, with_files=True))
                return
        except Exception:
            pass
        # 独立运行（无 launcher）：退回提示，不打断当前窗口
        self.result.set("成品在：%s（去主界面选择对应功能即可）" % p)

    def _go_trim(self):
        """带成品跳「剪辑/拼接」。"""
        p = self._last_out
        if not p or not __import__("pathlib").Path(str(p)).is_file():
            self.result.set("没有可处理的成品（先下载一次）")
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
        self.result.set("成品在：%s（去主界面选「剪辑 / 拼接」即可）" % p)

    def _arm_convert(self, p):
        """下载成功后点亮「完成后动作」组：GO（按下拉目标）+ 去剪辑。"""
        self._last_out = p
        try:
            for b in (self.b_conv, self.b_trim):
                b.state(["!disabled"])
                b.pack_forget()
            self.cb_after.pack_forget()
            self.cb_after.pack(side="left", padx=(4, 2))
            self.b_conv.pack(side="left", padx=2)
            self.b_trim.pack(side="left", padx=2)
            for w in (self.cb_after, self.b_conv, self.b_trim):
                w.lift()
        except Exception:
            pass

    # ---------- 直链 ----------
    def lines(self):
        r = self.state["res"]
        if not r or not r.get("ok"):
            return []
        return [LC.label(r["pid"], u, "直链%d" % i)
                for i, u in enumerate(r["urls"], 1)]

    def copy_links(self):
        lines = self.lines()
        if not lines:
            self.result.set("先点「解析」拿到直链")
            return
        try:
            self.root.clipboard_clear()
            self.root.clipboard_append("\n".join(lines))
            self.root.update()
            self.result.set("已复制 %d 条到剪贴板：去别处按 Ctrl+V 粘贴" % len(lines))
            self.say("已复制 %d 条带平台名的直链到剪贴板（本按钮只复制，不粘贴）" % len(lines))
        except Exception:
            pass

    def check_links(self):
        lines = self.lines()
        if not lines:
            self.result.set("先点「解析」拿到直链")
            return
        self.set_status("正在检测 %d 条直链的格式与可达性…" % len(lines), "busy")
        def work():
            _ref = (self.state["res"] or {}).get("page_url", "")
            res = LC.probe_many(lines, timeout=3.0, referer=_ref)
            good = sum(1 for _l, st, _w in res if st == "可达")
            def ui():
                if not self.alive():
                    return
                # 检测是旁路动作，结果不抢"正在下载/已取消/失败"的状态行
                self.say("检测结果：" + "、".join("%s %s" % (s, w) for _l, s, w in res))
                if self.state["busy"] or self.cancel.is_set():
                    return
                self.set_status("✓ 检测完成：%d 可达 / %d 待确认 / %d 连不上"
                               % (good, sum(1 for _l, s, _w in res if s == "未知"),
                                  sum(1 for _l, s, _w in res if s == "不可达")), "ok")
            self.post(ui)
        threading.Thread(target=work, daemon=True).start()

    # ---------- 下载 ----------
    def download(self):
        r = self.state["res"]
        if not r or not r.get("ok"):
            self.result.set("先点「解析」拿到直链")
            return
        if self.state["busy"]:
            return
        self._set_busy(True)
        name = self.e_name.get().strip() or (r.get("title") or "未命名")[:60]
        self.cancel = threading.Event()
        self.set_status("正在下载音频：%s" % name)
        ff = FB.find_ffmpeg() or ""
        def work():
            try:
                p, note = SV.download(r, name, lambda s: self.post(lambda: self.say(s)),
                                      self.cancel, ff,
                                      prog=self.dl_meter.update_prog)
                def ui():
                    if not self.alive():
                        return
                    self._set_busy(False)
                    if self.cancel.is_set():
                        self.set_status("已取消下载（已下部分保留可续传）", "warn")
                        return
                    self.dl_meter.finish()
                    # 状态行放最前：后面写日志/结果框万一抛异常，也不能让状态
                    # 行一直停在"正在下载"（旧版就是这个现象）
                    self.set_status("✓ 已完成 %s（%.1f MB）" %
                                   (p.name, p.stat().st_size / 1048576.0), "ok")
                    self.say("✓ 已保存：%s（%.1f MB）" % (p.name, p.stat().st_size / 1048576.0))
                    self.say("✓ 文件已保存到：%s" % p)
                    self.result.set("✓ 完成：%s ｜ %s" % (p.name, note))
                    self._arm_convert(p)
                    self._auto_convert_if_wanted(p)
                self.post(ui)
            except Exception as exc:
                _msg = str(exc)[:160]   # except 的 exc 出块即被清除，异步回调不能用
                def ui():
                    if not self.alive():
                        return
                    self._set_busy(False)
                    if self.cancel.is_set():
                        self.set_status("已取消下载（已下部分保留可续传）", "warn")
                        return
                    self.set_status("下载失败：%s（可复制直链交给别的下载器）"
                                    % _msg[:80], "err")
                    self.result.set("下载失败：%s" % _msg[:130])
                    self.say("下载失败：" + _msg)
                self.post(ui)
        threading.Thread(target=work, daemon=True).start()


def fmt(sec):
    sec = int(sec or 0)
    return ("%d:%02d" % (sec // 60, sec % 60)) if sec else "-"
