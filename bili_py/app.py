#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""app.py · 全部窗口与交互（App 类）。

只负责界面与调度：网络/选版/下载/命名/解码分别在 net / selection /
download / naming / mf_wav 等模块，报错里带模块名，一眼定位。
"""
import os
import queue
import re
import subprocess
import sys
import threading
import webbrowser
from pathlib import Path

import tkinter as tk
from tkinter import ttk, messagebox, scrolledtext, filedialog

import artist_intel as AI
import artist_rules as AR
import author_probe as AP
import ffmpeg_bootstrap as FB
import dependency_installer as DI
import install_ui as IU
import format_state as FS
import batch_state as BS
import filter_prefs as FP
import preview_player as PP
import providers as PV
import link_check as LC
import shortvideo as SV
import search_cache as SC
import time as _time
from config import (BATCH_ITEM_TIMEOUT, DEFAULT_FORMAT, FORMATS,
                    FORMAT_NOTE, needs_ffmpeg)
from net import bili_audio_urls, bili_get, bili_url, bootstrap_cookies
from naming import guess_artist, guess_song_name, out_dir, safe_name
from selection import clean_title, fetch_candidates, iter_candidates
from download import download_audio
from ui import (bind_wheel, pick_ui_font, bounded_log_append,
                BoundedUIQueue, TONE, button_state, fit_to_screen,
                scrollable_frame, DownloadMeter)

class App:
    def __init__(self, root, home_cb=None):
        self.root = root
        # 由 launcher 传入：点了「主界面」就收掉本窗口回到四按钮主界面。
        # 直接 python main.py --app 启动时为 None，界面上不会出现这个按钮。
        self.home_cb = home_cb
        root.title("BiliWav · B站音轨选版与 WAV 提取")
        root.geometry("1000x780")
        root.minsize(860, 620)
        self.cands = []
        self.path = ""
        self.song = ""
        self.ffmpeg_path = ""
        self.ffmpeg_info = None
        self._help_shown = False
        self._fetching = False
        self.cancel_dl = threading.Event()
        self._dl_active = False
        self._install_win = None
        # TXT 批量队列：一次只弹一个候选窗，确认/下载完才推进下一首
        self.batch = []
        self.batch_idx = 0
        self.batch_active = False
        self.batch_tag = ""
        self._prefetch = {}
        # 批次断点存档：停了/超时了，下次直接从下一首接着跑
        self.filter_cfg = FP.load(out_dir())
        self._raw_final = []
        # 同类窗口防重表：快速点击 / 重复推进时绝不叠第二个同类窗口
        self._wins = {}
        self._search_busy = False
        self.batch_doc = None
        self._batch_item_t0 = 0.0
        self._batch_busy = False
        self._watch_on = True
        self._lyric_queue = []   # 歌词找歌的自动下载队列（v7.8，空=普通批次）
        # 作者交叉核验（只在没填必选作者时启用）
        self.author_evidence = None
        self._evidence_cb = None
        self.uiq = BoundedUIQueue()   # 后台线程 → 主线程：所有界面更新走这里（tk 不是线程安全的）
        self._build()
        # 小屏适配：主窗位置/尺寸钳进屏幕
        fit_to_screen(root)
        # 启动只做本地检查，绝不联网拉大文件：M4A 直存零依赖，随时可用
        threading.Thread(target=self._boot_ffmpeg, daemon=True).start()

    def _boot_ffmpeg(self):
        """启动时只做本地检查：组件有没有都不刷屏，需要它的格式在下拉里自己标。"""
        try:
            ff = FB.find_ffmpeg()
            if ff:
                self.ffmpeg_path = ff
        except Exception:
            pass   # 没有/检查失败都不影响零下载组，静默即可

    def kick_ffmpeg_fetch(self):
        """按需自举：只有用户主动选了转码格式才触发，且只跑一次。"""
        if self._fetching or self.ffmpeg_path:
            return
        self._fetching = True
        self.log("    开始按需获取转码组件（不影响 M4A 下载，可随时改用 M4A）")
        self.show_install_progress()

        def work():
            try:
                ff, info = FB.ensure_ffmpeg(self._install_log, self._need_ffmpeg_browser)
                self.ffmpeg_info = info
                if ff:
                    self.ffmpeg_path = ff
                    self.log("    ✓ 组件已就绪，现在 16 种格式全都能出")
                    self.post(lambda: self._install_done("安装完成，组件已就绪"))
                else:
                    self.post(lambda: self._install_done("自动获取未完成，可用 M4A 或手动下载"))
            except Exception as exc:
                self.log("    组件获取没完成（M4A 不受影响）：%s" % str(exc)[:100])
                self.post(lambda: self._install_done("获取未完成，M4A 不受影响"))
            finally:
                self._fetching = False
        threading.Thread(target=work, daemon=True).start()

    def _install_log(self, s):
        """组件安装日志：同时写主日志和进度弹窗。"""
        self.log(s)
        self.post(lambda: self._install_set(str(s)))

    def _install_set(self, s):
        try:
            if self._install_win and self._install_win.winfo_exists():
                self._install_var.set(s.strip())
        except Exception:
            pass

    def _install_done(self, msg):
        self._install_set(msg)
        try:
            if self._install_win and self._install_win.winfo_exists():
                for w in self._install_win.winfo_children():
                    pass
                self._install_win.title("组件安装/更新 · 完成")
        except Exception:
            pass

    def show_install_progress(self):
        """「正在安装更新」进度弹窗：内置下载程序运行时的可见反馈。"""
        if not self._win_claim("install"):
            return
        if self._install_win:
            try:
                if self._install_win.winfo_exists():
                    self._install_win.lift()
                    return
            except Exception:
                pass
        top = tk.Toplevel(self.root)
        self._install_win = top
        self._win_reg("install", top)
        top.title("正在安装 / 更新转码组件")
        top.geometry("600x260+320+240")
        top.transient(self.root)
        f = ttk.Frame(top, padding=18)
        f.pack(fill="both", expand=True)
        ttk.Label(f, text="正在安装 / 更新转码组件…", foreground="#0a6").pack(anchor="w")
        ttk.Label(f, text="这是可选组件：程序内置的下载器正在获取，",
                  foreground="#666").pack(anchor="w", pady=(8, 0))
        ttk.Label(f, text="默认 M4A 原始音轨直存不依赖它，随时可以关掉这个窗口继续用。",
                  foreground="#666").pack(anchor="w")
        self._install_var = tk.StringVar(value="准备中…")
        ttk.Label(f, textvariable=self._install_var, wraplength=540,
                  foreground="#333").pack(anchor="w", pady=14)
        pb = ttk.Progressbar(f, mode="indeterminate", length=540)
        pb.pack(anchor="w")
        try:
            pb.start(80)
        except Exception:
            pass

        def cancel():
            self.log("    已关闭安装提示（后台获取继续，M4A 不受影响）")
            top.destroy()
            self._install_win = None
        ttk.Button(f, text="关掉提示，继续用 M4A", command=cancel).pack(anchor="e", pady=(14, 0))

    def _need_ffmpeg_browser(self, info):
        self.post(lambda: self.show_ffmpeg_help(info))

    def _build(self):
        self.ui = pick_ui_font(self.root)
        try:
            from tkinter import font as _tkfont
            self.ui_bold = _tkfont.Font(self.root, family=self.ui.cget("family"),
                                        size=self.ui.cget("size"), weight="bold")
        except Exception:
            self.ui_bold = self.ui
        ui = self.ui
        line = ui.metrics("linespace")
        st = ttk.Style(self.root)
        st.configure(".", font=ui)                       # 全局 ttk 默认字体
        st.configure("Treeview", font=ui, rowheight=line + 16)
        st.configure("Treeview.Heading", font=ui, padding=(6, 8))
        st.configure("TLabel", font=ui)
        st.configure("TEntry", font=ui)
        st.configure("TButton", font=ui)
        st.configure("TCombobox", font=ui)
        st.configure("TCheckbutton", font=ui)
        self.root.option_add("*Font", ui)                 # tk 原生控件兜底
        self.root.option_add("*TCombobox*Listbox.font", ui)
        f = scrollable_frame(self.root)
        _pad = ttk.Frame(f, padding=10)
        _pad.pack(fill="both", expand=True)
        f = _pad
        self.v = {}
        rows = [
            ("歌名/关键词 *", "song", "支持任意组合，如：熊出没 主题曲"),
            ("必选关键词", "must_kw", "Hi-Res,无损,录音棚（逗号分隔）"),
            ("必选作者", "must_author", "如 周杰伦；填了就强制原唱准入"),
            ("可选关键词", "opt_kw", "逗号分隔，命中即加分"),
            ("可选作者", "opt_author", "命中即加分，不强制"),
        ]
        for i, (label, key, hint) in enumerate(rows):
            ttk.Label(f, text=label, width=13).grid(row=i, column=0, sticky="w", pady=6)
            # 用原生 tk.Entry 而非 ttk.Entry：Windows 上 ttk 主题引擎绘制的
            # entry 有 IME 候选框不跟随光标/组合被吞的老问题，tk.Entry 走
            # 经典 tkEntry + imm32 路径，微软拼音/搜狗都能正常组字。
            e = tk.Entry(f, width=52, font=ui, relief="solid", bd=1)
            e.grid(row=i, column=1, sticky="ew", pady=4, ipady=4)
            if hint:
                ttk.Label(f, text=hint, foreground="#888").grid(row=i, column=2, sticky="w", padx=8)
            self.v[key] = e
        f.columnconfigure(1, weight=1)

        bar = ttk.Frame(f)
        bar.grid(row=5, column=0, columnspan=3, sticky="ew", pady=8)
        ttk.Label(bar, text="弹窗按钮数").pack(side="left")
        self.btn_count = ttk.Combobox(bar, values=["3（取消/确认/打开作品页面）", "2（取消/确认）"],
                                      width=26, state="readonly")
        self.btn_count.current(0)
        self.btn_count.pack(side="left", padx=6)
        self.btn = ttk.Button(bar, text="开始搜索", command=self.on_search)
        self.btn.pack(side="left", padx=14)
        ttk.Button(bar, text="取消下载", command=self.on_cancel_dl).pack(side="left", padx=4)
        ttk.Button(bar, text="导入 TXT", command=self.import_txt).pack(side="left", padx=10)
        self.stop_btn = ttk.Button(bar, text="停止批次", command=self._batch_stop,
                                   state="disabled")
        self.stop_btn.pack(side="left", padx=4)
        self.resume_btn = ttk.Button(bar, text="继续上次批次", command=self.continue_batch,
                                     state="disabled")
        self.resume_btn.pack(side="left", padx=4)
        ttk.Button(bar, text="设置", command=self.show_filter_settings).pack(side="left", padx=4)
        ttk.Button(bar, text="全网搜", command=self.show_platforms).pack(side="left", padx=4)
        ttk.Button(bar, text="短视频音频", command=self.show_shortvideo).pack(side="left", padx=4)
        ttk.Button(bar, text="强制重搜", command=self.force_refresh).pack(side="left", padx=4)
        ttk.Button(bar, text="帮助", command=self.show_help).pack(side="left", padx=4)
        ttk.Button(bar, text="打开目录", command=self.open_out).pack(side="right", padx=4)
        if getattr(self, "home_cb", None):
            ttk.Button(bar, text="主界面", command=self.home_cb).pack(side="right", padx=4)

        # ── 搜索过程可见区：当前查询词 + 状态（检索中/搜完/下载中/已保存）──
        srch = ttk.Frame(f)
        srch.grid(row=6, column=0, columnspan=3, sticky="ew", pady=(2, 4))
        ttk.Label(srch, text="当前搜索").pack(side="left")
        self.q = tk.StringVar(value="（还没开始）")
        qe = tk.Entry(srch, textvariable=self.q, width=76, font=ui,
                      relief="solid", bd=1, state="readonly", readonlybackground="#f7f7f7")
        qe.pack(side="left", padx=8, ipady=3, fill="x", expand=True)
        self.status = tk.StringVar(value="就绪 · 输出：%s" % out_dir())
        self._tone = [self.status.get(), TONE["ok"]]
        self._last_status, self._last_tone = self.status.get(), TONE["ok"]
        self.status_lab = ttk.Label(f, textvariable=self.status, foreground="#0a6",
                                    wraplength=940)
        self.status_lab.grid(row=7, column=0, columnspan=3, sticky="w", pady=(4, 8))
        # 第十一轮：真实下载进度条（百分比+MB+速度+剩余时间），下载时才有内容
        self.dl_meter = DownloadMeter(f, self.ui)
        self.dl_meter.frame.grid(row=75, column=0, columnspan=3,
                                 sticky="ew", pady=(0, 2))

        self.logbox = scrolledtext.ScrolledText(f, height=14, wrap="word", font=ui,
                                                spacing1=7, spacing2=5, spacing3=7,
                                                padx=8, pady=6)
        self.logbox.grid(row=8, column=0, columnspan=3, sticky="nsew", pady=4)
        f.rowconfigure(8, weight=1)
        # 日志区只放"结果和当下动作"，不再刷一大段组件原理/格式清单。
        # 完整规则挪进「帮助」窗口，想看再看。
        self.log("就绪：填歌名点「开始搜索」；「导入 TXT」连下整单；「设置」调剔除规则。\n"
                 "歌曲保存到：%s\n"
                 "当前筛选口径：%s（详细规则点「帮助」）\n"
                 % (out_dir(), FP.summary(self.filter_cfg)))
        _d = BS.load(out_dir())
        if _d and int(_d.get("idx", 0)) < len(_d.get("items", [])):
            button_state(self.resume_btn, True)
            self.log("    发现上次批次存档：%s" % BS.summary(_d))
            self.log("    点「继续上次批次」从那一首接着跑，已下好的不会重来。")
        self.root.after(120, self._pump_uiq)
        self.root.after(5000, self._batch_watchdog)

    def _pump_uiq(self):
        """主线程定时消费界面更新队列；tk 只能由创建它的线程操作。"""
        handled = 0
        try:
            for _ in range(200):
                fn = self.uiq.get_nowait()
                handled += 1
                try:
                    fn()
                except Exception as exc:
                    # 之前这里 except:pass，界面回调一炸批次就无声卡死。
                    # 现在给足线索，并让批量队列继续往下走。
                    self.log("    [界面回调错误] %s：%s" % (type(exc).__name__, str(exc)[:160]))
                    try:
                        import traceback
                        self.log("    " + " | ".join(
                            "%s:%d %s" % (f.filename.split("/")[-1], f.lineno, f.name)
                            for f in traceback.extract_tb(exc.__traceback__)[-3:]))
                    except Exception:
                        pass
                    self._ui_error_recover()
        except queue.Empty:
            pass
        try:
            # 有更新时才跑快一点；空闲时放慢到 120ms，别让窗口一直重绘
            self.root.after(30 if handled else 120, self._pump_uiq)
        except Exception:
            pass

    def post(self, fn):
        """后台线程安全地投递一个界面操作。"""
        try:
            self.uiq.put_nowait(fn)
        except Exception:
            pass

    # ====================== 同类窗口防重 ======================
    def _win_claim(self, key):
        """创建窗口前调一次：同类窗口还活着就抬起它、返回 False（不再开第二个）。

        快点击确认/搜索/设置/查看直链时，Tk 会连续派发 command；没有这层
        守卫就会出现两个候选窗/两个命名窗堆叠、旧窗再也回不去的问题。
        """
        w = self._wins.get(key)
        if w is not None:
            try:
                if w.winfo_exists():
                    w.lift()
                    return False
            except Exception:
                pass
        return True

    def _win_reg(self, key, top):
        # 弹窗统一小屏适配：全部弹窗都从这儿注册（含安装界面），一处钳屏
        # 就能覆盖，不必每个窗口各写一遍（函数内部自带 try/except，不抛）。
        try:
            fit_to_screen(top)
        except Exception:
            pass
        self._wins[key] = top
        self._win_seq = getattr(self, "_win_seq", {})
        self._win_seq[key] = getattr(self, "_win_seq_n", 0) + 1
        self._win_seq_n = self._win_seq[key]
        try:
            top.bind("<Destroy>", lambda _e, k=key, w=top: self._win_release(k, w),
                     add="+")
        except Exception:
            pass

    def _win_release(self, key, w=None):
        cur = self._wins.get(key)
        if w is not None:
            # 旧窗口的 Destroy 不能把刚注册的新窗口挤掉
            if cur is w:
                self._wins.pop(key, None)
                try:
                    self.root.after_idle(self._restore_grab)
                except Exception:
                    pass
            return
        if cur is None:
            return
        try:
            if cur.winfo_exists():
                return
        except Exception:
            pass
        self._wins.pop(key, None)

    GRAB_ORDER = ("naming", "filter", "links", "noresult", "shortvideo", "platforms",
                  "settings", "help", "ffmpeg_help", "install")

    def _sync_grab(self, prefer=None):
        """统一决定"谁持有输入焦点"，替代散落的 grab_set。

        ★ 关键：Tk 的 grab_set() 是**应用内局部 grab**，会把本程序所有窗口的
        鼠标/键盘事件都重定向到它。候选窗一旦 grab，后面开的试听窗就收不到
        点击（X、暂停、停止全点不动），但 after 计时照走，看起来像"卡住"。
        所以试听窗活着时一律不设 grab，候选列表和试听条都能点（边听边选）。
        """
        try:
            cur = self.root.grab_current()
        except Exception:
            cur = None
        if cur is not None:
            try:
                cur.grab_release()
            except Exception:
                pass
        if self._win_live("preview"):
            return                      # 试听中：不锁任何窗口
        live = []
        for k in self.GRAB_ORDER + ("picker",):
            w = self._wins.get(k)
            if w is None:
                continue
            try:
                if w.winfo_exists():
                    live.append((self._win_seq.get(k, 0), k, w))
            except Exception:
                pass
        # 最近打开的窗口优先：否则后开的「其他平台」窗会被命名窗的 grab 挡住
        live.sort(key=lambda x: -x[0])
        if prefer:
            for _s, k, w in live:
                if k == prefer:
                    live = [(10 ** 9, k, w)] + [x for x in live if x[1] != k]
                    break
        for _s, _k, w in live:
            try:
                w.grab_set()
                w.lift()
                return
            except Exception:
                pass

    _restore_grab = _sync_grab   # 兼容旧调用点

    def _win_live(self, key):
        w = self._wins.get(key)
        if w is None:
            return False
        try:
            return bool(w.winfo_exists())
        except Exception:
            return False

    # ====================== 批次容错 / 看门狗 ======================
    def _close_leftover_windows(self):
        """推进下一首前清掉遗留的候选窗/命名窗/引导窗，保证一次只有一个弹窗。

        之前命名窗打叉会直接推进批次，旧候选窗留在后面被新窗盖住、
        又没法回头重选 —— 这里是最后一道兜底。
        """
        self._search_busy = False   # 旧检索作废，别残留占用挡住以后搜索
        self._stop_preview()        # 先走试听窗自己的停播清理，再统一收窗口
        try:
            for w in list(self.root.winfo_children()):
                if isinstance(w, tk.Toplevel) and w not in (
                        getattr(self, "_install_win", None),
                        getattr(self, "_settings_win", None)):
                    for k, v in list(self._wins.items()):
                        if v is w:
                            self._wins.pop(k, None)
                    try:
                        w.grab_release()
                    except Exception:
                        pass
                    try:
                        w.destroy()
                    except Exception:
                        pass
        except Exception:
            pass

    def _ui_error_recover(self):
        """界面回调异常时，批量队列不能停在这儿。"""
        if self.batch_active:
            self._batch_busy = False
            self._close_leftover_windows()
            self._batch_mark("失败")
            self.log("    这首因界面异常跳过，批次继续下一首")
            self._batch_next()

    def _batch_watchdog(self):
        """每 5 秒看一次：检索/下载卡超过 BATCH_ITEM_TIMEOUT 就跳过这首、继续批次。

        只在「检索中 / 下载中」计时；候选窗或命名窗等人操作时一律不计时，
        你离开十分钟回来接着选也不会被强行跳过。
        """
        try:
            if self.batch_active and self._batch_busy and self._batch_item_t0:
                dt = _time.time() - self._batch_item_t0
                if dt > BATCH_ITEM_TIMEOUT:
                    self.log("    ⏱ 这首已卡 %.0f 秒，判为超时，跳过并继续下一首" % dt)
                    try:
                        self.search_cancel.set()
                        self.cancel_dl.set()
                    except Exception:
                        pass
                    self._batch_busy = False
                    self._close_leftover_windows()
                    self._batch_mark("超时")
                    self._batch_next()
        except Exception:
            pass
        try:
            if self._watch_on:
                self.root.after(5000, self._batch_watchdog)
        except Exception:
            pass

    def log(self, s):
        def _do():
            try:
                if self.logbox.winfo_exists():
                    bounded_log_append(self.logbox, s)
            except Exception:
                pass   # 主窗口已关闭时，后台线程的日志直接丢掉，不抛异常
        if threading.current_thread() is threading.main_thread():
            _do()          # 主线程直接写，预览/启动日志不用等泵
        else:
            self.post(_do)

    def gets(self, key):
        return self.v[key].get().strip()

    def set_status(self, s, tone="ok"):
        """去重：内容没变就不写 StringVar；同时按结果给状态行配色。

        之前每个 phase / 每次 tick 都无脑 set，Tk 会重绘整块标签与它所在的
        Entry/窗口，中文输入法组字时表现为"屏幕不停刷新、输入很卡"。
        也别让"失败/取消"顶着成功绿。
        """
        color = TONE.get(tone, TONE["ok"])
        if s.startswith("✓"):
            try:
                self.dl_meter.finish()
            except Exception:
                pass
        if getattr(self, "_last_status", None) == s and \
           getattr(self, "_last_tone", None) == color:
            return
        self._last_status, self._last_tone = s, color
        def ui():
            try:
                self.status.set(s)
                self.status_lab.configure(foreground=color)
            except Exception:
                pass
        try:
            self.post(ui)
        except Exception:
            pass

    def set_query(self, s):
        if getattr(self, "_last_query", None) == s:
            return
        self._last_query = s
        try:
            self.post(lambda: self.q.set(s))
        except Exception:
            pass

    def open_out(self):
        """直接打开下载文件夹，不用再猜装哪里了。"""
        d = out_dir()
        try:
            if sys.platform.startswith("win"):
                os.startfile(str(d))
            else:
                subprocess.Popen(["xdg-open", str(d)])
            self.log("    已打开下载文件夹：%s" % d)
        except Exception as exc:
            self.log("    打不开文件夹，自己复制这个路径：%s（%s）" % (d, str(exc)[:80]))

    def on_cancel_dl(self):
        if self._dl_active:
            self.cancel_dl.set()
            self.log("    已请求取消本次下载（最多 18 秒内停下，已下部分保留可续传）")
            self.set_status("已请求取消本次下载", "warn")
        else:
            self.log("    当前没有正在进行的下载")

    def on_search(self):
        # 快速连点 / 已有弹窗时，只抬起现有窗口，绝不叠第二个检索
        if self.batch_active:
            messagebox.showinfo("批次进行中", "TXT 批次还没跑完，先点「停止批次」再单独搜。")
            return
        if self._win_live("picker") or self._win_live("naming") or self._search_busy:
            for k in ("naming", "picker"):
                w = self._wins.get(k)
                if w is not None:
                    try: w.lift()
                    except Exception: pass
                    break
            return
        song = self.gets("song")
        if not song:
            messagebox.showwarning("还没填搜索内容", "填歌名或任意关键词组合，如：熊出没 主题曲")
            return
        self.song = song
        self._auto_complete_libs()
        args = (song, self.gets("must_author"),
                [x.strip() for x in re.split(r"[,，、\s]+", self.gets("must_kw")) if x.strip()],
                [x.strip() for x in re.split(r"[,，、\s]+", self.gets("opt_kw")) if x.strip()],
                self.gets("opt_author"))
        self._start_stream(args, self.btn_count.current() == 0)

    def _stat(self, s, tone="ok"):
        """状态行；批量时带上 [i/N] 序号，别被检索状态冲掉。"""
        tag = (self.batch_tag + " ｜ ") if (self.batch_active and self.batch_tag) else ""
        self.set_status(tag + s, tone)

    def _start_stream(self, args, btn3, on_done=None, cached=None):
        """流式检索 + 弹窗。on_done 给批量队列用（一次只推进一首）。

        cached: 预取好的 (候选列表, 路径)，有就直接渲染，不重复请求。
        """
        # 快速推进/重复调用会叠两个候选窗 + 两条检索线程，直接挡掉
        if self._win_live("picker") or self._search_busy:
            self.log("    已有检索/候选窗在进行，忽略这次重复启动")
            return
        self._search_busy = True
        song = args[0]
        done_flag = [False]
        # 前提：没有必选作者才做交叉核验（填了就是以你指定的为准）
        self.author_evidence = None
        self._evidence_cb = None
        self._probe_started = False
        self._probe_song = song if not (args[1] or "").strip() else ""
        # 作者核验在后台跑，结果直接落在命名窗提示上，不再往日志区刷过程说明

        def finish_once():
            if done_flag[0]:
                return
            done_flag[0] = True
            self._batch_busy = False
            if on_done:
                on_done()

        button_state(self.btn, False)
        self.log("─" * 44)
        self.log("[%s] 开始检索…（搜到一个就列一个，没搜完也能选）" % song)
        self.search_cancel = threading.Event()
        self.picker_done = False
        self.cands, self.path = [], "检索中"
        self._cand_by_bv = {}
        # 先把空候选窗摆出来，后台每找到一条就往里插一行
        self.show_picker(btn3, streaming=True, on_skip=finish_once if on_done else None,
                         naming_done=finish_once if on_done else None)
        self._stat("🔎 检索中… 找到一条列一条，可提前选中确认")

        def finish():
            self._search_busy = False       # 所有结束路径都走这里，不残留占用
            if not on_done:
                self.post(lambda: button_state(self.btn, True))

        def render(final, path):
            self._raw_final = list(final)   # 未经类别剔除的原始池
            self.cands, self.path, self.picker_done = final, path, True
            self._batch_busy = False       # 等人选稿源，不算卡顿
            self.post(lambda: self._render_final(final, path))
            self.log("    ✓ 全部搜完：采用「%s」池，共 %d 个候选" % (path, len(final)))
            self._stat("✓ 全部搜完，共 %d 个候选" % len(final))
            if self._probe_song and final:
                self.kick_author_probe(final)
            if not final:
                self.log("    没有合规候选（均被排除词过滤或接口失败）")
                if on_done:
                    self.log("    批量：这首没候选，跳到下一首")
                    try:
                        self.picker_top.destroy()
                    except Exception:
                        pass
                    self._batch_mark("无候选")
                    finish_once()
            finish()

        if cached is not None:
            self.log("    使用预取结果，直接出候选窗")
            render(cached[0], cached[1])
            return

        def work():
            try:
                bootstrap_cookies()
                for ev in iter_candidates(*args, log=self.log,
                                          canceled=self.search_cancel.is_set):
                    if self.search_cancel.is_set():
                        self.log("    已按你选中的那条提前结束检索")
                        finish(); return
                    if ev[0] == "phase":
                        text = ev[1]
                        self.set_query(text)
                        self._stat("🔎 " + text)
                        if "正在搜第" in text or "原始结果" in text:
                            self.log("    " + text)
                        self._set_picker_status("🔎 " + text + "（还没搜完，可提前选）")
                    elif ev[0] == "cand":
                        c = ev[1]
                        self._cand_by_bv[c["bvid"]] = c
                        self.post(lambda cc=c: self._add_stream_cand(cc))
                    elif ev[0] == "done":
                        render(ev[1], ev[2]); return
                finish()
            except Exception as exc:
                self.log("    [检索错误] %s：%s" % (type(exc).__name__, str(exc)[:200]))
                self._stat("这首检索出错，记入存档后继续下一首")
                self._batch_busy = False
                if on_done:
                    self._close_leftover_windows()
                    self._batch_mark("失败")
                    self.log("    这首检索失败，批次继续（不会整体停）")
                    finish_once()
                finish()
        threading.Thread(target=work, daemon=True).start()

    # ====================== 作者交叉核验 ======================
    def kick_author_probe(self, cands):
        """后台跑四路证据；结果一律 post 回主线程，绝不阻塞检索/弹窗。"""
        song = getattr(self, "_probe_song", "")
        if not song or getattr(self, "_probe_started", False):
            return
        self._probe_started = True
        # 四路短超时哪路先赶回来不定 → 结果缓存，连搜两次作者不会变
        import search_cache as SC
        ck = SC.key_of(song, "", (), (), "", ("evidence",))
        snap = SC.get(ck, "evidence")
        if snap is not None:
            self.post(lambda: self._set_evidence(snap))
            return

        def w():
            try:
                ev = AP.probe(song, cands=cands, bili_get=bili_get,
                              infer=AI.infer, log=self.log)
                SC.put(ck, "evidence", ev)
            except Exception as exc:
                self.log("    作者核验没跑完（不影响下载）：%s" % str(exc)[:100])
                return
            self.post(lambda: self._set_evidence(ev))
        threading.Thread(target=w, daemon=True).start()

    def _set_evidence(self, ev):
        """主线程里落地证据；命名窗若已打开，让它的提示/候选下拉跟着刷新。"""
        self.author_evidence = ev
        cb = self._evidence_cb
        if cb:
            try:
                cb(ev)
            except Exception:
                pass

    # ====================== TXT 歌单批量 ======================
    @staticmethod
    def parse_songlist(text):
        """一行一首：`歌名 - 作者` 或只有 `歌名`。

        分隔符固定「空格-空格」，歌名里自带减号（如 "Sing-a-Long"）不会被切开；
        也兼容全角「 － 」。作者为空 / 不写 = 只按歌名搜（纯评分池）。
        """
        items, bad = [], []
        for ln, raw in enumerate(text.splitlines(), 1):
            line = raw.strip().lstrip("\ufeff")
            if not line or line.startswith("#"):
                continue
            song, author = line, ""
            for sep in (" - ", " － ", " — "):
                if sep in line:
                    song, author = line.split(sep, 1)
                    break
            song, author = song.strip(), author.strip()
            if not song:
                bad.append((ln, raw))
                continue
            items.append({"song": song, "author": author})
        return items, bad

    def import_txt(self):
        if self.batch_active:
            messagebox.showinfo("批次进行中", "当前 TXT 批次还没跑完，先点「停止批次」再导入。")
            return
        p = filedialog.askopenfilename(
            title="选择 TXT 歌单（一行一首：歌名 - 作者）",
            filetypes=[("文本文件", "*.txt"), ("所有文件", "*.*")],
            initialdir=str(out_dir()) if out_dir().is_dir() else None)
        if not p:
            return
        try:
            raw = Path(p).read_text(encoding="utf-8-sig")
        except UnicodeDecodeError:
            try:
                raw = Path(p).read_text(encoding="gbk")
            except Exception as exc:
                messagebox.showerror("读不了", "这个 TXT 编码识别不了：%s" % str(exc)[:100])
                return
        except Exception as exc:
            messagebox.showerror("读不了", str(exc)[:150])
            return
        items, bad = self.parse_songlist(raw)
        if not items:
            messagebox.showwarning("空歌单", "没解析出歌。格式：一行一首，写成 `歌名 - 作者` 或直接 `歌名`。")
            return
        preview = "、".join(("%s%s" % (x["song"], (" - " + x["author"]) if x["author"] else ""))
                           for x in items[:6])
        if len(items) > 6:
            preview += " …"
        if bad:
            self.log("    TXT 第 %s 行格式异常，已跳过" % ", ".join(str(n) for n, _ in bad[:10]))
        fp = BS.fingerprint(items)
        old = BS.load(out_dir())
        start = 0
        doc = None
        if old and old.get("fp") == fp and int(old.get("idx", 0)) < len(items):
            pick = messagebox.askyesnocancel(
                "发现上次批次", "%s\n\n是：从第 %d 首接着跑（已下好的自动跳过）\n"
                "否：清空存档，从第 1 首重来\n取消：先不导入"
                % (BS.summary(old), int(old["idx"]) + 1))
            if pick is None:
                return
            if pick:
                doc, start = old, int(old["idx"])
            else:
                BS.clear(out_dir())
        elif old and old.get("fp") == fp:
            # 上次已跑完整单：重新导入就是想从头再来一遍，直接清掉旧记录
            BS.clear(out_dir())
        if doc is None:
            if not messagebox.askyesno(
                    "确认批量", "共解析出 %d 首：\n\n%s\n\n"
                    "每搜好一首弹一个候选窗；确认（或点「跳过这首」）后才弹下一首。\n"
                    "带作者的会连同作者一起搜。" % (len(items), preview)):
                return
        self.log("═" * 44)
        self.log("导入 TXT 歌单：%s ｜ 共 %d 首｜从第 %d 首开始"
                 % (Path(p).name, len(items), start + 1))
        self.batch, self.batch_idx, self.batch_active = items, start, True
        self.batch_doc = doc or BS.new(items, out_dir())
        self.batch_doc["idx"] = start
        BS.save(self.batch_doc, out_dir())
        self._prefetch = {}
        button_state(self.btn, False)
        button_state(self.stop_btn, True)
        button_state(self.resume_btn, False)
        try:
            bootstrap_cookies()
        except Exception:
            pass
        self._batch_next()

    def continue_batch(self):
        """不用重新选 TXT，直接按存档接着跑。"""
        if self.batch_active:
            messagebox.showinfo("批次进行中", "当前批次还没停，不用点继续。")
            return
        d = BS.load(out_dir())
        if not d or not d.get("items"):
            messagebox.showinfo("没有存档", "还没有 TXT 批次的断点存档。")
            button_state(self.resume_btn, False)
            return
        if int(d.get("idx", 0)) >= len(d["items"]):
            messagebox.showinfo("已跑完", "上次批次已经跑完了，重新导入 TXT 可从头再来。")
            return
        self.batch = d["items"]
        self.batch_idx = int(d["idx"])
        self.batch_doc = d
        self.batch_active = True
        self._prefetch = {}
        self.log("═" * 44)
        self.log("继续上次批次：%s" % BS.summary(d))
        if getattr(self, "_lyric_queue", None):
            self.log("　歌词找歌批次：本存档继续自动下载")
        button_state(self.btn, False)
        button_state(self.stop_btn, True)
        button_state(self.resume_btn, False)
        try:
            bootstrap_cookies()
        except Exception:
            pass
        self._batch_next()

    def _batch_mark(self, status, filename=""):
        """记一首的结局并立刻落盘，掉电/强关也留得下断点。"""
        if not self.batch_doc:
            return
        i = max(0, self.batch_idx - 1)
        song = self.batch[i]["song"] if i < len(self.batch) else ""
        BS.mark(self.batch_doc, i, song, status, filename)
        BS.save(self.batch_doc, out_dir())

    def _batch_stop(self):
        if not self.batch_active:
            return
        self.batch_active = False
        self.batch_tag = ""
        self._batch_busy = False
        self._prefetch = {}
        try:
            self.search_cancel.set()
        except Exception:
            pass
        self._close_leftover_windows()
        if self.batch_doc:
            # idx 已指向"下一首"，存档就停在这儿，不会回退也不会重下
            BS.save(self.batch_doc, out_dir())
        button_state(self.btn, True)
        button_state(self.stop_btn, False)
        button_state(self.resume_btn, True)
        nxt = min(self.batch_idx + 1, len(self.batch))
        self.log("    ⏹ 批次已停止（已完成的文件不受影响）")
        self.log("    断点已存档：下次点「继续上次批次」或重新导入同一 TXT，"
                 "从第 %d/%d 首接着跑" % (nxt, len(self.batch)))
        self.set_status("批次已停止｜断点在第 %d 首，可继续" % nxt, "warn")

    def _lyric_q_on_batch_next(self):
        """歌词找歌（v7.8）自动确认：队列非空时每首候选窗弹出后自动
        全选并点「下载选中」，不用人工逐首点；队空时恢复人工模式。
        """
        q = getattr(self, "_lyric_queue", None)
        if not q:
            return
        q.pop(0)
        self.root.after(600, self._lyric_q_pick_all)

    def _lyric_q_pick_all(self):
        """把当前候选窗的全部候选选中并触发批量下载（歌词找歌专用）。"""
        tv = getattr(self, "picker_tv", None)
        try:
            if tv is None or not tv.winfo_exists():
                return
        except Exception:
            return
        iids = list(tv.get_children())
        if not iids:
            self._batch_mark("无合规候选")
            self._batch_next()
            return
        tv.selection_set(iids)
        self.log("    ♪ 歌词找歌：自动选满 %d 条并开始下载" % len(iids))
        for w in tv.winfo_toplevel().winfo_children():
            try:
                if isinstance(w, ttk.Button) and str(w.cget("text")).startswith("下载选中"):
                    w.invoke()
                    return
            except Exception:
                pass

    def _batch_next(self):
        """推进队列；所有界面动作都回到主线程执行。"""
        self.post(self._batch_next_ui)

    def _batch_prefetch(self, item):
        """后台提前把下一首解析好，弹窗衔接不用干等（弹窗仍一次只出一个）。"""
        key = item["song"] + "|" + item["author"]
        if key in self._prefetch:
            return

        def w():
            try:
                cands, path = fetch_candidates(
                    item["song"], item["author"], [], [], "", log=lambda s: None)
            except Exception:
                cands, path = [], "评分"
            self._prefetch[key] = (cands, path)
        threading.Thread(target=w, daemon=True).start()

    def _batch_next_ui(self):
        if not self.batch_active:
            return
        if getattr(self, "_lyric_queue", None):
            self._lyric_q_on_batch_next()
        if self.batch_idx >= len(self.batch):
            n = len(self.batch)
            self.batch_active = False
            self.batch_tag = ""
            self._batch_busy = False
            self._close_leftover_windows()
            button_state(self.btn, True)
            button_state(self.stop_btn, False)
            button_state(self.resume_btn, False)
            if self.batch_doc:
                self.batch_doc["idx"] = n
                self.batch_doc["finished"] = True
                BS.save(self.batch_doc, out_dir())
            self.log("    ✓ 批次跑完：共 %d 首，弹窗已全部处理；断点存档已标记完成" % n)
            if getattr(self, "_lyric_queue", None):
                self.log("    ✓ 歌词找歌：全部搜完下完")
                self._lyric_queue = []
            self.set_status("✓ 批次跑完（%d 首）；下载文件夹：%s" % (n, out_dir()))
            return
        # 推进前先把上一首遗留的候选窗/命名窗清干净，绝不让旧窗被新窗盖住
        self._close_leftover_windows()
        i = self.batch_idx
        # 已完成且成品还在 → 连窗都不弹，这就是"不用从第一首重下"
        prev = BS.file_done(self.batch_doc, i) if self.batch_doc else ""
        if prev and (out_dir() / prev).exists():
            self.log("    跳过 [第 %d 首] %s：上次已完成 %s" % (i + 1, self.batch[i]["song"], prev))
            self.batch_idx += 1
            self.post(self._batch_next_ui)
            return
        self.batch_idx += 1
        item = self.batch[i]
        self.song = item["song"]
        self._batch_item_t0 = _time.time()
        self._batch_busy = True
        if self.batch_doc:
            self.batch_doc["idx"] = self.batch_idx
            BS.save(self.batch_doc, out_dir())
        # 主界面同步显示当前条目，方便对照
        self.v["song"].delete(0, "end"); self.v["song"].insert(0, item["song"])
        self.v["must_author"].delete(0, "end")
        if item["author"]:
            self.v["must_author"].insert(0, item["author"])
        tag = "[%d/%d] %s" % (i + 1, len(self.batch),
                              item["song"] + ((" - " + item["author"]) if item["author"] else ""))
        self.batch_tag = tag
        self.log("── 批量 %s ──" % tag)
        self.set_status("批量 %s ｜ 正在检索" % tag, "busy")
        # 同时预取下一首（只是后台解析，不弹窗）
        if self.batch_idx < len(self.batch):
            self._batch_prefetch(self.batch[self.batch_idx])
        key = item["song"] + "|" + item["author"]
        cached = self._prefetch.pop(key, None)
        # 预取失败/空结果不算数，现场再搜一次，别把这首直接判成"没候选"
        if cached is not None and not cached[0]:
            cached = None
            self.log("    预取没拿到候选，改为现场重搜")
        args = (item["song"], item["author"], [], [], "")
        self._start_stream(args, self.btn_count.current() == 0,
                           on_done=self._batch_next, cached=cached)

    def _set_picker_status(self, s):
        if getattr(self, "_last_picker_status", None) == s:
            return
        self._last_picker_status = s
        try:
            self.post(lambda: self.picker_status.set(s))
        except Exception:
            pass

    def _row_of(self, c):
        st, d = c["stat"], c.get("duration") or 0
        return ("%.2f" % c["score"], c["tier"],
                clean_title(c["title"])[:60], c["up"][:18],
                st.get("view", 0), "%d:%02d" % (d // 60, d % 60))

    def _add_stream_cand(self, c):
        """流式插入：按分数降序找到位置放一行，搜到一个放一个。"""
        if not hasattr(self, "picker_tv") or not self.picker_tv.winfo_exists():
            return
        tv = self.picker_tv
        bv = c["bvid"]
        if tv.exists(bv):
            return
        pos = "end"
        for i, iid in enumerate(tv.get_children()):
            try:
                old = float(tv.item(iid, "values")[0])
            except (ValueError, IndexError):
                continue
            if c["score"] > old:
                pos = i
                break
        tv.insert("", pos, iid=bv, values=self._row_of(c))
        if not tv.selection():
            tv.selection_set(bv)
        self._set_picker_status("🔎 检索中… 已列出 %d 条（还没搜完，可提前选中确认）"
                                % len(tv.get_children()))

    def _render_final(self, final, path):
        """搜完后按最终池重绘，明确提示"全部搜完"。"""
        if not hasattr(self, "picker_tv") or not self.picker_tv.winfo_exists():
            return
        tv = self.picker_tv
        for iid in tv.get_children():
            tv.delete(iid)
        for c in final:
            tv.insert("", "end", iid=c["bvid"], values=self._row_of(c))
        if final:
            tv.selection_set(final[0]["bvid"])
        else:
            # ★ 零结果不能只改上面一行小字：表格里插醒目行 + 大状态 + 弹窗
            tv.insert("", "end", iid="__none__",
                      values=("⚠", "0 个", "没搜到任何稿源：换个歌名/作者，或点「全网搜」", "", 0, "-"))
            self.show_noresult(self.song or "", batch=self.batch_active)
        self.picker_top.title("候选稿源（%s池，共 %d 个 · 已搜完）" % (path, len(final)))
        self.picker_status.set(("⚠ 一个都没搜到！换词再搜 / 试「全网搜」/ 放宽设置"
                                if not final else
                                "✓ 全部搜完，共 %d 个；按分数降序，滚轮可上下查看" % len(final)))
        self.set_query(("⚠ 全部搜完：0 个候选（没搜到任何稿源）" if not final else
                        "✓ 全部搜完：采用「%s」池，共 %d 个" % (path, len(final))))
        if not final:
            self.set_status("⚠ 没搜到任何稿源｜%s" % (self.song or ""), "err")
        # 搜完后才做类别剔除：勾了「始终以设置为主」直接按设置筛，否则弹本次筛选窗
        self._filter_step(final, path)

    def show_noresult(self, song, batch=False):
        """搜完 0 条时的醒目提示；批量模式只刷醒目日志，不弹窗打断队列。"""
        self.log("═" * 44)
        self.log("⚠ 没搜到任何稿源：《%s》" % (song or ""))
        self.log("  可以：换个歌名写法 / 少填必选词 / 关掉设置里几类剔除 / 点「全网搜」")
        self.log("═" * 44)
        if batch or not self._win_claim("noresult"):
            return
        top = tk.Toplevel(self.root)
        self._win_reg("noresult", top)
        top.title("没搜到任何稿源")
        top.geometry("460x230+400+300")
        top.resizable(False, False)
        try:
            top.transient(self.root)
        except Exception:
            pass
        f = ttk.Frame(top, padding=20)
        f.pack(fill="both", expand=True)
        ttk.Label(f, text="⚠ 一个都没搜到", font=self.ui_bold,
                  foreground="#c30").pack(anchor="w")
        ttk.Label(f, text="《%s》在 B 站没有合规候选，或被全部剔除/接口没返回。"
                  % (song or ""), wraplength=410,
                  foreground="#555").pack(anchor="w", pady=(8, 4))
        ttk.Label(f, text="建议：换个歌名写法、少填必选词、到「设置」关掉几类剔除，"
                  "或直接去 7 个平台同时搜。", wraplength=410,
                  foreground="#888").pack(anchor="w")
        bar = ttk.Frame(f)
        bar.pack(fill="x", pady=(16, 0))
        def close():
            top.destroy()
            self._sync_grab()
        def go_all():
            close()
            self.show_platforms()
        def go_back():
            close()
            try:
                self.v["song"].focus_set()
                self.v["song"].select_range(0, "end")
            except Exception:
                pass
        ttk.Button(bar, text="换个词再搜", command=go_back).pack(side="left")
        ttk.Button(bar, text="去全网搜", command=go_all).pack(side="left", padx=6)
        ttk.Button(bar, text="关闭", command=close).pack(side="right")
        top.protocol("WM_DELETE_WINDOW", close)
        self._sync_grab(prefer="noresult")

    # ====================== 类别筛选：设置 / 本次弹窗 ======================
    def _filter_step(self, final, path):
        """搜完之后：设置说了算就直接剔；否则在候选窗上弹「本次筛选」。"""
        cfg = self.filter_cfg
        if cfg.get("always"):
            out, cnt = FP.apply_filters(final, cfg["exclude"], cfg["keep_order"])
            self.log("    始终以设置为主 → 直接按设置剔除（不再弹筛选窗）")
            self._show_filtered(out, path, cnt, "按设置")
        elif final:
            self._ask_filter(final, path)

    def _show_filtered(self, out, path, cnt, how):
        """把筛选后的池重绘到候选窗，并同步索引，保证选中项一定在列表里。"""
        if not hasattr(self, "picker_tv") or not self.picker_tv.winfo_exists():
            return
        tv = self.picker_tv
        for iid in tv.get_children():
            tv.delete(iid)
        keep = set(c["bvid"] for c in out)
        # 被剔除的从索引里也拿掉，避免 cur() 取到一个不在列表里的候选
        if hasattr(self, "_cand_by_bv"):
            self._cand_by_bv = dict((k, v) for k, v in self._cand_by_bv.items()
                                    if k in keep)
        for c in out:
            tv.insert("", "end", iid=c["bvid"], values=self._row_of(c))
        if out:
            tv.selection_set(out[0]["bvid"])
        else:
            tv.insert("", "end", iid="__none__",
                      values=("⚠", "0 个", "筛完一个都不剩：取消筛选或到「设置」关掉几类", "", 0, "-"))
        self.cands = out
        detail = "、".join("%s %d" % (FP.LABEL[k], v) for k, v in cnt.items() if v)
        self.picker_top.title("候选稿源（%s池，共 %d 个 · %s筛后）"
                              % (path, len(out), how))
        self.picker_status.set(
            "⚠ 筛完 0 个！取消本次筛选或到「设置」关掉几类剔除" if not out else
            "✓ 全部搜完 → %s筛后剩 %d 个；滚轮可上下查看%s"
            % (how, len(out), ("｜剔除：" + detail) if detail else ""))
        self.set_query("✓ 全部搜完：%s池 %d 个 → %s筛后 %d 个"
                       % (path, len(self._raw_final), how, len(out)))
        self.log("    %s筛选：%d → %d 个%s"
                 % (how, len(self._raw_final), len(out),
                    ("（剔除 " + detail + "）") if detail else "（未剔除任何类别）"))
        if not out and self._raw_final:
            self.log("    ⚠ 本次把所有候选都筛掉了；可取消筛选或到「设置」里关掉几类")

    def _ask_filter(self, final, path):
        """「本次筛选」多选弹窗：勾要筛去哪几类 + 是否保持顺序；取消=不筛选。"""
        if not self._win_claim("filter"):
            return
        cfg = self.filter_cfg
        parent = getattr(self, "picker_top", self.root)
        top = tk.Toplevel(parent)
        self._win_reg("filter", top)
        top.title("本次筛选 · 要筛去哪几类")
        top.geometry("560x520+300+170")
        top.transient(parent)
        f = ttk.Frame(top, padding=16)
        f.pack(fill="both", expand=True)
        ttk.Label(f, text="搜完共 %d 个候选；勾掉要筛去的类别（不勾的会保留）"
                  % len(final), foreground="#555", wraplength=510).pack(anchor="w")
        picks = {}
        for key, name, desc in FP.CATEGORIES:
            v = tk.BooleanVar(value=bool(cfg["exclude"].get(key, True)))
            picks[key] = v
            row = ttk.Frame(f)
            row.pack(fill="x", pady=3)
            ttk.Checkbutton(row, text=name, variable=v).pack(side="left")
            ttk.Label(row, text=desc, foreground="#888").pack(side="left", padx=8)
        keep_order = tk.BooleanVar(value=bool(cfg["keep_order"]))
        ttk.Checkbutton(f, text="保持这种顺序（只删行，不重新按分数排序）",
                        variable=keep_order).pack(anchor="w", pady=(12, 2))
        ttk.Label(f, text="取消 = 本次不做任何筛选，保留全部候选。",
                  foreground="#a60").pack(anchor="w")

        def close(apply):
            try:
                top.grab_release()
            except Exception:
                pass
            top.destroy()
            try:
                if parent.winfo_exists():
                    self._sync_grab()
            except Exception:
                pass
            if not apply:
                self.log("    本次筛选：取消 → 不做任何筛选，保留 %d 个候选" % len(final))
                self.picker_status.set("✓ 全部搜完，共 %d 个；本次未筛选" % len(final))
                return
            ex = dict((k, v.get()) for k, v in picks.items())
            out, cnt = FP.apply_filters(final, ex, keep_order.get())
            # 本次选择记为默认口径（不动「始终以设置为主」开关）
            cfg["exclude"], cfg["keep_order"] = ex, keep_order.get()
            FP.save(cfg, out_dir())
            self._show_filtered(out, path, cnt, "本次")

        bar = ttk.Frame(f)
        bar.pack(fill="x", pady=(14, 0))
        ttk.Button(bar, text="取消（不筛选）", command=lambda: close(False)).pack(side="right", padx=4)
        ttk.Button(bar, text="确认", command=lambda: close(True)).pack(side="right", padx=4)
        top.protocol("WM_DELETE_WINDOW", lambda: close(False))
        self._sync_grab()

    def show_help(self):
        """完整规则放这里，不再刷进日志区；同类窗口防堆叠。"""
        if not self._win_claim("help"):
            return
        top = tk.Toplevel(self.root)
        self._win_reg("help", top)
        top.title("帮助 · 使用说明")
        top.geometry("760x620+240+110")
        top.transient(self.root)
        f = ttk.Frame(top, padding=16)
        f.pack(fill="both", expand=True)
        box = scrolledtext.ScrolledText(f, wrap="word", font=self.ui,
                                        spacing1=3, spacing3=3, padx=10, pady=8)
        box.pack(fill="both", expand=True)
        box.insert("end",
            "【怎么下】\n"
            "填歌名 → 开始搜索；候选窗按分数降序，滚轮上下翻，确认后弹命名/格式窗。\n"
            "必选关键词/作者 → 可选 → 纯评分（只留高于平均分）三级降级。\n"
            "默认命名「作者 - 歌名」，只记住上次选的格式。\n"
            "候选窗点「试听 / 听」开一个小播放条：显示曲名、当前/总时长、进度条，\n"
            "可播放暂停、停止、拖动定位，还能用倍速滑块在 0.25×~4× 之间变速；\n"
            "换一首再点就是切歌，不会叠第二个窗。\n"
            "MP3/FLAC 等格式缺组件时，会弹「正在安装 / 更新组件」窗，写清正在下载\n"
            "什么、从哪个源、下了多少，可「找一个 / 取一个（换源）/ 取消 / 后台继续」；\n"
            "装好自动继续下载，组件放在程序目录 BiliWav组件/，整目录拷走即可携带。\n\n"
            "【批量】\n"
            "导入 TXT：一行一首，`歌名 - 作者`（空格-空格分隔），不写作者就只按歌名搜。\n"
            "一次只弹一个候选窗，确认/下载完才弹下一首；停止或超时后点「继续上次批次」\n"
            "从断点接着跑，已下好的不重来。命名窗打叉=回候选窗重选，不跳下一首。\n\n"
            "【剔除规则】\n"
            "检索阶段只做「标题不含歌名」准入，其余类别只打标记，由「设置」决定是否剔除。\n"
            "勾「始终以设置为主」则搜完直接按设置筛；没勾则每次弹「本次筛选」，取消=不筛。\n"
            "短曲不按秒数一刀切：先查维基/iTunes 得宽松时长区间，区间外只大幅降权。\n\n"
            "【格式 16 种】\n"
            "零下载组：M4A / WAV / AIFF / AIFC / AU / PCM。\n"
            "需本机已有 ffmpeg.exe：MP3 / FLAC / AAC / OGG / OPUS / WMA / ALAC / MP2 / AC3 / WV。\n"
            "WAV 等 PCM 容器由系统解码器 + 标准库生成；已有 ffmpeg.exe 时自动兜底，不联网下载。\n"
            "组件下不动可一键改用零下载格式，或用「查看直链」交给别的下载器。\n\n"
            "【多平台 / 稳定性】\n"
            "「全网搜」会**同时**向 B站/抖音/快手/视频号/网易云/QQ音乐/酷狗\n"
            "发起检索，谁先回来谁先列；各自独立超时，一个被风控不拖其它平台。\n"
            "能拿音频直链的（B站/网易云外链/酷狗 play_url）可直接下；拿不到的\n"
            "标「仅发现」，点「打开作品页面」跳浏览器，还能把作者回填到主界面。\n"
            "同一首歌连搜两次会复用会话快照，结果一致；点「强制重搜」才重新取。\n\n"
            "【短视频音频】列出 15 个平台的梯队/规模/口碑/兼容接口：贴公开作品链接\n"
            "即可解析出音轨直链并下载。优先第三方库 yt-dlp（自动补全到程序目录，\n"
            "安装时弹窗写清在装什么），没装就用自研短链/内嵌 JSON 通道；没有独立\n"
            "音轨时下含音轨视频后由系统解码器转 WAV，不需要外网组件。视频号无公开\n"
            "接口，明确标「不支持」；私密/会员/直播内容不解锁。\n\n"
            "【保存位置】%s\n" % out_dir())
        box.configure(state="disabled")
        ttk.Button(f, text="关闭", command=top.destroy).pack(anchor="e", pady=(10, 0))
        self._sync_grab()

    def show_filter_settings(self):
        """设置窗：逐类选择要不要剔除 + 「始终以设置为主」总开关。"""
        cfg = self.filter_cfg
        if not self._win_claim("settings"):
            return
        if getattr(self, "_settings_win", None):
            try:
                if self._settings_win.winfo_exists():
                    self._settings_win.lift()
                    return
            except Exception:
                pass
        top = tk.Toplevel(self.root)
        self._settings_win = top
        self._win_reg("settings", top)
        top.title("设置 · 候选剔除规则")
        top.geometry("580x560+260+140")
        top.transient(self.root)
        f = ttk.Frame(top, padding=16)
        f.pack(fill="both", expand=True)
        ttk.Label(f, text="勾选 = 搜完后剔除这一类；取消勾选 = 保留它。",
                  foreground="#555", wraplength=530).pack(anchor="w")
        ttk.Label(f, text="短曲不会被一刀切：时长靠百科/发行资料给宽松区间，"
                  "区间外只大幅降权；只有「标题带片段词且很短」才算小片段。",
                  foreground="#888", wraplength=530).pack(anchor="w", pady=(4, 8))
        picks = {}
        for key, name, desc in FP.CATEGORIES:
            v = tk.BooleanVar(value=bool(cfg["exclude"].get(key, True)))
            picks[key] = v
            row = ttk.Frame(f)
            row.pack(fill="x", pady=3)
            ttk.Checkbutton(row, text=name, variable=v).pack(side="left")
            ttk.Label(row, text=desc, foreground="#888").pack(side="left", padx=8)
        always = tk.BooleanVar(value=bool(cfg["always"]))
        ttk.Checkbutton(f, text="始终以设置为主（每次都按设置算，不再弹本次筛选窗）",
                        variable=always).pack(anchor="w", pady=(14, 2))
        # —— AI 判别档位（v7.6）：off 连判别都不跑 ——
        import relai_state as _RS
        _lv0 = _RS.load()
        ttk.Separator(f).pack(fill="x", pady=(12, 8))
        ttk.Label(f, text="AI 相关性判别（伴奏/铃声/蹭词文案由本地 AI 打标）：",
                  foreground="#555").pack(anchor="w")
        ttk.Label(f, text="标记是否剔除仍由上面的勾选决定；关闭后完全不跑判别。",
                  foreground="#888", wraplength=530).pack(anchor="w", pady=(0, 4))
        _lv = tk.StringVar(value=_lv0)
        _lvrow = ttk.Frame(f)
        _lvrow.pack(anchor="w")
        for _k in _RS.LEVELS:
            ttk.Radiobutton(_lvrow, text=_RS.LEVEL_DESC[_k], value=_k,
                            variable=_lv).pack(side="left", padx=(0, 10))
        keep_order = tk.BooleanVar(value=bool(cfg["keep_order"]))
        ttk.Checkbutton(f, text="保持这种顺序（剔除后不重新按分数排序）",
                        variable=keep_order).pack(anchor="w")

        def close(save_it):
            try:
                top.grab_release()
            except Exception:
                pass
            top.destroy()
            self._settings_win = None
            if save_it:
                cfg["exclude"] = dict((k, v.get()) for k, v in picks.items())
                cfg["always"], cfg["keep_order"] = always.get(), keep_order.get()
                _RS.save(_lv.get())
                FP.save(cfg, out_dir())
                self.log("    设置已保存：%s" % FP.summary(cfg))
                self.set_status("设置已保存｜%s" % FP.summary(cfg))
        bar = ttk.Frame(f)
        bar.pack(fill="x", pady=(16, 0))
        ttk.Button(bar, text="取消", command=lambda: close(False)).pack(side="right", padx=4)
        ttk.Button(bar, text="确认", command=lambda: close(True)).pack(side="right", padx=4)
        top.protocol("WM_DELETE_WINDOW", lambda: close(False))
        self._sync_grab()

    def show_picker(self, btn3, streaming=False, on_skip=None, naming_done=None):
        """多候选择一弹窗。streaming=True 时先摆空窗口，后台流式往里插行。

        on_skip     : 取消/关窗时的回调（批量模式用它跳过这首、推进下一首）
        naming_done : 传给命名窗的完成回调（下载完/取消命名才推进）
        """
        if not self._win_claim("picker"):
            return
        top = tk.Toplevel(self.root)
        self.picker_top = top
        self._win_reg("picker", top)
        top.title("候选稿源（检索中…）" if streaming else
                  ("候选稿源（%s池，共 %d 个）" % (self.path, len(self.cands))))
        top.geometry("1120x700+120+40")
        top.transient(self.root)
        self._sync_grab()
        self.picker_status = tk.StringVar(value="🔎 检索中… 搜到一个就列一个，可提前选中确认"
                                          if streaming else
                                          "按分数降序，滚轮可上下查看；超 15 分钟合集 / 标题不含歌名的已剔除")
        ttk.Label(top, textvariable=self.picker_status, foreground="#a60",
                  padding=10, wraplength=1050).pack(fill="x")
        cols = ("分数", "层级", "标题", "UP", "播放", "时长")
        body = ttk.Frame(top)
        body.pack(fill="both", expand=True, padx=10, pady=6)
        tv = ttk.Treeview(body, columns=cols, show="headings", height=11)
        self.picker_tv = tv
        sb = ttk.Scrollbar(body, orient="vertical", command=tv.yview)
        tv.configure(yscrollcommand=sb.set)
        widths = (90, 60, 500, 160, 110, 85)
        for c, w in zip(cols, widths):
            tv.heading(c, text=c)
            tv.column(c, width=w, anchor="w")
        if not streaming:
            for c in self.cands:
                tv.insert("", "end", iid=c["bvid"], values=self._row_of(c))
        tv.pack(side="left", fill="both", expand=True)
        sb.pack(side="right", fill="y")
        if tv.get_children():
            tv.selection_set(tv.get_children()[0])
        # 列表与滚动条各自绑定，跨平台归一 + break 防双滚；不绑 Toplevel/all，
        # 保证输入框与下拉框的滚轮不会被列表抢走
        bind_wheel(tv, tv)
        bind_wheel(sb, tv)

        def cur():
            s = tv.selection()
            if not s:
                return None
            c = self._cand_by_bv.get(s[0]) if hasattr(self, "_cand_by_bv") else None
            if c:
                return c
            for x in self.cands:      # 非流式（预览/兼容）路径
                if x["bvid"] == s[0]:
                    return x
            return None

        def on_close():
            if streaming and not self.picker_done:
                self.search_cancel.set()
            self._batch_busy = False
            self._stop_preview()
            top.destroy()
            if on_skip:
                # 批量：关候选窗 = 明确跳过这首，记存档后推进下一首
                self._batch_mark("跳过")
                on_skip()
        top.protocol("WM_DELETE_WINDOW", on_close)

        bar = ttk.Frame(top, padding=(10, 10))
        bar.pack(fill="x")
        ttk.Button(bar, text="取消", command=on_close).pack(side="right", padx=4)
        if on_skip:
            ttk.Button(bar, text="跳过这首", command=on_close).pack(side="left", padx=4)

        confirm_fired = [False]
        # 命名窗取消回候选窗时，允许重新确认（见 show_naming.on_naming_close）
        top._reset_confirm = lambda: confirm_fired.__setitem__(0, False)

        def confirm():
            if confirm_fired[0]:      # 双击按钮 / 按钮+列表双击同时触发，只认第一次
                return
            c = cur()
            if not c:
                return
            confirm_fired[0] = True
            if streaming and not self.picker_done:
                self.search_cancel.set()
                self.log("    检索还没完，已采用你选中的这一条，其余不再搜")
                self.set_status("已提前选中，检索停止")
            self.log("    已选 %s 《%s》 @%s" % (c["bvid"], clean_title(c["title"]), c["up"]))
            if getattr(self, "_probe_song", "") and not self.author_evidence:
                pool = list(getattr(self, "_cand_by_bv", {}).values()) or [c]
                self.kick_author_probe(pool)
            # 候选窗不撤掉，在其之上再弹命名与格式窗口；等人操作，不算卡顿
            self._batch_busy = False
            self.show_naming(top, c, on_done=naming_done)

        def view():
            """只打开作品页面，不再偷偷改剪贴板（要复制请用「查看直链 / 复制」）。"""
            c = cur()
            if not c:
                return
            u = bili_url(c["bvid"])
            self.log("    打开作品页面：%s（剪贴板未改动）" % u)
            webbrowser.open(u)

        if btn3:
            ttk.Button(bar, text="打开作品页面", command=view).pack(side="right", padx=4)
        # 显眼的直链入口：程序自己下不动 / 组件装不上时，复制直链用别的下载器
        ttk.Button(bar, text="查看直链 / 复制",
                   command=lambda: self.show_links(cur())).pack(side="left", padx=4)
        ttk.Button(bar, text="试听 / 听",
                   command=lambda: self.show_preview(cur())).pack(side="left", padx=4)
        ttk.Button(bar, text="确认", command=confirm).pack(side="right", padx=4)
        tv.bind("<Double-1>", lambda e: confirm())

    # ====================== 可选库自动补全 ======================
    def _auto_complete_libs(self):
        """第一次搜索时静默补齐可选库：不弹窗、不阻塞、失败照常跑标准库。

        装进程序目录 BiliWav组件/_vendor，整目录拷到别的电脑即携带；
        用 sys.executable -m pip，先 ensurepip 兜底（不要求 pip 在 PATH）。
        """
        if getattr(self, "_lib_autofill", False):
            return
        self._lib_autofill = True
        try:
            import config as CFG
            if getattr(CFG, "_creq", None) is not None:
                return
        except Exception:
            return

        def w():
            try:
                ok = DI.install_lib("curl_cffi", "curl_cffi>=0.7")
                if ok:
                    DI.vendor_on_path()
                    self.post(lambda: self.log(
                        "    可选库已补进程序目录（以后整目录拷走即可用）"))
            except Exception:
                pass
        threading.Thread(target=w, daemon=True).start()

    # ====================== 多平台 / 强制重搜 ======================
    def force_refresh(self):
        """清掉会话快照：下次搜索重新取当前网络结果（平时两次搜索保证一致）。"""
        SC.drop()
        self.log("    已清空会话快照：下次搜索重新取；之后再连搜同一首仍保持一致")
        self.set_status("已强制重搜：快照已清空")

    def show_shortvideo(self):
        """★ 短视频平台公开视频里的音频：平台分级清单 + 粘贴链接解析下载。

        第三方库 yt-dlp 缺失时会弹「正在安装 / 更新组件」窗写清在干什么，
        装好继续解析；取消则退回纯标准库自研通道，不报错卡死。
        """
        if not self._win_claim("shortvideo"):
            return
        top = tk.Toplevel(self.root)
        self._win_reg("shortvideo", top)
        top.title("短视频音频 · 15 个平台")
        top.geometry("1000x700+150+70")
        top.transient(self.root)
        f = ttk.Frame(top, padding=14)
        f.pack(fill="both", expand=True)
        stvar = tk.StringVar(value=SV.summary())
        ttk.Label(f, textvariable=stvar, font=self.ui_bold,
                  foreground="#0a6", wraplength=950).pack(anchor="w")
        ttk.Label(f, text="分级依据 2026 年公开流量/口碑资料；接口按兼容度选择："
                  "yt-dlp 提取器 → 自研短链/内嵌 JSON → 可选自部署服务。"
                  "只处理公开作品，不碰登录、签名绕过、会员/私密内容。",
                  foreground="#888", wraplength=950).pack(anchor="w", pady=(2, 8))

        # 平台清单：梯队 / 规模 / 口碑 / 接口 / 能否取音频
        cols = ("平台", "梯队", "规模", "口碑/特点", "兼容接口", "音轨")
        pf = ttk.Frame(f)
        pf.pack(fill="both", expand=True)
        ptv = ttk.Treeview(pf, columns=cols, show="headings", height=9)
        for c, w in zip(cols, (130, 100, 190, 230, 230, 80)):
            ptv.heading(c, text=c)
            ptv.column(c, width=w, anchor="w")
        psb = ttk.Scrollbar(pf, orient="vertical", command=ptv.yview)
        ptv.configure(yscrollcommand=psb.set)
        ptv.pack(side="left", fill="both", expand=True)
        psb.pack(side="right", fill="y")
        bind_wheel(ptv, ptv)
        bind_wheel(psb, ptv)
        for p in SV.platforms():
            pid, name, tier, scale, rep, _hosts, api, can, note = p
            ptv.insert("", "end", iid=pid, values=(
                name, tier, scale, rep, api,
                "可" if can is True else ("部分" if can is None else "不支持")))
        def pick_platform(_e=None):
            sel = ptv.selection()
            if sel and not entry_url.get().strip():
                pid = sel[0]
                p = next((x for x in SV.platforms() if x[0] == pid), None)
                if p:
                    stvar.set("已选 %s（%s）：%s" % (p[1], p[2], p[8]))
        ptv.bind("<<TreeviewSelect>>", pick_platform)

        inp = ttk.Frame(f)
        inp.pack(fill="x", pady=(10, 4))
        ttk.Label(inp, text="作品链接").pack(side="left")
        entry_url = tk.Entry(inp, width=64, font=self.ui)
        entry_url.pack(side="left", padx=6, fill="x", expand=True)
        ttk.Label(inp, text="命名用歌名").pack(side="left", padx=(10, 0))
        entry_name = tk.Entry(inp, width=22, font=self.ui)
        entry_name.pack(side="left", padx=6)

        result = tk.StringVar(value="（还没解析）")
        ttk.Label(f, textvariable=result, foreground="#a60",
                  wraplength=950).pack(anchor="w", pady=(2, 4))
        box = scrolledtext.ScrolledText(f, height=7, wrap="word", font=self.ui,
                                        spacing1=3, spacing3=3, padx=8, pady=6)
        box.pack(fill="x", pady=(0, 8))
        state = {"res": None, "busy": False}

        def sv_alive():
            """窗口关掉后，后台线程的迟到回调一律不再碰已销毁控件。"""
            try:
                return bool(top.winfo_exists())
            except Exception:
                return False

        def out(s):
            bounded_log_append(box, s)

        def extract_url(text):
            m = re.search(r"https?://[^\s\u4e00-\u9fff]+", text or "")
            return m.group(0) if m else (text or "").strip()

        def do_resolve(after=None):
            """解析；after(r) 在拿到结果后继续（如下载）。"""
            raw = extract_url(entry_url.get())
            if not raw.startswith("http"):
                result.set("先粘贴一条公开作品链接（可以带分享文案，会自动抽出 URL）")
                return
            if state["busy"]:
                return
            state["busy"] = True
            stvar.set("正在解析：%s" % raw[:90])
            self.log("    [短视频] 解析 %s" % raw[:100])
            def w():
                try:
                    r = SV.resolve(raw, log=self.log, timeout=25)
                except Exception as exc:
                    r = {"ok": False, "note": str(exc)[:150]}
                def ui():
                    if not sv_alive():
                        return          # 关闭后解析才回来：不碰旧窗口、不刷错误
                    state["busy"] = False
                    state["res"] = r
                    if r.get("ok"):
                        result.set("✓ %s ｜ %s ｜ %s ｜ %d 条直链"
                                   % (r["platform"], (r["title"] or "无标题")[:48],
                                      r["source"], len(r["urls"])))
                        out("─" * 40)
                        out("%s ｜ %s ｜ 时长 %s" %
                            (r["platform"], r["title"][:80], PV_fmt(r["duration"])))
                        out("音频：%s ｜ 通道：%s" %
                            ("独立音轨，直存" if r["pure_audio"] else
                             "无独立音轨，下含音轨视频后本地转 WAV", r["source"]))
                        for i, u in enumerate(r["urls"], 1):
                            out(LC.label(r["pid"], u, "直链%d" % i))
                        stvar.set("✓ 解析完成，可复制直链或直接下载音频")
                        if not entry_name.get().strip() and r.get("title"):
                            t = re.sub(r"[\\/:*?\"<>|]", "_", r["title"])[:60]
                            entry_name.delete(0, "end")
                            entry_name.insert(0, t)
                    else:
                        result.set("没解析出来：%s" % (r.get("note") or "")[:130])
                        out("没解析出来：%s" % (r.get("note") or ""))
                        stvar.set("没解析出来，可点「装解析库」或用自研通道重试")
                    if after:
                        after(r)
                self.post(ui)
            threading.Thread(target=w, daemon=True).start()

        def PV_fmt(sec):
            sec = int(sec or 0)
            return ("%d:%02d" % (sec // 60, sec % 60)) if sec else "-"

        def ensure_lib(after=None, fallback=None):
            """yt-dlp 没装就弹安装进度窗，写清在装什么，装完继续。"""
            if SV.ytdlp_present():
                if after:
                    after()
                return
            self.log("    [短视频] 解析库未就绪，弹安装窗补全")
            IU.show_installer(
                self, "lib:yt_dlp",
                on_done=lambda _p: (DI.vendor_on_path(),
                                    self.log("    yt-dlp 已就绪，继续解析"),
                                    after() if after else None),
                on_cancel=lambda: (self.log("    已取消装库，改用自研通道解析"),
                                   after() if after else None))

        def download_now():
            r = state["res"]
            if not r or not r.get("ok"):
                result.set("先点「解析」拿到直链")
                return
            if state["busy"]:
                return
            state["busy"] = True
            name = entry_name.get().strip() or (r.get("title") or "未命名")[:60]
            stvar.set("正在下载音频：%s" % name)
            ff = self.ffmpeg_path or FB.find_ffmpeg() or ""
            ev = threading.Event()
            top._sv_cancel = ev
            def w():
                try:
                    p, note = SV.download(r, name, self.log, ev, ff)
                    self.post(lambda: (
                        state.__setitem__("busy", False),
                        (out("✓ 已保存：%s（%.1f MB）" % (p, p.stat().st_size / 1048576.0)),
                        result.set("✓ 完成：%s ｜ %s" % (p.name, note)),
                        stvar.set("✓ 音频已保存到下载目录"),
                        self.set_status("短视频音频完成：%s" % p.name))
                        if sv_alive() else None))
                except Exception as exc:
                    _msg = str(exc)[:160]   # except 的 exc 出块即被清除，异步 lambda 不能用
                    self.post(lambda: (
                        state.__setitem__("busy", False),
                        (result.set("下载失败：%s" % _msg[:130]),
                         out("下载失败：%s" % _msg))
                        if sv_alive() else None))
            threading.Thread(target=w, daemon=True).start()

        def copy_links():
            r = state["res"]
            if not r or not r.get("ok"):
                result.set("先解析出直链")
                return
            lines = [LC.label(r["pid"], u, "直链%d" % i)
                     for i, u in enumerate(r["urls"], 1)]
            try:
                self.root.clipboard_clear()
                self.root.clipboard_append("\n".join(lines))
                self.root.update()
                self.log("    已复制 %d 条带平台名的短视频直链" % len(lines))
                result.set("已复制 %d 条直链（前面带平台名）" % len(lines))
            except Exception:
                pass

        def check_links():
            r = state["res"]
            if not r or not r.get("ok"):
                result.set("先解析出直链")
                return
            lines = [LC.label(r["pid"], u, "直链%d" % i)
                     for i, u in enumerate(r["urls"], 1)]
            stvar.set("正在检测 %d 条直链的格式与可达性…" % len(lines))
            def w():
                res = LC.probe_many(lines, timeout=3.0,
                                referer="https://www.bilibili.com/")
                good = sum(1 for _l, st, _w in res if st == "可达")
                self.post(lambda: (
                    (stvar.set("✓ 检测完成：%d 可达 / %d 待确认 / %d 连不上"
                              % (good, sum(1 for _l, st, _w in res if st == "未知"),
                                 sum(1 for _l, st, _w in res if st == "不可达"))),
                     out("检测结果：" + "、".join("%s %s" % (st, why) for _l, st, why in res)))
                    if sv_alive() else None))
            threading.Thread(target=w, daemon=True).start()

        bar = ttk.Frame(f)
        bar.pack(fill="x")
        ttk.Button(bar, text="解析", command=lambda: do_resolve()).pack(side="left")
        def parse_then_download():
            ensure_lib(after=lambda: do_resolve(
                lambda r: self.root.after(60, download_now)
                if r.get("ok") else None))
        ttk.Button(bar, text="解析并下载",
                   command=parse_then_download).pack(side="left", padx=5)
        ttk.Button(bar, text="下载音频", command=download_now).pack(side="left", padx=4)
        ttk.Button(bar, text="装解析库",
                   command=lambda: ensure_lib()).pack(side="left", padx=4)
        ttk.Button(bar, text="复制直链到剪贴板", command=copy_links).pack(side="left", padx=4)
        ttk.Button(bar, text="检测直链可达性", command=check_links).pack(side="left", padx=4)
        ttk.Button(bar, text="取消", command=lambda: (
            getattr(top, "_sv_cancel", threading.Event()).set(),
            state.__setitem__("busy", False),
            stvar.set("已取消"))).pack(side="left", padx=4)
        ttk.Button(bar, text="关闭", command=top.destroy).pack(side="right")
        top.protocol("WM_DELETE_WINDOW", top.destroy)
        self._sync_grab(prefer="shortvideo")

    def show_platforms(self):
        """★ 真·多平台同时搜索：7 个源并发，谁先回来谁先列出来。

        能拿音频直链的条目可以直接下；拿不到的标「仅发现」，点「打开作品页面」跳
        浏览器。搜索 / 下载都在后台线程，进度一律 post 回主线程。
        """
        if not self._win_claim("platforms"):
            return
        song = self.gets("song").strip() or getattr(self, "song", "") or ""
        author = self.gets("must_author").strip()
        top = tk.Toplevel(self.root)
        self._win_reg("platforms", top)
        top.title("全网搜 · 7 个平台同时搜")
        top.geometry("980x620+180+90")
        top.transient(self.root)
        f = ttk.Frame(top, padding=14)
        f.pack(fill="both", expand=True)
        ttk.Label(f, text="同时搜索：%s%s" % (song or "（未填歌名）",
                  (" - " + author) if author else ""),
                  font=self.ui_bold).pack(anchor="w")
        stvar = tk.StringVar(value="准备同时搜索 %d 个平台…" % len(PV.PLATFORMS))
        ttk.Label(f, textvariable=stvar, foreground="#a60",
                  wraplength=930).pack(anchor="w", pady=(2, 6))
        ttk.Label(f, text=PV.summary() + "；抖音/快手/视频号受动态签名限制，"
                  "抓不到站内结果就给搜索页，不拖慢其它平台。",
                  foreground="#888", wraplength=930).pack(anchor="w", pady=(0, 8))

        # ★ 表格里直接显示链接，且每条前面带平台名；「检测」列显示可达性
        cols = ("平台", "标题", "作者", "时长", "状态", "链接（带平台名）", "检测")
        body = ttk.Frame(f)
        body.pack(fill="both", expand=True)
        tv = ttk.Treeview(body, columns=cols, show="headings", height=14,
                          selectmode="extended")   # Ctrl/Shift 多选：批量排队下载
        widths = (100, 260, 110, 60, 90, 330, 80)
        for c, w in zip(cols, widths):
            tv.heading(c, text=c)
            tv.column(c, width=w, anchor="w")
        sb = ttk.Scrollbar(body, orient="vertical", command=tv.yview)
        tv.configure(yscrollcommand=sb.set)
        tv.pack(side="left", fill="both", expand=True)
        sb.pack(side="right", fill="y")
        bind_wheel(tv, tv)
        bind_wheel(sb, tv)
        items = {}
        n_done = [0]
        cancel = threading.Event()
        busy = [False]

        def put_rows(pid, its, err):
            for it in its:
                key = "r%d" % len(items)
                items[key] = it
                self.post(lambda k=key, x=it: (
                    tv.insert("", "end", iid=k, values=(
                        x["platform"], x["title"][:70], x["author"][:24],
                        PV_fmt(x["duration"]),
                        "可直接下载" if x["mode"] == "download" else "仅发现",
                        LC.label(x["pid"], x["page_url"]), "待检测"))
                    if tv.winfo_exists() else None))
            self.post(lambda: (
                n_done.__setitem__(0, n_done[0] + 1),
                stvar.set("正在同时搜索… 已完成 %d/%d 个平台，"
                          "已列出 %d 条（可提前点选）"
                          % (n_done[0], len(PV.SEARCHERS), len(items)))))

        def go_search():
            if busy[0] or not song:
                return
            busy[0] = True
            cancel.clear()
            for k in tv.get_children():
                tv.delete(k)
            items.clear()
            n_done[0] = 0
            stvar.set("正在同时搜索 %d 个平台…（各自独立超时，互不等）"
                      % len(PV.SEARCHERS))
            self.log("    [全网搜] 同时发起 %d 个平台检索：%s"
                     % (len(PV.SEARCHERS), song))

            def w():
                try:
                    _all, errs = PV.search_all(song, author, self.log, cancel,
                                               on_platform=put_rows)
                    def fin():
                        busy[0] = False
                        stvar.set("✓ 全部搜完：%d 个平台 / %d 条结果，"
                                  "可直接下 %d 条%s"
                                  % (len(PV.SEARCHERS), len(items),
                                     sum(1 for x in items.values() if x["mode"] == "download"),
                                     ("；%d 个平台被签名挡住（已给搜索页）" % len(errs)) if errs else ""))
                        self.set_status("全网搜完成：%d 条结果" % len(items))
                    self.post(fin)
                except Exception as exc:
                    _msg = str(exc)[:160]
                    self.post(lambda: (busy.__setitem__(0, False),
                                       stvar.set("全网搜中断：%s" % _msg[:100])))
            threading.Thread(target=w, daemon=True).start()

        def PV_fmt(sec):
            sec = int(sec or 0)
            return ("%d:%02d" % (sec // 60, sec % 60)) if sec else "-"

        def selected():
            s = tv.selection()
            return items.get(s[0]) if s else None

        def open_it():
            it = selected()
            if it:
                self.log("    打开作品页面：%s ｜ %s" % (it["platform"], it["title"][:40]))
                try:
                    webbrowser.open(it["page_url"])
                except Exception:
                    pass

        def copy_sel():
            it = selected()
            if it:
                try:
                    self.root.clipboard_clear()
                    self.root.clipboard_append("%s - %s\n%s"
                                               % (it["title"], it["author"],
                                                  LC.label(it["pid"], it["page_url"])))
                    self.root.update()
                    self.log("    已复制作品信息到剪贴板：%s（去别处 Ctrl+V 粘贴）" % it["title"][:40])
                except Exception:
                    pass

        def use_author():
            it = selected()
            if it and it["author"]:
                try:
                    self.v["must_author"].delete(0, "end")
                    self.v["must_author"].insert(0, it["author"])
                    self.log("    作者已回填：%s（再点开始搜索就能带上）" % it["author"])
                except Exception:
                    pass

        def check_links():
            """★ 检测表格里所有链接：格式 + 轻量 HEAD/Range 可达性，后台并发。"""
            rows = list(tv.get_children())
            if not rows:
                stvar.set("还没有链接可检测，先点「重新全网搜」")
                return
            if getattr(check_links, "busy", False):
                return
            check_links.busy = True
            lines = []
            for r in rows:
                v = tv.item(r)["values"]
                lines.append((r, v[5]))
                tv.set(r, "检测", "检测中…")
            stvar.set("正在检测 %d 条链接（格式 + 可达性，不下载音频）…" % len(lines))
            self.log("    [链接检测] 共 %d 条" % len(lines))
            def cb(line, state, why):
                for r, ln in lines:
                    if ln == line:
                        self.post(lambda rr=r, s=state, w=why: (
                            tv.set(rr, "检测", s),
                            stvar.set("检测结果 %s：%s" % (s, w)) if tv.winfo_exists() else None))
                        break
            def w():
                try:
                    res = LC.probe_many([ln for _r, ln in lines], cb,
                                        referer="https://www.bilibili.com/")
                    okc = sum(1 for _l, st, _w in res if st == "可达")
                    self.post(lambda: (
                        setattr(check_links, "busy", False),
                        stvar.set("✓ 检测完成：%d 可达 / %d 待确认 / %d 连不上"
                                  % (okc, sum(1 for _l, st, _w in res if st == "未知"),
                                     sum(1 for _l, st, _w in res if st == "不可达")))))
                except Exception as exc:
                    _msg = str(exc)[:160]
                    self.post(lambda: (setattr(check_links, "busy", False),
                                       stvar.set("检测中断：%s" % _msg[:90])))
            threading.Thread(target=w, daemon=True).start()

        def export_links():
            """把带平台名的链接写进下载目录的 链接清单.txt。"""
            lines = [tv.item(r)["values"][5] for r in tv.get_children()]
            if not lines:
                stvar.set("还没有链接可导出")
                return
            try:
                p = out_dir() / "链接清单.txt"
                p.write_text("# 全网搜链接（每行前是该平台名）\n" + "\n".join(lines) + "\n",
                             encoding="utf-8")
                self.log("    已导出 %d 条：%s" % (len(lines), p))
                stvar.set("✓ 已导出 %d 条带平台名的链接到 %s" % (len(lines), p.name))
            except Exception as exc:
                stvar.set("导出失败：%s" % str(exc)[:90])

        def download_sel():
            sels = list(tv.selection())
            if busy[0]:
                return
            if not sels:
                stvar.set("先在列表里选中条目：按住 Ctrl 多选 / Shift 连选，再点「下载选中」")
                return
            todo = [items[i] for i in sels]
            dl = [t for t in todo if t["mode"] == "download"]
            skip = len(todo) - len(dl)
            if not dl:
                stvar.set("选中的 %d 条都拿不到音频直链：请点「打开作品页面」或改用 B 站候选窗"
                          % skip)
                return
            busy[0] = True
            ev = threading.Event()
            top._dl_cancel = ev          # 「取消」按钮同样能停批量队列
            if skip:
                self.log("    [批量下载] 跳过 %d 条无音频直链的条目（可点「打开作品页面」）" % skip)
            stvar.set("批量下载：共 %d 条，排队开始…" % len(dl))
            self.log("    [批量下载] 共 %d 条，排队逐个下" % len(dl))
            def work():
                ok = fail = 0
                cancel = False
                total_mb = 0.0
                for idx, it in enumerate(dl, 1):
                    if ev.is_set():
                        cancel = True
                        break
                    clean_song = PV_title(song) if song else PV_title(it["title"])
                    name = ("%s - %s" % (it["author"], clean_song)) if it["author"] else clean_song
                    self.post(lambda idx=idx, it=it: (
                        stvar.set("[%d/%d] 正在下载：%s ｜ %s"
                                  % (idx, len(dl), it["platform"], it["title"][:40])),
                        self.log("    [%d/%d] %s ｜ %s"
                                 % (idx, len(dl), it["platform"], it["title"][:50]))))
                    try:
                        pth = PV.download_item(it, name, self.log, ev)
                        mb = pth.stat().st_size / 1048576.0
                        total_mb += mb
                        ok += 1
                        self.post(lambda pth=pth, mb=mb: self.log(
                            "    ✓ 已保存：%s（%.1f MB）" % (pth.name, mb)))
                    except Exception as exc:
                        if ev.is_set():
                            cancel = True
                            break
                        fail += 1
                        _msg = str(exc)[:200]
                        self.post(lambda n=idx, m=_msg: self.log(
                            "    ✗ 第 %d 条没下成：%s" % (n, m)))
                def fin():
                    busy[0] = False
                    if cancel:
                        stvar.set("批量下载已取消：成功 %d / 失败 %d（已下的文件保留）" % (ok, fail))
                    else:
                        stvar.set("批量下载完成：成功 %d / 失败 %d ｜ 共 %.1f MB（BiliWav下载/音乐）"
                                  % (ok, fail, total_mb))
                    self.set_status("批量下载结束：%d 成功 / %d 失败" % (ok, fail))
                    self.log("    [批量下载] 结束：成功 %d / 失败 %d ｜ 共 %.1f MB"
                             % (ok, fail, total_mb))
                self.post(fin)
            threading.Thread(target=work, daemon=True).start()

        def PV_title(t):
            return re.sub(r"[\\/:*?\"<>|\r\n]", "_", t or "未命名")[:80]

        bar = ttk.Frame(f)
        bar.pack(fill="x", pady=(10, 0))
        ttk.Button(bar, text="重新全网搜", command=go_search).pack(side="left")
        ttk.Button(bar, text="打开作品页面", command=open_it).pack(side="left", padx=5)
        ttk.Button(bar, text="复制作品信息", command=copy_sel).pack(side="left", padx=4)
        ttk.Button(bar, text="检测可达性", command=check_links).pack(side="left", padx=4)
        ttk.Button(bar, text="导出链接清单", command=export_links).pack(side="left", padx=4)
        ttk.Button(bar, text="用这个作者", command=use_author).pack(side="left", padx=4)
        ttk.Button(bar, text="下载选中", command=download_sel).pack(side="left", padx=4)
        ttk.Button(bar, text="取消", command=lambda: (
            cancel.set(), getattr(top, "_dl_cancel", threading.Event()).set(),
            stvar.set("已取消搜索/下载"))).pack(side="left", padx=4)
        ttk.Button(bar, text="关闭", command=top.destroy).pack(side="right")
        top.protocol("WM_DELETE_WINDOW", lambda: (cancel.set(), top.destroy()))
        self._sync_grab(prefer="platforms")
        if song:
            top.after(120, go_search)

    # ====================== 试听（酷狗底栏式小窗） ======================
    def _stop_preview(self):
        """候选窗消失时停播试听、清临时文件，避免留一个孤零零的窗口。"""
        w = self._wins.get("preview")
        if w is None:
            return
        try:
            fn = getattr(w, "_stop", None)
            if fn and w.winfo_exists():
                fn()
            elif w.winfo_exists():
                w.destroy()
        except Exception:
            pass
    def show_preview(self, cand=None):
        """候选窗上点「试听 / 听」：紧凑播放条 + 进度/时长/暂停/拖动。

        已有试听窗时复用它切歌（像酷狗底栏换曲），不再叠第二个；
        音轨准备在后台，主线程绝不卡；关闭即停播并清临时文件。
        """
        c = cand
        if not c:
            return
        old = self._wins.get("preview")
        if old is not None:
            try:
                if old.winfo_exists():
                    old.lift()
                    fn = getattr(old, "_play_cand", None)
                    if fn:
                        fn(c)
                    return
            except Exception:
                pass
        if not self._win_claim("preview"):
            return
        parent = self.picker_top if getattr(self, "picker_top", None) else self.root
        top = tk.Toplevel(self.root)          # 直接挂 root，便于批次清理统一收掉
        self._win_reg("preview", top)
        try:
            top.transient(parent)
        except Exception:
            pass
        top.title("试听")
        top.geometry("640x218+330+470")
        top.resizable(True, False)

        head = ttk.Frame(top, padding=(14, 10, 14, 0))
        head.pack(fill="x")
        song = tk.StringVar(value="♪  " + clean_title(c.get("title", ""))[:52])
        ttk.Label(head, textvariable=song, font=self.ui_bold,
                  wraplength=600).pack(anchor="w")
        upvar = tk.StringVar(value="@" + (c.get("up") or ""))
        ttk.Label(head, textvariable=upvar, foreground="#888").pack(anchor="w")

        ctl = ttk.Frame(top, padding=(14, 8, 14, 0))
        ctl.pack(fill="x")
        btn_play = ttk.Button(ctl, text="暂停", width=7)
        btn_play.pack(side="left")
        btn_stop = ttk.Button(ctl, text="停止", width=6)
        btn_stop.pack(side="left", padx=4)
        tvar = tk.StringVar(value="00:00 / 00:00")
        ttk.Label(ctl, textvariable=tvar, width=14, anchor="center").pack(side="left", padx=8)
        scale = ttk.Scale(ctl, orient="horizontal", from_=0, to=100, length=300)
        scale.pack(side="left", fill="x", expand=True, padx=4)

        # 倍速：0.25×~4×，滑块 + 下拉预设双入口，拖动时若正在播放则从当前点续播
        spd = ttk.Frame(top, padding=(14, 6, 14, 0))
        spd.pack(fill="x")
        ttk.Label(spd, text="倍速").pack(side="left")
        speed_var = tk.StringVar(value="1.00×")
        spd_scale = ttk.Scale(spd, orient="horizontal", from_=0.25, to=4.0, length=250)
        spd_scale.set(1.0)
        spd_scale.pack(side="left", padx=8, fill="x", expand=True)
        ttk.Label(spd, textvariable=speed_var, width=7, anchor="center").pack(side="left")
        spd_cb = ttk.Combobox(spd, width=8, state="readonly",
                              values=["0.25×", "0.5×", "0.75×", "1×", "1.25×",
                                      "1.5×", "2×", "3×", "4×"])
        spd_cb.set("1×")
        spd_cb.pack(side="left", padx=6)
        btn_spd_reset = ttk.Button(spd, text="重置 1×", width=9)
        btn_spd_reset.pack(side="left", padx=4)

        foot = ttk.Frame(top, padding=(14, 8, 14, 8))
        foot.pack(fill="x")
        svar = tk.StringVar(value="正在准备试听…（取音轨中）")
        ttk.Label(foot, textvariable=svar, foreground="#a60",
                  wraplength=610).pack(anchor="w")
        note = tk.StringVar(value="")
        ttk.Label(foot, textvariable=note, foreground="#888",
                  wraplength=610).pack(anchor="w", side="left")
        btn_close = ttk.Button(foot, text="关闭试听")
        btn_close.pack(side="right")

        backend = PP.AudioBackend()
        st = {"info": None, "offset": 0.0, "t0": 0.0, "playing": False,
              "token": 0, "dragging": False, "done": False, "alive": True,
              "speed": 1.0, "speed_dragging": False}
        ft = PP.fmt_t

        def total():
            return float((st["info"] or {}).get("total") or 0)

        def now_sec():
            if st["playing"]:
                return min(total(), st["offset"] +
                           (_time.monotonic() - st["t0"]) * st["speed"])
            return st["offset"]

        def refresh():
            t = total()
            cur = now_sec()
            # 去重：tick 每 200ms 跑一次，但秒数/滑块没变时不写 StringVar，
            # 否则窗口一直重绘，中文输入法候选框会被刷掉（表现为输入很卡）
            txt = "%s / %s" % (ft(cur), ft(t))
            if tvar.get() != txt:
                tvar.set(txt)
            if not st["dragging"]:
                try:
                    if abs(float(scale.get()) - cur) >= 0.2:
                        scale.set(cur)
                except Exception:
                    pass

        def status(s):
            svar.set(s)

        def halt():
            backend.halt()
            st["playing"] = False
            btn_play.config(text="播放")

        def play_from(off):
            info = st["info"]
            if not info:
                return
            off = max(0.0, min(float(off), total()))
            if off >= total() > 0:
                off = 0.0
            backend.start(off, st["speed"])
            st["offset"], st["t0"] = off, _time.monotonic()
            st["playing"], st["done"] = True, False
            btn_play.config(text="暂停")
            status("播放中 · %s · 从 %s 开始 ／ 共 %s"
                   % (("%g×" % st["speed"]), ft(off), ft(total())))
            refresh()

        def pause():
            if not st["playing"]:
                return
            st["offset"] = now_sec()
            halt()
            status("已暂停 · 从 %s 开始 ／ 共 %s" % (ft(st["offset"]), ft(total())))
            refresh()

        def toggle():
            if st["playing"]:
                pause()
            elif st["info"]:
                play_from(0.0 if st["done"] or st["offset"] >= total() else st["offset"])

        def stop_all():
            halt()
            st["offset"], st["done"] = 0.0, False
            status("已停止 · 点播放从 00:00 开始")
            refresh()

        def seek(sec):
            if not st["info"]:
                return
            sec = max(0.0, min(float(sec), total()))
            if st["playing"]:
                play_from(sec)
            else:
                backend.halt()
                st["offset"], st["done"] = sec, False
                status("已定位到 %s ／ 共 %s（点播放从这里开始）" % (ft(sec), ft(total())))
                refresh()

        def fmt_spd(v):
            return ("%g×" % v) if float(v) != int(float(v)) else ("%d×" % int(v))

        def set_speed(v):
            """统一变速入口：量化到 0.25 档；播放中则从当前位置无缝续播。"""
            try:
                v = max(0.25, min(4.0, float(v)))
                v = round(v * 4) / 4.0
            except Exception:
                return
            if abs(v - st["speed"]) < 1e-6:
                return
            was = st["playing"]
            cur = now_sec() if was else st["offset"]
            st["speed"] = v
            speed_var.set("%.2f×" % v)
            try:
                if not st["speed_dragging"]:
                    spd_scale.set(v)
                spd_cb.set(fmt_spd(v))
            except Exception:
                pass
            if was and st["info"]:
                halt()
                play_from(cur)        # 新倍速从同一秒接着放，不回开头
            elif st["info"]:
                refresh()

        def on_speed_scale(v):
            st["speed_dragging"] = True
            try:
                q = round(max(0.25, min(4.0, float(v))) * 4) / 4.0
                speed_var.set("%.2f×" % q)
            except Exception:
                pass

        def on_speed_release(_e):
            st["speed_dragging"] = False
            set_speed(spd_scale.get())

        def on_speed_pick(_e=None):
            t = spd_cb.get().rstrip("×") or "1"
            try:
                set_speed(float(t))
            except Exception:
                pass

        def on_ready(tok, info):
            if tok != st["token"] or not st["alive"]:
                return
            try:
                if not top.winfo_exists():
                    return
            except Exception:
                return
            st["info"] = info
            backend.set_source(info)
            scale.config(to=max(1.0, total()))
            note.set(info.get("note", ""))
            refresh()
            play_from(0.0)

        def start_cand(cc):
            if not cc or not st["alive"]:
                return
            st["token"] += 1
            tok = st["token"]
            halt()
            st["info"], st["offset"], st["done"] = None, 0.0, False
            song.set("♪  " + clean_title(cc.get("title", ""))[:52])
            upvar.set("@" + (cc.get("up") or ""))
            note.set("")
            tvar.set("00:00 / 00:00")
            scale.config(to=100)
            scale.set(0)
            status("正在准备试听…（取音轨中，可继续在列表里选别的）")

            def work():
                PP.prepare(cc, lambda info, err: self.post(lambda: on_ready(tok, info)),
                           log=self.log)
            threading.Thread(target=work, daemon=True).start()

        def tick():
            if not st["alive"]:
                return
            try:
                if not top.winfo_exists():
                    st["alive"] = False
                    backend.close()
                    return
            except Exception:
                st["alive"] = False
                backend.close()
                return
            if st["playing"] and st["info"] and now_sec() >= total() > 0:
                halt()
                st["offset"], st["done"] = total(), True
                status("已播完 %s · 点播放重听" % ft(total()))
            refresh()
            top.after(200, tick)

        def on_scale(v):
            if st["dragging"] and st["info"]:
                st["drag_to"] = float(v)
                tvar.set("%s / %s" % (ft(float(v)), ft(total())))

        def on_release(_e):
            st["dragging"] = False
            if st["info"]:
                # 用拖动过程中记录的值：ttk.Scale 松手时会按指针坐标重算 value，
                # 直接读 scale.get() 在部分主题下会跳回旧位置
                seek(st.get("drag_to", scale.get()))

        def on_press(_e):
            st["dragging"] = True
            st["drag_to"] = now_sec()

        close_fired = [False]

        def close():
            if close_fired[0]:       # X / 关闭按钮 / 候选窗清理可能同时来
                return
            close_fired[0] = True
            st["alive"] = False
            halt()
            backend.close()
            try:
                top.grab_release()
            except Exception:
                pass
            top.destroy()
            self._sync_grab()        # 关掉试听后把焦点还给候选窗（若还活着）

        btn_play.config(command=toggle)
        btn_stop.config(command=stop_all)
        btn_close.config(command=close)
        spd_scale.config(command=on_speed_scale)
        spd_scale.bind("<ButtonPress-1>", lambda e: st.__setitem__("speed_dragging", True), add="+")
        spd_scale.bind("<ButtonRelease-1>", on_speed_release, add="+")
        spd_cb.bind("<<ComboboxSelected>>", on_speed_pick)
        btn_spd_reset.config(command=lambda: set_speed(1.0))
        scale.config(command=on_scale)
        scale.bind("<ButtonPress-1>", on_press, add="+")
        scale.bind("<ButtonRelease-1>", on_release, add="+")
        top._play_cand = start_cand
        top._stop = close         # 候选窗收掉时一并停播，不留孤窗
        top._seek = seek          # 供自动化回归直接驱动进度定位
        top._set_speed = set_speed
        top.protocol("WM_DELETE_WINDOW", close)
        top.bind("<Escape>", lambda _e: close())
        # ★ 打开试听时立刻解除候选窗的局部 grab，否则 X/暂停/停止都点不动
        self._sync_grab()
        top.after(200, tick)
        start_cand(c)

    def show_links(self, cand=None):
        """查看/复制音轨直链：程序自己下不动时，交给浏览器或别的下载器。

        这条路径完全不碰 ffmpeg，也不需要组件安装 —— 最彻底的降级。
        """
        # 解析是后台线程，窗口还没建好时也要占位，否则快点击会排 5 个窗
        if self._win_live("links") or getattr(self, "_links_pending", False):
            return
        self._links_pending = True
        c = cand
        if c is None:
            s = self.cands or []
            c = s[0] if s else None
        if not c:
            messagebox.showinfo("没有稿源", "先搜索并选中一个稿源")
            return
        bv = c["bvid"]
        self.log("    查看直链：%s（%s）" % (bv, clean_title(c.get("title", ""))[:40]))

        def work():
            try:
                urls = bili_audio_urls(bv, c.get("cid", 0))
            except Exception as exc:
                self.log("    直链解析失败：%s" % str(exc)[:120])
                urls = []
            self.post(lambda: self._links_window(c, urls))

        threading.Thread(target=work, daemon=True).start()

    def _links_window(self, cand, urls):
        self._links_pending = False
        if not self._win_claim("links"):
            return
        top = tk.Toplevel(self.root)
        self._win_reg("links", top)
        top.title("音轨直链 · 可用别的下载器")
        top.geometry("820x520+200+100")
        top.transient(self.root)
        f = ttk.Frame(top, padding=16)
        f.pack(fill="both", expand=True)
        ttk.Label(f, text="%s  《%s》" % (cand["bvid"],
                  clean_title(cand.get("title", ""))[:44])).pack(anchor="w")
        ttk.Label(f, text="下面是 B 站音轨直链（多条 = 多个 CDN）。每行前带"
                  "【哔哩哔哩·CDN序号】平台名；程序下不动时，复制一条到浏览器、"
                  "迅雷/IDM 或任意下载器即可；需带 Referer: https://www.bilibili.com/",
                  wraplength=780, foreground="#555").pack(anchor="w", pady=(6, 0))
        box = scrolledtext.ScrolledText(f, height=14, wrap="word", font=self.ui,
                                        spacing1=3, spacing3=3, padx=8, pady=6)
        box.pack(fill="both", expand=True, pady=10)
        lines = [LC.label("bilibili", u, "CDN%d" % i)
                 for i, u in enumerate(urls, 1)]
        if lines:
            box.insert("end", "\n".join(lines))
            # 同时落一份到输出目录，方便直接拿走（同样带平台名前缀）
            try:
                (out_dir() / "直链.txt").write_text(
                    "# %s %s\n" % (cand["bvid"], clean_title(cand.get("title", "")))
                    + "\n".join(lines) + "\n", encoding="utf-8")
                self.log("    已写出：%s" % (out_dir() / "直链.txt"))
            except Exception:
                pass
        else:
            box.insert("end", "（没解析到直链：可能是 412/登录限制，把浏览器 Cookie 串填进 COOKIE_STRING 再试）")
        box.configure(state="disabled")

        def copy_all():
            if not urls:
                return
            try:
                self.root.clipboard_clear()
                self.root.clipboard_append("\n".join(lines))
                self.root.update()
                self.log("    已复制 %d 条带平台名的直链到剪贴板" % len(urls))
            except Exception:
                pass

        def open_first():
            """★ 不再裸开 CDN 直链：防盗链/签名校验会让浏览器报"错误的链接"。
            要看作品就打开作品页面；直链只用于复制到下载器（带 Referer）。"""
            u = bili_url(cand["bvid"])
            self.log("    打开作品页面：%s（直链需 Referer，浏览器直接开会被拦）" % u)
            try:
                webbrowser.open(u)
            except Exception:
                pass

        def check_all():
            if not lines:
                return
            self.log("    [直链检测] 共 %d 条 CDN" % len(lines))
            def w():
                res = LC.probe_many(lines, timeout=3.0,
                                    referer="https://www.bilibili.com/")
                good = [LC.plain(ln) for ln, st, _why in res if st == "可达"]
                self.post(lambda: self.log(
                    "    ✓ 检测完成：%d/%d 可达%s" %
                    (len(good), len(lines),
                     ("；推荐第一条：" + good[0][:70]) if good else "（防盗链也会判未知，浏览器里可能能开）")))
            threading.Thread(target=w, daemon=True).start()
        bar = ttk.Frame(f)
        bar.pack(fill="x")
        ttk.Button(bar, text="关闭", command=top.destroy).pack(side="right", padx=4)
        ttk.Button(bar, text="打开作品页面", command=open_first).pack(side="right", padx=4)
        ttk.Button(bar, text="复制全部直链到剪贴板", command=copy_all).pack(side="right", padx=4)
        ttk.Button(bar, text="检测直链可达性", command=check_all).pack(side="right", padx=4)
        ttk.Button(bar, text="改用零下载格式（M4A）", command=lambda: (
            self.log("    可回到命名窗选 M4A；此路径也不需要任何组件"), top.destroy()
        )).pack(side="left", padx=4)
        self._sync_grab()

    def show_ffmpeg_help(self, info, on_use_m4a=None):
        """自动下载失败时才弹一次：写清楚系统、要下哪个文件、放到哪。

        on_use_m4a 不为空时多一个「改用零下载格式（M4A）」按钮 —— 这是永远走得通的
        零依赖退路，用户不必等外网组件下完。
        """
        if not self._win_claim("ffmpeg_help"):
            return
        if self._help_shown:
            try:
                if self._help_win and self._help_win.winfo_exists():
                    self._help_win.lift()
                    return
            except Exception:
                pass
        # 补齐字段：从自检线程来的是完整 info，点下载时临时调过来的可能只有系统信息
        base = FB.sys_info()
        base.update(info or {})
        bits = base.get("want_bits", 32)
        base.setdefault("sources", FB.SOURCES.get(bits, FB.SOURCES[32]))
        base.setdefault("page", FB.HELP_PAGES.get(bits, FB.HELP_PAGES[32]))
        base.setdefault("page2", FB.FALLBACK_PAGES.get(bits, FB.FALLBACK_PAGES[32]))
        base.setdefault("dest", str(FB.app_dir() / "ffmpeg.exe"))
        info = base
        self._help_shown = True
        top = tk.Toplevel(self.root)
        self._help_win = top
        self._win_reg("ffmpeg_help", top)
        top.title("转码组件（可选）· 也能直接用 M4A")
        top.geometry("800x760+200+50")
        top.transient(self.root)
        f = ttk.Frame(top, padding=18)
        f.pack(fill="both", expand=True)

        ttk.Label(f, text="★ 不想装组件：直接点「改用 M4A 原始音轨」，立刻就能下载",
                  font=self.ui, foreground="#0a6").pack(anchor="w")
        ttk.Label(f, text="M4A/WAV/AIFF/AIFC/AU/PCM 六种本地零下载；只有 MP3、FLAC 等"
                  " 10 种外部编码格式才按下面 3 步做一次",
                  font=self.ui, foreground="#a33").pack(anchor="w", pady=(4, 0))
        box = scrolledtext.ScrolledText(f, height=22, wrap="word", font=self.ui,
                                        spacing1=4, spacing3=4, padx=8, pady=6)
        box.pack(fill="both", expand=True, pady=10)

        bits = info.get("want_bits", 32)
        src = info.get("sources", [])
        first = src[0] if src else ("", "ffmpeg.zip", 90, "对应位数的 ffmpeg 静态版")
        lines = [
            "你的电脑：%s，系统 %d 位，本程序 %d 位 → 需要【%d 位】版本" %
            (info.get("win", "Windows"), info.get("sys_bits", 0),
             info.get("proc_bits", 0), bits),
            "",
            "第 1 步：点下面「打开下载页」，在页面里找到并下载这个文件：",
            "        %s" % first[1],
            "        （%s，约 %d MB）" % (first[3], first[2]),
            "        页面里同名文件可能带日期前缀，认准 win32 / 32-bit 或 x64 / 64-bit 字样。",
            "",
            "第 2 步：下载完解压，在解压出来的文件夹里找到 bin\\ffmpeg.exe，",
            "        把【ffmpeg.exe 这一个文件】复制到下面这个位置：",
            "        %s" % info.get("dest", ""),
            "        （也就是和 BiliWav.exe / bili_wav_gui.py 同一层）",
            "",
            "第 3 步：回到这个窗口点「我放好了，重新检测」。",
            "",
            "之后就再也不用管它了；已下载好的歌曲在程序同目录的「BiliWav下载」文件夹里。",
            "如果第一个页面打不开，点「备用下载页」；也可以自己从任何可信来源",
            "弄一个能运行的 ffmpeg.exe 放到上面位置，效果一样。",
            "",
            "★ 其实 B 站音轨本来就是 M4A(AAC)：选 M4A 就是原样保存，",
            "  不重编码、不损失音质、不需要任何组件、下载也最快。",
            "★ WAV/AIFF/AIFC/AU/PCM 也不用装：系统解码出 PCM，标准库直接封容器；",
            "  本机若已有 ffmpeg.exe 会自动兜底（只用它转，不联网下载）。",
            "  外网慢 / 组件反复中断时，直接点「改用零下载格式（M4A）」最省事。",
        ]
        box.insert("end", "\n".join(lines))
        box.configure(state="disabled")

        bar = ttk.Frame(f)
        bar.pack(fill="x")
        ttk.Button(bar, text="稍后再说", command=top.destroy).pack(side="right", padx=4)

        def recheck():
            ff = FB.find_ffmpeg()
            if ff:
                self.ffmpeg_path = ff
                self.log("    ✓ 转码组件已就绪：%s" % ff)
                self.log("    输出目录：%s" % out_dir())
                top.destroy()
                self._help_shown = False
            else:
                self.log("    还没检测到 ffmpeg.exe，放到 %s 后再点一次" % info.get("dest", "程序同目录"))

        def open_page(u):
            self.log("    已打开下载页：%s" % u)
            try:
                webbrowser.open(u)
            except Exception:
                pass

        ttk.Button(bar, text="我放好了，重新检测", command=recheck).pack(side="right", padx=4)
        ttk.Button(bar, text="备用下载页",
                   command=lambda: open_page(info.get("page2", ""))).pack(side="right", padx=4)
        ttk.Button(bar, text="打开下载页",
                   command=lambda: open_page(info.get("page", ""))).pack(side="right", padx=4)

        if on_use_m4a:
            def use_m4a():
                self._help_shown = False
                try:
                    top.destroy()
                except Exception:
                    pass
                self.log("    已切到 M4A 原始音轨直存，跳过全部组件依赖")
                try:
                    on_use_m4a()
                except Exception as exc:
                    self.log("    切换没完成：%s" % str(exc)[:100])
            ttk.Button(bar, text="改用零下载格式（M4A）",
                       command=use_m4a).pack(side="left", padx=4)
        self._sync_grab()

    def show_naming(self, picker, cand, on_done=None):
        """确认稿源后弹的二级窗口：是否改名 + 格式下拉，候选窗仍留在后面。

        IME 安全设计（这是中文输入法能不能用的关键）：
          · 不用 textvariable + trace_add("write")：微软拼音/搜狗在预编辑期
            每敲一个字母/拼音都会触发 trace，回调里再动控件就会打断组字
          · 不用 validate / validatecommand：同样会逐字符回调吞掉 composition
          · 绝不 config(state=...)：disabled↔normal 切换会重置 IME 组合与焦点
          · 输入框用原生 tk.Entry 而非 ttk.Entry
          · 预览只在 <KeyRelease>、勾选变化、格式变化时更新一个 Label，
            不碰输入框状态、不抢焦点
        """
        manual = self.gets("must_author") or self.gets("opt_author")
        # 先补全歌名，再推断作者：残缺歌名会把歌名片段误判成作者
        # （「斯内西的」→「Track Mack」被当成歌手）
        song_full, filled = guess_song_name(cand, self.song)
        if filled:
            self.log("    歌名已从稿源标题补全：%s → %s" % (self.song, song_full))
        author, source, ranked = guess_artist(cand, song_full, manual, self.cands)
        state = {"author": author, "song": song_full}
        # 作者交叉核验结果（只在没填必选作者时才有）
        evidence = {"ev": getattr(self, "author_evidence", None) if not manual else None}
        touched = {"author": False}

        def default_name():
            return "%s - %s" % (state["author"], state["song"])

        self.log("    识别作者：%s（%s）｜候选 %d 个" % (author, source, len(ranked)))

        if not self._win_claim("naming"):
            return
        top = tk.Toplevel(picker)
        self._win_reg("naming", top)
        top.title("命名与格式 · 作者可改")
        top.geometry("740x600+290+130")
        top.transient(picker)
        f = ttk.Frame(top, padding=18)
        f.pack(fill="both", expand=True)
        ttk.Label(f, text="已选：%s  《%s》" % (cand["bvid"],
                  clean_title(cand["title"])[:34]), foreground="#555").pack(anchor="w")

        use_default = tk.BooleanVar(value=True)
        # 默认格式 = 上一次选的格式（只记这一项，不记歌名/关键词/作者/命名）
        valid_fmts = list(FORMATS.keys())
        last_fmt = FS.load(valid_fmts, FB.app_dir(), out_dir(), self.log)
        fmt = tk.StringVar(value=last_fmt)
        preview = tk.StringVar()
        hint = tk.StringVar()
        fnote = tk.StringVar()
        state_hint = tk.StringVar()
        warn_hint = tk.StringVar()
        ev_hint = tk.StringVar()

        def remember(f_):
            """换格式立刻写回：哪怕这次取消下载，下次新歌也默认这个格式。"""
            FS.save(f_, valid_fmts, FB.app_dir(), out_dir())

        def sync_name_entry():
            """勾了「不改名」时，让名字框始终跟着当前作者走。

            之前只改 Label 不碰 entry，于是作者被改成/推断成周林枫后，
            名字框还留着上一次的「最近超火 - 阿嬷」，而下面保存预览已是
            「周林枫 - 阿嬷.wav」—— 两行打架，很骗人。
            IME 安全仍保住：只在名字框**没有焦点**时改内容（用户没在它里面组字），
            只 delete/insert 文本，绝不改 state、不抢焦点、不用 trace/validate。
            """
            if not use_default.get() or not entry.winfo_exists():
                return
            try:
                if str(entry.focus_get()) == str(entry):
                    return          # 正在这个框里输入中文，别打断
            except Exception:
                pass
            want = default_name()
            if entry.get() != want:
                entry.delete(0, "end")
                entry.insert(0, want)

        def refresh(*_):
            """改 Label + 同步名字框文本；不碰 state、不抢焦点。"""
            # 作者框是唯一事实来源：只读对齐一次，防止某个 KeyRelease 事件
            # 在特定窗口管理器下丢失，导致名字框/预览还停在旧作者
            if use_default.get():
                try:
                    cur = aentry.get().strip()
                    if cur:
                        state["author"] = cur
                except Exception:
                    pass
            n = default_name() if use_default.get() else entry.get().strip()
            f_ = fmt.get()
            ext = FORMATS.get(f_, FORMATS[DEFAULT_FORMAT])[0]
            preview.set("保存到：%s" % (out_dir() / ("%s.%s" %
                                                   (safe_name(n) or "未命名", ext))))
            fnote.set(FORMAT_NOTE.get(f_, ""))
            state_hint.set(
                ("已沿用上次格式：%s；换别的会记住，下首歌默认用它" % last_fmt)
                if f_ == last_fmt else
                ("格式已改为 %s，已存档，下首歌默认用它" % f_))
            # 置信度跟候选下拉用同一口径，避免出现「96%」和「58%」两个打架的数
            conf = next((cf for nm, cf, _ in cur_ranked if AP._same(nm, state["author"])), None)
            why = ("智能推断（置信度 %d%%）" % conf) if conf is not None else source
            hint.set("已识别作者：%s（%s）；可在下面直接改或选候选" % (state["author"], why)
                     if use_default.get() else "当前使用自定义名，可直接用中文输入法输入")
            suspect = not AR.valid_artist(state["author"], state["song"])[0]
            warn_hint.set("⚠ 作者没确认好（当前：%s），请手填或从上方候选下拉挑一个，"
                          "别直接用「歌名 - 歌名」这种名字" % state["author"]
                          if suspect else "")
            sync_name_entry()

        def on_format_change(_e=None):
            f_ = fmt.get()
            remember(f_)
            self.log("    格式已改为 %s（已存档，下首歌默认用它）" % f_)
            refresh()
        # 作者：可编辑输入框（IME 安全）+ 智能推断出来的候选下拉
        arow = ttk.Frame(f)
        arow.pack(fill="x", pady=(12, 0))
        ttk.Label(arow, text="作者").pack(side="left")
        aentry = tk.Entry(arow, width=26, font=self.ui, relief="solid", bd=1)
        aentry.insert(0, author)
        aentry.pack(side="left", padx=8, ipady=3)

        # 下拉只留"能当作者"的名字： versions/文案词、歌名片段、
        # 全大写拼音串全部不准出现（用户点名的"完整歌词版""拼音全大写"）
        cur_ranked = [r for r in ranked if AR.valid_artist(r[0], state["song"])[0]]
        ranked = cur_ranked

        def combo_texts():
            return ["%s  (%d%%)" % (nm, cf) for nm, cf, _ in cur_ranked]

        def combo_index_of(name):
            for i, (nm, _cf, _w) in enumerate(cur_ranked):
                if AR.same(nm, name):
                    return i
            return -1

        def set_author(name, from_combo=False):
            """★ 唯一事实来源：作者框 / 下拉选中项 / state / 名字框 / 预览
            一次对齐。之前 apply_evidence 改 state、acb.current(0) 又是另一套，
            才出现"下滑栏选的词跟前面标识的名字完全不一样"。"""
            ok, _why = AR.valid_artist(name, state["song"])
            if not ok:
                return False
            state["author"] = name
            touched["author"] = True
            try:
                if aentry.winfo_exists():
                    aentry.delete(0, "end")
                    aentry.insert(0, name)
            except Exception:
                pass
            idx = combo_index_of(name)
            if idx < 0:
                # 外部资料补的名字：插到下拉首位，保证"选中的就是显示的"
                cur_ranked.insert(0, (name, 90, "资料交叉核验"))
                try:
                    acb["values"] = combo_texts()
                except Exception:
                    pass
                idx = 0
            try:
                acb.current(idx)
            except Exception:
                pass
            refresh()
            return True

        def on_author_key(_e):
            touched["author"] = True
            state["author"] = aentry.get().strip() or "未知作者"
            refresh()
        aentry.bind("<KeyRelease>", on_author_key)
        # 兜底：某些窗口管理器下 KeyRelease 可能丢失；离开作者框时再对齐一次。
        # 组字已结束才触发，只读作者框 + 改 Label/名字框文本，不碰 state 与焦点。
        aentry.bind("<FocusOut>", lambda _e: refresh())
        acb = ttk.Combobox(arow, values=["%s  (%d%%)" % (nm, cf) for nm, cf, _ in cur_ranked],
                           width=24, state="readonly")
        if cur_ranked:
            acb.current(0)
        acb.pack(side="left", padx=6)

        def pick_author(_e=None):
            i = acb.current()
            if 0 <= i < len(cur_ranked):
                set_author(cur_ranked[i][0], from_combo=True)
        acb.bind("<<ComboboxSelected>>", pick_author)
        ttk.Label(f, text="↑ 智能推断 + 资料交叉核验，不放心就自己改 / 从候选里挑",
                  foreground="#888").pack(anchor="w")

        ttk.Checkbutton(f, text="不改名，使用默认「作者 - 歌名」",
                        variable=use_default, command=refresh).pack(anchor="w", pady=(10, 4))
        entry = tk.Entry(f, width=48, font=self.ui, relief="solid", bd=1)
        entry.insert(0, default_name())
        entry.pack(fill="x", pady=4, ipady=5)

        def on_name_key(_e):
            """在名字框里补字（比如把「斯内西的」补成「Track麦克」），
            即使忘了取消「不改名」的勾也照样生效：发现内容与默认名不同
            就自动解勾。只读 entry、只改 BooleanVar 与 Label，
            不写 entry、不改 state、不抢焦点，IME 组字不受影响。
            """
            if use_default.get() and entry.get().strip() != default_name():
                use_default.set(False)
            refresh()
        # KeyRelease 只在按键抬起后触发，不干预 IME 预编辑组合过程
        entry.bind("<KeyRelease>", on_name_key)
        # 兜底：某些窗口管理器下 KeyRelease 可能丢失；离开名字框时再判一次。
        # 回调里先解勾再 refresh，避免 sync_name_entry 把用户补的字冲掉。
        entry.bind("<FocusOut>", on_name_key)
        ttk.Label(f, textvariable=hint, foreground="#888").pack(anchor="w")
        ttk.Label(f, textvariable=warn_hint, foreground="#c30",
                  wraplength=690).pack(anchor="w", pady=(2, 0))
        ev_label = ttk.Label(f, textvariable=ev_hint, foreground="#888",
                             wraplength=690)
        ev_label.pack(anchor="w", pady=(2, 0))

        def apply_evidence(ev):
            """四路证据落地：抬置信度 / 补默认作者 / 冲突时把两边摆进候选。

            只动 Label、Combobox 的 values 与作者框文本（且仅在未手动改、
            仍勾着默认命名时），不改 entry 的 state、不抢焦点、不弹新窗，
            IME 组字不受影响。证据晚到也能调用一次刷新。
            """
            evidence["ev"] = ev
            if not ev:
                return
            ext = ev.get("external", "") or ""
            cons = ev.get("consensus", "") or ""
            conflict, verified = ev.get("conflict", False), ev.get("verified", False)
            # 脏词（完整歌词版 / 拼音全大写 / 歌名片段）在这里统一拦掉
            merged = list(cur_ranked)
            for nm, sc, ss in (ev.get("votes") or [])[:4]:
                if AR.valid_artist(nm, state["song"])[0] and not any(
                        AR.same(nm, x[0]) for x in merged):
                    merged.append((nm, max(30, min(95, int(45 + sc * 8))),
                                   "资料:" + "/".join(ss)))
            if conflict and ext and AR.valid_artist(ext, state["song"])[0]:
                merged.sort(key=lambda x: 0 if AR.same(x[0], ext) else 1)
            elif verified and cons and AR.valid_artist(cons, state["song"])[0]:
                merged.sort(key=lambda x: 0 if AR.same(x[0], cons) else 1)
            cur_ranked[:] = merged[:8]
            try:
                acb["values"] = combo_texts()
                # 下拉选中项始终对齐当前作者框，不再无脑 current(0)
                j = combo_index_of(state["author"])
                acb.current(j if j >= 0 else 0)
            except Exception:
                pass
            if not manual and not touched["author"] and use_default.get():
                weak = (state["author"] in ("未知作者", "") or
                        AI._song_conflict(state["author"], state["song"]))
                pick = cons if (verified and cons) else (ext if (ext and weak and not conflict) else "")
                if pick and not AR.same(pick, state["author"]):
                    set_author(pick)   # 统一改 state + 作者框 + 下拉 + 预览
            if verified:
                ev_hint.set("✓ 已交叉核对：正式发行资料与 B站站内多数一致（%s）" % (ext or cons))
                color = "#0a6"
            elif conflict:
                ev_hint.set("⚠ 资料打架：外部「%s」 / 站内「%s」，候选里两边都列了，请挑一个"
                            % (ext, ev.get("internal", "")))
                color = "#c30"
            elif ext:
                ev_hint.set("ℹ 外部资料补上作者「%s」（站内没推出来），本次默认用它，仍可改" % ext)
                color = "#a60"
            else:
                ev_hint.set("ℹ 外部资料这次没查到，沿用站内推断，可手填核对")
                color = "#888"
            try:
                ev_label.config(foreground=color)
            except Exception:
                pass
            refresh()

        self._evidence_cb = apply_evidence
        if evidence["ev"]:
            apply_evidence(evidence["ev"])
        else:
            refresh()

        row = ttk.Frame(f)
        row.pack(fill="x", pady=14)
        ttk.Label(row, text="输出格式").pack(side="left")
        cb = ttk.Combobox(row, textvariable=fmt, values=valid_fmts,
                          width=12, state="readonly")
        cb.pack(side="left", padx=12)
        cb.bind("<<ComboboxSelected>>", on_format_change)
        ttk.Label(row, text="共 %d 种（前 6 种零下载）" % len(valid_fmts),
                  foreground="#888").pack(side="left")
        ttk.Label(f, textvariable=state_hint, foreground="#a60").pack(anchor="w", pady=(4, 0))
        ttk.Label(f, textvariable=fnote, foreground="#888").pack(anchor="w", pady=(6, 8))
        ttk.Label(f, textvariable=preview, foreground="#0a6",
                  wraplength=690).pack(anchor="w", fill="x")

        fired = [False]
        started = [False]
        alive = [True]
        try:
            top.bind("<Destroy>", lambda _e: alive.__setitem__(0, False), add="+")
        except Exception:
            pass

        def naming_alive():
            """命名窗还在、且是这次的那个窗口，回调迟到时用它挡住陈旧操作。"""
            try:
                return alive[0] and top.winfo_exists()
            except Exception:
                return False

        def done_once():
            if fired[0]:
                return
            fired[0] = True
            if on_done:
                on_done()

        def on_naming_close():
            """打叉/取消 = 点错稿源了，回到候选窗重选，绝不推进批次。

            之前这里直接 done_once() 推进下一首：旧候选窗被留着、被新窗盖住，
            又回不去重选。现在明确分成两条路：
              命名窗「取消/打叉」 → 回到候选窗，可重选或点「跳过这首」
              候选窗「跳过这首/取消」 → 才推进下一首
            """
            if self._evidence_cb is apply_evidence:
                self._evidence_cb = None
            alive[0] = False
            top.destroy()
            self._batch_busy = False
            reset = getattr(picker, "_reset_confirm", None)
            if reset:
                try: reset()
                except Exception: pass
            try:
                if picker.winfo_exists():
                    picker.deiconify()
                    picker.lift()
                    self._sync_grab()
                    self.log("    已取消命名，回到候选窗：可重新选一条再确认，"
                             "或点「跳过这首」进入下一首")
                    self.set_status("已取消命名，候选窗可重新选")
            except Exception:
                pass
        top.protocol("WM_DELETE_WINDOW", on_naming_close)

        bar = ttk.Frame(f)
        bar.pack(fill="x", pady=(16, 0))
        ttk.Button(bar, text="取消（回候选窗重选）",
                   command=on_naming_close).pack(side="right", padx=4)

        def start(n, f_):
            """启动一次下载。零下载组直走；外部编码器组要本机已有 FF。

            两道行为守卫：
              · 命名窗已经取消/关掉时（安装窗的 on_done/on_cancel 迟到），
                不销毁候选窗、不偷偷下载 —— 之前这会造成"取消后界面失效"
              · 快速连点「开始下载」或安装回调重复到达，只认第一次
            """
            if not naming_alive():
                self.log("    这次命名已取消，忽略迟到的下载回调")
                return False
            if started[0]:
                return False
            started[0] = True
            remember(f_)
            ff = self.ffmpeg_path or FB.find_ffmpeg() or ""
            if ff and not os.path.isfile(ff):
                self.ffmpeg_path = ""
                ff = ""
            if needs_ffmpeg(f_) and not ff:
                started[0] = False
                return False
            if self._evidence_cb is apply_evidence:
                self._evidence_cb = None
            self._stop_preview()
            top.destroy()
            picker.destroy()
            self._sync_grab()   # 别让 grab 留在刚销毁的窗口上
            self.cancel_dl = threading.Event()
            self._dl_active = True
            self._batch_busy = True
            self._batch_item_t0 = _time.time()
            dest = out_dir()
            self.set_status("↓ 下载 / 转码中… 完成后会告诉你完整路径", "busy")
            def w():
                try:
                    p = download_audio(cand, n, f_, self.log, ff, self.cancel_dl,
                                       prog=self.dl_meter.update_prog)
                    mb = p.stat().st_size / 1048576.0
                    # 转得快也要给个明确的"装完了、装哪了"，别让人猜
                    self.log("    ✓ 已完成：%s" % p.name)
                    self.log("    ✓ 文件已保存到：%s" % p)
                    self.log("    ✓ 大小 %.1f MB｜点主界面「打开下载文件夹」可直接查看" % mb)
                    self.set_status("✓ 已完成 %s（%.1f MB）→ %s" % (p.name, mb, dest))
                    self._batch_mark("完成", p.name)
                except Exception as exc:
                    self.log("    [下载失败] %s：%s" % (type(exc).__name__, str(exc)[:200]))
                    self.set_status("这首下载失败，已记入存档；批次继续下一首｜%s" % dest, "err")
                    self._batch_mark("失败")
                finally:
                    self._dl_active = False
                    self._batch_busy = False
                    done_once()      # 批量：这首下载/转码结束，弹下一首
            threading.Thread(target=w, daemon=True).start()
            return True

        def go():
            if not naming_alive():
                return
            n = default_name() if use_default.get() else entry.get().strip()
            if not n:
                messagebox.showwarning("名字为空", "填个名字或勾回默认命名", parent=top)
                return
            f_ = fmt.get()
            # 前 6 种零下载格式：都不检查 ffmpeg，不触发任何下载
            if not needs_ffmpeg(f_):
                start(n, f_)
                return
            ff = self.ffmpeg_path or FB.find_ffmpeg()
            # 组件目录被挪走/删掉时，路径还记着但文件已不在 → 当缺组件处理，
            # 不要拿一个失效路径去下载（那只会报一段英文堆栈）
            if ff and not os.path.isfile(ff):
                self.ffmpeg_path = ""
                ff = ""
            if ff:
                self.ffmpeg_path = ff
                start(n, f_)
                return
            # 缺组件：弹「正在安装 / 更新组件」进度窗，写清楚正在下载什么；
            # 装好后自动继续这次下载，取消/装不上则退回 M4A 原始音轨。
            self.log("    %s 需要转码组件，正在按需装进程序目录" % f_)
            def _after_install(path):
                # 命名窗已取消时连全局组件路径都别记，避免污染下一次下载
                if not naming_alive():
                    self.log("    这次命名已取消，忽略迟到的组件就绪回调")
                    return
                self.ffmpeg_path = path
                start(n, f_)
            def _fallback():
                """取消安装 / 装不上 = 真取消，只把格式退回 M4A 并提示。

                之前这里无条件 start(n,"M4A")，点「取消」反而开始下载；
                若命名窗此时已关，还会连带把候选窗销毁 —— 就是"确认取消
                时界面失效"的根因。现在决定权还给用户。
                """
                if not naming_alive():
                    return
                fmt.set("M4A")
                remember("M4A")
                refresh()
                state_hint.set("已取消组件安装：格式改为 M4A，点「开始下载」继续")
                self.log("    已取消组件安装，格式退回 M4A；要下载请再点「开始下载」")
                self.set_status("已取消组件安装｜格式改为 M4A，可点开始下载", "warn")
            IU.show_installer(self, "ffmpeg", on_done=_after_install,
                              on_cancel=_fallback)
        ttk.Button(bar, text="开始下载", command=go).pack(side="right", padx=4)
        refresh()
        self._sync_grab()
