from copy import deepcopy
from datetime import datetime, timedelta
import json
import os
import unittest
from unittest.mock import Mock

from openrivals.database import Database, DatabaseError
from openrivals.events import EventCalendar, TABLES, calendar_snapshot, catalogue, stamp


NOW = datetime(2026, 12, 8, 12)


def monster(identifier=1, **values):
    return {"id": identifier, "target_id": 2101000, "server_group": 10061, "name": "Santa Cat",
            "starts_at": "2021-01-01T00:00:00", "ends_at": "2021-01-08T00:00:00", **values}


def reward(identifier=1, **values):
    return {"id": identifier, "target_id": 7004810, "name": "Capsule", "event_type": 2,
            "quantity": 5, "scope": 255, "required_level": 0, "membership": True, "pc_bang": False,
            "starts_at": "2020-01-01T00:00:00", "ends_at": "2032-01-01T00:00:00", **values}


def happy(identifier=1, **values):
    return {"id": identifier, "weekday": 2, "scope": 4, "min_level": 11, "max_level": 116,
            "xp": 25, "spi": 0, "drops": 1, "rare_drops": 0, "war_points": 2,
            "starts_at": "2013-01-01T10:00:00", "ends_at": "2033-01-01T14:00:00", **values}


class EventCalendarTests(unittest.TestCase):
    def test_calendar_groups_existing_monster_rules_and_honors_exact_horizon(self):
        boundary = NOW + timedelta(days=30)
        rows = [monster(), monster(2),
                monster(3, target_id=20, starts_at=stamp(NOW), ends_at=stamp(NOW + timedelta(hours=1))),
                monster(4, target_id=30, starts_at=stamp(boundary), ends_at=stamp(boundary + timedelta(hours=1))),
                monster(5, target_id=40, starts_at=stamp(boundary + timedelta(seconds=1)),
                        ends_at=stamp(boundary + timedelta(hours=1))),
                monster(6, target_id=50, starts_at=stamp(NOW - timedelta(hours=1)), ends_at=stamp(NOW))]
        data = calendar_snapshot(rows, [], [], NOW)
        self.assertEqual(len(data["catalogue"]), 5)
        self.assertEqual(data["catalogue"][0]["rules"], 2)
        self.assertEqual([entry["key"] for entry in data["active"]], ["monster:20:10061"])
        self.assertEqual([entry["key"] for entry in data["upcoming"]], ["monster:30:10061"])

    def test_legacy_reward_types_are_reference_only_not_falsely_scheduled(self):
        data = calendar_snapshot([], [reward(), reward(2, event_type=4, required_level=20),
                                      reward(3, name=None)], [], NOW)
        self.assertEqual(len(data["active"]), 1)
        self.assertEqual(data["catalogue"], [])
        self.assertEqual(len(data["level_rewards"]), 1)
        self.assertEqual(len(data["item_rewards"]), 2)
        self.assertEqual([entry["status"] for entry in data["level_rewards"] + data["item_rewards"]].count("reference"), 2)

    def test_variant_names_do_not_make_missing_spawn_definitions_activatable(self):
        data = calendar_snapshot([monster(target_id=2090201, name=None, family_name="V-Vipera",
                                          definition_id=None)], [], [], NOW)
        self.assertEqual(data["catalogue"][0]["name"], "V-Vipera (variant 1)")
        self.assertFalse(data["catalogue"][0]["editable"])
        self.assertEqual(data["active"], [])

    def test_level_reward_grants_require_current_unrestricted_native_rule(self):
        row = reward(event_type=4, membership=False, can_grant=True, required_level=3, native_revision="a" * 64)
        database = Mock()
        database.query.return_value = [[], [row], [], [{"now": stamp(NOW)}]]
        revision = catalogue([], [row], [])["reward:1"]["revision"]
        calendar = EventCalendar(database)
        self.assertEqual(calendar.level_reward(1, revision), row)
        for identifier, version in ((True, revision), (1, "0" * 64), (2, revision)):
            with self.subTest(identifier=identifier), self.assertRaises(DatabaseError):
                calendar.level_reward(identifier, version)
        row["fixed_period"] = 1
        revision = catalogue([], [row], [])["reward:1"]["revision"]
        with self.assertRaisesRegex(DatabaseError, "native eligibility"):
            calendar.level_reward(1, revision)

    def test_happy_hour_uses_weekday_times_clipped_to_period_not_stored_years(self):
        rows = [happy(), happy(10, weekday=7, starts_at="2026-12-08T11:00:00", ends_at="2026-12-09T01:00:00")]
        data = calendar_snapshot([], [], rows, NOW)
        self.assertEqual(len(data["active"]), 1)
        self.assertEqual(data["active"][0]["starts_at"], "2026-12-08T11:00:00.000")
        self.assertEqual(data["active"][0]["ends_at"], "2026-12-08T14:00:00.000")
        self.assertEqual(data["upcoming"], [])
        rows[1]["ends_at"] = "2026-12-08T11:59:59"
        self.assertEqual(calendar_snapshot([], [], rows, NOW)["active"], [])

    def test_happy_hour_first_matching_rule_wins_even_with_different_levels(self):
        rows = [happy(), happy(2, min_level=117, max_level=123,
                              starts_at="2013-01-01T11:00:00", ends_at="2033-01-01T16:00:00"),
                happy(3, weekday=7, starts_at="2026-12-08T00:00:00", ends_at="2026-12-08T23:59:00")]
        data = calendar_snapshot([], [], rows, NOW)
        self.assertEqual(len(data["active"]), 1)
        self.assertIn("rule #1", data["active"][0]["detail"])
        self.assertEqual(data["upcoming"][0]["starts_at"], "2026-12-08T14:00:00.000")
        self.assertIn("rule #2", data["upcoming"][0]["detail"])

    def test_invalid_or_overnight_happy_hour_rules_are_not_reported_active(self):
        rows = [happy(starts_at="2013-01-01T23:00:00", ends_at="2033-01-01T02:00:00"),
                happy(2, weekday=7), happy(3, weekday=8)]
        data = calendar_snapshot([], [], rows, NOW)
        self.assertEqual(data["active"], [])
        self.assertEqual(data["upcoming"], [])
        self.assertEqual(len(data["catalogue"]), 1)

    def test_validation_rejects_bad_dates_keys_and_unbounded_native_types(self):
        tables = [[monster()], [reward(2, event_type=4)], [], [{"now": stamp(NOW)}]]
        database = Mock()
        database.query.return_value = tables
        calendar = EventCalendar(database)
        groups = catalogue(*tables[:3])
        payload = {"key": "monster:2101000:10061", "revision": groups["monster:2101000:10061"]["revision"],
                   "starts_at": "2026-12-08T12:00", "ends_at": "2026-12-09T12:00"}
        invalid = [None, [], {}, {**payload, "key": "monster:1;DROP:2"},
                   {**payload, "starts_at": "2026-12-08T12:00+02:00"},
                   {**payload, "starts_at": "1700-01-01T12:00"},
                   {**payload, "starts_at": "2026-12-08T12:00:00.001"},
                   {**payload, "ends_at": payload["starts_at"]},
                   {**payload, "ends_at": "2026-12-08T11:00"},
                   {**payload, "revision": "0" * 64},
                   {**payload, "key": "monster:999:10061"},
                   {**payload, "key": "reward:2", "revision": groups["reward:2"]["revision"]}]
        for data in invalid:
            with self.subTest(data=data), self.assertRaises(DatabaseError):
                calendar.schedule(data)
        self.assertTrue(all("UPDATE" not in call.args[1] for call in database.query.call_args_list))

    def test_rescheduling_groups_original_ids_and_uses_typed_dates(self):
        rows = [monster(), monster(2)]
        original = deepcopy(rows)
        database = Mock()
        database.query.side_effect = [[rows, [], [], [{"now": stamp(NOW)}]], []]
        group = catalogue(rows, [], [])["monster:2101000:10061"]
        result = EventCalendar(database).schedule({
            "key": group["key"], "revision": group["revision"],
            "starts_at": "2026-12-08T12:00", "ends_at": "2026-12-09T12:00",
        })
        self.assertEqual(result["rules"], 2)
        self.assertEqual(rows, original)
        parameters = {entry["name"]: entry for entry in database.query.call_args.args[2]}
        self.assertEqual(parameters["@id0"]["value"], 1)
        self.assertEqual(parameters["@id1"]["value"], 2)
        self.assertEqual(parameters["@start"]["type"], "DateTime")
        self.assertEqual(parameters["@oldend0"]["value"], original[0]["ends_at"])


@unittest.skipUnless(os.environ.get("OPENRIVALS_LIVE_SQL") == "1", "Opt-in live SQL rollback checks.")
class LiveEventCalendarTests(unittest.TestCase):
    def test_timed_activation_preserves_conditions_audits_and_rolls_back(self):
        database = Database()
        snapshot = EventCalendar(database).status()
        groups = snapshot["catalogue"] + snapshot["item_rewards"]
        keys = ["monster:2101000:10061", "reward:123", "happy_hour:73"]
        for key in keys:
            with self.subTest(key=key):
                group = next(entry for entry in groups if entry["key"] == key)
                table, identifier, start_column, end_column = TABLES[group["kind"]]
                captured = []

                class RollbackDatabase:
                    def query(self, db, sql, parameters=()):
                        if "UPDATE dbo." not in sql:
                            return database.query(db, sql, parameters)
                        ids = ",".join(parameter["name"] for parameter in parameters
                                       if parameter["name"].startswith("@id"))
                        rows_sql = f"SELECT * FROM dbo.{table} WHERE {identifier} IN ({ids}) FOR JSON PATH"
                        wrapped = f"""
                            DECLARE @before nvarchar(max)=({rows_sql});
                            BEGIN TRANSACTION;
                            {sql}
                            SELECT @before AS original,({rows_sql}) AS changed,
                                (SELECT TOP 1 PreviousRows FROM dbo.OpenRivalsEventHistory
                                 WHERE EventKey=@key ORDER BY ID DESC) AS audited;
                            ROLLBACK TRANSACTION;
                            SELECT ({rows_sql}) AS restored;
                        """
                        result = database.query(db, wrapped, parameters)
                        captured.extend(result)
                        return []

                starts = datetime.now().replace(microsecond=0)
                EventCalendar(RollbackDatabase()).schedule({
                    "key": key, "revision": group["revision"],
                    "starts_at": starts.isoformat(), "ends_at": (starts + timedelta(hours=6)).isoformat(),
                })
                before, after = json.loads(captured[0][0]["original"]), json.loads(captured[0][0]["changed"])
                self.assertEqual(before, json.loads(captured[0][0]["audited"]))
                self.assertEqual(before, json.loads(captured[1][0]["restored"]))
                self.assertEqual(len(after), group["rules"])
                for old, new in zip(before, after):
                    self.assertNotEqual(old[start_column], new[start_column])
                    for column in (start_column, end_column):
                        del old[column]
                        del new[column]
                    self.assertEqual(old, new)
