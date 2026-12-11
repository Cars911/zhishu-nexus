"""历史记忆保留策略的手工入口：看一个用户占了多少，或按「只留最近 N 条轮次」清理。

默认只统计（dry-run），要真删必须显式 --apply。

用法::

    cd ai-backend
    python ../scripts/prune_past_memory.py --owner NX_xxxxxxxxxxxxxxxx
    python ../scripts/prune_past_memory.py --owner NX_xxxxxxxxxxxxxxxx --keep 2000 --apply
"""
from __future__ import annotations

import argparse
import sys
from collections import Counter
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1] / "ai-backend"
sys.path.insert(0, str(BACKEND))

import knowledge_service as ks  # noqa: E402
from services import past_memory as pm  # noqa: E402


def summarize(owner: str, collection: str = pm.COLLECTION) -> dict:
    col = ks._get_collection(collection, None)
    metas = col.get(include=["metadatas"]).get("metadatas") or []
    mine = [m for m in metas if m and str(m.get("owner")) == owner]
    kinds = Counter(str(m.get("kind") or "(legacy)") for m in mine)
    docs = {str(m.get("doc_id")) for m in mine if m.get("doc_id")}
    turns = {str(m.get("doc_id")) for m in mine if m.get("kind") == "turn"}
    return {"chunks": len(mine), "docs": len(docs), "turns": len(turns), "kinds": dict(kinds)}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="历史记忆：统计 / 按轮次保留清理")
    parser.add_argument("--owner", required=True, help="用户 uid（NX_ 开头）")
    parser.add_argument("--keep", type=int, default=None, help="保留最近多少条轮次（默认读 PAST_MEMORY_MAX_TURNS）")
    parser.add_argument("--collection", default=pm.COLLECTION)
    parser.add_argument("--apply", action="store_true", help="真的删除；不加只统计")
    args = parser.parse_args(argv)

    before = summarize(args.owner, args.collection)
    print(f"owner={args.owner}")
    print(f"  片段 {before['chunks']} / 文档 {before['docs']} / 自动轮次 {before['turns']}")
    print(f"  分类 {before['kinds']}")
    print(f"  保留策略 {args.keep if args.keep is not None else pm.turn_limit()} 条轮次")

    if not args.apply:
        print("  这是 dry-run；确认后加 --apply 才会真删（只删 kind=turn）")
        return 0

    removed = pm.prune_turns(args.owner, keep=args.keep, collection=args.collection)
    after = summarize(args.owner, args.collection)
    print(f"  已回收 {removed} 条；剩余轮次 {after['turns']} / 片段 {after['chunks']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
