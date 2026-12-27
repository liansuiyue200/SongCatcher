# -*- coding: utf-8 -*-
"""
relai.train — 训练入口（SGD 逻辑回归 + 负样本数据增强 + CLI）

用法（在项目根目录，即本文件上级目录执行）：
    python3 relai/train.py --data data/seed_samples.json --out relai/weights.json
    python3 relai/train.py --data a.jsonl b.jsonl --out relai/weights.json --epochs 40

数据格式（两种任选，可混用）：
· JSON 数组：  [{"query": "...", "title": "...", "uploader": "", "desc": "", "label": 1}, ...]
· JSONL 行：   每行一条同上结构

label: 1 = 相关（就是这首歌/这个查询要找的歌）
       0 = 不相关（伴奏/翻唱/铃声/蹭关键词文案…）
"""
from __future__ import annotations

import argparse
import json
import random
import sys
from typing import Dict, List

try:  # pragma: no cover
    from . import core
    from . import classifier as _clf
except Exception:  # pragma: no cover
    sys.path.insert(0, __file__.rsplit("/", 1)[0])
    import core  # type: ignore
    import classifier as _clf  # type: ignore


# ---------------------------------------------------------------------------
# 数据加载
# ---------------------------------------------------------------------------
def load_samples(paths: List[str]) -> List[Dict[str, object]]:
    out: List[Dict[str, object]] = []
    for p in paths:
        with open(p, "r", encoding="utf-8") as fh:
            first = fh.read(1)
            fh.seek(0)
            if first == "[":
                data = json.load(fh)
                if isinstance(data, list):
                    out.extend(data)
            else:
                for line in fh:
                    line = line.strip()
                    if not line or line.startswith("//"):
                        continue
                    try:
                        out.append(json.loads(line))
                    except json.JSONDecodeError:
                        continue  # 忍耐坏行，训练不中断
    return out


def validate_sample(s: Dict[str, object]) -> bool:
    try:
        int(s["label"])
        str(s["query"])
        str(s["title"])
        return True
    except Exception:
        return False


# ---------------------------------------------------------------------------
# 负样本增强：把正标题与负词组合成「标题带负词的脏条目」，教模型警惕词面
# ---------------------------------------------------------------------------
_NEG_TEMPLATES = [
    "《%s》%s伴奏",
    "%s 翻唱 cover",
    "【钢琴版】%s",
    "%s（铃声剪辑 30 秒）",
    "%s DJ版 加速",
    "%s 教学 教程",
    "%s 纯音乐 无人声",
    "%s 串烧 合集",
    "%s - 吉他谱 教程",
    "%s remix 混音",
]


def augment(samples: List[Dict[str, object]], rng: random.Random) -> List[Dict[str, object]]:
    neg_titles = [str(s["title"]) for s in samples if int(s["label"]) == 0]
    extra: List[Dict[str, object]] = []
    for s in samples:
        if int(s["label"]) != 1:
            continue
        title = str(s["title"])
        # 每个正样本造 2 条带负词的仿冒标题
        for _ in range(2):
            tpl = rng.choice(_NEG_TEMPLATES)
            cnt = tpl.count("%s")
            fake = tpl % (title, "") if cnt == 2 else (tpl % (title,) if cnt == 1 else title)
            extra.append({
                "query": s["query"],
                "title": fake,
                "uploader": str(s.get("uploader", "")),
                "desc": str(s.get("desc", "")),
                "label": 0,
            })
        # 再从全局负标题池抽 1 条配上同 query（同歌不同坑）
        if neg_titles:
            extra.append({
                "query": s["query"],
                "title": rng.choice(neg_titles),
                "uploader": "",
                "desc": "",
                "label": 0,
            })
    return samples + extra


# ---------------------------------------------------------------------------
# 训练主流程
# ---------------------------------------------------------------------------
def train(samples: List[Dict[str, object]], epochs: int = 30, lr: float = 0.05,
          seed: int = 20261226, l2: float = 1e-5, val_ratio: float = 0.2,
          verbose: bool = True) -> tuple:
    rng = random.Random(seed)
    clean = [s for s in samples if validate_sample(s)]
    dropped = len(samples) - len(clean)
    if dropped and verbose:
        print(f"[warn] 丢弃无效样本 {dropped} 条")

    # 划分训练/验证（训练内再增强，验证集保持原始分布）
    idx = list(range(len(clean)))
    rng.shuffle(idx)
    n_val = max(1, int(len(clean) * val_ratio)) if len(clean) >= 10 else 0
    val_idx = set(idx[:n_val])
    train_raw = [clean[i] for i in range(len(clean)) if i not in val_idx]
    val = [clean[i] for i in range(len(clean)) if i in val_idx]

    train = augment(train_raw, rng)
    pos = sum(1 for s in train if int(s["label"]) == 1)
    neg = len(train) - pos
    pos_weight = min(4.0, neg / max(1, pos))  # 类别均衡：正样本梯度加权
    if verbose:
        print(f"样本：原始 {len(clean)} → 训练 {len(train)}（正 {pos}/负 {neg}，"
              f"正样本权重 ×{pos_weight:.1f}）｜验证 {len(val)}")

    model = _clf.RelevanceModel()
    best_val_acc, best_snapshot, patience, bad = 0.0, None, 6, 0
    order = list(range(len(train)))

    for ep in range(1, epochs + 1):
        rng.shuffle(order)
        total_loss = 0.0
        for i in order:
            s = train[i]
            w = pos_weight if int(s["label"]) == 1 else 1.0
            total_loss += model.fit_example(
                str(s["query"]), str(s["title"]), int(s["label"]),
                str(s.get("uploader", "")), str(s.get("desc", "")),
                lr=lr, l2=l2, weight=w,
            )
        if val:
            metrics = _clf.evaluate(model, val)
            acc = metrics["acc"]
            if verbose:
                print(f"epoch {ep:>3}  loss={total_loss / max(1, len(train)):.4f}  "
                      f"val_acc={acc:.3f}  val_recall_pos={metrics['recall_pos']:.3f}  "
                      f"val_precision_neg={metrics['precision_neg']:.3f}")
            if acc > best_val_acc:
                best_val_acc, bad = acc, 0
                best_snapshot = dict(model.weights), model.bias, model.trained_n
            else:
                bad += 1
                if bad >= patience:
                    if verbose:
                        print(f"[early-stop] 连续 {patience} 轮无提升，停在第 {ep} 轮")
                    break
        elif verbose:
            print(f"epoch {ep:>3}  loss={total_loss / max(1, len(train)):.4f}")

    if best_snapshot:
        model.weights, model.bias, model.trained_n = best_snapshot  # 回滚到最佳
    return model, best_val_acc or 0.0


def main() -> int:
    ap = argparse.ArgumentParser(description="relai 训练器")
    ap.add_argument("--data", nargs="+", required=True, help="样本文件（json/jsonl）")
    ap.add_argument("--out", default="relai/weights.json", help="模型输出路径")
    ap.add_argument("--epochs", type=int, default=30)
    ap.add_argument("--lr", type=float, default=0.05)
    ap.add_argument("--l2", type=float, default=1e-5)
    ap.add_argument("--seed", type=int, default=20261226)
    ap.add_argument("--quiet", action="store_true")
    args = ap.parse_args()

    samples = load_samples(args.data)
    if not samples:
        print("[error] 没读到有效样本，检查 --data 路径与格式", file=sys.stderr)
        return 1

    model, val_acc = train(samples, epochs=args.epochs, lr=args.lr, l2=args.l2,
                           seed=args.seed, verbose=not args.quiet)
    model.save(args.out)
    if not args.quiet:
        print(f"[done] 模型已保存 → {args.out}（权重 {len(model.weights)} 项，"
              f"训练样本步数 {model.trained_n}，最佳 val_acc={val_acc:.3f}）")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())