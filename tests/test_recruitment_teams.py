from __future__ import annotations

import unittest

from partynyang.db import Database, metadata
from partynyang.domain import Actor, RuleError, has_confirmed_teams
from partynyang.formation import Formation
from partynyang.service import Service


class RecruitmentTests(unittest.TestCase):
    def setUp(self):
        self.db = Database("sqlite:///:memory:")
        metadata.create_all(self.db.engine)
        self.service = Service(self.db, clock=lambda: 1800000000)
        self.owner = Actor("90", "1")
        self.party = self.service.create(self.owner, "100", "내전", "테스트 모집", 10, host_join=False)
        for n in range(1, 11):
            self.party = self.service.execute(self.party.id, self.owner, "add", user=str(n))

    def tearDown(self):
        self.db.engine.dispose()

    def apply(self, d, **overrides):
        p = d.as_party()
        values = dict(
            targets=p.targets,
            pairs=p.groups,
            teams=p.teams,
            size=p.team_size,
            mode=p.team_mode,
            uneven=p.team_uneven,
            locks=p.locks,
            names=p.team_names,
        )
        values.update(overrides)
        return self.service.execute(
            self.party.id, self.owner, "team_apply", expected_revision=d.party_revision, **values
        )

    def test_draft_changes_are_private_until_atomic_confirmation(self):
        d = Formation.from_party(self.party, self.owner.id)
        for n in range(1, 10, 2):
            d.add_pair([str(n), str(n + 1)])
        d.form()
        before = self.service.get(self.party.id)
        self.assertFalse(before.teams)
        saved = self.apply(d)
        self.assertTrue(has_confirmed_teams(saved))
        self.assertEqual(saved.groups, d.pairs)
        self.assertEqual(saved.participants, self.party.participants)
        self.assertEqual(self.service.get(saved.id).teams, saved.teams)

    def test_invalid_application_rolls_back(self):
        d = Formation.from_party(self.party, self.owner.id)
        d.add_pair(["1", "2"])
        d.form()
        teams = [self.party.participants[:5], self.party.participants[5:]]
        with self.assertRaises(RuleError):
            self.apply(d, teams=teams)
        p = self.service.get(self.party.id)
        self.assertFalse(p.teams)
        self.assertEqual(p.revision, self.party.revision)

    def test_other_manager_changes_reject_outdated_draft(self):
        d = Formation.from_party(self.party, self.owner.id)
        d.form()
        self.service.execute(self.party.id, self.owner, "remove", user="1")
        with self.assertRaises(RuleError):
            self.apply(d)
        self.assertFalse(self.service.get(self.party.id).teams)

    def test_permissions_and_cross_guild_access(self):
        for actor in [Actor("999", "1"), Actor("90", "2")]:
            with self.assertRaises(RuleError):
                self.service.execute(self.party.id, actor, "team_form", count=2, size=5)

    def test_legacy_random_and_team_moves_still_work(self):
        p = self.service.execute(self.party.id, self.owner, "team_form", count=2, size=5)
        a, b = p.teams[0][0], p.teams[1][0]
        p = self.service.execute(p.id, self.owner, "team_move", user=a, team=1, swap=b)
        p = self.service.execute(p.id, self.owner, "team_confirm")
        self.assertTrue(has_confirmed_teams(p))
        self.assertIn(a, p.teams[1])
        self.assertIn(b, p.teams[0])

    def test_backend_pair_overlap_blocked(self):
        self.service.execute(self.party.id, self.owner, "group_add", users=["1", "2"])
        with self.assertRaises(RuleError):
            self.service.execute(self.party.id, self.owner, "group_add", users=["2", "3"])
        with self.assertRaises(RuleError):
            self.service.execute(self.party.id, self.owner, "group_add", users=["3", "3"])
        self.assertEqual(self.service.get(self.party.id).groups, [["1", "2"]])

    def test_uneven_confirmation_round_trip(self):
        self.party = self.service.execute(self.party.id, self.owner, "remove", user="10")
        d = Formation.from_party(self.party, self.owner.id)
        d.form()
        saved = self.apply(d)
        self.assertEqual(list(map(len, saved.teams)), [5, 4])
        self.assertTrue(has_confirmed_teams(self.service.get(saved.id)))

    def test_request_receipts_do_not_repeat_an_action(self):
        p = self.service.execute(self.party.id, self.owner, "remove", user="1", request_id="same-click")
        again = self.service.execute(self.party.id, self.owner, "remove", user="1", request_id="same-click")
        self.assertEqual(p.revision, again.revision)

    def test_waiting_list_and_ready_regression(self):
        p = self.service.create(self.owner, "100", "게임", "대기 테스트", 2)
        p = self.service.execute(p.id, Actor("1", "1"), "join")
        p = self.service.execute(p.id, Actor("2", "1"), "join")
        self.assertEqual(p.waiting, ["2"])
        self.service.execute(p.id, self.owner, "ready_start")
        self.service.execute(p.id, Actor("1", "1"), "ready")
        p = self.service.execute(p.id, Actor("1", "1"), "leave")
        self.assertEqual(p.participants, ["90", "2"])
        self.assertFalse(p.waiting)
        self.assertFalse(p.ready)
        p = self.service.execute(p.id, self.owner, "close")
        with self.assertRaises(RuleError):
            self.service.execute(p.id, Actor("3", "1"), "join")
        self.assertFalse(p.accepting)

    def test_match_readiness_excludes_members_outside_selected_roster(self):
        from partynyang.team_results import result_payload

        d = Formation.from_party(self.party, self.owner.id)
        d.set_members(["1", "2", "3", "4"])
        d.form()
        p = self.apply(d, result_channel="100")
        p = self.service.execute(p.id, self.owner, "ready_start")
        self.service.execute(p.id, Actor("9", "1"), "ready")
        with self.assertRaises(RuleError):
            self.service.execute(p.id, Actor("9", "1"), "ready", round_id=p.ready_round)
        self.service.execute(p.id, Actor("1", "1"), "ready", round_id=p.ready_round)
        key = "p:" + p.id
        payload = result_payload(key, self.service.result(key))
        self.assertIn("준비 확인 1/4명", payload["embed"].description)


class SessionStorageTests(unittest.TestCase):
    def setUp(self):
        self.db = Database("sqlite:///:memory:")
        metadata.create_all(self.db.engine)
        self.service = Service(self.db)
        self.actor = Actor("90", "1")
        self.addCleanup(self.db.engine.dispose)

    def test_resume_restart_and_explicit_new_session(self):
        d, created = self.service.open_formation(self.actor)
        self.assertTrue(created)
        d.set_members([str(n) for n in range(1, 11)])
        d.add_pair(["1", "2"])
        d.form()
        d.voice = {"common": "100", "0": "101", "1": "102"}
        self.service.save_formation(self.actor, d)
        resumed, created = Service(self.db).open_formation(self.actor)
        self.assertFalse(created)
        self.assertEqual(resumed.dump(), d.dump())
        fresh, created = self.service.open_formation(self.actor, new=True)
        self.assertTrue(created)
        self.assertNotEqual(fresh.id, d.id)
        self.assertFalse(self.service.get_formation(d.id).active)
        self.assertEqual(self.service.get_formation(d.id).voice, d.voice)

    def test_owner_and_optimistic_revision_guards(self):
        d, _ = self.service.open_formation(self.actor)
        stale = Formation.load(d.dump())
        d.set_members(["1", "2"])
        self.service.save_formation(self.actor, d)
        for actor, value in [(self.actor, stale), (Actor("91", "1"), d), (Actor("90", "2"), d)]:
            with self.assertRaises(RuleError):
                self.service.save_formation(actor, value)
        self.assertEqual(self.service.get_formation(d.id).participants, ["1", "2"])
        self.service.end_formation(self.actor, d.id, d.stored_revision)
        with self.assertRaises(RuleError):
            self.service.save_formation(self.actor, d)

    def test_departure_invalidates_and_deleted_channel_preserves_others(self):
        d, _ = self.service.open_formation(self.actor)
        d.set_members(["1", "2", "3", "4"])
        d.add_pair(["1", "2"])
        d.form()
        d.confirmed = True
        d.voice = {"common": "100", "0": "101", "1": "102"}
        self.service.save_formation(self.actor, d)
        self.service.formation_member_departed("1", "1")
        restored = self.service.get_formation(d.id)
        self.assertFalse(restored.confirmed)
        self.assertNotIn("1", restored.participants)
        self.service.formation_channel_deleted("1", "101")
        self.assertEqual(self.service.get_formation(d.id).voice, {"common": "100", "1": "102"})

    def test_server_defaults_snapshot_and_explicit_restore(self):
        admin = Actor("90", "1", admin=True)
        self.service.configure(
            admin, dict(default_voice="100", default_team_voice={"0": "101", "1": "102", "2": "103"})
        )
        d, _ = self.service.open_formation(self.actor)
        self.assertEqual(d.voice, {"common": "100", "0": "101", "1": "102"})
        d.configure(3, None, "random", True)
        self.assertEqual(d.voice["2"], "103")
        self.service.save_formation(self.actor, d)
        p = self.service.create(admin, "200", "게임", "모집", 10, allow_shared_voice=True)
        self.assertEqual(p.voice_defaults["2"], "103")
        self.assertEqual(p.team_count, 2)
        self.service.configure(admin, dict(default_voice="110", default_team_voice={"0": "111", "1": "112"}))
        self.assertEqual(self.service.get(p.id).voice["common"], "100")
        self.assertEqual(self.service.get_formation(d.id).voice["common"], "100")
        restored = self.service.execute(p.id, admin, "voice_restore", allow_shared=True)
        self.assertEqual(restored.voice, {"common": "110", "0": "111", "1": "112"})
        changed = self.service.execute(p.id, admin, "voice", team="0", channel=None)
        self.assertEqual(changed.voice, {"common": "110", "1": "112"})
        self.assertEqual(self.service.settings("1")["default_team_voice"]["0"], "111")

    def test_ready_round_rejects_old_buttons_and_deduplicates(self):
        d, _ = self.service.open_formation(self.actor)
        d.set_members(["1", "2", "3", "4"])
        d.form()
        d.confirmed, d.ready_active, d.ready_round = True, True, 1
        self.service.save_formation(self.actor, d)
        participant = Actor("1", "1")
        self.service.formation_ready(participant, d.id, "same", 1)
        self.service.formation_ready(participant, d.id, "same", 1)
        self.assertEqual(self.service.get_formation(d.id).ready, ["1"])
        d.voice = {"common": "100"}
        self.service.save_formation(self.actor, d)
        self.assertEqual(self.service.get_formation(d.id).ready, ["1"])
        d.ready_round += 1
        d.ready = []
        self.service.save_formation(self.actor, d)
        with self.assertRaises(RuleError):
            self.service.formation_ready(participant, d.id, "old", 1)
        with self.assertRaises(RuleError):
            self.service.formation_ready(Actor("99", "1"), d.id, "outsider", 2)

    def test_sqlite_upgrade_preserves_existing_recruitment_json(self):
        from pathlib import Path
        from tempfile import TemporaryDirectory

        from alembic import command
        from alembic.config import Config
        from sqlalchemy import insert, select

        from partynyang.db import parties
        from partynyang.domain import Party

        root = Path(__file__).resolve().parent.parent
        with TemporaryDirectory() as directory:
            db = Database(f"sqlite:///{Path(directory) / 'legacy.sqlite3'}")
            try:
                config = Config(str(root / "alembic.ini"))
                config.set_main_option("script_location", str(root / "migrations"))
                config.attributes["database_url"] = db.url
                command.upgrade(config, "0003")
                legacy = Party("legacy", "1", "100", "90", "게임", "모집", 10).dump()
                for key in ["team_count", "voice_defaults", "ready_round"]:
                    legacy.pop(key)
                legacy["voice"] = {"common": "1001"}
                with db.transaction() as c:
                    c.execute(insert(parties).values(id="legacy", guild_id="1", data=legacy))
                db.migrate()
                with db.engine.connect() as c:
                    self.assertEqual(c.execute(select(parties.c.data)).scalar_one(), legacy)
                service = Service(db)
                self.assertEqual(service.get("legacy").voice, {"common": "1001"})
                service.open_formation(self.actor)
                service.restore()
                self.assertEqual(service.get("legacy").participants, [])
            finally:
                db.engine.dispose()

    def test_concurrent_session_save_rejects_one_writer(self):
        from concurrent.futures import ThreadPoolExecutor
        from pathlib import Path
        from tempfile import TemporaryDirectory

        with TemporaryDirectory() as directory:
            db = Database(f"sqlite:///{Path(directory) / 'concurrent.sqlite3'}")
            try:
                db.migrate()
                service = Service(db)
                d, _ = service.open_formation(self.actor)
                candidates = [Formation.load(d.dump()), Formation.load(d.dump())]
                for n, candidate in enumerate(candidates):
                    candidate.set_members([str(n + 1), str(n + 3)])

                def save(candidate):
                    try:
                        service.save_formation(self.actor, candidate)
                        return True
                    except RuleError:
                        return False

                with ThreadPoolExecutor(max_workers=2) as executor:
                    self.assertCountEqual(list(executor.map(save, candidates)), [True, False])
                self.assertEqual(service.get_formation(d.id).stored_revision, 1)
            finally:
                db.engine.dispose()

    def test_bump_and_reminder_keep_published_team_metadata(self):
        clock = [1800000000]
        self.service.clock = lambda: clock[0]
        p = self.service.create(self.actor, "200", "게임", "모집", 10)
        p = self.service.execute(p.id, self.actor, "add", user="91")
        d = Formation.from_party(p, self.actor.id)
        d.form()
        values = d.as_party()
        p = self.service.execute(
            p.id,
            self.actor,
            "team_apply",
            targets=values.targets,
            pairs=values.groups,
            teams=values.teams,
            size=values.team_size,
            mode=values.team_mode,
            uneven=values.team_uneven,
            locks=values.locks,
            names=values.team_names,
            result_channel="200",
        )
        self.service.message_state(p.id, message_id="300")
        original = self.service.result("p:" + p.id)
        queued = self.service.request_bump(p.id, self.actor, request_id="bump-once")
        self.assertEqual(
            self.service.request_bump(p.id, self.actor, request_id="bump-once").bump_job, queued.bump_job
        )
        token = queued.bump_job["token"]
        self.service.update_bump(p.id, token, state="posted", new_message_id="301")
        self.service.adopt_bump(p.id, token)
        self.service.clear_bump(p.id, token)
        self.assertEqual(self.service.get(p.id).message_id, "301")
        self.assertEqual(self.service.get(p.id).teams, p.teams)
        self.assertEqual(self.service.result("p:" + p.id)["snapshot"]["teams"], original["snapshot"]["teams"])
        self.service.execute(
            p.id, self.actor, "reminder", reminder_enabled=True, reminder_mode="bump", reminder_minutes=5
        )
        clock[0] += 301
        self.service.tick()
        self.assertIsNotNone(self.service.request_bump(p.id, automatic=True))
        self.assertEqual(self.service.result("p:" + p.id)["snapshot"]["teams"], p.teams)
