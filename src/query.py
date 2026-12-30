#!/usr/bin/env python3
"""カードDBを検索する。

使い方:
  python3 src/query.py --db cards.sqlite3 --name ラノワール
  python3 src/query.py --db cards.sqlite3 --color G --type Creature --cmc 1
  python3 src/query.py --db cards.sqlite3 --tag ramp --legal-on 2027-02-03
"""
import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from common import connect, latest_rarity


def search(con, name=None, color=None, type_=None, cmc=None, tag=None,
           legal=None, limit=50, fmt="paper", arena=False):
    where, params = [], []
    if name:
        where.append("(c.name_en LIKE ? OR c.name_ja LIKE ?)")
        params += [f"%{name}%", f"%{name}%"]
    if color:
        where.append("c.colors LIKE ?")
        params.append(f"%{color}%")
    if type_:
        where.append("c.type_line LIKE ?")
        params.append(f"%{type_}%")
    if cmc is not None:
        where.append("c.cmc = ?")
        params.append(cmc)
    if tag:
        where.append(
            "EXISTS (SELECT 1 FROM tagger_tags t "
            "WHERE t.oracle_id = c.oracle_id AND t.slug = ?)")
        params.append(tag)
    if arena:
        where.append("c.arena = 1")
    if legal:
        where.append("c.banned = 0")
        if fmt == "arena":
            where.append("c.arena = 1")
        column = "standard_until_arena" if fmt == "arena" else "standard_until"
        where.append(
            "EXISTS (SELECT 1 FROM printings p JOIN sets s "
            "ON s.code = p.set_code WHERE p.oracle_id = c.oracle_id "
            "AND s.released_at <= ? "
            f"AND (s.{column} IS NULL OR s.{column} >= ?))")
        params += [legal, legal]
    sql = "SELECT c.* FROM cards c"
    if where:
        sql += " WHERE " + " AND ".join(where)
    sql += " ORDER BY c.cmc, c.name_en LIMIT ?"
    params.append(limit)
    return con.execute(sql, params).fetchall()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--db", default="cards.sqlite3")
    ap.add_argument("--name")
    ap.add_argument("--color")
    ap.add_argument("--type", dest="type_")
    ap.add_argument("--cmc", type=float)
    ap.add_argument("--tag")
    ap.add_argument("--legal-on", dest="legal")
    ap.add_argument("--format", choices=["paper", "arena"], default="paper")
    ap.add_argument("--arena", action="store_true",
                    help="MTG Arenaで使えるカードだけ")
    ap.add_argument("--limit", type=int, default=50)
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args()
    con = connect(args.db)
    rows = search(con, args.name, args.color, args.type_, args.cmc,
                  args.tag, args.legal, args.limit, args.format, args.arena)
    if args.json:
        print(json.dumps([dict(r) for r in rows], ensure_ascii=False,
                         indent=2))
        return 0
    for r in rows:
        ja = r["name_ja"] or "（日本語版なし）"
        print(f"{ja} / {r['name_en']} {r['mana_cost'] or ''} "
              f"{r['type_line']} [{latest_rarity(con, r['oracle_id'])}]")
    print(f"# {len(rows)} cards", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
