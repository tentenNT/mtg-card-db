#!/usr/bin/env python3
"""カードDBを構築する。

通常は Scryfall のセット単位検索で取得する。
--from-dir を付けると、保存済みJSON（<set>.json と <set>.ja.json）から
オフラインで構築する。テストと再現確認用。

使い方:
  python3 src/build.py --db cards.sqlite3 [--tagger oracle-tags.jsonl.gz]
  python3 src/build.py --db cards.sqlite3 --from-dir fixtures/
"""
import argparse
import datetime
import os
import gzip
import json
import sys
import time
import re
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from common import connect, init_schema, load_sets

API = "https://api.scryfall.com/cards/search"
HEADERS = {
    "User-Agent": "mtg-card-db/0.1 (personal card database; contact via GitHub)",
    "Accept": "application/json",
}


def fetch_search(query):
    """Scryfall検索をページ送りで全件取得する。"""
    url = API + "?" + urllib.parse.urlencode(
        {"q": query, "unique": "prints", "order": "set"})
    out = []
    first_request = True
    while url:
        req = urllib.request.Request(url, headers=HEADERS)
        try:
            with urllib.request.urlopen(req, timeout=60) as res:
                data = json.load(res)
        except urllib.error.HTTPError as e:
            if e.code == 404 and first_request:
                # 最初のリクエストの404だけ「該当なし」とする
                # （日本語印刷が無いセットなど）。ページ途中の404は
                # 不完全な取得になるため例外にする。
                return out
            raise
        first_request = False
        out.extend(data.get("data", []))
        url = data.get("next_page") if data.get("has_more") else None
        if url:
            time.sleep(0.1)  # Scryfall の推奨間隔 50-100ms
    return out


def ja_name(card):
    """日本語印刷名。両面カードは表面を採る。無ければ None。"""
    if card.get("printed_name"):
        return card["printed_name"]
    faces = card.get("card_faces") or []
    if faces:
        return faces[0].get("printed_name")
    return None


def ja_text(card):
    """日本語印刷テキスト。両面カードは面ごとに連結する。無ければ None。"""
    if card.get("printed_text"):
        return card["printed_text"]
    faces = card.get("card_faces") or []
    texts = [f.get("printed_text", "") for f in faces]
    if any(texts):
        return "\n//\n".join(texts)
    return None


def upsert_card(con, card):
    faces = card.get("card_faces") or [card]
    front = faces[0]
    oracle_text = "\n//\n".join(f.get("oracle_text", "") for f in faces)
    con.execute(
        """INSERT INTO cards (oracle_id, name_en, mana_cost, cmc, type_line,
               oracle_text, colors, color_identity, power, toughness, keywords,
               arena, banned, produced_mana, loyalty)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
           ON CONFLICT(oracle_id) DO UPDATE SET
             name_en=excluded.name_en, mana_cost=excluded.mana_cost,
             cmc=excluded.cmc, type_line=excluded.type_line,
             oracle_text=excluded.oracle_text, colors=excluded.colors,
             color_identity=excluded.color_identity, power=excluded.power,
             toughness=excluded.toughness, keywords=excluded.keywords,
             arena=MAX(cards.arena, excluded.arena),
             banned=excluded.banned,
             produced_mana=excluded.produced_mana,
             loyalty=excluded.loyalty""",
        (
            card["oracle_id"], card["name"],
            card.get("mana_cost") or front.get("mana_cost"),
            card.get("cmc"), card.get("type_line"), oracle_text,
            "".join(card.get("colors") or front.get("colors") or []),
            "".join(card.get("color_identity") or []),
            front.get("power"), front.get("toughness"),
            json.dumps(card.get("keywords", []), ensure_ascii=False),
            1 if "arena" in (card.get("games") or []) else 0,
            1 if (card.get("legalities") or {}).get("standard") == "banned" else 0,
            json.dumps(card["produced_mana"]) if card.get("produced_mana") else None,
            card.get("loyalty") or front.get("loyalty"),
        ),
    )
    if card.get("card_faces"):
        for i, face in enumerate(card["card_faces"]):
            con.execute(
                """INSERT INTO faces (oracle_id, face_index, name_en, mana_cost,
                       type_line, oracle_text, power, toughness, loyalty)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                   ON CONFLICT(oracle_id, face_index) DO UPDATE SET
                     name_en=excluded.name_en, mana_cost=excluded.mana_cost,
                     type_line=excluded.type_line,
                     oracle_text=excluded.oracle_text, power=excluded.power,
                     toughness=excluded.toughness, loyalty=excluded.loyalty""",
                (card["oracle_id"], i, face.get("name"), face.get("mana_cost"),
                 face.get("type_line"), face.get("oracle_text"),
                 face.get("power"), face.get("toughness"), face.get("loyalty")),
            )
    image = (card.get("image_uris") or front.get("image_uris") or {}).get("normal")
    con.execute(
        """INSERT INTO printings (scryfall_id, oracle_id, set_code,
               collector_number, rarity, released_at, image_uri)
           VALUES (?, ?, ?, ?, ?, ?, ?)
           ON CONFLICT(scryfall_id) DO UPDATE SET
             rarity=excluded.rarity, image_uri=excluded.image_uri""",
        (card["id"], card["oracle_id"], card["set"],
         card.get("collector_number"), card.get("rarity"),
         card.get("released_at"), image),
    )


JA_CHARS = re.compile(r"[\u3040-\u30ff\u4e00-\u9fff]")


def ja_best(ja_cards):
    """oracle_id ごとに日本語名と日本語本文を独立に選ぶ。

    日本語印刷の中にも名前や本文が英語のままのものがあるため、
    名前・本文それぞれについて、日本語の文字を含むものを優先し、
    その中では最新の印刷を選ぶ。片方だけ日本語の印刷同士を
    組み合わせても、もう片方を失わない。
    """
    best_name = {}
    best_text = {}
    for card in ja_cards:
        oid = card["oracle_id"]
        released = card.get("released_at", "")
        name = ja_name(card)
        if name:
            score = (bool(JA_CHARS.search(name)), released)
            if oid not in best_name or score > best_name[oid][0]:
                best_name[oid] = (score, name)
        text = ja_text(card)
        if text:
            score = (bool(JA_CHARS.search(text)), released)
            if oid not in best_text or score > best_text[oid][0]:
                best_text[oid] = (score, text)
    best = {}
    for oid in set(best_name) | set(best_text):
        best[oid] = (
            best_name[oid][1] if oid in best_name else None,
            best_text[oid][1] if oid in best_text else None,
        )
    return best


def apply_ja_names(con, ja_cards):
    """oracle_id ごとに日本語印刷名と印刷テキストを入れる。"""
    best = ja_best(ja_cards)
    for oid, (name, text) in best.items():
        con.execute(
            "UPDATE cards SET name_ja = ?, oracle_text_ja = ? "
            "WHERE oracle_id = ?", (name, text, oid))
    return len(best)


def ja_missing_targets(con, ja_cards):
    """対象セット内の日本語印刷で名前・本文が埋まらないカード。

    日本語印刷が範囲外セットにだけあるカード（再録先にだけ
    日本語が登録されている等）を、範囲外検索の対象にする。
    """
    best = ja_best(ja_cards)
    targets = []
    for oid, oracle_text in con.execute(
            "SELECT oracle_id, oracle_text FROM cards"):
        name, text = best.get(oid, (None, None))
        if not (name and JA_CHARS.search(name)):
            targets.append(oid)
        elif oracle_text and oracle_text.strip() and not (
                text and JA_CHARS.search(text)):
            targets.append(oid)
    return targets


def fetch_ja_extra(con, ja_cards, from_dir=None):
    """範囲外セットの日本語印刷を、欠けているカード分だけ取得する。

    取得した印刷は日本語名・本文の材料としてだけ使い、
    printings へは入れない（対象セットの印刷ではないため）。
    オフライン構築では ja-extra.json があればそれを読む。
    """
    targets = ja_missing_targets(con, ja_cards)
    if not targets:
        return []
    if from_dir:
        path = Path(from_dir) / "ja-extra.json"
        if not path.exists():
            return []
        cards = json.loads(path.read_text(encoding="utf-8"))
        wanted = set(targets)
        return [c for c in cards if c.get("oracle_id") in wanted]
    out = []
    for i in range(0, len(targets), 20):
        chunk = targets[i:i + 20]
        query = "lang:ja (" + " or ".join(
            f"oracleid:{oid}" for oid in chunk) + ")"
        out.extend(fetch_search(query))
        time.sleep(0.1)
    print(f"# ja-extra: targets={len(targets)} prints={len(out)}",
          file=sys.stderr)
    return out


def load_tagger(con, path):
    """Tagger bulk（oracle-tags.jsonl.gz）から役割タグを取り込む。

    祖先タグも含める。役割タグは Tagger のみ（テキスト推定はしない）。
    """
    tags = {}
    with gzip.open(path, "rt", encoding="utf-8") as f:
        for line in f:
            if line.strip():
                t = json.loads(line)
                tags[t["id"]] = t
    rows = set()
    for t in tags.values():
        slugs = {t["slug"]}
        stack = list(t.get("parent_ids", []))
        seen = set()
        while stack:
            pid = stack.pop()
            if pid in seen or pid not in tags:
                continue
            seen.add(pid)
            slugs.add(tags[pid]["slug"])
            stack.extend(tags[pid].get("parent_ids", []))
        for tagging in t.get("taggings", []):
            for slug in slugs:
                rows.add((tagging["oracle_id"], slug))
    con.executemany(
        "INSERT OR IGNORE INTO tagger_tags (oracle_id, slug) VALUES (?, ?)",
        sorted(rows))
    return len(rows)


def build(db_path, from_dir=None, tagger_path=None, sets=None):
    """一時DBへ全件構築し、成功時のみ本来のDBへ置き換える。

    取得元から消えた印刷・タグは残らず、失敗しても既存DBは壊れない。
    """
    tmp_path = f"{db_path}.tmp"
    if os.path.exists(tmp_path):
        os.remove(tmp_path)
    try:
        meta = _build_into(tmp_path, from_dir, tagger_path, sets)
    except BaseException:
        if os.path.exists(tmp_path):
            os.remove(tmp_path)
        raise
    os.replace(tmp_path, db_path)
    return meta


def _build_into(db_path, from_dir=None, tagger_path=None, sets=None):
    con = connect(db_path)
    try:
        init_schema(con)
        sets = sets if sets is not None else load_sets()
        for s in sets:
            con.execute(
                """INSERT INTO sets (code, name, released_at, standard_until,
                       standard_until_arena)
                   VALUES (?, ?, ?, ?, ?)
                   ON CONFLICT(code) DO UPDATE SET name=excluded.name,
                     released_at=excluded.released_at,
                     standard_until=excluded.standard_until,
                     standard_until_arena=excluded.standard_until_arena""",
                (s["code"], s["name"], s.get("released_at"),
                 s.get("standard_until"), s.get("standard_until_arena")))
        total_prints = 0
        ja_all = []
        for s in sets:
            code = s["code"]
            if from_dir:
                en = json.loads((Path(from_dir) / f"{code}.json").read_text(encoding="utf-8"))
                ja_path = Path(from_dir) / f"{code}.ja.json"
                ja = json.loads(ja_path.read_text(encoding="utf-8")) if ja_path.exists() else []
            else:
                en = fetch_search(f"set:{code} lang:en")
                time.sleep(0.1)
                ja = fetch_search(f"set:{code} lang:ja")
                time.sleep(0.1)
            for card in en:
                if card.get("oracle_id"):
                    upsert_card(con, card)
                    total_prints += 1
            ja_all.extend(ja)
            con.commit()
            print(f"# {code}: prints={len(en)} ja_prints={len(ja)}",
                  file=sys.stderr)
        ja_all.extend(fetch_ja_extra(con, ja_all, from_dir))
        apply_ja_names(con, ja_all)
        con.commit()
        tagger_rows = load_tagger(con, tagger_path) if tagger_path else 0
        cards = con.execute("SELECT COUNT(*) FROM cards").fetchone()[0]
        ja_cards = con.execute(
            "SELECT COUNT(*) FROM cards WHERE name_ja IS NOT NULL").fetchone()[0]
        meta = {
            "built_at": datetime.datetime.now(datetime.timezone.utc).isoformat(),
            "source": "Scryfall / Scryfall Tagger",
            "cards": str(cards),
            "cards_with_ja": str(ja_cards),
            "printings": str(total_prints),
            "tagger_rows": str(tagger_rows),
        }
        con.executemany(
            "INSERT INTO meta (key, value) VALUES (?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            sorted(meta.items()))
        con.commit()
        return meta


    finally:
        con.close()
def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--db", default="cards.sqlite3")
    ap.add_argument("--from-dir")
    ap.add_argument("--tagger")
    args = ap.parse_args()
    meta = build(args.db, from_dir=args.from_dir, tagger_path=args.tagger)
    print(json.dumps(meta, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
