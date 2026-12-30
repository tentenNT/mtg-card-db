#!/usr/bin/env python3
"""アリーナ形式デッキリストをDBの情報で日本語レポートにする。

使い方: python3 src/deck.py --db cards.sqlite3 deck.txt [--rotate-on 2027-02-03]
レアリティは最新印刷のもので、生成コストは見積もり。
"""
import argparse
import json
import re
import sys
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from common import connect, latest_rarity, legal_on

ROLE_LABELS = [
    ("landfall", "上陸"), ("ramp", "ランプ"), ("mana-rock", "マナ加速"),
    ("removal", "除去"), ("card-advantage", "アドバンテージ"),
    ("draw", "ドロー"), ("tutor", "サーチ"),
    ("token-generator", "トークン生成"), ("counterspell", "打ち消し"),
    ("bounce", "バウンス"), ("protection", "保護"),
    ("graveyard-hate", "墓地対策"), ("recursion", "再帰"),
    ("lifegain", "ライフゲイン"), ("evasion", "回避能力"),
    ("mana-sink", "マナの使い道"), ("hate", "妨害"),
    ("discount-self", "自己割引"),
]


def parse_deck(text):
    main, side, cur = [], [], None
    for line in text.splitlines():
        line = line.strip()
        if not line:
            continue
        if line.lower() == "deck":
            cur = main
            continue
        if line.lower() == "sideboard":
            cur = side
            continue
        m = re.match(r"^(\d+)\s+(.+)$", line)
        if m and cur is not None:
            cur.append((int(m.group(1)), m.group(2).strip()))
    return main, side


def lookup(con, name):
    row = con.execute(
        "SELECT * FROM cards WHERE name_en = ?", (name,)).fetchone()
    if row is None:  # 両面カードの表面名で引く
        row = con.execute(
            "SELECT * FROM cards WHERE name_en LIKE ?",
            (name + " //%",)).fetchone()
    return row


def report(con, main_deck, side, rotate_on):
    missing = [n for _, n in main_deck + side if lookup(con, n) is None]
    if missing:
        raise ValueError(f"DBに無いカード: {missing}")

    def roles(row):
        tags = {r[0] for r in con.execute(
            "SELECT slug FROM tagger_tags WHERE oracle_id = ?",
            (row["oracle_id"],))}
        return "・".join(label for slug, label in ROLE_LABELS
                         if slug in tags) or "-"

    out = []

    def table(entries, title):
        out.append(f"\n## {title}（{sum(n for n, _ in entries)}枚）\n")
        out.append("| 枚数 | 日本語名 | コスト | タイプ | 役割 | 落ちる |")
        out.append("|---|---|---|---|---|---|")
        for n, name in entries:
            r = lookup(con, name)
            ja = r["name_ja"] or f"{name}（日本語版なし）"
            drops = not legal_on(con, r["oracle_id"], rotate_on)
            out.append(
                f"| {n} | {ja} | {r['mana_cost'] or '-'} "
                f"| {r['type_line']} | {roles(r)} "
                f"| {'**落ちる**' if drops else ''} |")

    table(main_deck, "メイン")
    if side:
        table(side, "サイドボード")

    curve, types, rarity = Counter(), Counter(), Counter()
    rotating, cmc_sum, cmc_n = [], 0.0, 0
    for n, name in main_deck:
        r = lookup(con, name)
        rarity[latest_rarity(con, r["oracle_id"])] += n
        if "Land" in r["type_line"]:
            types["土地"] += n
        else:
            curve[int(r["cmc"])] += n
            cmc_sum += r["cmc"] * n
            cmc_n += n
            for t, label in [("Creature", "クリーチャー"),
                             ("Instant", "インスタント"),
                             ("Sorcery", "ソーサリー"),
                             ("Enchantment", "エンチャント"),
                             ("Artifact", "アーティファクト"),
                             ("Planeswalker", "プレインズウォーカー")]:
                if t in r["type_line"]:
                    types[label] += n
                    break
        if not legal_on(con, r["oracle_id"], rotate_on):
            rotating.append(f"{r['name_ja'] or name}×{n}")
    side_rarity, side_rotating = Counter(), []
    for n, name in side:
        r = lookup(con, name)
        side_rarity[latest_rarity(con, r["oracle_id"])] += n
        if not legal_on(con, r["oracle_id"], rotate_on):
            side_rotating.append(f"{r['name_ja'] or name}×{n}")

    out.append("\n## 集計\n")
    out.append("- マナカーブ（土地除く）: " + " / ".join(
        f"{c}マナ {curve[c]}枚" for c in sorted(curve)))
    if cmc_n:
        out.append(f"- 平均マナ総量（土地除く）: {cmc_sum / cmc_n:.2f}")
    out.append("- タイプ別: " + " / ".join(
        f"{k} {v}枚" for k, v in types.items()))
    out.append("- レアリティ（メイン）: " + " / ".join(
        f"{k} {v}枚" for k, v in rarity.items()))
    out.append("- レアリティ（サイド）: " + " / ".join(
        f"{k} {v}枚" for k, v in side_rarity.items()))
    out.append(f"- {rotate_on}時点で合法でない（メイン）: "
               f"{', '.join(rotating) or 'なし'}")
    out.append(f"- {rotate_on}時点で合法でない（サイド）: "
               f"{', '.join(side_rotating) or 'なし'}")
    return "\n".join(out)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--db", default="cards.sqlite3")
    ap.add_argument("--rotate-on", default="2027-02-03")
    ap.add_argument("deck")
    args = ap.parse_args()
    main_deck, side = parse_deck(Path(args.deck).read_text(encoding="utf-8"))
    con = connect(args.db)
    try:
        print(report(con, main_deck, side, args.rotate_on))
    except ValueError as e:
        print(f"# {e}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
