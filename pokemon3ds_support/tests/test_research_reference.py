import unittest
raise unittest.SkipTest("Optional private research database excluded: redistribution licence unverified")
import unittest

from pokemon3ds_support.research_reference import database_path, search_entries, summarize


class ResearchReferenceTests(unittest.TestCase):
    def test_import_is_readable_and_counts_match_manifest(self):
        self.assertTrue(database_path().is_file())
        summary = summarize()
        self.assertEqual(summary["total_entries"], 562)
        self.assertEqual(summary["profiles"], 6)
        self.assertEqual(summary["sources"], 14)

    def test_y_cursor_is_local_and_wild_buffer_is_external(self):
        cursor = search_entries(game="Y", symbol="menu.battle_command_index")
        wild = search_entries(game="Y", symbol="pokemon.wild_base")
        self.assertEqual(cursor[0]["status"], "VERIFIED_LOCAL")
        self.assertEqual(wild[0]["status"], "EXTERNAL_REFERENCE")

    def test_unknown_ownership_is_preserved(self):
        rows = search_entries(game="Y", domain="battle", status="UNRESOLVED", text="owner")
        self.assertTrue(any(row["symbol"] == "battle.current_enemy_owner" for row in rows))

    def test_external_rows_are_not_production_local_rows(self):
        rows = search_entries(game="Y", status="EXTERNAL_REFERENCE", symbol="battle.controller_get_pokemon")
        self.assertTrue(rows)
        self.assertTrue(all(row["status"] != "VERIFIED_LOCAL" for row in rows))


if __name__ == "__main__":
    unittest.main()
