# -*- coding: utf-8 -*-
"""AI 判别档位存档（relai 相关性判别，v7.6 接入）。

四档：
    off    = 完全不跑判别（模型都不加载，恒放行；用户核心诉求：可彻底关闭）
    loose  = 只拦最板的（相关概率 < 0.05 才标，几乎只认模型硬规则）
    normal = 平衡（< 0.30 标记；默认档）
    strict = 从严（< 0.55 标记，宁可多滤不漏）

文件：程序同目录 BiliWavAI判别档位.json；原子写（tmp+replace）；坏值回落 normal。
环境变量 RELAI_LEVEL 优先级最高（排障/测试用，不落盘）。
被打 ai_bad 标记的条目是否剔除，仍由既有「设置/本次筛选」机制决定——
软标记，不一刀切，AI 永远不直接挡用户。
"""
import json
import os
import sys
from pathlib import Path

LEVELS = ("off", "loose", "normal", "strict")
THRESH = {"loose": 0.05, "normal": 0.30, "strict": 0.55}
LEVEL_DESC = {"off": "关闭", "loose": "宽松", "normal": "平衡（默认）", "strict": "严格"}
FILE = "BiliWavAI判别档位.json"


def _paths():
    """存档位置：冻结 EXE 旁 → 模块旁（跟 format_state 同一哲学）。"""
    out = []
    try:
        if getattr(sys, "frozen", False):
            out.append(Path(sys.executable).resolve().parent / FILE)
    except Exception:
        pass
    try:
        out.append(Path(__file__).resolve().parent / FILE)
    except Exception:
        pass
    seen, uniq = set(), []
    for p in out:
        s = str(p)
        if s not in seen:
            seen.add(s)
            uniq.append(p)
    return uniq


def load():
    """当前档位：环境变量 > 存档 > normal。永不抛异常。"""
    try:
        lv = os.environ.get("RELAI_LEVEL", "").strip().lower()
        if lv in LEVELS:
            return lv
    except Exception:
        pass
    for p in _paths():
        try:
            if not p.is_file():
                continue
            lv = str(json.loads(p.read_text(encoding="utf-8")).get("level", "")).strip().lower()
            if lv in LEVELS:
                return lv
        except Exception:
            continue
    return "normal"


def save(level, path=None):
    """写档（原子写）。path 参数供测试重定向；写失败静默不影响主流程。"""
    level = str(level).strip().lower()
    if level not in LEVELS:
        return False
    targets = [Path(path)] if path else _paths()
    for p in targets:
        try:
            p.parent.mkdir(parents=True, exist_ok=True)
            tmp = str(p) + ".tmp"
            with open(tmp, "w", encoding="utf-8") as fh:
                json.dump({"level": level}, fh, ensure_ascii=False, indent=1)
            os.replace(tmp, str(p))
            return True
        except Exception:
            continue
    return False