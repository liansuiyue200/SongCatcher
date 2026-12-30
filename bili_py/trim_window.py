# -*- coding: utf-8 -*-
"""trim_window.py · 「剪辑 / 拼接」窗口。

用户原话："增加性功能支持对音频，视频的操作及去掉部分内容或加上部分内容，
相当于剪切和复制粘贴这一类的东西，就像剪映"。

能力（音频 + 视频通吃，零 ffmpeg 时音频也能剪）：
  · 剪切：输入起止时间（HH:MM:SS），保留中间段
    - WAV → 标准库 wave 切 PCM，组件都没装也能用
    - 视频/压缩音频 → ffmpeg -ss/-to 流复制（秒级精度、几乎瞬时）
  · 拼接：多个同类文件按顺序连成一个；全 WAV 直接拼 PCM，其余 ffmpeg concat
  · 章节检测：输入 B 站 BV 号检测章节，一键填入起止时间（按章节剪）
规格与转换窗同款：进度条/取消/中文失败原因/迟到回调守卫/小屏钳屏/装完自动续。
"""
import os
import re
import time
import threading
import subprocess
import tkinter as tk
from tkinter import ttk, filedialog, messagebox

import convert_core as CC
import ffmpeg_bootstrap as FB
import install_ui as IU
import naming as NM
import version as _V
from ui import (pick_ui_font, pick_ui_font_bold, bounded_log_append,
                scrollable_frame,
                BoundedUIQueue, tone_state, lock_controls, button_state,
                fit_to_screen)


def _sec(s):
    """'HH:MM:SS' / 'MM:SS' / '90' / '1.5' → 秒（float）；非法返回 None。"""
    s = str(s or "").strip()
    if not s:
        return None
    if re.fullmatch(r"[\d.]+", s):
        try:
            v = float(s)
            return v if v >= 0 else None
        except Exception:
            return None
    p = s.split(":")
    if not all(re.fullmatch(r"\d+(\.\d+)?", x or "") for x in p):
        return None
    try:
        v = 0.0
        for x in p:
            v = v * 60 + float(x)
        return v
    except Exception:
        return None


def _fmt_t(sec):
    sec = int(float(sec or 0))
    return "%d:%02d:%02d" % (sec // 3600, (sec % 3600) // 60, sec % 60)


def _cut_wav(src, dst, a, b, log):
    """零依赖 WAV 剪切：读 PCM 切片重写。返回输出路径。"""
    import wave
    with wave.open(str(src), "rb") as r:
        p = r.getparams()
        rate, ch, width = p.framerate, p.nchannels, p.sampwidth
        total = r.getnframes()
        f0 = max(0, int(a * rate))
        f1 = min(total, int(b * rate)) if b > 0 else total
        if f1 <= f0:
            raise RuntimeError("剪切范围无效：起点 %.1fs 在终点 %.1fs 之后或没有内容" % (a, b))
        r.setpos(f0)
        pcm = r.readframes(f1 - f0)
    with wave.open(str(dst), "wb") as w:
        w.setnchannels(ch)
        w.setsampwidth(width)
        w.setframerate(rate)
        w.writeframes(pcm)
    log("    零依赖剪切：保留 %.1f 秒（组件都没动用）" % ((f1 - f0) / max(1, rate)))
    return dst


def _join_wav(paths, dst, log):
    """零依赖 WAV 拼接：参数不一致给中文原因。"""
    import wave
    ref = None
    out = wave.open(str(dst), "wb")
    try:
        for i, p in enumerate(paths, 1):
            with wave.open(str(p), "rb") as r:
                q = r.getparams()
            if ref is None:
                ref = (q.nchannels, q.sampwidth, q.framerate)
                out.setnchannels(ref[0])
                out.setsampwidth(ref[1])
                out.setframerate(ref[2])
            elif (q.nchannels, q.sampwidth, q.framerate) != ref:
                raise RuntimeError(
                    "第 %d 个文件参数不一致（%d声道/%d位/%dHz ≠ %d声道/%d位/%dHz）；"
                    "先在「转音频格式」统一成同参数 WAV 再拼"
                    % (i, q.nchannels, q.sampwidth, q.framerate,
                       ref[0], ref[1], ref[2]))
            with wave.open(str(p), "rb") as r:
                while True:
                    chunk = r.readframes(65536)
                    if not chunk:
                        break
                    out.writeframes(chunk)
            log("    已并入 %d/%d：%s" % (i, len(paths), os.path.basename(str(p))))
    finally:
        out.close()
    return dst


class TrimWindow:
    def __init__(self, root, home_cb=None, preset=None):
        self.root, self.home_cb = root, home_cb
        self.ui = pick_ui_font(root)
        self.ui_bold = pick_ui_font_bold(root)
        self.files = []
        self.busy = False
        self.cancel = threading.Event()
        self.fired = [False]
        self._resume = None       # 被缺组件拦下的操作，装完自动续
        self._chapters = []
        self._status = ""
        root.title("剪辑 / 拼接 · BiliWav " + _V.APP_VERSION)
        root.geometry("880x680+260+60")
        root.minsize(760, 560)
        f = scrollable_frame(root)
        _pad = ttk.Frame(f, padding=16)
        _pad.pack(fill="both", expand=True)
        f = _pad
        ttk.Label(f, text="剪辑 / 拼接", font=self.ui_bold).pack(anchor="w")
        ttk.Label(f, text="剪切＝去掉两头留中间；拼接＝多个文件按顺序连成一条。"
                  "WAV 零组件可用；视频与压缩音频需本机 ffmpeg（秒级完成）。",
                  foreground="#777", wraplength=820, font=self.ui).pack(anchor="w", pady=(2, 8))

        pick = ttk.LabelFrame(f, padding=12, text=" 源文件（剪切选 1 个；拼接可多选） ")
        pick.pack(fill="x")
        self.fvar = tk.StringVar(value="（还没选文件）")
        ttk.Label(pick, textvariable=self.fvar, foreground="#555",
                  wraplength=760, font=self.ui).pack(anchor="w")
        pb = ttk.Frame(pick)
        pb.pack(fill="x", pady=(8, 0))
        self.btn_choose = ttk.Button(pb, text="选文件（可多选）", command=self.choose)
        self.btn_choose.pack(side="left")
        self.btn_clear = ttk.Button(pb, text="清空", command=self.clear)
        self.btn_clear.pack(side="left", padx=6)
        self.btn_bv = ttk.Button(pb, text="B站章节检测", command=self.pick_bv_chapters)
        self.btn_bv.pack(side="left", padx=6)
        ttk.Label(pb, text="输出：%s" % NM.out_dir(), foreground="#888",
                  wraplength=400, font=self.ui).pack(side="left", padx=12)

        opf = ttk.LabelFrame(f, padding=12, text=" 操作 ")
        opf.pack(fill="x", pady=(10, 0))
        self.op = tk.StringVar(value="cut")
        ttk.Radiobutton(opf, text="剪切（保留起止之间）", value="cut",
                        variable=self.op).pack(side="left")
        ttk.Radiobutton(opf, text="拼接（按列表顺序连成一条）", value="join",
                        variable=self.op).pack(side="left", padx=(16, 0))

        tr = ttk.LabelFrame(f, padding=12, text=" 剪切范围（拼接时忽略） ")
        tr.pack(fill="x", pady=(10, 0))
        ttk.Label(tr, text="起点", font=self.ui).pack(side="left")
        self.e_a = ttk.Entry(tr, width=11, font=self.ui)
        self.e_a.pack(side="left", padx=(4, 2))
        ttk.Label(tr, text="终点（留空=到结尾）", font=self.ui).pack(side="left", padx=(12, 0))
        self.e_b = ttk.Entry(tr, width=11, font=self.ui)
        self.e_b.pack(side="left", padx=(4, 2))
        self.t_hint = tk.StringVar(value="支持 1:30 / 01:30 / 90 秒")
        ttk.Label(tr, textvariable=self.t_hint, foreground="#888",
                  font=self.ui).pack(side="left", padx=(14, 0))

        self.stage = tk.StringVar(value="就绪 · 选好文件与操作后点「执行」")
        self._status = self.stage.get()
        self._tone = [self.stage.get(), "#0a6"]
        self.stage_lab = ttk.Label(f, textvariable=self.stage, foreground="#0a6",
                                   wraplength=820, font=self.ui)
        self.stage_lab.pack(anchor="w", pady=(12, 2))
        self.pbar = ttk.Progressbar(f, orient="horizontal", mode="determinate",
                                    maximum=1000, length=800)
        self.pbar.pack(fill="x")
        self.pct = tk.StringVar(value="")
        ttk.Label(f, textvariable=self.pct, foreground="#a60", font=self.ui).pack(anchor="e")

        self.box = tk.Text(f, height=8, wrap="word", font=self.ui,
                           spacing1=3, spacing3=3, padx=8, pady=6,
                           relief="solid", bd=1)
        self.box.pack(fill="both", expand=True, pady=(8, 8))
        self.box.configure(state="disabled")

        bar = ttk.Frame(f.master._sf_host)
        bar.pack(side="bottom", fill="x", before=f.master._sf_canvas)   # 操作栏钉在滚动区外：缩窗后按钮永远可见
        ttk.Separator(f.master._sf_host).pack(side="bottom", fill="x", before=f.master._sf_canvas)
        self.go = ttk.Button(bar, text="执行", command=self.run)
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
        fit_to_screen(root)
        self.say("输出目录：%s" % NM.out_dir())
        self.say("提示：WAV 剪切/拼接零组件；视频与压缩音频用 ffmpeg 流复制，几乎秒级")

    # ---------- 基础（与转换窗同规格） ----------
        # ---- preset：下载窗「去剪辑」带文件直达（与转换窗 preset 同款机制） ----
        self._preset = [str(x) for x in (preset or []) if str(x)]
        if self._preset:
            self.root.after(120, self._apply_preset)

    def _apply_preset(self):
        """应用预置文件：存在才填入，让用户打开就"文件已带好"。"""
        fs = [x for x in getattr(self, "_preset", []) or [] if os.path.isfile(x)]
        if not fs:
            return
        self.files = fs
        self._show_files()

    def alive(self):
        try:
            return bool(self.root.winfo_exists())
        except Exception:
            return False

    def post(self, fn):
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
                except Exception:
                    pass
                handled = True
        except Exception:
            pass
        try:
            if self.alive():
                self.root.after(60 if handled else 120, self._pump_uiq)
        except Exception:
            pass

    def set_stage(self, s, tone="ok"):
        if not self.alive():
            return
        self._status = str(s)
        tone_state(self.stage_lab, self.stage, s, tone, self._tone)

    def lock(self, busy):
        lock_controls(busy, self.btn_choose, self.btn_clear, self.btn_bv,
                      self.btn_install)
        button_state(self.go, not busy)

    def say(self, s):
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
            rr = min(1.0, max(0.0, r))
            self.pbar["value"] = int(rr * 1000)
            self.pct.set("%.0f%%" % (rr * 100) if 0 < rr < 1 else
                         ("完成 100%" if rr >= 1 else ""))
        self.post(ui)

    # ---------- 选文件 / B站章节 ----------
    def choose(self):
        if self.busy:
            return
        exts = sorted(set(list(CC.accept_exts("audio")) + list(CC.accept_exts("video"))))
        types = [("音频/视频", " ".join("*" + e for e in exts)),
                 ("所有文件", "*.*")]
        _od = NM.out_dir()
        fs = filedialog.askopenfilenames(title="选文件（剪切 1 个；拼接可多选）",
                                        filetypes=types, parent=self.root,
                                        initialdir=str(_od) if _od.is_dir() else None)
        if not fs:
            return
        self.files = [str(x) for x in fs]
        self._show_files()

    def _show_files(self):
        self.fvar.set("已选 %d 个：%s%s"
                      % (len(self.files),
                         "；".join(os.path.basename(x) for x in self.files[:4]),
                         " …" if len(self.files) > 4 else ""))
        self.set_stage("已选 %d 个文件，选操作后点「执行」" % len(self.files))

    def clear(self):
        if self.busy:
            return
        self.files = []
        self.fvar.set("（还没选文件）")
        self.set_stage("已清空")

    def pick_bv_chapters(self):
        """输入 B 站 BV 号 → 检测章节 → 选一个，起止时间自动填进剪切范围。"""
        if self.busy:
            return
        win = tk.Toplevel(self.root)
        win.title("B站章节检测")
        win.geometry("520x170+300+200")
        win.transient(self.root)
        win.grab_set()
        ttk.Label(win, text="输入 B 站 BV 号或视频链接：", font=self.ui).pack(
            anchor="w", padx=12, pady=(12, 4))
        e = tk.Entry(win, width=52, font=self.ui)
        e.pack(padx=12)
        e.insert(0, "BV")
        ttk.Label(win, text="检测到章节后选一个，起止自动填进剪切范围。",
                  foreground="#888", font=self.ui).pack(anchor="w", padx=12, pady=(6, 0))

        def go():
            t = e.get().strip()
            m = re.search(r"BV[0-9A-Za-z]{10}", t)
            if not m:
                messagebox.showinfo("没认出 BV 号", "贴带 BV 号的链接或直接填 BV 号", parent=win)
                return
            bv = m.group(0)
            win.destroy()
            self.set_stage("正在检测章节：%s …" % bv, "busy")

            def work():
                import net
                cid = 0
                try:
                    pages = net.view_pages(bv)
                    if pages:
                        cid = int(pages[0].get("cid") or 0)
                except Exception:
                    pass
                vod = {}
                if cid:
                    try:
                        vod = net.player_vod(bv, cid) or {}
                    except Exception:
                        vod = {}
                self.post(lambda: self._apply_chapters(bv, vod.get("segments") or []))
            threading.Thread(target=work, daemon=True).start()

        ttk.Button(win, text="检测", command=go).pack(pady=(8, 12))

    def _apply_chapters(self, bv, segs):
        if not self.alive():
            return
        if not segs:
            self.set_stage("这个视频没有公开章节信息（需要 UP 主标注过章节）", "warn")
            return
        self._chapters = segs
        win = tk.Toplevel(self.root)
        win.title("章节列表 · %s" % bv)
        win.geometry("560x420+320+160")
        win.transient(self.root)
        win.grab_set()
        ttk.Label(win, text="检测到 %d 个章节，双击或选中后确认，起止填进剪切范围："
                  % len(segs), font=self.ui).pack(anchor="w", padx=12, pady=(12, 6))
        tv = ttk.Treeview(win, columns=("rng", "name"), show="headings", height=12)
        tv.heading("rng", text="时间范围")
        tv.heading("name", text="章节名")
        tv.column("rng", width=170, anchor="w")
        tv.column("name", width=330, anchor="w")
        tv.pack(fill="both", expand=True, padx=12)
        for i, s in enumerate(segs, 1):
            tv.insert("", "end", iid=str(i),
                      values=("%s - %s" % (_fmt_t(s["from"]), _fmt_t(s["to"])),
                              s["name"] or ("章节 %d" % i)))

        def pick(_e=None):
            sel = tv.selection()
            if not sel:
                return
            s = self._chapters[int(sel[0]) - 1]
            self.e_a.delete(0, "end")
            self.e_a.insert(0, _fmt_t(s["from"]))
            self.e_b.delete(0, "end")
            self.e_b.insert(0, _fmt_t(s["to"]))
            win.destroy()
            self.set_stage("已按章节填好 %s - %s，选好文件点「执行」剪切"
                           % (_fmt_t(s["from"]), _fmt_t(s["to"])))
        tv.bind("<Double-1>", pick)
        ttk.Button(win, text="填入选中章节", command=pick).pack(pady=8)

    # ---------- 执行 ----------
    def run(self):
        if self.busy or self.fired[0]:
            return
        self.fired[0] = True
        if not self.files:
            self.fired[0] = False
            self.set_stage("先点「选文件」挑文件")
            return
        op = self.op.get()
        if op == "join" and len(self.files) < 2:
            self.fired[0] = False
            self.set_stage("拼接至少要 2 个文件（选文件时可多选）")
            return
        a = _sec(self.e_a.get()) or 0.0
        bs = self.e_b.get().strip()
        b = _sec(bs) if bs else 0.0
        if op == "cut":
            if a <= 0 and not bs:
                self.fired[0] = False
                self.set_stage("剪切要填起点（如 0:30 或 90），终点留空=到结尾")
                return
            if b and b <= a:
                self.fired[0] = False
                self.set_stage("终点要晚于起点（现在 %.1f ≤ %.1f）" % (b, a))
                return
        ff = FB.find_ffmpeg() or ""
        self.busy = True
        self.cancel = threading.Event()
        self.lock(True)
        self.pbar["value"] = 0
        self.pct.set("")
        self.set_stage("开始%s…" % ("剪切" if op == "cut" else "拼接"), "busy")
        self.say("─" * 44)

        def work():
            try:
                if op == "cut":
                    p = self._do_cut(self.files[0], a, b, ff, self._dst_base("剪辑"))
                else:
                    p = self._do_join(self.files, ff, self._dst_base("拼接"))
                mb = os.path.getsize(str(p)) / 1048576.0
                def ui():
                    if not self.alive():
                        return
                    self.busy = False
                    self.fired[0] = False
                    self.lock(False)
                    self.set_prog(1.0)
                    self.set_stage("✓ 完成：%s（%.1f MB）→ %s" % (p.name, mb, NM.out_dir("剪辑")))
                    self.say("✓ 已保存：%s" % p)
                    self.say("✓ 大小 %.1f MB" % mb)
                self.post(ui)
            except Exception as exc:
                _msg = str(exc)[:200]
                def ui():
                    if not self.alive():
                        return
                    self.busy = False
                    self.fired[0] = False
                    self.lock(False)
                    self.set_stage("✗ %s失败：%s" % ("剪切" if op == "cut" else "拼接",
                                   _msg[:90]), "err")
                    self.say("失败：" + _msg)
                self.post(ui)
        threading.Thread(target=work, daemon=True).start()

    def _dst_base(self, suffix):
        stem = re.sub(r"\.[^.]+$", "", os.path.basename(self.files[0]))[:50]
        return NM.out_dir("剪辑") / ("%s_%s" % (stem, suffix))

    def _need_ff(self, resume):
        """没 ffmpeg 时拦下并记录意图（装完自动续）；返回是否可用。"""
        ff = FB.find_ffmpeg() or ""
        if ff and os.path.isfile(ff):
            return True
        self._resume = resume
        self.say("需要转码组件：点「装转码组件」，装完会自动继续这次操作")
        raise RuntimeError("需要转码组件（点「装转码组件」后自动继续；或改用 WAV 文件零组件操作）")

    def _do_cut(self, src, a, b, ff, dst_base):
        """剪切：WAV 走零依赖 PCM 切片；其余 ffmpeg 流复制（秒级）。"""
        ext = os.path.splitext(src)[1].lower()
        if ext == ".wav":
            _od = NM.out_dir()
            _od.mkdir(parents=True, exist_ok=True)
            dst = NM.unique_final(_od / (dst_base.name + ".wav"), lambda s: self.say(s))
            return _cut_wav(src, dst, a, b, self.say)
        self._need_ff(("cut", src, a, b))
        _od = NM.out_dir()
        _od.mkdir(parents=True, exist_ok=True)
        dst = NM.unique_final(_od / (dst_base.name + (ext or ".mp4")),
                              lambda s: self.say(s))
        args = ["-ss", "%.3f" % a]
        if b > a:
            args += ["-to", "%.3f" % b]
        args += ["-i", src, "-c", "copy"]
        ok, why = self._run_ff_simple(args, dst)
        if not ok:
            raise RuntimeError(why)
        return dst

    def _do_join(self, paths, ff, dst_base):
        """拼接：全 WAV 零依赖；其余 ffmpeg concat 流复制。"""
        exts = {os.path.splitext(p)[1].lower() for p in paths}
        if exts == {".wav"}:
            _od = NM.out_dir()
            _od.mkdir(parents=True, exist_ok=True)
            dst = NM.unique_final(_od / (dst_base.name + ".wav"), lambda s: self.say(s))
            return _join_wav(paths, dst, self.say)
        self._need_ff(("join", list(paths), 0, 0))
        _od = NM.out_dir()
        _od.mkdir(parents=True, exist_ok=True)
        ext = list(exts)[0] if len(exts) == 1 else ".mp4"
        dst = NM.unique_final(_od / (dst_base.name + ext), lambda s: self.say(s))
        lst = _od / ("_concat_%d.txt" % int(time.time() * 1000 % 100000000))
        with open(str(lst), "w", encoding="utf-8") as fo:
            for p in paths:
                fo.write("file '%s'\n" % str(p).replace("'", r"'\''"))
        ok, why = self._run_ff_simple(
            ["-f", "concat", "-safe", "0", "-i", str(lst), "-c", "copy"], dst)
        try:
            lst.unlink(missing_ok=True)
        except Exception:
            pass
        if not ok:
            raise RuntimeError(why + "（提示：只有同编码参数才能流复制拼接；不同格式先各自转成相同格式再拼）")
        return dst

    def _run_ff_simple(self, args, dst):
        """流复制级 ffmpeg 执行：600 秒上限、取消终止、中文报错。"""
        ff = FB.find_ffmpeg() or ""
        cmd = [ff, "-hide_banner", "-loglevel", "error", "-y"] + args + [str(dst)]
        try:
            proc = subprocess.Popen(cmd, stdout=subprocess.DEVNULL,
                                    stderr=subprocess.PIPE, text=True,
                                    errors="replace")
        except Exception as exc:
            return False, "转码程序起不来：%s" % str(exc)[:120]
        try:
            _err = proc.communicate(timeout=600)[1]
        except Exception:
            try:
                proc.terminate()
            except Exception:
                pass
            if self.cancel.is_set():
                return False, "已取消"
            return False, "处理超时（600 秒上限）"
        if proc.returncode != 0:
            tail = [l for l in (_err or "").strip().splitlines() if l.strip()][-3:]
            _msg = "；".join(tail) or ("返回码 %d" % proc.returncode)
            return False, "ffmpeg 报错：%s" % CC.humanize_ff_error(_msg)
        return True, ""

    # ---------- 取消 / 安装 / 打开目录 ----------
    def on_cancel(self):
        if not self.busy:
            self.set_stage("当前没有正在进行的操作")
            return
        self.cancel.set()
        self.set_stage("正在取消…", "warn")
        self.say("已请求取消")

    def install_component(self):
        """复用按需安装窗；若有被拦下的操作，装完自动续起。"""
        resume = getattr(self, "_resume", None)

        def _after():
            self.post(self._resume_run)
        IU.show_installer(self, "ffmpeg",
                          on_done=lambda _p: (_after() if resume else self.post(lambda: (
                              self.set_stage("✓ 组件就绪，可以点「执行」了"),
                              self.say("转码组件已放进程序目录，整目录拷走即可携带")))),
                          on_cancel=lambda: self.post(lambda: self.set_stage(
                              "已取消安装", "warn")))

    def _resume_run(self):
        r = getattr(self, "_resume", None)
        self._resume = None
        if not r or not self.alive():
            return
        self.set_stage("✓ 组件就绪，正在继续刚才的操作…")
        self.say("转码组件已放进程序目录，整目录拷走即可携带")
        op, src, a, b = r
        self._bg_run((self._do_cut if op == "cut" else self._do_join),
                     src, a, b)

    def _bg_run(self, fn, src, a, b):
        """装完组件后续跑：收尾与 run() 同款。"""
        self.busy = True
        self.cancel = threading.Event()
        self.lock(True)

        def work():
            try:
                p = fn(src, a, b, FB.find_ffmpeg() or "", self._dst_base("剪辑" if fn is self._do_cut else "拼接"))
                mb = os.path.getsize(str(p)) / 1048576.0
                def ui():
                    if not self.alive():
                        return
                    self.busy = False
                    self.lock(False)
                    self.set_prog(1.0)
                    self.set_stage("✓ 完成：%s（%.1f MB）" % (p.name, mb))
                    self.say("✓ 已保存：%s" % p)
                self.post(ui)
            except Exception as exc:
                _msg = str(exc)[:200]
                def ui():
                    if not self.alive():
                        return
                    self.busy = False
                    self.lock(False)
                    self.set_stage("✗ 失败：%s" % _msg[:90], "err")
                    self.say("失败：" + _msg)
                self.post(ui)
        threading.Thread(target=work, daemon=True).start()

    # ---------- 宿主接口（安装窗需要） ----------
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
            os.startfile(str(NM.out_dir("剪辑")))
        except Exception:
            try:
                subprocess.Popen(["xdg-open", str(NM.out_dir("剪辑"))])
            except Exception:
                self.set_stage("输出目录：%s" % NM.out_dir())

    def close(self):
        self.cancel.set()
        self.fired[0] = False
        self.busy = False
        try:
            self.root.destroy()
        except Exception:
            pass