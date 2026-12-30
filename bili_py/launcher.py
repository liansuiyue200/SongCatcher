#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""launcher.py · 主界面：9 个主按钮，点一个进一个功能模块。

1 通过模糊搜索下载音乐 → app.App（现有全部功能原样保留）
2 通过链接下载音乐     → link_music.LinkMusicWindow
3 通过模糊搜索下载视频 → video_dl.VideoWindow(mode="search")
4 通过链接下载视频     → video_dl.VideoWindow(mode="link")
5 转音频格式           → convert_window.ConvertWindow(kind="audio")
6 转视频格式           → convert_window.ConvertWindow(kind="video")
7 视频转音频           → convert_window.ConvertWindow(kind="v2a")

5/6/7 共用同一个「体验级」窗口规格：选文件（可多选）、格式下拉沿用上次
存档、进度条、取消真取消、完成给完整路径与大小、关窗不锁死、后台迟到
回调不碰旧控件。

主界面只是入口：打开模块时把自己收起来，模块关闭/点「主界面」就回来，
同一时刻只有一个模块活着，不会叠两层窗口，也不改原有模块的任何逻辑。
"""
import tkinter as tk
from tkinter import ttk, font as tkfont

from ui import (pick_ui_font, pick_ui_font_bold, fit_to_screen, bind_wheel)

MODULES = [
    ("1", "通过模糊搜索下载音乐",
     "歌名 + 关键词/作者 → 多组检索、评分选版、命名与 16 种格式、批量断点、试听倍速",
     "music_search", "#0a6"),
    ("2", "通过链接下载音乐",
     "贴公开作品链接 → 解析音轨直链 → 直存或本地解码 WAV；带平台名直链与检测",
     "music_link", "#a60"),
    ("3", "通过模糊搜索下载视频",
     "关键词/作者 → 7 平台并发搜 → 取视频直链下载，与音乐搜索同一套去重",
     "video_search", "#46a"),
    ("4", "通过链接下载视频",
     "贴作品链接 → yt-dlp / 自研通道取视频直链 → 断点续传、复制、检测、取消",
     "video_link", "#862"),
    ("5", "转音频格式",
     "本地音频 → 16 种格式（前 6 种零下载）；可多选排队、进度条、取消、给完整路径",
     "audio_convert", "#2a8"),
    ("6", "转视频格式",
     "本地视频 → MP4/MKV/MOV/AVI/WebM 等 9 种容器；优先无损重封装",
     "video_convert", "#75a"),
    ("7", "视频转音频",
     "本地视频抽出音轨：WAV 等 PCM 零下载，M4A 无损抽轨，其余用本机组件",
     "v2a", "#a46"),
    ("9", "歌词找歌",
     "哼两句歌词、或选个音频让 AI 听唱词 → 找出含这段词的歌 → 弹窗选音频/视频 → 候选多选或自动连下",
     "lyric_search", "#5a8"),
    ("8", "剪辑 / 拼接",
     "音频视频剪掉一段留中间、多个文件拼成一条；支持按B站章节剪；WAV 零组件",
     "trim", "#668"),
]

# 下载模块 → 转换模块的「带文件跳转」：模块窗完成后点「转成其他格式」，
# launcher 负责收掉旧窗、打开转换窗并把刚下载的文件自动带入，省去
# 「记住路径 → 回主界面 → 进转换窗 → 重新选文件」四步手工操作。
_launcher_ref = None


def current_launcher():
    """给各模块窗反向拿 launcher 实例用（独立运行时返回 None）。"""
    return _launcher_ref


class Launcher:
    def __init__(self, root):
        self.root = root
        self.ui = pick_ui_font(root)
        self.ui_bold = pick_ui_font_bold(root)
        import version as _V
        root.title("BiliWav · 主界面 · " + _V.APP_VERSION)
        # 小屏适配：按屏幕可用高度收着开（1366x768 放不下 900 高），minsize
        # 同步放宽到屏幕内——否则底部卡片被裁掉，用户连缩小都救不回来。
        try:
            root.update_idletasks()
            _sh = root.winfo_screenheight()
            _h = max(560, min(900, _sh - 36))
            root.geometry("800x%d" % _h)
            root.minsize(720, max(520, min(820, _sh - 36)))
        except Exception:
            root.geometry("800x900")
            root.minsize(720, 820)
        self.host = None
        self.cur = ""
        # 「带文件跳转」要传给转换窗的文件列表（来自下载模块的完成动作）
        self.pending_files = None
        f = ttk.Frame(root, padding=(26, 20))
        f.pack(fill="both", expand=True)
        # 小屏（如 1366x768）放不下 7 张卡时必须有滚动，否则底部卡片与
        # 状态行整块出屏、也拖不回来。Canvas 滚动容器 + 宽度联动。
        try:
            sc_host = ttk.Frame(f)
            sc_host.pack(fill="both", expand=True)
            canvas = tk.Canvas(sc_host, highlightthickness=0, bd=0)
            vsb = ttk.Scrollbar(sc_host, orient="vertical", command=canvas.yview)
            canvas.configure(yscrollcommand=vsb.set)
            vsb.pack(side="right", fill="y")
            canvas.pack(side="left", fill="both", expand=True)
            inner = ttk.Frame(canvas)
            _cid = canvas.create_window((0, 0), window=inner, anchor="nw")
            inner.bind("<Configure>",
                       lambda _e: canvas.configure(scrollregion=canvas.bbox("all")))
            canvas.bind("<Configure>",
                        lambda e: canvas.itemconfigure(_cid, width=e.width))
            bind_wheel(canvas, canvas)
            bind_wheel(vsb, canvas)
        except Exception:
            inner = f   # 极端情况下退化为原布局（不滚动）
        _V = __import__("version")
        # ── 品牌区（第十一轮界面重构）：深蓝横幅 + 大字 + 一句话定位，第一眼定调 ──
        try:
            f_big = tkfont.Font(root=root, family=self.ui_bold.actual("family"),
                                size=24, weight="bold")
            f_sub = tkfont.Font(root=root, family=self.ui.actual("family"), size=11)
        except Exception:
            f_big, f_sub = self.ui_bold, self.ui
        head = tk.Canvas(inner, height=88, highlightthickness=0, bd=0,
                         bg="#22334f")
        head.pack(fill="x", pady=(0, 12))
        head.create_text(24, 34, anchor="w", text="BiliWav",
                         font=f_big, fill="#ffffff")
        head.create_text(24, 66, anchor="w",
                         text="B 站 / 全网 音乐视频下载 · 格式转换 · 剪辑拼接",
                         font=f_sub, fill="#9fb3d1")
        _ver_id = head.create_text(0, 34, anchor="e", text=_V.APP_VERSION,
                                   font=f_sub, fill="#7f95b8")
        def _place_ver(_e=None):
            # 画布刚创建时 winfo_reqwidth()=1，必须等 Configure 事件再定位，
            # 否则版本号被放到可视区外（2026-12-26 实测踩坑）
            try:
                head.coords(_ver_id, head.winfo_width() - 24, 34)
            except Exception:
                pass
        head.bind("<Configure>", _place_ver)
        ttk.Label(f, text="选一个要用的功能；进去后点「主界面」或关掉窗口就能回来。",
                  foreground="#666", font=self.ui).pack(in_=inner, anchor="w",
                                                        pady=(0, 12))
        for num, title, desc, key, color in MODULES:
            card = ttk.LabelFrame(f, padding=(18, 10), text="  %s  " % num)
            card.pack(in_=inner, fill="x", pady=6)
            row = ttk.Frame(card)
            row.pack(fill="x", pady=(2, 0))
            ttk.Label(row, text=title, font=self.ui_bold,
                      foreground=color).pack(side="left")
            ttk.Button(row, text="进 入", width=10,
                       command=lambda k=key: self.open_module(k)).pack(side="right")
            # 描述固定一行、绝不自动换行；与标题之间靠 padding 拉开行距。
            # Xvfb/Xft 下 CJK 字体 metrics 偏小，相邻 Label 不拉开就会叠绘成黑糊子
            ttk.Label(card, text=desc, foreground="#888", font=self.ui,
                      wraplength=0).pack(anchor="w", pady=(9, 3))
        # v7.9.4 检查更新：右下角入口，后台联网拉更新源，不卡主界面
        upd_bar = ttk.Frame(f)
        upd_bar.pack(side="bottom", anchor="e", pady=(10, 0))
        ttk.Button(upd_bar, text="检查更新", width=12,
                   command=self.check_updates).pack()
        ttk.Label(f, text="纯 Python · 组件与可选库自动装进程序目录，整目录拷走即可携带",
                  foreground="#aaa", font=self.ui).pack(side="bottom", anchor="w", pady=(10, 0))
        self.status = tk.StringVar(value="就绪")
        ttk.Label(f, textvariable=self.status, foreground="#0a6",
                  font=self.ui).pack(side="bottom", anchor="w")
        root.protocol("WM_DELETE_WINDOW", self.quit)
        # 位置/尺寸最终钳进屏幕（异步收敛，不阻塞构建）
        fit_to_screen(root)
        # 注册全局引用：模块窗下载完成后靠它把成品带回转换窗（带文件跳转）
        global _launcher_ref
        _launcher_ref = self
        root.after(1500, self._watchdog)

    def quit(self):
        try:
            self.root.destroy()
        except Exception:
            pass

    def check_updates(self):
        # v7.9.4 检查更新：后台拉更新源，有新版弹窗确认后自动下载并覆盖
        import threading
        from tkinter import messagebox
        self.status.set("正在检查更新…")

        def work():
            try:
                import updater as UP
                res = UP.check_sync()
            except Exception as e:
                res = {"ok": False, "msg": "检查更新异常：%r" % (e,)}
            self.root.after(0, lambda r=res: self._upd_result(r))

        threading.Thread(target=work, daemon=True).start()

    def _upd_result(self, res):
        from tkinter import messagebox
        import version as _V
        if not res.get("ok"):
            self.status.set("检查更新：%s" % res.get("msg", "失败"))
            return
        if not res.get("has_new"):
            self.status.set("已是最新版 · %s" % res.get("msg", ""))
            return
        meta = res.get("meta") or {}
        rv = str(meta.get("version", "?"))
        notes = res.get("notes") or []
        detail = "\n".join("· %s" % x for x in notes) or "（源里没写更新说明）"
        go = messagebox.askyesno(
            "发现新版本",
            "最新版本 %s（本机 %s）\n\n更新内容：\n%s\n\n现在就自动更新吗？\n"
            "（自动下载并覆盖程序文件；下载/组件/模型等数据不会动）"
            % (rv, _V.APP_VERSION, detail), parent=self.root)
        if not go:
            self.status.set("已取消更新（当前 %s）" % _V.APP_VERSION)
            return
        self.status.set("正在下载 %s …" % rv)
        self._upd_pct = -2  # -2=下载中，-1=结束
        import threading
        threading.Thread(target=self._upd_download, args=(meta, rv), daemon=True).start()
        self.root.after(400, self._upd_poll)

    def _upd_poll(self):
        if self._upd_pct <= -1:
            return
        if self._upd_pct >= 0:
            self.status.set("下载更新包 … %d%%" % self._upd_pct)
        self.root.after(400, self._upd_poll)

    def _upd_download(self, meta, rv):
        import tempfile
        try:
            import updater as UP
            url = str(meta.get("zip") or "").strip()
            if not url:
                raise RuntimeError("更新源里没有 zip 直链，请按说明手动下载")
            tmp = Path(tempfile.gettempdir()) / ("biliwav_update_%s.zip" % rv)
            UP.download_zip(url, tmp, progress=lambda p: setattr(self, "_upd_pct", int(p)))
            self._upd_pct = -1
            self.root.after(0, lambda p=tmp: self._upd_apply(p))
        except Exception as e:
            self._upd_pct = -1
            msg = "更新失败：%s" % (str(e) or repr(e))
            self.root.after(0, lambda m=msg: self.status.set(m))

    def _upd_apply(self, zip_path):
        from tkinter import messagebox
        try:
            import updater as UP
            msg = UP.apply_update(zip_path)
            try:
                zip_path.unlink()
            except Exception:
                pass
            self.status.set(msg + " · 重启程序生效")
            if messagebox.askyesno("更新完成", "%s\n\n现在重启进入新版吗？" % msg,
                                   parent=self.root):
                import os, sys
                main_py = Path(__file__).resolve().with_name("main.py")
                self.root.destroy()
                os.execl(sys.executable, sys.executable, str(main_py))
        except Exception as e:
            self.status.set("安装更新失败：%s" % (str(e) or repr(e)))

    def open_module(self, key, with_files=None):
        if self.host is not None:
            try:
                if self.host.winfo_exists():
                    # 带文件跳转 = 用户明确要换模块，旧窗不能挡路；普通点击
                    # 仍保持"已有窗口就置前"的防叠行为。
                    if with_files:
                        self.back()
                    else:
                        self.host.lift()
                        return
            except Exception:
                pass
        global _launcher_ref
        _launcher_ref = self
        title = next((t for _n, t, _d, k, _c in MODULES if k == key), key)
        host = tk.Toplevel(self.root)
        self.host = host
        self.cur = key
        # ★ 绝不 host.transient(self.root)：主界面 withdraw 时，Tk/WM 会把
        #   transient 到它的窗口一起撤下（Windows 与 X11 均复现），结果是
        #   "点任何按钮 → 所有窗口消失、cmd 还在、零报错"。
        #   模块窗做独立顶层；模块内部弹窗仍 transient 到 host（host 一直可见）。
        self.root.withdraw()
        self.status.set("已打开：%s" % title)
        try:
            if key == "music_search":
                import app
                app.App(host, home_cb=self.back)
            elif key == "music_link":
                import link_music
                link_music.LinkMusicWindow(host, home_cb=self.back)
            elif key == "lyric_search":
                import lyric_search
                lyric_search.LyricSearchWindow(host, home_cb=self.back)
            elif key in ("video_search", "video_link"):
                import video_dl
                video_dl.VideoWindow(
                    host, home_cb=self.back,
                    mode="search" if key == "video_search" else "link")
            elif key in ("audio_convert", "video_convert", "v2a"):
                import convert_window
                convert_window.ConvertWindow(
                    host, home_cb=self.back,
                    kind={"audio_convert": "audio", "video_convert": "video",
                          "v2a": "v2a"}[key],
                    preset=self.pending_files)
                self.pending_files = None   # 只用一次，防止下次打开又带上旧文件
            elif key == "trim":
                import trim_window
                trim_window.TrimWindow(host, home_cb=self.back,
                                       preset=self.pending_files)
                self.pending_files = None   # 只用一次，防止下次打开又带上旧文件
        except Exception as exc:
            # 模块起不来也要能回主界面，不能把人锁在一片空白里
            import traceback
            traceback.print_exc()
            try:
                from pathlib import Path as _P
                (_P(__file__).parent / "运行错误.log").write_text(
                    traceback.format_exc(), encoding="utf-8")
            except Exception:
                pass
            try:
                from tkinter import messagebox
                messagebox.showerror("打不开这个功能",
                                    "%s：%s" % (type(exc).__name__, str(exc)[:200]),
                                    parent=host)
            except Exception:
                pass
            self.back()
            return
        try:
            host.bind("<Destroy>", lambda _e: self._on_host_destroy(host), add="+")
        except Exception:
            pass
        # ★ 不覆盖 host.protocol("WM_DELETE_WINDOW")：video_dl / convert_window
        #   自己的 close 会先取消后台再销毁；Tk 默认关闭也是 destroy。
        #   两者都会触发上面的 <Destroy> → _show()，无需 launcher 抢协议。
        try:
            host.deiconify()
            host.lift()
        except Exception:
            pass

    def _on_host_destroy(self, host):
        if self.host is host:
            self.host = None
            self.cur = ""
            try:
                self.root.after_idle(self._show)
            except Exception:
                pass

    def _watchdog(self):
        """兜底：主界面收着但没有任何可见窗口时，把能拉的拉回来。

        针对"窗口全消失、进程还在、无报错"这类状态错乱：只管 launcher 自己
        的 root 与 host，不碰模块内部弹窗（它们的"后台继续"是用户主动收起）。
        """
        try:
            h = self.host
            if h is None:
                if str(self.root.state()) != "normal":
                    self._show()
            else:
                alive = False
                try: alive = bool(h.winfo_exists())
                except Exception: pass
                if not alive:
                    self.host = None
                    self.cur = ""
                    self._show()
                else:
                    # 被 WM/transient 连带撤下、或莫名 withdrawn 的模块窗
                    try:
                        if str(h.state()) == "withdrawn" or not h.winfo_viewable():
                            if str(h.state()) != "iconic":   # 用户主动最小化不打扰
                                h.deiconify()
                                h.lift()
                    except Exception:
                        pass
        except Exception:
            pass
        try:
            self.root.after(1500, self._watchdog)
        except Exception:
            pass

    def _show(self):
        try:
            self.root.deiconify()
            self.root.lift()
            try:
                self.root.focus_force()
            except Exception:
                pass   # 某些无 WM 的环境不支持抢焦点，不影响窗口显出来
            self.status.set("就绪 · 已回到主界面")
        except Exception:
            pass

    def back(self):
        """模块里的「主界面」按钮 / 关窗 → 收掉模块，回到主界面。"""
        h = self.host
        self.host = None
        self.cur = ""
        if h is not None:
            try:
                h.grab_release()
            except Exception:
                pass
            try:
                h.destroy()
            except Exception:
                pass
        self._show()
