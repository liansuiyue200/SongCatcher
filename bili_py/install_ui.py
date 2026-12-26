#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""install_ui.py · 「正在安装 / 更新组件」进度窗。

用户明确要求：下载外置组件时弹一个界面，亲自写清楚界面在干什么；
有「找一个 / 取一个 / 取消」，显示正在下载什么，下载完继续。

所有后台动作（下载、解压、pip）都在子线程，进度通过 app.post 回主线程；
Tk 控件绝不跨线程触碰。取消 / 换源 / 后台继续都不阻塞主窗口。
"""
import threading
import tkinter as tk
from tkinter import ttk

import dependency_installer as DI


def show_installer(app, kind="ffmpeg", on_done=None, on_cancel=None, log=None):
    """kind: 'ffmpeg' | 'lib:curl_cffi'。

    on_done(path 或 None) —— 装好后继续刚才被打断的下载；
    on_cancel()          —— 取消后走零依赖降级，不弹错误堆栈。
    """
    say = log or app.log
    if not app._win_claim("install"):
        return None
    root = app.root
    top = tk.Toplevel(root)
    app._win_reg("install", top)
    top.title("正在安装 / 更新组件")
    top.geometry("620x340+300+220")
    top.resizable(False, False)
    try:
        top.transient(root)
    except Exception:
        pass

    f = ttk.Frame(top, padding=16)
    f.pack(fill="both", expand=True)
    stage = tk.StringVar(value="正在准备…")
    ttk.Label(f, textvariable=stage, font=app.ui_bold,
              wraplength=580).pack(anchor="w", pady=(0, 6))
    srcvar = tk.StringVar(value="")
    ttk.Label(f, textvariable=srcvar, foreground="#555",
              wraplength=580).pack(anchor="w")
    note = tk.StringVar(value="")
    ttk.Label(f, textvariable=note, foreground="#888",
              wraplength=580).pack(anchor="w", pady=(2, 8))
    pb = ttk.Progressbar(f, orient="horizontal", length=560, mode="determinate",
                         maximum=1000)
    pb.pack(fill="x")
    pct = tk.StringVar(value="0%")
    ttk.Label(f, textvariable=pct, foreground="#a60").pack(anchor="e", pady=2)
    ttk.Label(f, text=("组件会放进程序目录 %s。\n"
                       "整个程序目录拷到另一台电脑即可继续用，不必每台重新下载。\n"
                       "M4A 原始音轨 / WAV 等格式本来就不依赖这个组件。")
              % DI.component_dir_text(), foreground="#666",
              wraplength=580, justify="left").pack(anchor="w", pady=(8, 4))

    bar = ttk.Frame(f)
    bar.pack(fill="x", pady=(10, 0))
    cancel = threading.Event()
    switch = threading.Event()
    finished = [False]

    def set_stage(v):
        stage.set(v)

    def on_progress(s, done=0, total=0, source="", why=""):
        """后台线程回调：只投递，不碰 Tk。"""
        def ui():
            try:
                if not top.winfo_exists():
                    return
                set_stage(s)
                srcvar.set(("当前源：%s" % source) if source else "")
                note.set(why or "")
                if total and total > 0:
                    r = min(1.0, max(0.0, done / float(total)))
                    pb["value"] = int(r * 1000)
                    pct.set("%.1f%%  ·  %.1f / %.1f MB" %
                            (r * 100, done / 1048576.0, total / 1048576.0))
                else:
                    pct.set("")
            except Exception:
                pass
        app.post(ui)

    def close_win():
        try:
            top.grab_release()
        except Exception:
            pass
        try:
            top.destroy()
        except Exception:
            pass
        app._sync_grab()

    def do_cancel():
        if finished[0]:
            return
        cancel.set()
        set_stage("已取消")
        say("    已取消组件安装，改用零依赖方式继续")
        close_win()
        if on_cancel:
            try:
                on_cancel()
            except Exception:
                pass

    def do_switch(text):
        switch.set()
        say("    " + text)
        app.post(lambda: (set_stage(text), note.set("正在换源，下载会从断点或新源继续")))

    ttk.Button(bar, text="找一个", command=lambda: do_switch("正在找一个能用的源…")
               ).pack(side="left")
    ttk.Button(bar, text="取一个", command=lambda: do_switch("按你的选择，取下一个源")
               ).pack(side="left", padx=6)
    ttk.Button(bar, text="后台继续", command=top.withdraw).pack(side="left", padx=6)
    ttk.Button(bar, text="取消", command=do_cancel).pack(side="right")
    top.protocol("WM_DELETE_WINDOW", do_cancel)

    def work():
        result = None
        try:
            if kind.startswith("lib:"):
                spec_name = kind.split(":", 1)[1]
                spec = next((s for n, s, _d in DI.OPTIONAL_LIBS if n == spec_name), spec_name)
                ok = DI.install_lib(spec_name, spec, on_progress, cancel, switch)
                result = spec_name if ok else None
            else:
                path, _new = DI.download_ffmpeg(on_progress, cancel, switch)
                result = path
        except DI.Cancelled:
            return
        except Exception as exc:
            on_progress("组件没装成，可以改用 M4A 原始音轨或「查看直链」",
                        0, 0, "", "零依赖降级：" + str(exc)[:120])
            result = None

        def finish_ui():
            if finished[0]:
                return
            finished[0] = True
            if cancel.is_set():
                return
            try:
                if not top.winfo_exists():
                    return
            except Exception:
                return
            if result:
                set_stage("✓ 装好了，继续刚才的下载")
                srcvar.set("")
                note.set("已放进程序目录，以后整目录拷走即可")
                pb["value"] = 1000
                pct.set("100%")
                say("    组件已就绪，继续下载")
                if on_done:
                    top.after(500, lambda: (close_win(), on_done(result)))
                else:
                    top.after(900, close_win)
            else:
                set_stage("没装成，但不影响继续用")
                note.set("可改用 M4A 原始音轨，或点「查看直链」交给别的下载器")
                say("    组件没装成，已降级为零依赖方式")
                top.after(1200, lambda: (close_win(), on_cancel() if on_cancel else None))
        app.post(finish_ui)

    threading.Thread(target=work, daemon=True).start()
    app._sync_grab(prefer="install")
    return top
