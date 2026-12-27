# -*- coding: utf-8 -*-
"""
relai.predict — 预测 CLI

单条模式：
    python3 relai/predict.py --query "晴天 周杰伦" --title "晴天 MV 官方完整版"
    python3 relai/predict.py --query "晴天" --title "晴天钢琴版伴奏" --explain

批量模式（json/jsonl，字段同训练数据，逐条输出）：
    python3 relai/predict.py --file data/seed_samples.json --model relai/weights.json

不给 --model 时用内置默认权重（若 relai/weights.json 存在则自动加载）。
"""
from __future__ import annotations

import argparse
import json
import os
import sys

try:  # pragma: no cover
    from . import classifier as _clf
except Exception:  # pragma: no cover
    sys.path.insert(0, __file__.rsplit("/", 1)[0])
    import classifier as _clf  # type: ignore


def load_model(path: str):
    if path and os.path.exists(path):
        return _clf.RelevanceModel.load(path)
    return _clf.RelevanceModel()  # 空模型：仅偏置+规则层，仍可用


def main() -> int:
    ap = argparse.ArgumentParser(description="relai 预测器")
    ap.add_argument("--query", help="歌曲名 / 用户查询")
    ap.add_argument("--title", help="候选条目标题")
    ap.add_argument("--uploader", default="", help="UP主（可选）")
    ap.add_argument("--desc", default="", help="可选，简介")
    ap.add_argument("--file", help="批量模式：json/jsonl 文件")
    ap.add_argument("--model", default="relai/weights.json", help="模型路径")
    ap.add_argument("--explain", action="store_true", help="输出逐特征解释")
    args = ap.parse_args()

    model = load_model(args.model)

    if args.file:
        rows = []
        with open(args.file, "r", encoding="utf-8") as fh:
            first = fh.read(1)
            fh.seek(0)
            if first == "[":
                data = json.load(fh)
                if isinstance(data, list):
                    rows = data
            else:
                for line in fh:
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        rows.append(json.loads(line))
                    except json.JSONDecodeError:
                        continue
        ok = 0
        for r in rows:
            out = model.predict(str(r["query"]), str(r["title"]),
                                str(r.get("uploader", "")), str(r.get("desc", "")))
            tag = "相关" if out["relevant"] else "不相关"
            want = "相关" if int(r.get("label", 0)) == 1 else "不相关"
            mark = "✓" if tag == want else "✗"
            ok += 1 if mark == "✓" else 0
            print(f"{mark} [{tag}] q={r['query']!r} t={r['title']!r} "
                  f"score={out['score']} via={out['via']}")
            if args.explain:
                print(model.explain(str(r["query"]), str(r["title"]),
                                    str(r.get("uploader", "")), str(r.get("desc", ""))))
        print(f"---- 批量 {len(rows)} 条，命中标注 {ok}/{len(rows)} ----")
        return 0

    if not (args.query and args.title):
        ap.error("单条模式需要 --query 与 --title（或用 --file 批量）")

    out = model.predict(args.query, args.title, args.uploader, args.desc)
    print(f"结论：{'相关' if out['relevant'] else '不相关'}  "
          f"score={out['score']}  prob={out['prob']}  via={out['via']}")
    if args.explain:
        print(model.explain(args.query, args.title, args.uploader, args.desc))
    return 0 if out["relevant"] else 2  # 退出码：0=相关 2=不相关


if __name__ == "__main__":
    raise SystemExit(main())