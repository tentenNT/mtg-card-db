"""共通処理: スキーマ、接続、合法性判定。"""
import json
import sqlite3
from pathlib import Path

HERE = Path(__file__).resolve().parent

SCHEMA = """
CREATE TABLE IF NOT EXISTS sets (
    code TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    released_at TEXT,
    standard_until TEXT,
    standard_until_arena TEXT
);
CREATE TABLE IF NOT EXISTS cards (
    oracle_id TEXT PRIMARY KEY,
    name_en TEXT NOT NULL,
    name_ja TEXT,
    mana_cost TEXT,
    cmc REAL,
    type_line TEXT,
    oracle_text TEXT,
    oracle_text_ja TEXT,
    colors TEXT,
    color_identity TEXT,
    power TEXT,
    toughness TEXT,
    keywords TEXT,
    arena INTEGER NOT NULL DEFAULT 0,
    banned INTEGER NOT NULL DEFAULT 0,
    produced_mana TEXT,
    loyalty TEXT
);
CREATE TABLE IF NOT EXISTS faces (
    oracle_id TEXT NOT NULL REFERENCES cards(oracle_id),
    face_index INTEGER NOT NULL,
    name_en TEXT,
    mana_cost TEXT,
    type_line TEXT,
    oracle_text TEXT,
    power TEXT,
    toughness TEXT,
    loyalty TEXT,
    PRIMARY KEY (oracle_id, face_index)
);
CREATE INDEX IF NOT EXISTS idx_cards_name_en ON cards(name_en);
CREATE TABLE IF NOT EXISTS printings (
    scryfall_id TEXT PRIMARY KEY,
    oracle_id TEXT NOT NULL REFERENCES cards(oracle_id),
    set_code TEXT NOT NULL REFERENCES sets(code),
    collector_number TEXT,
    rarity TEXT,
    released_at TEXT,
    image_uri TEXT
);
CREATE INDEX IF NOT EXISTS idx_printings_oracle ON printings(oracle_id);
CREATE TABLE IF NOT EXISTS tagger_tags (
    oracle_id TEXT NOT NULL,
    slug TEXT NOT NULL,
    PRIMARY KEY (oracle_id, slug)
);
CREATE TABLE IF NOT EXISTS meta (
    key TEXT PRIMARY KEY,
    value TEXT
);
"""


def connect(db_path):
    con = sqlite3.connect(db_path)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA foreign_keys = ON")
    return con


def init_schema(con):
    con.executescript(SCHEMA)


def load_sets():
    return json.loads((HERE / "sets.json").read_text(encoding="utf-8"))


def legal_on(con, oracle_id, date, fmt="paper"):
    """date（YYYY-MM-DD）に合法なら True。終了日未定は合法扱い。

    fmt は "paper"（紙）か "arena"（MTG Arena）。終了日は
    最後に合法な日を保持する。
    """
    card = con.execute(
        "SELECT banned, arena FROM cards WHERE oracle_id = ?", (oracle_id,)
    ).fetchone()
    if card and card[0]:
        return False
    if fmt == "arena" and not (card and card[1]):
        return False
    column = "standard_until_arena" if fmt == "arena" else "standard_until"
    row = con.execute(
        f"""SELECT 1 FROM printings p JOIN sets s ON s.code = p.set_code
           WHERE p.oracle_id = ?
             AND s.released_at <= ?
             AND (s.{column} IS NULL OR s.{column} >= ?)
           LIMIT 1""",
        (oracle_id, date, date),
    ).fetchone()
    return row is not None


def latest_rarity(con, oracle_id):
    row = con.execute(
        """SELECT rarity FROM printings WHERE oracle_id = ?
           ORDER BY released_at DESC LIMIT 1""",
        (oracle_id,),
    ).fetchone()
    return row[0] if row else None
