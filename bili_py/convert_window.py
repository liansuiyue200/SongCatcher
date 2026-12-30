#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""convert_window.py · 按钮 5/6/7 共用的「体验级」转换窗口。

三个按钮只换标题、可选格式、源文件类型，交互规格完全一致：
  · 选文件（可多选，按队列逐个转，状态写 [i/n]）
  · 格式下拉沿用「上次选的格式」存档；换一次立刻写回
  · 进度条 + 阶段文字 + 中文日志（只报进度/结果/失败，不刷技术说明）
  · 取消 = 真取消：terminate 进程、删临时文件，已完成的保留
  · 完成给完整绝对路径 + 大小 + 「打开目录」按钮
  · 关窗 = 先取消再销毁；后台迟到回调一律不碰已销毁控件
  · 字体显式构造、字号加大、状态行内容去重（不闪屏、不打断中文输入法）
"""
import os
import threading
import tkinter as tk
from tkinter import ttk, filedialog, font as tkfont

import convert_core as CC
import format_state as FS
import ffmpeg_bootstrap as FB
import install_ui as IU
import naming as NM
import version as _V
from ui import (pick_ui_font, pick_ui_font_bold, bounded_log_append,
                scrollable_frame,
BoundedUIQueue, tone_state, lock_controls, button_state, fit_to_screen)

KIND_TITLE = {
    "audio": "转音频格式",
    "video": "转视频格式",
    "v2a":   "视频转音频",
}
KIND_TIP = {
    "audio": "选本地音频文件 → 选目标格式 → 开始转换。前 6 种格式零下载组件。",
    "video": "选本地视频文件 → 选目标容器 → 开始转换。优先无损重封装，不行再兼容重编码。",
    "v2a":   "选本地视频文件 → 抽出音轨存成音频。WAV 等 PCM 容器零下载，M4A 无损抽轨。",
}


class ConvertWindow:
    def __init__(self, root, kind, home_cb=None, preset=None):
        self.root, self.kind, self.home_cb = root, kind, home_cb
        self.ui = pick_ui_font(root)
        self.ui_bold = pick_ui_font_bold(root)
        self.files = []
        self.busy = False
        self.cancel = threading.Event()
        self.fired = [False]
        self._resume_intent = None   # 因缺组件被拦下的转换（格式, kind），装完自动续
        self._status = ""
        root.title("%s · BiliWav " % KIND_TITLE[kind] + _V.APP_VERSION)
        root.geometry("900x700+180+40")
        root.minsize(780, 600)
        _inner = scrollable_frame(root)
        f = ttk.Frame(_inner, padding=16)
        f.pack(fill="both", expand=True)
        ttk.Label(f, text=KIND_TITLE[kind], font=self.ui_bold).pack(anchor="w")
        ttk.Label(f, text=KIND_TIP[kind], foreground="#777",
                  wraplength=850, font=self.ui).pack(anchor="w", pady=(2, 8))

        pick = ttk.LabelFrame(f, padding=12, text=" 源文件 ")
        pick.pack(fill="x")
        self.fvar = tk.StringVar(value="（还没选文件）")
        ttk.Label(pick, textvariable=self.fvar, foreground="#555",
                  wraplength=780, font=self.ui).pack(anchor="w")
        pb = ttk.Frame(pick)
        pb.pack(fill="x", pady=(8, 0))
        self.btn_choose = ttk.Button(pb, text="选文件（可多选）", command=self.choose)
        self.btn_choose.pack(side="left")
        self.btn_clear = ttk.Button(pb, text="清空", command=self.clear)
        self.btn_clear.pack(side="left", padx=6)
        ttk.Label(pb, text="输出目录：%s" % NM.out_dir("转换"),
                  foreground="#888", wraplength=520, font=self.ui).pack(side="left", padx=12)

        fmtf = ttk.LabelFrame(f, padding=12, text=" 目标格式 ")
        fmtf.pack(fill="x", pady=(10, 0))
        self.valid = CC.formats_of(kind)
        self.fmt = tk.StringVar()
        row = ttk.Frame(fmtf)
        row.pack(fill="x")
        self.cb = ttk.Combobox(row, textvariable=self.fmt, values=self.valid,
                               width=12, state="readonly", font=self.ui)
        self.cb.pack(side="left")
        self.cb.bind("<<ComboboxSelected>>", self.on_fmt)
        self.fnote = tk.StringVar()
        ttk.Label(row, textvariable=self.fnote, foreground="#888",
                  wraplength=600, font=self.ui).pack(side="left", padx=10)
        last = FS.load(self.valid, FB.app_dir(), NM.out_dir("转换"), lambda s: None,
                       kind=self.kind)   # 三种转换窗各自记各自的格式，互不串台
        self.fmt.set(last if last in self.valid else self.valid[0])
        self.on_fmt()

        self.stage = tk.StringVar(value="就绪 · 选好文件与格式后点「开始转换」")
        self._status = self.stage.get()   # 首帧就参与去重，避免启动时无谓重绘
        self._tone = [self.stage.get(), "#0a6"]   # 首帧就参与去重，不做无谓重绘
        self.stage_lab = ttk.Label(f, textvariable=self.stage, foreground="#0a6",
                                   wraplength=850, font=self.ui)
        self.stage_lab.pack(anchor="w", pady=(12, 2))
        self.pbar = ttk.Progressbar(f, orient="horizontal", mode="determinate",
                                    maximum=1000, length=840)
        self.pbar.pack(fill="x")
        self.pct = tk.StringVar(value="")
        ttk.Label(f, textvariable=self.pct, foreground="#a60", font=self.ui).pack(anchor="e")

        self.box = tk.Text(f, height=9, wrap="word", font=self.ui,
                           spacing1=3, spacing3=3, padx=8, pady=6,
                           relief="solid", bd=1)
        self.box.pack(fill="both", expand=True, pady=(8, 8))
        self.box.configure(state="disabled")

        bar = ttk.Frame(_inner._sf_host)
        bar.pack(side="bottom", fill="x", before=_inner._sf_canvas)   # 操作栏钉在滚动区外：缩窗后按钮永远可见
        ttk.Separator(_inner._sf_host).pack(side="bottom", fill="x", before=_inner._sf_canvas)
        self.go = ttk.Button(bar, text="开始转换", command=self.start)
        self.go.pack(side="left")
        self.btn_cancel = ttk.Button(bar, text="取消", command=self.on_cancel)
        self.btn_cancel.pack(side="left", padx=6)
        self.btn_install = ttk.Button(bar, text="装转码组件", command=self.install_component)
        self.btn_install.pack(side="left", padx=6)
        self.btn_out = ttk.Button(bar, text="打开目录", command=self.open_out)
        self.btn_out.pack(side="left", padx=6)

        if home_cb:
            ttk.Button(bar, text="主界面", command=home_cb).pack(side="right", padx=6)
        ttk.Button(bar, text="关闭", command=self.close).pack(side="right", padx=6)
        root.protocol("WM_DELETE_WINDOW", self.close)
        self.uiq = BoundedUIQueue()
        self._pump_uiq()
        # 小屏适配：位置/尺寸钳进屏幕（写死的 +180+40 在小屏会把下缘顶出屏）
        fit_to_screen(root)
        self.say("输出目录：%s" % NM.out_dir("转换"))
        self.say("提示：%s" % CC.summary())
        # 跨模块带文件跳转：下载窗「转成其他格式」直接把成品带进来
        self._apply_preset(preset)

    # ---------- 预置文件（跨模块带文件跳转） ----------
    def _apply_preset(self, files):
        """把外部（下载模块）带来的文件直接填进转换队列，免再手工选一遍。"""
        try:
            ok = [str(x) for x in (files or []) if x and os.path.isfile(str(x))]
        except Exception:
            ok = []
        if not ok:
            return
        self.files = ok
        self.fvar.set("已选 %d 个：%s%s"
                      % (len(ok), "；".join(os.path.basename(x) for x in ok[:4]),
                         " …" if len(ok) > 4 else ""))
        self.set_stage("✓ 已带入 %d 个刚下载的文件，格式 %s，点「开始转换」即可"
                       % (len(ok), self.fmt.get()))
        self.say("已自动带入 %d 个文件（来自下载模块）：%s"
                 % (len(ok), "；".join(os.path.basename(x) for x in ok[:3])))

    # ---------- 体验基础 ----------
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
        """内容+色调双去重：相同文本不重绘，成功/失败/进行中颜色分明。"""
        if not self.alive():
            return
        self._status = str(s)      # 兼容旧断言与 _last_line 去重口径
        tone_state(self.stage_lab, self.stage, s, tone, self._tone)

    def lock(self, busy):
        """忙时锁住会改任务状态的控件；只留「取消 / 打开目录 / 主界面 / 关闭」。"""
        lock_controls(busy, self.btn_choose, self.btn_clear, self.cb,
                      self.btn_install)
        button_state(self.go, not busy)

    def say(self, s):
        # 连续相同的行只记一次（连点按钮不会把日志刷成一片同样的话）
        if str(s) == getattr(self, "_last_line", None):
            return
        self._last_line = str(s)
        def ui():
            try:
                bounded_log_append(self.box, s)
            except Exception:
                pass
        if threading.current_thread() is threading.main_thread():
            ui()
        else:
            self.post(ui)

    def set_prog(self, r):
        def ui():
            if not self.alive():
                return
            rr = min(1.0, max(0.0, r))   # 不能给闭包变量 r 赋值，否则读 r 时未绑定
            self.pbar["value"] = int(rr * 1000)
            self.pct.set("%.0f%%" % (rr * 100) if 0 < rr < 1 else
                         ("完成 100%" if rr >= 1 else ""))
        self.post(ui)

    def on_fmt(self, _e=None):
        f = self.fmt.get()
        if not f or self.busy:
            return              # 转换进行中不写存档，免得下首歌默认格式被改
        FS.save(f, self.valid, FB.app_dir(), NM.out_dir("转换"), kind=self.kind)
        if f in CC.VIDEO_FORMATS:
            self.fnote.set("视频容器 · 需本机 ffmpeg.exe（缺了可点「装转码组件」）")
        elif __import__("config").local_pcm_ext(f):
            self.fnote.set("零下载：本地系统解码 + 标准库写容器头")
        elif f == "M4A":
            self.fnote.set("原始音轨：源文件已是 M4A 就无损复制；否则用本机 ffmpeg 抽轨")
        else:
            self.fnote.set("需本机 ffmpeg.exe 编码（缺了可点「装转码组件」）")

    # ---------- 选文件 ----------
    def choose(self):
        if self.busy:
            return              # 忙时别换队列，进度分母与界面会对不上
        exts = sorted(CC.accept_exts(self.kind))
        types = [("支持的媒体文件", " ".join("*" + e for e in exts)),
                 ("所有文件", "*.*")]
        # 默认落在下载目录：刚下载的成品就在这儿，不用每次从别的目录翻找
        _od = NM.out_dir()
        fs = filedialog.askopenfilenames(title="选文件（可多选）",
                                        filetypes=types, parent=self.root,
                                        initialdir=str(_od) if _od.is_dir() else None)
        if not fs:
            return
        self.files = [str(x) for x in fs]
        self.fvar.set("已选 %d 个：%s%s"
                      % (len(fs), "；".join(os.path.basename(x) for x in self.files[:4]),
                         " …" if len(self.files) > 4 else ""))
        self.set_stage("已选 %d 个文件，格式 %s，点「开始转换」" % (len(fs), self.fmt.get()))
        self.say("已选 %d 个文件" % len(fs))

    def clear(self):
        if self.busy:
            return
        self.files = []
        self.fvar.set("（还没选文件）")
        self.set_stage("已清空")

    # ---------- 转换 ----------
    def start(self):
        if self.busy or self.fired[0]:
            return
        self.fired[0] = True
        if not self.files:
            self.fired[0] = False
            self.set_stage("先点「选文件（可多选）」挑一个文件")
            return
        fmt, kind = self.fmt.get(), self.kind
        ff = FB.find_ffmpeg() or ""
        need = any(CC.needs_component(kind, fmt, __import__("pathlib").Path(p))
                   for p in self.files)
        if need and (not ff or not os.path.isfile(ff)):
            self.fired[0] = False
            # 记住这次转换意图：装完组件自动续起，不用人再点一遍
            self._resume_intent = (fmt, kind)
            self.set_stage("这个格式需要转码组件：点「装转码组件」，装完自动继续转换")
            self.say("缺转码组件：可点「装转码组件」（装完自动继续），或改选 WAV / AIFF / AIFC / AU / PCM / 同源 M4A")
            return
        self._resume_intent = None   # 组件齐了，清除遗留的续转意图
        self.busy = True
        self.cancel = threading.Event()
        self.lock(True)          # 忙时锁住改格式/清空/选文件/装组件，避免状态错乱
        self.pbar["value"] = 0
        self.pct.set("")
        self.set_stage("开始转换…", "busy")
        self.say("─" * 44)
        self.say("开始：%d 个文件 → %s" % (len(self.files), fmt))

        def work():
            n, done, fail = len(self.files), 0, 0
            for i, p in enumerate(self.files, 1):
                if self.cancel.is_set():
                    break
                name = os.path.basename(p)
                self.post(lambda i=i, name=name: self.set_stage(
                    "[%d/%d] 正在转换：%s" % (i, n, name), "busy"))
                def prog(r, i=i, n=n):
                    self.set_prog((i - 1 + r) / n)
                try:
                    out, why = CC.convert_one(p, fmt, kind, self.say,
                                              self.cancel, ff, prog)
                    done += 1
                    mb = out.stat().st_size / 1048576.0
                    self.post(lambda out=out, mb=mb, why=why: (
                        self.say("✓ 已完成：%s" % out.name),
                        self.say("✓ 文件已保存到：%s" % out),
                        self.say("✓ 大小 %.1f MB｜%s" % (mb, why))))
                except Exception as exc:
                    fail += 1
                    self.post(lambda name=name, e=exc: self.say(
                        "✗ %s 没转成：%s" % (name, str(e)[:400])))
            def finish():
                if not self.alive():
                    return          # 关窗后回调迟到：不碰旧控件
                self.busy = False
                self.fired[0] = False
                self.lock(False)
                # 进度按"实际完成 / 总数"给，部分成功不再假装 100%
                done_ratio = (done / float(n)) if n else 0.0
                self.set_prog(done_ratio if done_ratio else 0.0)
                if self.cancel.is_set():
                    self.set_stage("已取消｜已完成 %d 个，点「打开目录」查看" % done, "warn")
                    self.say("已取消，已完成的文件保留在输出目录")
                elif fail:
                    # 失败不再打绿色 ✓：全失败红、部分失败橙
                    self.set_stage("转换结束：成功 %d / 失败 %d｜输出 %s"
                                   % (done, fail, NM.out_dir("转换")),
                                   "err" if done == 0 else "warn")
                    self.say("全部结束：成功 %d、失败 %d；输出目录 %s"
                             % (done, fail, NM.out_dir("转换")))
                else:
                    self.set_stage("✓ 转换结束：成功 %d / 失败 0｜输出 %s"
                                   % (done, NM.out_dir("转换")), "ok")
                    self.say("全部结束：成功 %d、失败 0；输出目录 %s"
                             % (done, NM.out_dir("转换")))
            self.post(finish)
        threading.Thread(target=work, daemon=True).start()

    def on_cancel(self):
        if not self.busy:
            self.set_stage("当前没有正在进行的转换")
            return
        self.cancel.set()
        self.set_stage("正在取消…会停掉转码进程并删掉没转完的临时文件")
        self.say("已请求取消")

    def install_component(self):
        """复用按需安装窗：写明在装什么、进度、可换源/取消，装完回本窗口。

        若此前因缺组件拦下过转换（_resume_intent 有值），装完自动把
        刚才那次转换续起来——不用人再点一遍「开始转换」。
        """
        def _after_install():
            self.post(lambda: (
                self.set_stage("✓ 组件就绪，正在继续刚才的转换…"),
                self.say("转码组件已放进程序目录，整目录拷走即可携带"),
                self.start()))
        IU.show_installer(self, "ffmpeg",
                          on_done=lambda _p: (
                              _after_install() if getattr(self, "_resume_intent", None)
                              else self.post(lambda: (
                                  self.set_stage("✓ 组件就绪，可以点「开始转换」了"),
                                  self.say("转码组件已放进程序目录，整目录拷走即可携带")))),
                          on_cancel=lambda: self.post(lambda: self.set_stage(
                              "已取消安装；可改用零下载格式继续")))

    # ---------- 安装窗 / 主界面 需要的宿主接口 ----------
    @property
    def ui_bold_font(self):
        return self.ui_bold

    def log(self, s):
        self.say(s)

    def _win_claim(self, key):
        w = getattr(self, "_inst_win", None)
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

    def open_out(self):
        try:
            os.startfile(str(NM.out_dir()))
        except Exception:
            try:
                import subprocess
                subprocess.Popen(["xdg-open", str(NM.out_dir())])
            except Exception:
                self.set_stage("输出目录：%s" % NM.out_dir())

    def close(self):
        """关窗 = 先取消再销毁；不留 grab、不留孤窗。"""
        self.cancel.set()
        self.fired[0] = False   # 关了就别让防重标志留在"已触发"状态
        self.busy = False
        try:
            self.root.destroy()
        except Exception:
            pass
