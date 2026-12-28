#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""ui.py · Tk 交互底层：滚轮归一、中文字体挑选。

滚轮只绑列表与其滚动条，Linux Button-4/5 与 Windows MouseWheel 统一 3 行。
"""
import os
import sys
import time
import queue
import tkinter as tk
from tkinter import ttk
from tkinter import font as tkfont

# ====================== 界面 ======================
def bind_wheel(widget, target):
    """跨平台滚轮绑定：只作用于 widget 本身，绝不 bind_all 抢输入框。

    覆盖 tkinter 滚轮三大坑：
      · Windows/mac 是 <MouseWheel>（delta=±120 / ±1），Linux/X11 是
        <Button-4>/<Button-5> —— 只绑 MouseWheel 会在 Linux 完全不触发
      · widget 级绑定会先于 ttk::treeview 的 class 默认滚轮绑定执行，
        不 return "break" 就会「自己滚一次 + 默认再滚一次」双滚/跳行
      · bind_all 或绑到 Toplevel 会让别的控件（输入框、下拉）滚轮也去滚列表
    这里绑在列表与滚动条两个 widget 上，归一成约 3 行/格，并 return "break"。
    """
    def on_mousewheel(e):
        d = getattr(e, "delta", 0)
        if abs(d) <= 1:              # macOS：1 单位/格
            steps = -3 if d > 0 else 3
        else:                        # Windows：120 单位/格
            n = max(1, int(abs(d) / 120.0 * 3))
            steps = -n if d > 0 else n
        try:
            target.yview_scroll(steps, "units")
        except Exception:
            pass
        return "break"               # 关键：挡掉 class 级默认滚动，防双滚

    def on_x11(e, up):
        try:
            target.yview_scroll(-3 if up else 3, "units")
        except Exception:
            pass
        return "break"

    widget.bind("<MouseWheel>", on_mousewheel)
    widget.bind("<Button-4>", lambda e: on_x11(e, True))
    widget.bind("<Button-5>", lambda e: on_x11(e, False))


def scrollable_frame(parent, bg=""):
    """给窗口主体配滚动容器：缩窗后内容裁掉也能滚到（或拉滚动条），不再"看不见"。

    parent 是窗口（Toplevel/Tk）；返回装内容的 Frame，调用方把原来 pack 到
    根 Frame 的控件照常 pack 到返回值上即可。垂直滚动条常驻右侧。
    bg 透传 Canvas 底色（默认走系统色）。
    """
    host = ttk.Frame(parent)
    host.pack(fill="both", expand=True)
    canvas = tk.Canvas(host, highlightthickness=0, bd=0,
                       background=bg or ttk.Style().lookup("TFrame", "background") or "#f0f0f0")
    vsb = ttk.Scrollbar(host, orient="vertical", command=canvas.yview)
    canvas.configure(yscrollcommand=vsb.set)
    vsb.pack(side="right", fill="y")
    canvas.pack(side="left", fill="both", expand=True)
    inner = ttk.Frame(canvas)
    cid = canvas.create_window((0, 0), window=inner, anchor="nw")
    inner.bind("<Configure>",
               lambda _e: canvas.configure(scrollregion=canvas.bbox("all")))
    canvas.bind("<Configure>", lambda e: canvas.itemconfigure(cid, width=e.width))
    bind_wheel(canvas, canvas)
    bind_wheel(vsb, canvas)
    inner._sf_host = host   # 窗口可把操作栏钉到滚动区外（缩窗永远可见）
    inner._sf_canvas = canvas
    return inner


def pick_ui_font(root):
    """显式构造 tkfont.Font 并传给每个控件。

    不能只靠 nametofont("TkDefaultFont").configure(...)：Tk 9 + Xft 下
    命名字体走 CJK fallback 时，字形 metrics 与实际绘制高度不一致，中文
    笔画会互相叠绘糊成黑团（在 Xvfb 预览里已复现）。显式 Font 对象指向
    具体字族可绕开该 fallback 路径。
    Windows 用系统雅黑 / Segoe UI；Linux 预览用文泉驿微米黑。
    """
    # 注意：Tk 9 的 Font.actual("family") 在 Xft 下只回报 XLFD 槽位（"fixed"），
    # 不能拿它判断字族是否命中；同理 tkfont.families() 也不列真实字族。
    # 因此直接构造显式 Font 对象 —— 对照实验证明这一步就是清晰/糊字的分界线。
    if sys.platform.startswith("win"):
        # 字号刻意给大：小字号 + 中文笔画密，在缩放/截图/低分屏上容易糊成一团
        return tkfont.Font(root, family="Microsoft YaHei UI", size=12)
    # 预览脚本会注入一个从 TTC 提取出的纯 TTF 字族，专治 Xvfb/Xft 的叠绘
    fam = os.environ.get("BILIWAV_PREVIEW_FONT", "WenQuanYi Micro Hei")
    size = 13 if os.environ.get("BILIWAV_PREVIEW_FONT") else 13
    return tkfont.Font(root, family=fam, size=size)


def pick_ui_font_bold(root):
    """标题字体：必须显式指定与 pick_ui_font 相同的真实字族。

    不能用 Font.actual("family") —— Tk 9 + Xft 下它只回报 XLFD 槽位 "fixed"，
    拿它去构造 Font 会掉进 CJK fallback 链，彩色标题就会出现笔画叠绘的
    "黑糊子"（描述用正确字体时清晰、彩色标题糊，正是这个现象）。
    """
    if sys.platform.startswith("win"):
        return tkfont.Font(root, family="Microsoft YaHei UI", size=12)
    fam = os.environ.get("BILIWAV_PREVIEW_FONT", "WenQuanYi Micro Hei")
    return tkfont.Font(root, family=fam, size=13)


def fit_to_screen(win, pad=12):
    """小屏适配：把窗口位置/尺寸钳进屏幕，minsize 比屏还高时同步放宽。
    背景：launcher 写死 800x900、minsize 720x820，在 1366x768 笔记本上直接
    放不下——第 7 张功能卡和底部状态行整块在屏外，且 minsize 比屏高，
    用户连缩小窗口都救不回来；各模块窗写死的 +X+Y 也会把右/下缘顶出屏。
    窗口映射后异步收敛（after），绝不阻塞构建。
    """
    state = {"tries": 0}

    def _fit():
        try:
            if not win.winfo_exists():
                return
        except Exception:
            return
        state["tries"] += 1
        try:
            win.update_idletasks()
            sw, sh = win.winfo_screenwidth(), win.winfo_screenheight()
            w, h = win.winfo_width(), win.winfo_height()
            if w <= 1 or h <= 1:
                # 还没完成映射（geometry 尚未生效），稍后再试，最多等 10 轮
                if state["tries"] < 10:
                    win.after(150, _fit)
                return
            if w > sw - pad or h > sh - pad:
                win.geometry("%dx%d" % (min(w, sw - pad), max(1, min(h, sh - pad))))
            # minsize 比屏幕还大时放宽它，否则 geometry 钳不住（会被撑回去）
            try:
                mw, mh = win.wm_minsize()
                if mh and mh > sh - pad:
                    win.wm_minsize(max(320, mw or 320), max(360, sh - pad))
                elif mw and mw > sw - pad:
                    win.wm_minsize(max(320, sw - pad), mh or 360)
            except Exception:
                pass
            x, y = win.winfo_x(), win.winfo_y()
            x = min(max(0, x), max(0, sw - win.winfo_width()))
            y = min(max(0, y), max(0, sh - win.winfo_height()))
            win.geometry("+%d+%d" % (x, y))
        except Exception:
            pass

    try:
        win.after(0, _fit)
    except Exception:
        _fit()

# ====================== 反复报错 / 超长任务的两个硬护栏 ======================
LOG_MAX_LINES = 400      # 每个日志窗最多保留的行数
LOG_MAX_CHARS = 600      # 单行上限，超长异常/直链截断，不让 Text 吃进一整页
UI_QUEUE_MAX = 2000      # 后台 → 主线程界面更新队列上限


class BoundedUIQueue:
    """有界 UI 队列：满了丢最旧的一条，绝不阻塞后台线程。

    普通 Queue() 的 put 会阻塞；窗口关掉后泵不消费，后台线程再 post 就会
    永久挂住，攒一堆线程。封装而非继承：queue.Queue.put_nowait 内部会回调
    self.put，覆盖 put 会造成无限递归。
    """
    def __init__(self, maxsize=UI_QUEUE_MAX):
        self._q = queue.Queue()
        self.maxsize = maxsize

    def put(self, item, *a, **k):
        self.put_nowait(item)

    def put_nowait(self, item):
        if self._q.qsize() >= self.maxsize:
            try: self._q.get_nowait()   # 丢最旧：新状态/完成回调更重要
            except queue.Empty: pass
        try: self._q.put_nowait(item)
        except queue.Full: pass

    def get_nowait(self):
        return self._q.get_nowait()    # 抛 queue.Empty，各窗口泵原样捕获

    def qsize(self):
        return self._q.qsize()


def bounded_log_append(widget, text, max_lines=LOG_MAX_LINES):
    """往 tk.Text 追加一行，并滚动裁掉开头过老的行。

    反复报错（多 CDN 断点 / 批量 99 首 / 换源重试）时，Text 无限 insert 会
    让内存和重绘成本一直涨；这里把每个窗口的行数钉死。自动处理 disabled
    状态，调用方不用先 configure。
    """
    import tkinter as tk
    s = str(text)
    if len(s) > LOG_MAX_CHARS:
        s = s[:LOG_MAX_CHARS] + "…（本行已截断）"
    state = None
    try:
        state = widget.cget("state")
        if state == "disabled":
            widget.configure(state="normal")
    except Exception:
        return
    try:
        widget.insert("end", s + "\n")
        # 用计数器而不是每行 index("end-1c")；超阈值才批量删一次，
        # 8000 条连续报错时 delete 从 7600 次降到约 190 次
        n = getattr(widget, "_bw_lines", 0) + 1
        widget._bw_lines = n
        slack = max(20, max_lines // 10)
        if n > max_lines + slack:
            cut = n - max_lines + 1
            widget.delete("1.0", "%d.0" % cut)
            widget._bw_lines = max_lines
            widget.see("end")
        elif n % 8 == 0 or n < max_lines:
            # 零散日志（还没攒到上限）每行都滚到底；密集报错时才降频省重排
            widget.see("end")
    except Exception:
        pass
    finally:
        if state == "disabled":
            try:
                widget.configure(state="disabled")
            except Exception:
                pass


# ====================== 状态行色调 / 忙时锁定 ======================
TONE = {"ok": "#0a6", "busy": "#46a", "warn": "#a60", "err": "#c33", "idle": "#555"}


def tone_state(label, var, text, tone="ok", memo=None):
    """写状态行并同步颜色：成功绿、进行中蓝、警示橙、失败红、空闲灰。

    原来所有窗口的状态 Label 都写死 green(#0a6)，于是"成功 0 / 失败 2"
    也是绿色 ✓，用户一眼看不出到底成没成。memo 是窗口自己的
    [上次文本, 上次色调] 列表，用来做内容去重（不闪屏、不打断 IME）。
    """
    if memo is None:
        memo = []
    text, tone = str(text), TONE.get(tone, TONE["ok"])
    if memo and len(memo) >= 2 and memo[0] == text and memo[1] == tone:
        return
    memo[:] = [text, tone]
    try:
        var.set(text)
    except Exception:
        pass
    try:
        label.configure(foreground=tone)
    except Exception:
        pass


def button_state(w, enabled):
    """ttk.Button 的正确禁用方式。

    ★ ttk 按钮的 state 不是 option：`configure(state="disabled")` /
      `cget("state")` 永远回报 normal，按钮看着能点、点了却没反应，
      用户完全不知道当前被锁住了。必须用 widget.state(["disabled"])。
    """
    if w is None:
        return
    try:
        w.state(["!disabled"] if enabled else ["disabled"])
    except Exception:
        pass


def is_enabled(w):
    if w is None:
        return False
    try:
        return "disabled" not in w.state()
    except Exception:
        return True


def lock_controls(busy, *widgets):
    """忙时禁用一组控件，闲时恢复；兼容 ttk.Button / Combobox / Entry。

    防止"转换/下载进行中"用户改格式、清空队列、重新选文件、装组件：
    这些操作会让界面显示与实际任务不一致，或把上次格式存档改掉。
    """
    for w in widgets:
        if w is None:
            continue
        try:
            if not w.winfo_exists():
                continue
        except Exception:
            continue
        if isinstance(w, ttk.Combobox):
            try:
                w.configure(state="disabled" if busy else "readonly")
            except Exception:
                pass
        elif isinstance(w, ttk.Button):
            button_state(w, not busy)
        else:
            try:
                w.configure(state="disabled" if busy else "normal")
            except Exception:
                pass


# ====================== 下载进度（第十一轮） ======================
class DownloadMeter:
    """统一下载进度组件：进度条 + 文本行（百分比·已下/总量·速度·剩余时间）。

    之前音乐窗/链接窗下载只有日志（4 秒一行 ↓MB），400MB 刷一整屏；
    视频窗有进度条也只有一个干巴巴的百分比。现在一个组件全包：
      · update_prog(r, got, total)：后台线程直接调（内部 after 回主线程），
        0.12s 节流，速度/剩余按最近采样点回归，比瞬时值稳
      · finish()：完成态（进度条打满）；下次 update 自动恢复文本
      · total 未知时只显示已下 MB 与速度，不出假百分比
    """

    THROTTLE = 0.12
    WINDOW = 4

    def __init__(self, parent, font=None):
        self.frame = ttk.Frame(parent)
        self.bar = ttk.Progressbar(self.frame, orient="horizontal",
                                   mode="determinate", maximum=1000)
        self.bar.pack(fill="x")
        # 注意：不能用 textvariable——它与本类 _ui 里的 configure(text=) 互斥，
        # variable 优先会让文本行永远显示空（2026-12-26 实测踩坑）
        kw = {"text": "", "foreground": "#a60"}
        if font is not None:
            kw["font"] = font
        self._lab = ttk.Label(self.frame, **kw)
        self._lab.pack(anchor="e")
        self._last_t = 0.0
        self._samples = []

    @property
    def var(self):
        return self._lab.cget("textvariable")

    def reset(self):
        self._last_t = 0.0
        self._samples = []
        try:
            self.bar.configure(value=0)
            self._lab.configure(text="")
        except Exception:
            pass

    @staticmethod
    def _fmt_eta(sec):
        if sec >= 3600:
            return "%d:%02d:%02d" % (sec // 3600, (sec % 3600) // 60, sec % 60)
        return "%d:%02d" % (sec // 60, sec % 60)

    def _ui(self, r, got, total, speed):
        try:
            if not self.frame.winfo_exists():
                return
            rr = min(1.0, max(0.0, r))
            self.bar.configure(value=int(rr * 1000))
            if rr >= 1:
                self._lab.configure(text="完成 100%% ｜ %.1f MB"
                                    % (got / 1048576.0))
                return
            if total:
                base = "%.0f%% ｜ %.1f/%.1f MB" % (rr * 100, got / 1048576.0,
                                                   total / 1048576.0)
            else:
                base = "%.1f MB" % (got / 1048576.0)
            if speed > 0.05:
                base += " ｜ %.1f MB/s" % speed
                if total:
                    base += " ｜ 剩余 " + self._fmt_eta(
                        max(0, int((total - got) / speed / 1048576.0)))
            self._lab.configure(text=base)
        except Exception:
            pass

    def update_prog(self, r, got=0.0, total=None):
        now = time.time()
        rr = min(1.0, max(0.0, float(r)))
        if now - self._last_t < self.THROTTLE and rr < 1.0:
            return
        self._last_t = now
        if total:
            got = max(float(got), rr * total)
        else:
            got = 0.0
        self._samples = ([x for x in self._samples if now - x[0] <= 6.0] +
                         [(now, got)])[-self.WINDOW:]
        speed = 0.0
        if len(self._samples) >= 2:
            dt = self._samples[-1][0] - self._samples[0][0]
            if dt > 0.2:
                speed = (self._samples[-1][1] - self._samples[0][1]) / dt
        try:
            self.frame.after(0, lambda: self._ui(rr, got, total, speed))
        except Exception:
            pass

    def finish(self):
        self._last_t = 0.0
        self._samples = []
        try:
            if self.frame.winfo_exists():
                self.bar.configure(value=1000)
        except Exception:
            pass
