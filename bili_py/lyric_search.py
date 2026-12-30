# -*- coding: utf-8 -*-
"""lyric_search.py · 歌词找歌（v7.8 新增，按钮 9；v7.9 接入听音写字）。
哼两句歌词（不用准）→ 网易云歌词库搜出含这段词的歌 →
弹窗让你选「搜音频」还是「搜视频」→
  音频：走音乐窗（app.py）现成批量队列——逐首弹候选窗、可多选下载、断点续跑；
  视频：开视频搜索窗（video_dl.py）逐首自动搜索+排队多选下载。
v7.9 新增「听音写字」：选个音频/视频 → singasr(whisper.cpp) 听出唱词 →
自动转简体后直接填进搜索框（想换词可改）→ 一键搜歌。
引擎与模型（约150MB）首次使用自动下载，只用标准库；失败不影响手打歌词搜索。
全程复用既有链路，本窗只做"歌词 → 歌单"与流程编排。
"""
import threading
import urllib.parse
import urllib.request
import json
import time
import tkinter as tk
from pathlib import Path
from tkinter import ttk, messagebox, scrolledtext, filedialog
from naming import out_dir

from ui import (pick_ui_font, pick_ui_font_bold, scrollable_frame,
                fit_to_screen, bind_wheel, BoundedUIQueue)
import version as _V


def _netease_lyric_search(lyric, log=None):
    """网易云歌词搜索（type=1006）：返回 [{song, author, id, duration_ms}]。
    只用标准库；失败返回 []（调用方给中文提示）。
    """
    log = log or (lambda s: None)
    url = "https://music.163.com/api/search/get/web"
    data = urllib.parse.urlencode({"s": lyric, "type": "1006", "limit": "30"}).encode()
    h = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
         "Referer": "https://music.163.com/",
         "Content-Type": "application/x-www-form-urlencoded"}
    req = urllib.request.Request(url, data=data, headers=h)
    with urllib.request.urlopen(req, timeout=12) as r:
        d = json.loads(r.read().decode("utf-8", "ignore"))
    songs = ((d or {}).get("result") or {}).get("songs") or []
    out = []
    for s in songs:
        name = (s.get("name") or "").strip()
        if not name:
            continue
        ar = "/".join((a.get("name") or "").strip()
                      for a in (s.get("artists") or []) if (a.get("name") or "").strip())
        out.append({"song": name, "author": ar,
                    "id": str(s.get("id") or ""),
                    "duration": int(s.get("duration") or 0) / 1000.0})
    return out


def clean_lyric_line(t):
    """歌词片段清理：去掉来源站引用号/空段/超长段。"""
    t = (t or "").strip().strip("“”\"«»【】[]()（）")
    return " ".join(t.split())


# ================= 听音写字（v7.9：singasr 唱词识别 → 填入搜索框） =================
# ASR 状态记忆（模块级，跨窗口实例复用；只存布尔与路径，不存大对象）
_ASR_STATE = {"tested": False, "ok": False, "model": "base"}
_ASR_CANCEL = {"flag": False}


def _asr_load():
    """导入 singasr（与 bili_py 同目录的独立包）。失败返回 None。"""
    try:
        from singasr import asr
        return asr
    except Exception:
        return None


def _asr_cancelled():
    return bool(_ASR_CANCEL.get("flag"))


def _t2s_map():
    """复用 relai 的繁→简映射表（覆盖高频字，未收录字原样保留）。"""
    try:
        from relai import core as _rc
        return getattr(_rc, "_T2S", None)
    except Exception:
        return None


def _asr_pick_text(text):
    """转写全文 → 搜索框用的一句词：
    1) 去括号内容（和声/注释/（现场）之类干扰） 2) 繁转简 3) 取首个像歌词的短句。
    """
    import re as _re
    t = _re.sub(r"[（(【\[][^）)】\]]{1,24}[）)】\]]", " ", text or "")
    m = _t2s_map()
    if m:
        t = t.translate(m)
    t = clean_lyric_line(t)
    if not t:
        return ""
    parts = [p for p in _re.split(r"[。！？；;.!?]+", t) if len(p.strip()) >= 4]
    return parts[0].strip() if parts else t[:24]


def _asr_segments_text(segments, max_sec=90.0):
    """拼接前 max_sec 秒内的分段文本（长音频只取开头，省时间）。"""
    chunks = []
    for seg in segments or []:
        try:
            if float(seg.get("start", 0)) > max_sec:
                break
        except Exception:
            pass
        tx = (seg.get("text") or "").strip()
        if tx:
            chunks.append(tx)
    return " ".join(chunks)


class LyricSearchWindow:
    _last = None   # 最近一个歌词窗实例（video_dl 完成钩子回查用）

    def __init__(self, root, home_cb=None):
        self.root = root
        self.home_cb = home_cb
        LyricSearchWindow._last = self
        self.ui = pick_ui_font(root)
        self.ui_bold = pick_ui_font_bold(root)
        self.hits = []          # 歌词搜索结果
        self.chosen = []        # 勾选的歌
        self.searching = False
        self._all_done = False
        self._auto_probe = {"on": False}
        self._proc = {"on": False}
        self._auto_vq = []
        self._auto_vrunning = False
        self.uiq = BoundedUIQueue()
        self._pump_uiq()
        root.title("歌词找歌 · BiliWav " + _V.APP_VERSION)
        root.geometry("960x720+140+40")
        root.minsize(840, 620)
        f = scrollable_frame(root)
        _pad = ttk.Frame(f, padding=16)
        _pad.pack(fill="both", expand=True)
        f = _pad
        ttk.Label(f, text="歌词找歌", font=self.ui_bold).pack(anchor="w")
        ttk.Label(f, text="哼两句歌词就行，不用准——大致对上就能找到歌（模糊匹配）。"
                  "也可以点「听音写字」选个音频/视频，AI 听出唱词自动填进来。"
                  "找到后选「搜音频」或「搜视频」：音频走候选窗逐首确认（可多选），"
                  "视频开搜索窗自动逐首搜、你多选排队下载。",
                  foreground="#777", wraplength=880, font=self.ui).pack(anchor="w", pady=(2, 8))
        self.stvar = tk.StringVar(value="就绪")
        self.stage_lab = ttk.Label(f, textvariable=self.stvar, foreground="#888",
                                   wraplength=880, font=self.ui)
        self.stage_lab.pack(anchor="w")
        self.dl_meter = None
        inp = ttk.Frame(f)
        inp.pack(fill="x", pady=(8, 4))
        ttk.Label(inp, text="歌词片段", font=self.ui).pack(side="left")
        self.e_lyric = tk.Entry(inp, width=52, font=self.ui)
        self.e_lyric.pack(side="left", padx=6, fill="x", expand=True)
        self.e_lyric.bind("<Return>", self.search)
        self.b_asr = ttk.Button(inp, text="🎤 听音写字", command=self.listen_and_fill)
        self.b_asr.pack(side="left", padx=(2, 0))
        ttk.Label(inp, text="歌曲数", font=self.ui).pack(side="left", padx=(10, 0))
        self.v_limit = tk.StringVar(value="15")
        ttk.Combobox(inp, width=5, state="readonly", textvariable=self.v_limit,
                     values=("5", "10", "15", "20")).pack(side="left", padx=6)
        self.result = tk.StringVar(value="（还没搜）")
        ttk.Label(f, textvariable=self.result, foreground="#a60",
                  wraplength=880, font=self.ui).pack(anchor="w", pady=(4, 2))
        self._res_host = ttk.Frame(f)   # 歌词命中列表容器（勾选多选）
        self._res_host.pack(fill="x", pady=(0, 4))
        self.box = scrolledtext.ScrolledText(f, height=9, wrap="word",
                                             font=self.ui, spacing1=3,
                                             spacing3=3, padx=8, pady=6)
        self.box.pack(fill="both", expand=True, pady=(0, 8))
        self.box.configure(state="disabled")
        ttk.Label(f, text=("按钮说明：听音写字＝选个音频/视频，AI 听出唱词填进上面搜索框"
                  "（首次需下载约150MB识别组件）｜搜歌词＝只找歌不下｜搜音频＝勾选的歌进音乐窗候选逐首确认"
                  "（候选窗内可多选一起下）｜搜视频＝开视频搜索窗逐首自动搜，"
                  "多选排队下载｜获取下载链接＝后台按歌名探链接，回来在候选窗里选"),
                  foreground="#999", wraplength=880, font=self.ui).pack(
                side="bottom", anchor="w", before=self.box, pady=(0, 4))
        bar = ttk.Frame(f.master._sf_host)
        bar.pack(side="bottom", fill="x", before=f.master._sf_canvas)
        ttk.Separator(f.master._sf_host).pack(side="bottom", fill="x", before=f.master._sf_canvas)
        self.b_search = ttk.Button(bar, text="搜歌词", command=self.search)
        self.b_search.pack(side="left")
        self.b_audio = ttk.Button(bar, text="搜音频", command=lambda: self.start_download("audio"),
                                  state="disabled")
        self.b_audio.pack(side="left", padx=4)
        self.b_video = ttk.Button(bar, text="搜视频", command=lambda: self.start_download("video"),
                                  state="disabled")
        self.b_video.pack(side="left")
        self.b_probe = ttk.Button(bar, text="获取下载链接", command=self.probe_links,
                                  state="disabled")
        self.b_probe.pack(side="left", padx=4)
        self.b_save = ttk.Button(bar, text="💾 保存歌词文件", command=self.save_lrc)
        self.b_save.pack(side="left", padx=4)
        self.b_home = ttk.Button(bar, text="主界面", command=self.go_home)
        self.b_home.pack(side="right")
        fit_to_screen(root)
        self.post(lambda: self.set_stage("就绪：贴一段歌词点「搜歌词」，或点「听音写字」选个音频让 AI 听"))

    # ---------- 基建（与其它窗口同款） ----------
    def alive(self):
        try:
            return bool(self.root.winfo_exists())
        except Exception:
            return False

    def post(self, fn):
        self.uiq.put_nowait(fn)

    def _pump_uiq(self):
        if not self.alive():
            return
        for _ in range(200):
            try:
                fn = self.uiq.get_nowait()
            except Exception:
                break
            try:
                fn()
            except Exception:
                pass
        try:
            self.root.after(100, self._pump_uiq)
        except Exception:
            pass

    def set_stage(self, s, tone="ok"):
        if getattr(self, "_last_stage", None) == s:
            return
        self._last_stage = s
        self.stvar.set(s)
        self.stage_lab.configure(foreground={"ok": "#0a6", "busy": "#a60",
                                             "warn": "#b60", "err": "#c33"}.get(tone, "#0a6"))

    def log(self, s):
        try:
            from ui import bounded_log_append
            bounded_log_append(self.box, s)
        except Exception:
            pass

    def go_home(self):
        if callable(self.home_cb):
            self.home_cb()

    def _lock(self, busy):
        for b in (self.b_search, self.b_audio, self.b_video, self.b_probe, self.b_asr):
            b.configure(state="disabled" if busy else "normal")
        if not busy and self.hits:
            self._arm_choice_buttons()

    def _arm_choice_buttons(self):
        self.b_audio.configure(state="normal")
        self.b_video.configure(state="normal")
        self.b_probe.configure(state="normal")

    # ---------- 歌词搜索 ----------
    def search(self, _e=None):
        if self.searching:
            return
        raw = self.e_lyric.get().strip()
        lyric = clean_lyric_line(raw)
        if len(lyric) < 4:
            self.set_stage("先贴一段歌词（至少 4 个字；不用准，大致对上就行）", "warn")
            return
        self.searching = True
        self._lock(True)
        self.set_stage("🔎 正在按歌词搜歌（模糊匹配）…", "busy")
        self.result.set("搜索中…")
        def work():
            hits, err = [], ""
            try:
                hits = _netease_lyric_search(lyric)
            except Exception as exc:
                err = "%s：%s" % (type(exc).__name__, str(exc)[:120])
            self.post(lambda: self._got_hits(hits, err, lyric))
        threading.Thread(target=work, daemon=True).start()

    # ---------- 听音写字（v7.9） ----------
    def listen_and_fill(self):
        """选音频/视频 → singasr 听唱词 → 转简体填进搜索框（可改）→ 不自动搜。"""
        if getattr(self, "asr_busy", False):
            return
        p = filedialog.askopenfilename(
            title="选音频/视频（AI 听唱词，取开头 90 秒内的一句）",
            filetypes=[("音频/视频", "*.mp3 *.m4a *.wav *.flac *.aac *.ogg *.mp4 *.mkv *.mov *.webm"),
                       ("所有文件", "*.*")],
            initialdir=str(out_dir()) if out_dir().is_dir() else None)
        if not p:
            return
        src = Path(p)
        self.asr_busy = True
        _ASR_CANCEL["flag"] = False
        for b in (self.b_search, self.b_audio, self.b_video, self.b_probe):
            b.configure(state="disabled")
        self.b_asr.configure(text="⏹ 停止", command=self._asr_cancel_click)
        self.set_stage("🎧 AI 正在听：%s（首次需下载约 150MB 识别组件，之后秒开）"
                       % src.name[:40], "busy")
        self.result.set("识别中…")

        def work():
            ok, phrase, detail = False, "", ""
            asr = _asr_load()
            if asr is None:
                detail = "singasr 组件不齐（重装本程序可修复）；也可以直接手打歌词搜"
            else:
                try:
                    _ = asr.engine.ensure_engine  # 引擎在位检查（缺了会触发下载或报错）
                    have_engine = asr.engine.find_engine() is not None
                    have_model = asr.engine.find_model(_ASR_STATE.get("model", "base")) is not None
                    if not (have_engine and have_model):
                        self.post(lambda: self.set_stage(
                            "还没装识别组件，正在后台下载（约 150MB，只在首次）…", "busy"))
                    r = asr.transcribe(src, model=_ASR_STATE.get("model", "base"),
                                       lang="zh", want_srt=False, want_txt=True,
                                       timeout=1800,
                                       log=lambda s: self.post(
                                           lambda ss=s: self.log("  " + str(ss)[:120])))
                    try:
                        if r and r.get("txt"):
                            Path(str(r["txt"])).unlink(missing_ok=True)  # 临时唱词文件用完即清
                    except Exception:
                        pass
                    if _asr_cancelled():
                        detail = "已取消"
                    elif r is None:
                        detail = "没听出来（文件损坏/无清晰人声/组件缺失，详见日志）；试试换一段更清晰的开头"
                    else:
                        text = _asr_segments_text(r.get("segments")) or (r.get("text") or "")
                        phrase = _asr_pick_text(text)
                        ok = bool(phrase)
                        if not ok:
                            detail = "听出了内容但没法当歌词用（可能是纯音乐或纯噪音）"
                except Exception as exc:
                    detail = "%s：%s" % (type(exc).__name__, str(exc)[:140])

            def ui():
                if not self.alive():
                    return
                self.asr_busy = False
                self._lock(False)
                self.b_asr.configure(text="🎤 听音写字", command=self.listen_and_fill)
                if ok:
                    self.e_lyric.delete(0, "end")
                    self.e_lyric.insert(0, phrase)
                    self.set_stage("✓ 听到了：「%s」——不对就改几个字，点「搜歌词」" % phrase[:30])
                    self.log("🎧 听音写字：%s → 「%s」" % (src.name[:32], phrase[:40]))
                elif _asr_cancelled():
                    self.set_stage("听音写字已取消", "warn")
                else:
                    self.result.set("没听出来")
                    self.set_stage("听音写字没成：%s" % detail[:110], "err")
                    self.log("✗ 听音写字失败（%s）：%s" % (src.name[:32], detail))
            self.post(ui)
        threading.Thread(target=work, daemon=True).start()

    def _asr_cancel_click(self):
        _ASR_CANCEL["flag"] = True
        self.set_stage("正在取消…（当前这段听完就停）", "warn")

    def _got_hits(self, hits, err, lyric):
        self.searching = False
        if not self.alive():
            return
        self._lock(False)
        self.hits = hits
        self._render_table(hits)
        if err:
            self.set_stage("歌词搜索没完成：%s（网络恢复后再点一次）" % err[:100], "err")
            self.log("歌词搜索出错：" + err)
            return
        n = len(hits)
        if not n:
            self.result.set("没找到含这段词的歌：换一句更特别/更少见的词再试")
            self.set_stage("没找到：换个片段（越有辨识度越好找）", "warn")
            return
        prev = "、".join("%s-%s" % (h["song"], (h["author"].split("/")[0] if h["author"] else "佚名"))
                         for h in hits[:5])
        self.result.set("找到 %d 首：%s%s" % (n, prev, " …" if n > 5 else ""))
        self.set_stage("✓ 找到 %d 首。勾选想要的（默认全勾），点「搜音频」或「搜视频」" % n)
        self.log("═" * 44)
        self.log("歌词「%s」→ %d 首" % (lyric[:40], n))
        for h in hits:
            d = int(h["duration"])
            self.log("  · %s - %s%s" % (h["song"], h["author"] or "佚名",
                                        "（%d:%02d）" % (d // 60, d % 60) if d else ""))

    def tv_list(self):
        return []

    # ---------- 结果表 ----------
    def _render_table(self, hits):
        for w in self.root.winfo_children():
            pass
        body = getattr(self, "_res_host", None)
        if body is None:
            return
        for c in body.winfo_children():
            c.destroy()
        self._checks = {}
        head = ttk.Frame(body)
        head.pack(fill="x")
        ttk.Button(head, text="全选/全不选", width=12,
                   command=self._toggle_all).pack(side="left")
        ttk.Label(head, text="（默认全勾；只想要几首就点掉不要的）",
                  foreground="#999", font=self.ui).pack(side="left", padx=8)
        for i, h in enumerate(hits):
            row = ttk.Frame(body)
            row.pack(fill="x", pady=1)
            v = tk.StringVar(value="1")
            cb = ttk.Checkbutton(row, variable=v)
            cb.pack(side="left")
            d = int(h["duration"])
            txt = "%02d. %s —— %s%s" % (i + 1, h["song"], h["author"] or "佚名",
                                        "　%d:%02d" % (d // 60, d % 60) if d else "")
            ttk.Label(row, text=txt, font=self.ui).pack(side="left", padx=(4, 0))
            self._checks[i] = v
        bind_wheel(body, body)

    def _toggle_all(self):
        if not getattr(self, "_checks", None):
            return
        turn_off = all(x.get() == "1" for x in self._checks.values())
        for v in self._checks.values():
            v.set("0" if turn_off else "1")

    def _chosen(self):
        out = []
        for i, v in (getattr(self, "_checks", {}) or {}).items():
            try:
                if v.get() == "1":
                    out.append(self.hits[i])
            except Exception:
                pass
        return out

    # ---------- 保存歌词文件（v7.9.2：听音写字的本意就是拿歌词） ----------
    def save_lrc(self):
        """给选中的歌拉网易云 LRC 歌词，存成 .lrc 到 BiliWav下载/歌词/。
        听音写字识别出的词本来就是为了拿歌词文件——直接保存，不必先下整首歌。"""
        if getattr(self, "asr_busy", False):
            return
        songs = self._chosen()
        if not songs:
            self.set_stage("先勾选至少一首再保存", "warn")
            return
        import naming as _NM
        outd = _NM.out_dir("歌词")
        self.set_stage("正在拉取 %d 首的歌词…" % len(songs), "busy")
        self.b_save.configure(state="disabled")
        okn = [0]
        def work():
            for h in songs:
                try:
                    import re as _re
                    url = "https://music.163.com/api/song/lyric?lv=1&kv=1&tv=-1&id=%s" % h.get("id", "")
                    req = urllib.request.Request(url, headers={
                        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)",
                        "Referer": "https://music.163.com/"})
                    with urllib.request.urlopen(req, timeout=12) as r:
                        d = json.loads(r.read().decode("utf-8", "ignore"))
                    lrc = ((d or {}).get("lrc") or {}).get("lyric") or ""
                    if not lrc.strip():
                        self.post(lambda hh=h: self.log("  ✗ 没拿到歌词：%s" % hh["song"][:30]))
                        continue
                    safe = _re.sub(r'[\\/:*?"<>|]', "_", "%s - %s" %
                                   (h["song"], (h["author"] or "佚名").split("/")[0]))[:70]
                    fp = outd / (safe + ".lrc")
                    fp.write_text(lrc, encoding="utf-8")
                    okn[0] += 1
                    self.post(lambda s=str(fp): self.log("  ✓ %s" % s))
                except Exception as exc:
                    self.post(lambda hh=h, e=exc: self.log(
                        "  ✗ %s：%s" % (hh["song"][:24], str(e)[:80])))
            def fin():
                self.b_save.configure(state="normal")
                if okn[0]:
                    self.set_stage("✓ 已保存 %d/%d 份歌词 → BiliWav下载/歌词/" % (okn[0], len(songs)))
                else:
                    self.set_stage("一份都没拿到（纯音乐/版权受限概率高），已写进日志", "warn")
            self.post(fin)
        threading.Thread(target=work, daemon=True).start()

    # ---------- 类型选择弹窗 ----------
    def start_download(self, kind=None):
        hits = self.hits
        if not hits:
            self.set_stage("先点「搜歌词」找到歌", "warn")
            return
        self.chosen = self._chosen()
        if not self.chosen:
            self.set_stage("先勾选至少一首（列表里默认全勾，点掉不要的）", "warn")
            return
        top = tk.Toplevel(self.root)
        top.title("选择：搜音频还是搜视频？")
        top.geometry("560x300+260+180")
        top.transient(self.root)
        top.grab_set()
        preview = "、".join("%s-%s" % (h["song"], (h["author"].split("/")[0] if h["author"] else "佚名"))
                            for h in self.chosen[:4])
        ttk.Label(top, text=("已勾选 %d 首：%s%s" % (len(self.chosen), preview,
                   " …" if len(self.chosen) > 4 else "")),
                  wraplength=500, font=self.ui).pack(anchor="w", padx=16, pady=(14, 4))
        ttk.Label(top, text="接下来拿这些歌去搜什么？", font=self.ui_bold).pack(anchor="w", padx=16)
        mode = tk.StringVar(value=kind or "audio")
        tf = ttk.Frame(top)
        tf.pack(anchor="w", padx=24, pady=6)
        ttk.Radiobutton(tf, text="搜音频（逐首弹候选窗，可多选一起下；下载的是歌的声音）",
                        value="audio", variable=mode).pack(anchor="w", pady=2)
        ttk.Radiobutton(tf, text="搜视频（开视频搜索窗逐首自动搜，你多选排队下载）",
                        value="video", variable=mode).pack(anchor="w", pady=2)
        auto_v = tk.BooleanVar(value=False)
        self._auto_probe = {"on": False}
        ttk.Checkbutton(tf, text="（仅视频）后台自动探链接：搜完自动多选排队下，"
                        "不再每首要我点「下载选中」",
                        variable=auto_v, command=lambda: self._auto_probe.update(
                            {"on": bool(auto_v.get())})).pack(anchor="w", padx=(20, 0), pady=2)
        row = ttk.Frame(top)
        row.pack(side="bottom", pady=10)
        def go():
            top.destroy()
            self._launch(mode.get())
        ttk.Button(row, text="开始", command=go).pack(side="left", padx=8)
        ttk.Button(row, text="取消", command=top.destroy).pack(side="left")

    # ---------- 编排 ----------
    def _launch(self, kind):
        songs = [dict(h) for h in self.chosen]
        if kind == "audio":
            self._launch_audio(songs)
        else:
            self._launch_video(songs)

    def _launch_audio(self, songs):
        self.set_stage("→ 交给音乐窗：%d 首，逐首弹候选窗（可多选下载；可点「停止批次」中断）"
                       % len(songs), "busy")
        self.log("→ 音频路径：交给音乐窗批量队列 %d 首" % len(songs))
        try:
            import app as _app
        except Exception as exc:
            messagebox.showerror("音乐窗起不来", str(exc)[:160], parent=self.root)
            return
        inst = getattr(_app, "_LYRIC_APP", None)
        fresh = False
        if inst is None or not self._win_ok(inst):
            host = tk.Toplevel(self.root)
            host.geometry("1080x780+110+30")
            host.minsize(900, 640)
            inst = _app.App(host, home_cb=self._audio_home)
            _app._LYRIC_APP = inst
            self._audio_host = host
            fresh = True
        items = [{"song": h["song"], "author": h["author"]} for h in songs]
        inst._lyric_queue = list(items)
        inst.batch = list(items)
        inst.batch_idx = 0
        inst.batch_active = True
        inst.batch_tag = ""
        inst._batch_busy = False
        inst.batch_doc = None
        try:
            from ui import button_state
            button_state(inst.btn, False)
            button_state(inst.stop_btn, True)
        except Exception:
            pass
        inst.log("═" * 44)
        inst.log("♪ 歌词找歌：%d 首进队列（搜音频）" % len(items))
        inst._batch_next()

    def _audio_home(self):
        # 音乐窗点「主界面」：收掉音乐窗、清队列注册、回主界面
        try:
            import app as _app
            _app._LYRIC_APP = None
        except Exception:
            pass
        try:
            if getattr(self, "_audio_host", None) is not None:
                self._audio_host.destroy()
        except Exception:
            pass
        self.go_home()

    def _win_ok(self, w):
        try:
            return bool(w.root.winfo_exists())
        except Exception:
            return False

    def _launch_video(self, songs):
        self.set_stage("→ 开视频搜索窗：逐首自动搜索「歌名 作者」…", "busy")
        self.log("→ 视频路径：自动逐首搜索 %d 首" % len(songs))
        try:
            import video_dl as _vd
        except Exception as exc:
            messagebox.showerror("视频窗起不来", str(exc)[:160], parent=self.root)
            return
        inst = getattr(_vd, "_LYRIC_VWIN", None)
        if inst is None or not self._win_ok(inst):
            host = tk.Toplevel(self.root)
            host.geometry("1100x760+110+30")
            host.minsize(920, 640)
            inst = _vd.VideoWindow(host, mode="search", home_cb=self._video_home)
            _vd._LYRIC_VWIN = inst
            _vd.VideoWindow._last = inst   # 完成钩子按最近窗找队列宿主
            self._video_host = host
        if inst is None:
            messagebox.showerror("视频窗", "视频搜索窗没建起来", parent=self.root)
            return
        try:
            inst.e_q.delete(0, "end")
        except Exception:
            pass
        self._auto_vq = [("%s %s" % (h["song"], h["author"])).strip() for h in songs]
        self._auto_vrunning = True
        self.log("　视频自动队列：%d 首（搜完一首自动搜下一首）" % len(self._auto_vq))
        self._video_pump()

    def _video_home(self):
        try:
            import video_dl as _vd
            _vd._LYRIC_VWIN = None
            _vd.VideoWindow._last = None
        except Exception:
            pass
        try:
            if getattr(self, "_video_host", None) is not None:
                self._video_host.destroy()
        except Exception:
            pass
        self.go_home()

    def _video_pump(self):
        """视频自动队列（单步）：取队头一首填进视频搜索窗并触发搜索。
        上一首是否搜完由视频窗的完成钩子 _lyric_queue_search_done() 回调
        on_vsearch_done() 推进——绝不在 UI 线程里 sleep 等结果。
        """
        if not self._auto_vrunning or not self.alive():
            return
        if not self._auto_vq:
            self._auto_vrunning = False
            self._all_done = True
            self.set_stage("✓ 歌词找歌：视频全部搜完。在视频窗里多选要下的，点「下载选中」")
            return
        try:
            import video_dl as _vd
            inst = _vd._LYRIC_VWIN
        except Exception:
            inst = None
        if inst is None or not self._win_ok(inst):
            self._auto_vrunning = False
            self.set_stage("视频窗被关了，自动搜索停止（可重新点「搜视频」）", "warn")
            return
        q = self._auto_vq.pop(0)
        self._vq_current = q
        inst.e_q.delete(0, "end")
        inst.e_q.insert(0, q)
        n_done = len(self.chosen) - len(self._auto_vq) - 1
        self.set_stage("→ [视频 %d/%d] 搜：%s" % (n_done + 1, len(self.chosen), q[:40]), "busy")
        self.log("　[视频 %d/%d] %s" % (n_done + 1, len(self.chosen), q))
        auto = bool(self._auto_probe.get("on"))
        inst._lyric_auto = auto
        inst.search()
        # 搜索已交出去；完成后由 video_dl 的 _lyric_queue_search_done() 推进

    def on_vsearch_done(self):
        """视频窗搜完一首（成功或失败）回调：勾选全部结果并推进下一首。"""
        if not self._auto_vrunning or not self.alive():
            return
        try:
            import video_dl as _vd
            inst = _vd._LYRIC_VWIN
        except Exception:
            inst = None
        if inst is not None and self._win_ok(inst) and getattr(inst, "items", None):
            try:
                iids = [k for k in inst.tv.get_children() if k != "__none__"]
                if iids:
                    inst.tv.selection_set(iids)
                    self.log("　　已自动勾选 %d 条（%s）"
                             % (len(iids), (self._vq_current or "")[:32]))
            except Exception:
                pass
        self.root.after(150, self._video_pump)

    def probe_links(self):
        """后台按歌名探各平台链接（轻量）：完成列在日志，回音乐窗/视频窗挑着下。"""
        hits = self.hits
        if not hits:
            self.set_stage("先点「搜歌词」", "warn")
            return
        chosen = self._chosen() or hits[:1]
        self.b_probe.configure(state="disabled")
        self.set_stage("后台探测 %d 首的平台链接…" % len(chosen), "busy")
        def work():
            lines = []
            try:
                import providers as PV
                for h in chosen[:8]:
                    q = "%s %s" % (h["song"], h["author"])
                    try:
                        got = PV.search_links(h["song"], h["author"]) or []
                        names = "、".join(sorted({g["platform"] for g in got})) or "没找到"
                        lines.append("· %s → %s" % (q[:36], names))
                    except Exception as e:
                        lines.append("· %s → 探测失败 %s" % (q[:36], str(e)[:50]))
            except Exception as e:
                lines.append("探测出错：%s" % str(e)[:100])
            def ui():
                if not self.alive():
                    return
                self.b_probe.configure(state="normal")
                self.log("─" * 30 + " 链接探测")
                for s in lines:
                    self.log("  " + s)
                self.set_stage("✓ 链接探测完（见日志）。正式下载请点「搜音频」或「搜视频」")
            self.post(ui)
        threading.Thread(target=work, daemon=True).start()
