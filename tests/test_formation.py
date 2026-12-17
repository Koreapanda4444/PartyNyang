from __future__ import annotations

import unittest
from copy import deepcopy

from partynyang.domain import RuleError, check_teams, has_confirmed_teams, team_signature
from partynyang.formation import Formation, aligned_rows
from partynyang.formation_menu import result_embed, result_pages


def draft(total=10, pairs=5):
    d = Formation("1", "1", participants=[str(i) for i in range(1, total + 1)])
    for n in range(pairs):
        d.add_pair([str(2 * n + 1), str(2 * n + 2)])
    return d


class FormationTests(unittest.TestCase):
    def assert_valid(self, d):
        p = d.as_party()
        check_teams(p)
        flat = [u for team in d.teams for u in team]
        self.assertCountEqual(flat, d.participants)
        self.assertEqual(len(flat), len(set(flat)))
        if d.mode == "balance":
            for a, b in d.pairs:
                self.assertNotEqual(a in d.teams[0], b in d.teams[0])

    def test_ten_people_auto_five_vs_five_repeatedly(self):
        d = draft()
        signatures, orientations = set(), set()
        for _ in range(100):
            d.form()
            self.assertEqual([len(t) for t in d.teams], [5, 5])
            self.assert_valid(d)
            signatures.add(team_signature(d.teams))
            orientations.add("1" in d.teams[0])
        self.assertGreater(len(signatures), 1)
        self.assertEqual(orientations, {False, True})

    def test_random_two_and_multiple_teams(self):
        for count, total in [(2, 10), (3, 15), (25, 500), (3, 10)]:
            d = draft(total, 0)
            d.configure(count, None, "random", True)
            d.form()
            self.assert_valid(d)
            self.assertLessEqual(max(map(len, d.teams)) - min(map(len, d.teams)), 1)

    def test_partial_and_no_pairs(self):
        for pairs in [0, 1, 3]:
            d = draft(pairs=pairs)
            d.mode = "balance"
            d.form()
            self.assert_valid(d)

    def test_odd_number_is_balanced_without_dropping_anyone(self):
        d = draft(9, 4)
        d.form()
        self.assert_valid(d)
        self.assertEqual(list(map(len, d.teams)), [5, 4])

    def test_under_over_and_empty_rosters(self):
        for total, size in [(0, 5), (1, 5), (11, 5)]:
            d = draft(total, 0)
            d.size = size
            with self.assertRaises(RuleError):
                d.form()
        d = draft(9, 0)
        d.configure(2, 5, "random", False)
        with self.assertRaises(RuleError):
            d.form()
        d.configure(2, 5, "random", True)
        d.form()
        self.assert_valid(d)

    def test_pair_edit_self_and_duplicate_rejected_atomically(self):
        d = draft(pairs=2)
        original = deepcopy(d.pairs)
        for users in [["1", "1"], ["1", "5"], ["5", "99"], ["5", "6", "7"]]:
            with self.assertRaises(RuleError):
                d.add_pair(users)
            self.assertEqual(d.pairs, original)
        d.add_pair(["1", "5"], index=0)
        self.assertEqual(d.pairs[0], ["1", "5"])
        self.assertIn("2", d.unpaired)

    def test_multi_team_balance_explicitly_rejected(self):
        d = draft()
        with self.assertRaises(RuleError):
            d.configure(3, 5, "balance", True)
        d.configure(3, None, "random", True)
        with self.assertRaises(RuleError):
            d.add_pair(["1", "2"], index=0)
        d.form()
        self.assert_valid(d)

    def test_add_remove_dedupe_and_pairs_cleanup(self):
        d = draft()
        d.form()
        d.set_members(d.participants + ["10", "11", "11"])
        self.assertEqual(len(d.participants), 11)
        self.assertEqual(len(d.pairs), 5)
        self.assertFalse(d.teams)
        d.set_members([u for u in d.participants if u != "1"])
        self.assertEqual(len(d.pairs), 4)
        self.assertIn("2", d.unpaired)
        d.set_members([])
        self.assertFalse(d.pairs)

    def test_valid_swap_and_invalid_swap_leave_state_intact(self):
        d = draft(4, 2)
        d.form()
        d.swap(["1", "2"])
        self.assert_valid(d)
        left = d.teams[0][0]
        other = next(u for u in d.teams[1] if u not in next(pair for pair in d.pairs if left in pair))
        before = deepcopy(d.teams)
        with self.assertRaises(RuleError):
            d.swap([left, other])
        self.assertEqual(d.teams, before)

    def test_locked_pairs_and_conflicts(self):
        d = draft()
        d.locks = {"1": 0, "4": 1}
        for _ in range(20):
            d.form()
            self.assert_valid(d)
            self.assertIn("1", d.teams[0])
            self.assertIn("4", d.teams[1])
        d.locks = {"1": 0, "2": 0}
        with self.assertRaises(RuleError):
            d.form()

    def test_reroll_preserves_roster_and_pairs(self):
        d = draft()
        d.form()
        before = deepcopy((d.participants, d.pairs))
        signature = team_signature(d.teams)
        self.assertFalse(d.form())
        self.assertNotEqual(team_signature(d.teams), signature)
        self.assertEqual((d.participants, d.pairs), before)

    def test_full_pair_rows_and_partial_pair_rows(self):
        for total, pairs in [(10, 5), (9, 2), (500, 250)]:
            d = draft(total, pairs)
            d.form()
            p = d.as_party()
            rows = aligned_rows(p)
            for pair, row in zip(d.pairs, rows):
                self.assertEqual(set(row), set(pair))
            self.assertCountEqual([u for row in rows for u in row if u], d.participants)
            pages = [result_embed(p, page) for page in range(result_pages(p))]
            displayed = "\n".join(field.value for embed in pages for field in embed.fields)
            for user in d.participants:
                self.assertEqual(displayed.count(f"<@{user}>"), 1)
            self.assertTrue(all(field.inline for embed in pages for field in embed.fields))
            self.assertTrue(all(len(field.value) <= 1024 for embed in pages for field in embed.fields))

    def test_large_multi_team_public_roster_is_complete(self):
        d = draft(500, 0)
        d.configure(3, None, "random", True)
        d.form()
        p = d.as_party()
        embeds = [result_embed(p, page) for page in range(result_pages(p))]
        displayed = "\n".join(field.value for embed in embeds for field in embed.fields)
        for user in d.participants:
            self.assertEqual(displayed.count(f"<@{user}>"), 1)
        self.assertTrue(all(len(field.value) <= 1024 for embed in embeds for field in embed.fields))

    def test_reload_party_defaults_and_stale_draft(self):
        d = draft()
        d.form()
        p = d.as_party()
        p.team_confirmed = True
        loaded = p.load(p.dump())
        self.assertTrue(has_confirmed_teams(loaded))
        loaded.participants.remove("1")
        loaded.reconcile()
        self.assertFalse(loaded.team_confirmed)
        self.assertFalse(Formation.from_party(loaded, "1").teams)

    def test_manual_partial_assignment_and_atomic_capacity_failure(self):
        d = draft(4, 1)
        d.assign(["1", "3"], 0)
        self.assertEqual(d.unassigned, ["2", "4"])
        before = d.dump()
        with self.assertRaises(RuleError):
            d.assign(["2", "4"], 0)
        self.assertEqual(before, d.dump())
        d.assign(["2", "4"], 1)
        self.assert_valid(d)
        d.set_locks(["1", "2"])
        before = d.dump()
        with self.assertRaises(RuleError):
            d.swap(["1", "2"])
        self.assertEqual(before, d.dump())
        for _ in range(10):
            d.form()
            self.assertIn("1", d.teams[0])
            self.assertIn("2", d.teams[1])
        d.set_locks(["1"], locked=False)
        d.assign(["1"], None)
        self.assertEqual(d.unassigned, ["1"])
        with self.assertRaises(RuleError):
            check_teams(d.as_party())

    def test_pair_conflicting_locks_reject_without_clearing_result(self):
        d = draft(4, 0)
        d.form()
        pair = d.teams[0].copy()
        d.set_locks(pair)
        before = d.dump()
        with self.assertRaises(RuleError):
            d.add_pair(pair)
        self.assertEqual(d.dump(), before)

    def test_team_names_preserve_roster_and_reset(self):
        d = draft()
        d.form()
        d.confirmed = True
        before = deepcopy(d.teams)
        d.rename(0, "고양이 팀")
        self.assertEqual(d.as_party().team_names[0], "고양이 팀")
        self.assertTrue(d.confirmed)
        self.assertEqual(before, d.teams)
        d.rename(0)
        self.assertEqual(d.as_party().team_names[0], "BLUE TEAM")
        for name in ["", "x" * 51, "두\n줄"]:
            before = d.dump()
            with self.assertRaises(RuleError):
                d.rename(0, name)
            self.assertEqual(d.dump(), before)

    def test_uneven_vacancy_move_and_larger_red_team_lock(self):
        d = draft(9, 0)
        d.assign(["1", "2", "3", "4"], 0)
        d.assign(["5", "6", "7", "8", "9"], 1)
        self.assert_valid(d)
        d.assign(["5"], 0)
        self.assertEqual(list(map(len, d.teams)), [5, 4])
        d.assign(["5"], 1)
        d.set_locks(["5", "6", "7", "8", "9"])
        d.form()
        self.assertEqual(list(map(len, d.teams)), [4, 5])
        self.assert_valid(d)
