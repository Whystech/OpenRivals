from copy import deepcopy
from datetime import datetime, timedelta
import json
import os
import unittest
from unittest.mock import Mock
from xml.etree import ElementTree

from openrivals.database import Database, DatabaseError
from openrivals.events import HAPPY_RATES, EventCalendar, TABLES, calendar_snapshot, catalogue, happy_hour_plans, stamp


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
            "starts_at": "2013-01-01T10:00:00", "ends_at": "2033-01-01T14:00:00",
            "server_group": 0, "native_revision": f"{identifier:064x}", "repair": 0.6, **values}


class EventCalendarTests(unittest.TestCase):
    def happy_payload(self):
        rows = [happy(), happy(73, weekday=7)]
        plan = happy_hour_plans(rows)[0]
        payload = {key: deepcopy(plan[key]) for key in ("key", "revision", "starts_at", "ends_at", "rules")}
        payload.update(starts_at=stamp(NOW), ends_at=stamp(NOW + timedelta(days=7)))
        return rows, payload

    def test_happy_plans_keep_server_scopes_separate_and_expose_percentages(self):
        rows = [happy(), happy(73, weekday=7), happy(2, server_group=10061),
                happy(74, server_group=10061, weekday=7)]
        plans = happy_hour_plans(rows)
        self.assertEqual([plan["key"] for plan in plans], ["happy_plan:0:4", "happy_plan:10061:4"])
        self.assertEqual(plans[0]["rules"][0]["bonuses"]["xp"], 2500)
        self.assertEqual(plans[0]["rules"][0]["bonuses"]["repair"], 60)
        self.assertFalse(happy_hour_plans([happy()])[0]["editable"])
        self.assertFalse(happy_hour_plans([happy(73, weekday=7), happy(74, weekday=7)])[0]["editable"])

    def test_happy_save_converts_percentages_once_and_retains_native_ids(self):
        rows, payload = self.happy_payload()
        original = deepcopy(rows)
        payload["rules"][0]["bonuses"]["xp"] = 25
        payload["rules"][0]["bonuses"]["spi"] = 2.5
        payload["rules"].append({**deepcopy(payload["rules"][0]), "id": None, "weekday": 6})
        database = Mock()
        database.query.side_effect = [[[], [], rows, [{"now": stamp(NOW)}]], []]
        result = EventCalendar(database).configure_happy_hour(payload)
        self.assertEqual(result["rules"], 2)
        parameters = {entry["name"]: entry["value"] for entry in database.query.call_args.args[2]}
        compiled = [row.attrib for row in ElementTree.fromstring(parameters["@rules"])]
        self.assertEqual(compiled[0]["id"], "1")
        self.assertEqual(compiled[1]["id"], "0")
        self.assertEqual(float(compiled[0]["xp"]), 0.25)
        self.assertEqual(float(compiled[0]["spi"]), 0.025)
        self.assertEqual(float(compiled[0]["repair"]), 0.6)
        self.assertEqual(parameters["@scope"], 4)
        self.assertEqual(rows, original)

    def test_happy_save_rejects_bad_rates_foreign_rules_stale_forms_and_overlap(self):
        rows, valid = self.happy_payload()
        database = Mock()
        database.query.return_value = [[], [], rows, [{"now": stamp(NOW)}]]
        invalid = []
        for value in (True, -1, 10001, float("nan"), float("inf"), "25"):
            payload = deepcopy(valid)
            payload["rules"][0]["bonuses"]["xp"] = value
            invalid.append(payload)
        for changes in ({"id": 73}, {"id": 999}, {"weekday": 7}, {"min_level": -1},
                        {"max_level": 256}, {"min_level": 120, "max_level": 11},
                        {"starts_at": "23:00", "ends_at": "02:00"}, {"starts_at": "12:00+02:00"},
                        {"ends_at": "bad"}, {"bonuses": {"xp": 25}}):
            payload = deepcopy(valid)
            payload["rules"][0].update(changes)
            invalid.append(payload)
        for key in ("repair", "spi_discount", "wp_discount"):
            payload = deepcopy(valid)
            payload["rules"][0]["bonuses"][key] = 100.1
            invalid.append(payload)
        invalid.extend([
            {**valid, "revision": "0" * 64}, {**valid, "key": "happy_plan:999:4"},
            {**valid, "ends_at": valid["starts_at"]},
            {**valid, "rules": valid["rules"] * 2},
            {**valid, "rules": valid["rules"] + [{**deepcopy(valid["rules"][0]), "id": None}]},
        ])
        for payload in invalid:
            with self.subTest(payload=payload), self.assertRaises(DatabaseError):
                EventCalendar(database).configure_happy_hour(payload)
        self.assertTrue(all("UPDATE" not in call.args[1] for call in database.query.call_args_list))

    def test_happy_plan_can_disable_all_weekly_bonuses(self):
        rows, payload = self.happy_payload()
        payload["rules"] = []
        database = Mock()
        database.query.side_effect = [[[], [], rows, [{"now": stamp(NOW)}]], []]
        self.assertEqual(EventCalendar(database).configure_happy_hour(payload)["rules"], 0)
        parameters = {entry["name"]: entry["value"] for entry in database.query.call_args.args[2]}
        self.assertEqual(len(ElementTree.fromstring(parameters["@rules"])), 0)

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
    def test_happy_hour_fixture_saves_audits_and_rejects_connected_accounts(self):
        database = Database()
        plans = EventCalendar(database).status()["happy_hour_plans"]
        plan = next(entry for entry in plans if entry["editable"] and entry["rules"])
        for connected in (False, True):
            captured = []

            class FixtureDatabase:
                def query(self, db, sql, parameters=()):
                    if "DECLARE @rules_xml" not in sql:
                        return database.query(db, sql, parameters)
                    fixture_sql = (sql.replace("dbo.ti_HappyHourEvent", "#HappyFixture")
                                   .replace("dbo.td_Account", "#AccountsFixture")
                                   .replace("dbo.OpenRivalsEventHistory", "#HistoryFixture"))
                    wrapped = f"""
                        SELECT * INTO #HappyFixture FROM dbo.ti_HappyHourEvent;
                        CREATE TABLE #AccountsFixture (ConnectingServerGroupID int);
                        {'INSERT #AccountsFixture VALUES (10061);' if connected else ''}
                        DECLARE @before nvarchar(max)=(SELECT * FROM #HappyFixture ORDER BY UniqueNumber FOR JSON PATH);
                        BEGIN TRANSACTION;
                        BEGIN TRY
                            {fixture_sql}
                            SELECT @before AS original,
                                (SELECT * FROM #HappyFixture ORDER BY UniqueNumber FOR JSON PATH) AS changed,
                                (SELECT TOP 1 PreviousRows FROM #HistoryFixture ORDER BY ID DESC) AS audited;
                        END TRY BEGIN CATCH
                            SELECT ERROR_NUMBER() AS rejected;
                        END CATCH;
                        IF @@TRANCOUNT>0 ROLLBACK;
                        SELECT @before AS original,
                            (SELECT * FROM #HappyFixture ORDER BY UniqueNumber FOR JSON PATH) AS restored;
                    """
                    captured.extend(database.query(db, wrapped, parameters))
                    return []

            payload = {key: deepcopy(plan[key]) for key in ("key", "revision", "starts_at", "ends_at", "rules")}
            start = datetime.now().replace(microsecond=0)
            payload.update(starts_at=start.isoformat(), ends_at=(start + timedelta(days=7)).isoformat())
            payload["rules"] = [payload["rules"][0]]
            payload["rules"][0]["bonuses"]["xp"] = 25
            payload["rules"].append({**deepcopy(payload["rules"][0]), "id": None,
                                     "weekday": (payload["rules"][0]["weekday"] + 1) % 7})
            EventCalendar(FixtureDatabase()).configure_happy_hour(payload)
            final = captured[-1][0]
            self.assertEqual(json.loads(final["original"]), json.loads(final["restored"]))
            if connected:
                self.assertEqual(captured[0], [{"rejected": 51101}])
            else:
                result = captured[0][0]
                before, after = json.loads(result["original"]), json.loads(result["changed"])
                server, scope = map(int, plan["key"].split(":")[1:])
                old_plan = [row for row in before if row["ServerGroupID"] == server
                            and row["InfluenceType"] == scope and row["DayOfWeek"] <= 7]
                self.assertEqual(old_plan, json.loads(result["audited"]))
                unrelated = lambda rows: [row for row in rows if not (
                    row["ServerGroupID"] == server and row["InfluenceType"] == scope
                    and row["DayOfWeek"] <= 7)]
                self.assertEqual(unrelated(before), unrelated(after))
                period = lambda rows: [{key: value for key, value in row.items()
                                        if key not in ("StartTime", "EndTime")}
                                       for row in rows if row["ServerGroupID"] == server
                                       and row["InfluenceType"] == scope and row["DayOfWeek"] == 7]
                self.assertEqual(period(before), period(after))
                changed = [row for row in after if row["ServerGroupID"] == server
                           and row["InfluenceType"] == scope and row["DayOfWeek"] < 7]
                self.assertEqual(len(changed), 2)
                self.assertTrue(all(row["EXPRate"] == 0.25 for row in changed))
                retained = next(row for row in changed if row["UniqueNumber"] == payload["rules"][0]["id"])
                old = next(row for row in before if row["UniqueNumber"] == retained["UniqueNumber"])
                for key, column in HAPPY_RATES.items():
                    if key != "xp":
                        self.assertEqual(retained[column], old[column])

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
