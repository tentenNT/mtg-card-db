import gzip
import io
import urllib.error
from unittest import mock
import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))
import build as build_mod
import deck as deck_mod
import query as query_mod
from common import connect, legal_on

FIXTURES = Path(__file__).resolve().parent / "fixtures"
SETS = [
    {"code": "woe", "name": "Wilds of Eldraine",
     "released_at": "2023-09-08", "standard_until": "2027-01-29",
     "standard_until_arena": "2027-02-01"},
    {"code": "fdn", "name": "Foundations",
     "released_at": "2024-11-15", "standard_until": None,
     "standard_until_arena": None},
]


class ToolsTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = str(Path(self.tmp.name) / "cards.sqlite3")
        build_mod.build(self.db, from_dir=str(FIXTURES), sets=SETS)
        self.con = connect(self.db)

    def tearDown(self):
        self.con.close()
        self.tmp.cleanup()

    def test_ja_name(self):
        row = self.con.execute(
            "SELECT name_ja FROM cards WHERE name_en = 'Llanowar Elves'"
        ).fetchone()
        self.assertEqual(row[0], "ラノワールのエルフ")

    def test_ja_text(self):
        row = self.con.execute(
            "SELECT oracle_text_ja FROM cards "
            "WHERE name_en = 'Llanowar Elves'").fetchone()
        self.assertEqual(row[0], "{T}：{G}を加える。")

    def test_reprint_keeps_legality(self):
        # Old Card は WOE と FDN の両方に印刷があるのでローテーション後も合法
        self.assertTrue(legal_on(self.con, "o1", "2027-02-03"))
        self.assertTrue(legal_on(self.con, "o2", "2027-02-03"))

    def test_query_by_ja_name_and_color(self):
        rows = query_mod.search(self.con, name="ラノワール")
        self.assertEqual([r["name_en"] for r in rows], ["Llanowar Elves"])
        rows = query_mod.search(self.con, color="G", cmc=1)
        self.assertEqual([r["name_en"] for r in rows], ["Llanowar Elves"])

    def test_deck_report(self):
        main, side = deck_mod.parse_deck(
            "Deck\n4 Llanowar Elves\n2 Old Card\n\nSideboard\n1 Old Card\n")
        text = deck_mod.report(self.con, main, side, "2027-02-03")
        self.assertIn("ラノワールのエルフ", text)
        self.assertIn("古いカード", text)
        self.assertIn("1マナ 4枚", text)
        self.assertIn("合法でない（メイン）: なし", text)

    def test_deck_missing_card(self):
        main, side = deck_mod.parse_deck("Deck\n4 No Such Card\n")
        with self.assertRaises(ValueError):
            deck_mod.report(self.con, main, side, "2027-02-03")



class ReviewFixesTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = str(Path(self.tmp.name) / "cards.sqlite3")
        build_mod.build(self.db, from_dir=str(FIXTURES), sets=SETS)
        self.con = connect(self.db)

    def tearDown(self):
        self.con.close()
        self.tmp.cleanup()

    def test_legality_boundaries(self):
        # Rotating Card は WOE のみ: 発売日前は不合法、期間中は合法、
        # ローテーション後は不合法
        self.assertFalse(legal_on(self.con, "o3", "2023-09-07"))
        self.assertTrue(legal_on(self.con, "o3", "2023-09-08"))
        self.assertTrue(legal_on(self.con, "o3", "2027-01-29"))
        self.assertFalse(legal_on(self.con, "o3", "2027-01-30"))

    def test_arena_export_format(self):
        main, side = deck_mod.parse_deck(
            "Deck\n4 Llanowar Elves (FDN) 227\n2 Old Card\n")
        self.assertEqual(main[0], (4, "Llanowar Elves", "fdn", "227"))
        self.assertEqual(main[1], (2, "Old Card", None, None))
        text = deck_mod.report(self.con, main, side, "2027-02-03")
        self.assertIn("ラノワールのエルフ", text)
        self.assertIn("common 4枚", text)

    def test_rebuild_removes_stale_rows(self):
        # 取得元から消えたカードは再構築で残らない
        smaller = Path(self.tmp.name) / "smaller"
        smaller.mkdir()
        (smaller / "woe.json").write_text("[]")
        (smaller / "fdn.json").write_text(
            (FIXTURES / "fdn.json").read_text(encoding="utf-8"),
            encoding="utf-8")
        build_mod.build(self.db, from_dir=str(smaller), sets=SETS)
        con = connect(self.db)
        names = {r[0] for r in con.execute("SELECT name_en FROM cards")}
        con.close()
        self.assertNotIn("Rotating Card", names)

    def test_failed_build_removes_tmp_db(self):
        # 構築途中で例外が起きても一時DBは削除され、既存DBは維持される
        broken = Path(self.tmp.name) / "broken"
        broken.mkdir()
        (broken / "woe.json").write_text("{not json", encoding="utf-8")
        (broken / "fdn.json").write_text("[]", encoding="utf-8")
        with self.assertRaises(Exception):
            build_mod.build(self.db, from_dir=str(broken), sets=SETS)
        self.assertFalse(Path(self.db + ".tmp").exists())
        con = connect(self.db)
        self.assertGreater(
            con.execute("SELECT COUNT(*) FROM cards").fetchone()[0], 0)
        con.close()

    def test_failed_build_keeps_existing_db(self):
        with self.assertRaises(Exception):
            build_mod.build(self.db, from_dir=str(Path(self.tmp.name) / "nope"),
                            sets=SETS)
        con = connect(self.db)
        count = con.execute("SELECT COUNT(*) FROM cards").fetchone()[0]
        con.close()
        self.assertGreater(count, 0)


class SecondReviewTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = str(Path(self.tmp.name) / "cards.sqlite3")
        build_mod.build(self.db, from_dir=str(FIXTURES), sets=SETS)
        self.con = connect(self.db)

    def tearDown(self):
        self.con.close()
        self.tmp.cleanup()

    def test_paper_and_arena_rotation_differ(self):
        # 2027-01-30 は紙では不合法、Arenaではまだ合法
        self.assertFalse(legal_on(self.con, "o3", "2027-01-30", "paper"))
        self.assertTrue(legal_on(self.con, "o3", "2027-01-30", "arena"))
        self.assertFalse(legal_on(self.con, "o3", "2027-02-02", "arena"))

    def test_printing_mismatch_is_error(self):
        main, side = deck_mod.parse_deck(
            "Deck\n4 Llanowar Elves (FDN) 999\n")
        with self.assertRaises(ValueError):
            deck_mod.report(self.con, main, side, "2027-02-03")

    def test_unknown_set_code_is_error(self):
        main, side = deck_mod.parse_deck(
            "Deck\n4 Llanowar Elves (XXX) 227\n")
        with self.assertRaises(ValueError):
            deck_mod.report(self.con, main, side, "2027-02-03")

    def test_stale_tagger_tags_removed_on_rebuild(self):
        tagger = Path(self.tmp.name) / "oracle-tags.jsonl.gz"
        with gzip.open(tagger, "wt", encoding="utf-8") as f:
            f.write(json.dumps({
                "id": "t1", "slug": "ramp", "parent_ids": [],
                "taggings": [{"oracle_id": "o2"}]}) + "\n")
        build_mod.build(self.db, from_dir=str(FIXTURES), sets=SETS,
                        tagger_path=str(tagger))
        con = connect(self.db)
        self.assertEqual(con.execute(
            "SELECT COUNT(*) FROM tagger_tags").fetchone()[0], 1)
        con.close()
        # Tagger無しで再構築すると古いタグは残らない
        build_mod.build(self.db, from_dir=str(FIXTURES), sets=SETS)
        con = connect(self.db)
        self.assertEqual(con.execute(
            "SELECT COUNT(*) FROM tagger_tags").fetchone()[0], 0)
        con.close()


class FetchSearchTest(unittest.TestCase):
    def _http_error(self, code):
        return urllib.error.HTTPError("url", code, "err", {}, None)

    def test_first_page_404_is_empty(self):
        with mock.patch("build.urllib.request.urlopen",
                        side_effect=self._http_error(404)):
            self.assertEqual(build_mod.fetch_search("set:om1 lang:ja"), [])

    def test_other_http_error_raises(self):
        with mock.patch("build.urllib.request.urlopen",
                        side_effect=self._http_error(500)):
            with self.assertRaises(urllib.error.HTTPError):
                build_mod.fetch_search("set:woe lang:en")

    def test_later_page_404_raises(self):
        page1 = json.dumps({
            "data": [{"id": "p1"}], "has_more": True,
            "next_page": "https://api.scryfall.com/next"}).encode()
        responses = [io.BytesIO(page1), self._http_error(404)]
        def fake_open(req, timeout=None):
            r = responses.pop(0)
            if isinstance(r, Exception):
                raise r
            return r
        with mock.patch("build.urllib.request.urlopen", side_effect=fake_open):
            with self.assertRaises(urllib.error.HTTPError):
                build_mod.fetch_search("set:woe lang:en")


    def test_empty_first_page_then_404_raises(self):
        page1 = json.dumps({
            "data": [], "has_more": True,
            "next_page": "https://api.scryfall.com/next"}).encode()
        responses = [io.BytesIO(page1), self._http_error(404)]
        def fake_open(req, timeout=None):
            r = responses.pop(0)
            if isinstance(r, Exception):
                raise r
            return r
        with mock.patch("build.urllib.request.urlopen", side_effect=fake_open):
            with self.assertRaises(urllib.error.HTTPError):
                build_mod.fetch_search("set:woe lang:en")


class GroqCandidateTest(unittest.TestCase):
    """Groqの初期候補から、未カバーだったものを採用したテスト。"""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = str(Path(self.tmp.name) / "cards.sqlite3")
        build_mod.build(self.db, from_dir=str(FIXTURES), sets=SETS)
        self.con = connect(self.db)

    def tearDown(self):
        self.con.close()
        self.tmp.cleanup()

    def test_latest_ja_print_wins(self):
        build_mod.apply_ja_names(self.con, [
            {"oracle_id": "o2", "printed_name": "古い名前",
             "printed_text": "古い本文", "released_at": "2020-01-01"},
            {"oracle_id": "o2", "printed_name": "新しい名前",
             "printed_text": "新しい本文", "released_at": "2025-01-01"},
        ])
        row = self.con.execute(
            "SELECT name_ja, oracle_text_ja FROM cards "
            "WHERE oracle_id = 'o2'").fetchone()
        self.assertEqual(tuple(row), ("新しい名前", "新しい本文"))

    def test_double_faced_ja_text(self):
        card = {"card_faces": [
            {"printed_name": "表面", "printed_text": "表の本文"},
            {"printed_name": "裏面", "printed_text": "裏の本文"}]}
        self.assertEqual(build_mod.ja_name(card), "表面")
        self.assertEqual(build_mod.ja_text(card), "表の本文\n//\n裏の本文")

    def test_query_legal_format_differs(self):
        paper = query_mod.search(self.con, legal="2027-01-30", fmt="paper")
        arena = query_mod.search(self.con, legal="2027-01-30", fmt="arena")
        self.assertNotIn("Rotating Card", [r["name_en"] for r in paper])
        self.assertIn("Rotating Card", [r["name_en"] for r in arena])

    def test_query_combined_filters(self):
        rows = query_mod.search(self.con, color="G", type_="Creature", cmc=1)
        self.assertEqual([r["name_en"] for r in rows], ["Llanowar Elves"])


class ArenaBannedFacesTest(unittest.TestCase):
    """Groqの初期候補から採用したテスト。"""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = str(Path(self.tmp.name) / "cards.sqlite3")
        build_mod.build(self.db, from_dir=str(FIXTURES), sets=SETS)
        self.con = connect(self.db)

    def tearDown(self):
        self.con.close()
        self.tmp.cleanup()

    def test_arena_flag(self):
        rows = {r["name_en"]: r["arena"] for r in query_mod.search(self.con)}
        self.assertEqual(rows["Llanowar Elves"], 1)
        self.assertEqual(rows["Paper Only Walker"], 0)
        arena = query_mod.search(self.con, arena=True)
        self.assertNotIn("Paper Only Walker", [r["name_en"] for r in arena])

    def test_banned_is_not_legal(self):
        self.assertFalse(legal_on(self.con, "o9", "2026-01-01"))
        self.assertFalse(legal_on(self.con, "o9", "2026-01-01", fmt="arena"))
        rows = query_mod.search(self.con, legal="2026-01-01")
        self.assertNotIn("Banned Card", [r["name_en"] for r in rows])

    def test_faces_saved(self):
        rows = self.con.execute(
            "SELECT face_index, name_en, power FROM faces "
            "WHERE oracle_id = 'o11' ORDER BY face_index").fetchall()
        self.assertEqual([tuple(r) for r in rows],
                         [(0, "Front Face", "2"), (1, "Back Face", "4")])

    def test_produced_mana_and_loyalty(self):
        row = self.con.execute(
            "SELECT produced_mana, loyalty FROM cards "
            "WHERE name_en = 'Llanowar Elves'").fetchone()
        self.assertEqual(json.loads(row[0]), ["G"])
        self.assertIsNone(row[1])
        row = self.con.execute(
            "SELECT loyalty FROM cards "
            "WHERE name_en = 'Paper Only Walker'").fetchone()
        self.assertEqual(row[0], "4")


    def test_arena_legal_excludes_paper_only(self):
        self.assertTrue(legal_on(self.con, "o10", "2026-01-01", fmt="paper"))
        self.assertFalse(legal_on(self.con, "o10", "2026-01-01", fmt="arena"))
        rows = query_mod.search(self.con, legal="2026-01-01", fmt="arena")
        self.assertNotIn("Paper Only Walker", [r["name_en"] for r in rows])
        rows = query_mod.search(self.con, legal="2026-01-01", fmt="paper")
        self.assertIn("Paper Only Walker", [r["name_en"] for r in rows])


    def test_ja_print_prefers_japanese_over_newer_english(self):
        build_mod.apply_ja_names(self.con, [
            {"oracle_id": "o2", "printed_name": "日本語の名前",
             "printed_text": "日本語の本文", "released_at": "2024-01-01"},
            {"oracle_id": "o2", "printed_name": "English Name",
             "printed_text": "English text", "released_at": "2025-01-01"},
        ])
        row = self.con.execute(
            "SELECT name_ja, oracle_text_ja FROM cards "
            "WHERE oracle_id = 'o2'").fetchone()
        self.assertEqual(tuple(row), ("日本語の名前", "日本語の本文"))


    def test_ja_print_mixed_cases(self):
        # 名前と本文は独立に選ぶ。片方だけ日本語の印刷同士でも両方残る
        build_mod.apply_ja_names(self.con, [
            {"oracle_id": "o2", "printed_name": "日本語の名前",
             "printed_text": "English text", "released_at": "2025-01-01"},
            {"oracle_id": "o2", "printed_name": "English Name",
             "printed_text": "日本語の本文", "released_at": "2025-06-01"},
        ])
        row = self.con.execute(
            "SELECT name_ja FROM cards WHERE oracle_id = 'o2'").fetchone()
        self.assertEqual(row[0], "日本語の名前")
        build_mod.apply_ja_names(self.con, [
            {"oracle_id": "o2", "printed_name": "日本語の名前",
             "printed_text": "English text", "released_at": "2025-01-01"},
            {"oracle_id": "o2", "printed_name": "別の日本語名",
             "printed_text": "日本語の本文", "released_at": "2024-01-01"},
        ])
        row = self.con.execute(
            "SELECT name_ja, oracle_text_ja FROM cards "
            "WHERE oracle_id = 'o2'").fetchone()
        # 名前は最新の日本語名、本文は日本語本文を持つ印刷から採る
        self.assertEqual(tuple(row), ("日本語の名前", "日本語の本文"))


    def test_ja_extra_fills_out_of_scope_japanese(self):
        # 範囲外セットにだけ日本語印刷があるカードは ja-extra で埋まる
        row = self.con.execute(
            "SELECT name_ja, oracle_text_ja FROM cards "
            "WHERE oracle_id = 'o3'").fetchone()
        self.assertEqual(tuple(row), ("範囲外のカード", "範囲外の本文"))
        # 範囲外印刷は printings へ入らない
        count = self.con.execute(
            "SELECT COUNT(*) FROM printings WHERE set_code = 'ths'"
        ).fetchone()[0]
        self.assertEqual(count, 0)


    def test_ja_extra_does_not_override_complete_japanese(self):
        # 既に日本語が埋まっているカードは対象外で、古い範囲外印刷に
        # 置き換わらない
        row = self.con.execute(
            "SELECT name_ja FROM cards WHERE oracle_id = 'o2'").fetchone()
        self.assertEqual(row[0], "ラノワールのエルフ")


    def test_ja_extra_partial_name_missing_keeps_text(self):
        # 対象セット内に日本語本文があり名前だけ不足: 補完しても本文維持
        build_mod.apply_ja_names(self.con, [
            {"oracle_id": "o3", "printed_name": "English Name",
             "printed_text": "対象セット内の日本語本文",
             "released_at": "2024-01-01"},
            {"oracle_id": "o3", "printed_name": "範囲外の日本語名",
             "printed_text": "English text", "released_at": "2013-01-01"},
        ])
        row = self.con.execute(
            "SELECT name_ja, oracle_text_ja FROM cards "
            "WHERE oracle_id = 'o3'").fetchone()
        self.assertEqual(tuple(row),
                         ("範囲外の日本語名", "対象セット内の日本語本文"))


    def test_ja_extra_partial_text_missing_keeps_name(self):
        # 対象セット内に日本語名があり本文だけ不足: 補完しても名前維持
        build_mod.apply_ja_names(self.con, [
            {"oracle_id": "o3", "printed_name": "対象セット内の日本語名",
             "printed_text": "English text", "released_at": "2024-01-01"},
            {"oracle_id": "o3", "printed_name": "English Name",
             "printed_text": "範囲外の日本語本文",
             "released_at": "2013-01-01"},
        ])
        row = self.con.execute(
            "SELECT name_ja, oracle_text_ja FROM cards "
            "WHERE oracle_id = 'o3'").fetchone()
        self.assertEqual(tuple(row),
                         ("対象セット内の日本語名", "範囲外の日本語本文"))


    def test_ja_fields_null_without_japanese_candidates(self):
        cases = [
            # (候補, 期待する name_ja, 期待する oracle_text_ja)
            ([{"printed_name": "English Name",
               "printed_text": "日本語の本文"}], None, "日本語の本文"),
            ([{"printed_name": "日本語の名前",
               "printed_text": "English text"}], "日本語の名前", None),
            ([{"printed_name": "English Name",
               "printed_text": "English text"}], None, None),
        ]
        for cards, want_name, want_text in cases:
            for c in cards:
                c.update({"oracle_id": "o3", "released_at": "2024-01-01"})
            build_mod.apply_ja_names(self.con, cards)
            row = self.con.execute(
                "SELECT name_ja, oracle_text_ja FROM cards "
                "WHERE oracle_id = 'o3'").fetchone()
            self.assertEqual(tuple(row), (want_name, want_text))


if __name__ == "__main__":
    unittest.main()
