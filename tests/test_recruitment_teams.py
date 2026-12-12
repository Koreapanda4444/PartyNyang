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
