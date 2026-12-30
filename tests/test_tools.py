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
     "released_at": "2023-09-08", "standard_until": "2027-01-29"},
    {"code": "fdn", "name": "Foundations",
     "released_at": "2024-11-15", "standard_until": "2029-01-01"},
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


if __name__ == "__main__":
    unittest.main()
