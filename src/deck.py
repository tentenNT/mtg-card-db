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
        m = re.match(r"^(\d+)\s+(.+?)(?:\s+\(([A-Za-z0-9]+)\)\s+(\S+))?$",
                     line)
        if m and cur is not None:
            cur.append((int(m.group(1)), m.group(2).strip(),
                        m.group(3).lower() if m.group(3) else None,
                        m.group(4)))
    return main, side


def lookup(con, name, set_code=None, collector_number=None):
    """カードを引く。セットと番号があれば印刷も特定して rarity を付ける。"""
    row = con.execute(
        "SELECT * FROM cards WHERE name_en = ?", (name,)).fetchone()
    if row is None:  # 両面カードの表面名で引く
        row = con.execute(
            "SELECT * FROM cards WHERE name_en LIKE ?",
            (name + " //%",)).fetchone()
    if row is None:
        return None
    result = dict(row)
    if set_code and collector_number:
        printing = con.execute(
            """SELECT rarity FROM printings
               WHERE oracle_id = ? AND set_code = ?
                 AND collector_number = ?""",
            (row["oracle_id"], set_code, collector_number)).fetchone()
        if printing is None:
            result["printing_mismatch"] = f"{set_code} {collector_number}"
        else:
            result["printing_rarity"] = printing[0]
    return result


def report(con, main_deck, side, rotate_on, fmt="arena"):
    missing, mismatched = [], []
    for e in main_deck + side:
        row = lookup(con, e[1], e[2], e[3])
        if row is None:
            missing.append(e[1])
        elif row.get("printing_mismatch"):
            mismatched.append(f"{e[1]} ({row['printing_mismatch']})")
    if missing:
        raise ValueError(f"DBに無いカード: {missing}")
    if mismatched:
        raise ValueError(f"指定された印刷がDBに無い: {mismatched}")

    def roles(row):
        tags = {r[0] for r in con.execute(
            "SELECT slug FROM tagger_tags WHERE oracle_id = ?",
            (row["oracle_id"],))}
        return "・".join(label for slug, label in ROLE_LABELS
                         if slug in tags) or "-"

    out = []

    def table(entries, title):
        out.append(f"\n## {title}（{sum(e[0] for e in entries)}枚）\n")
        out.append("| 枚数 | 日本語名 | コスト | タイプ | 役割 | 落ちる |")
        out.append("|---|---|---|---|---|---|")
        for n, name, set_code, num in entries:
            r = lookup(con, name, set_code, num)
            ja = r["name_ja"] or f"{name}（日本語版なし）"
            drops = not legal_on(con, r["oracle_id"], rotate_on, fmt)
            out.append(
                f"| {n} | {ja} | {r['mana_cost'] or '-'} "
                f"| {r['type_line']} | {roles(r)} "
                f"| {'**落ちる**' if drops else ''} |")

    table(main_deck, "メイン")
    if side:
        table(side, "サイドボード")

    curve, types, rarity = Counter(), Counter(), Counter()
    rotating, cmc_sum, cmc_n = [], 0.0, 0
    for n, name, set_code, num in main_deck:
        r = lookup(con, name, set_code, num)
        rarity[r.get("printing_rarity") or latest_rarity(con, r["oracle_id"])] += n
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
        if not legal_on(con, r["oracle_id"], rotate_on, fmt):
            rotating.append(f"{r['name_ja'] or name}×{n}")
    side_rarity, side_rotating = Counter(), []
    for n, name, set_code, num in side:
        r = lookup(con, name, set_code, num)
        side_rarity[r.get("printing_rarity") or latest_rarity(con, r["oracle_id"])] += n
        if not legal_on(con, r["oracle_id"], rotate_on, fmt):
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
    ap.add_argument("--format", choices=["paper", "arena"], default="arena")
    ap.add_argument("deck")
    args = ap.parse_args()
    main_deck, side = parse_deck(Path(args.deck).read_text(encoding="utf-8"))
    con = connect(args.db)
    try:
        print(report(con, main_deck, side, args.rotate_on, args.format))
    except ValueError as e:
        print(f"# {e}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
