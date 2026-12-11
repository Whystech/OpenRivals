import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from openrivals.map_details import mission_definitions, mission_progress, monster_drops, pilot_details, quest_catalogue
from openrivals.prepare_runtime import RuntimeSetupError
from openrivals.storage import ValidationError


class MapDetailsTests(unittest.TestCase):
    def setUp(self):
        quest_catalogue.cache_clear()
        self.addCleanup(quest_catalogue.cache_clear)
        mission_definitions.cache_clear()
        self.addCleanup(mission_definitions.cache_clear)

    def test_quest_drops_include_names_and_ignore_kill_objectives(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory)
            (path / "q_000000.cfg").write_text("$Q_NAME = 'Pilot''s mission';\n", encoding="cp949")
            (path / "q_000001.cfg").write_text(
                "quest (108)\n{\nQUEST_NAME = $Q_NAME;\n"
                "C_REQ_ITEM = 7011350(7)\n FROM MONSTER(2002400, 1~2, 700000);\n"
                "C_REQ_ITEM = 0(-1) FROM MONSTER(2002400, 1~1, 1000000);\n}\n",
                encoding="cp949",
            )
            database = Mock()
            database.query.side_effect = [
                [[{"item_id": 1, "name": "SPI", "min_count": 1, "max_count": 1,
                   "probability": 1000000, "drop_type": 0}]],
                [[{"id": 7011350, "name": "Egg", "icon_source": 7009290}]],
            ]
            with patch("openrivals.map_details.QUEST_DIR", path):
                rows = monster_drops(database, {"kind": ["2002400"]})["drops"]
            self.assertEqual(len(rows), 2)
            self.assertEqual((rows[1]["name"], rows[1]["quest_name"], rows[1]["probability"]),
                             ("Egg", "Pilot's mission", 700000))
            self.assertEqual(rows[1]["icon_source"], 7009290)

    def test_unsupported_quest_drop_is_not_silently_omitted(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory)
            (path / "q_000000.cfg").write_text("", encoding="cp949")
            (path / "q_000001.cfg").write_text(
                "quest (108)\nC_REQ_ITEM = $ITEM(1) FROM MONSTER(42,1~1,100);\n", encoding="cp949")
            with patch("openrivals.map_details.QUEST_DIR", path), self.assertRaisesRegex(RuntimeSetupError, "Unsupported quest drop"):
                quest_catalogue()

    def test_saved_pilot_details_use_bound_ids_and_active_quests(self):
        database = Mock()
        database.query.return_value = [[{"id": 42, "level": 12, "unit_kind": 4096}], [{"id": 42, "quest_id": 108}]]
        with patch("openrivals.map_details.quest_catalogue", return_value=({108: "Tylent Jungle"}, {})):
            result = pilot_details(database, {"ids": ["42"]})
        self.assertEqual(result["pilots"][42], {"level": 12, "gear": "I-Gear", "quests": ["Tylent Jungle"]})
        self.assertIn("QuestState=1", database.query.call_args.args[1])
        self.assertEqual(database.query.call_args.args[2][0]["value"], 42)
        for value in ("", "42;DROP", "0", "2147483648", ",".join(["1"] * 257)):
            with self.assertRaises(ValidationError):
                pilot_details(database, {"ids": [value]})

    def test_mission_definitions_parse_item_kills_and_uncounted_objectives(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory)
            (path / "q_000001.cfg").write_text(
                "quest (108)\n{\nQUEST_END_TYPE = $QUEST_END_TYPE_REQESTED_BY_CLIENT;\n"
                "C_REQ_ITEM = 7011350(7) FROM MONSTER(2002400, 1~2, 700000);\n"
                "C_REQ_ITEM = 0(-1) FROM MONSTER(2002400, 1~1, 1000000);\n"
                "C_REQ_MONSTER = 2002400(5) AREA 3003;\n"
                "C_REQ_MEET_OBJ_INDEX = 1005 AREA 3351;\n}\n", encoding="cp949")
            with patch("openrivals.map_details.QUEST_DIR", path):
                result = mission_definitions()[108]["objectives"]
        self.assertEqual([obj["kind"] for obj in result], ["item", "monster", "other"])
        self.assertEqual(result[0]["source"], 2002400)
        self.assertEqual(result[1]["map_id"], 3003)
        self.assertIn("3351", result[2]["text"])

    def test_saved_mission_progress_uses_first_cargo_stack_and_quest_kill_count(self):
        database = Mock()
        database.query.side_effect = [
            [[{"quest_id": 108, "quest_param": 0, "level": 16}],
             [{"quest_id": 108, "monster_id": 2002400, "count": 3}],
             [{"item_id": 7011350, "count": 2}, {"item_id": 7011350, "count": 6}]],
            [[{"id": 7011350, "name": "Nating Egg"}], [{"id": 2002400, "name": "Nating"}]],
        ]
        definitions = {108: {"end_type": "QUEST_END_TYPE_REQESTED_BY_CLIENT", "objectives": [
            {"kind": "item", "target": 7011350, "required": 7, "source": 2002400, "map_id": None},
            {"kind": "monster", "target": 2002400, "required": 5, "source": None, "map_id": 3003},
            {"kind": "other", "text": "Reach object 1005 on map 3351"},
        ]}}
        with patch("openrivals.map_details.quest_catalogue", return_value=({108: "Tylent Jungle"}, {})), \
                patch("openrivals.map_details.mission_definitions", return_value=definitions):
            mission = mission_progress(database, {"character_id": ["42"]})["missions"][0]
        self.assertEqual(mission["name"], "Tylent Jungle")
        self.assertEqual([(obj["current"], obj["required"]) for obj in mission["objectives"]],
                         [(2, 7), (3, 5), (None, None)])
        self.assertIn("Nating Egg from Nating", mission["objectives"][0]["label"])
        self.assertIn("map 3003", mission["objectives"][1]["label"])
        self.assertEqual(database.query.call_args_list[0].args[2][0]["value"], 42)

    def test_unknown_mission_is_explicit_and_invalid_character_is_rejected(self):
        database = Mock()
        database.query.side_effect = [
            [[{"quest_id": 999, "quest_param": 0, "level": 1}], [], []], [[], []],
        ]
        with patch("openrivals.map_details.quest_catalogue", return_value=({}, {})), \
                patch("openrivals.map_details.mission_definitions", return_value={}):
            mission = mission_progress(database, {"character_id": ["42"]})["missions"][0]
        self.assertIn("unavailable", mission["objectives"][0]["label"])
        with self.assertRaises(ValidationError):
            mission_progress(database, {"character_id": ["-1"]})
