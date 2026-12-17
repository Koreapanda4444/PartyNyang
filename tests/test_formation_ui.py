from __future__ import annotations

import asyncio
import json
import time
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

import discord

from partynyang.domain import Actor, RuleError
from partynyang.formation import Formation
from partynyang.formation_menu import (
    confirm_formation,
    formation_screen,
    import_voice,
    open_formation,
    swap_screen,
)
from partynyang.panels import extras, handle_panel_interaction, screen, session
from partynyang.ui import Form, Menu
from tests.fakes import Interaction, voice_channel
from tests.test_formation import draft


class PanelTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.i = Interaction()
        from partynyang.db import Database
        from partynyang.service import Service

        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        db = Database(f"sqlite:///{Path(temp.name) / 'sessions.sqlite3'}")
        self.addCleanup(db.engine.dispose)
        db.migrate()
        self.i.client.service = Service(db)

    def next_click(self, view, item):
        j = Interaction(self.i.client, message=self.i.original)
        j.extras["panel"] = view.panel
        j.data = {"custom_id": item.custom_id}
        return j

    def assert_components_valid(self, view):
        payload = view.to_components()
        self.assertLessEqual(view.total_children_count, 40)
        self.assertLessEqual(view.content_length(), 4000)

        def walk(items):
            for item in items:
                if "custom_id" in item:
                    self.assertLessEqual(len(item["custom_id"]), 100)
                if item.get("type") == 1:
                    self.assertLessEqual(len(item["components"]), 5)
                if "options" in item:
                    self.assertLessEqual(len(item["options"]), 25)
                if "max_values" in item:
                    self.assertLessEqual(item["max_values"], 25)
                yield item
                yield from walk(item.get("components", []))

        list(walk(payload))
        json.dumps(payload)

    async def test_slash_auto_import_excludes_bots(self):
        bot = self.i.guild.me
        channel = voice_channel(5, self.i.guild, [self.i.user, self.i.guild.get_member(2), bot])
        self.i.user.voice = type("Voice", (), {"channel": channel})()
        await open_formation(self.i)
        d = session(self.i).formation
        self.assertEqual(d.participants, ["1", "2"])
        self.assertEqual(len(self.i.client.private_sends), 1)
        self.assertFalse(self.i.client.public_sends)

    async def test_voice_refresh_keeps_manually_added_members(self):
        d = draft(0, 0)
        channel = voice_channel(5, self.i.guild, [self.i.user, self.i.guild.get_member(2)])
        await import_voice(self.i, d, channel)
        d.set_members(d.participants + ["3"])
        channel.members = [self.i.guild.get_member(2), self.i.guild.get_member(4), self.i.guild.me]
        await import_voice(self.i, d, channel, refresh=True)
        self.assertCountEqual(d.participants, ["2", "3", "4"])
        self.assertNotIn("999", d.participants)

    async def test_screens_reuse_one_private_message_and_valid_components(self):
        d = draft(500, 250)
        d.form()
        for tab, page in [("members", 19), ("pairs", 9), ("pairs", 9), ("settings", 0), ("result", 12)]:
            await formation_screen(self.i, d, tab, page)
            self.assert_components_valid(session(self.i).view)
        self.assertEqual(len(self.i.client.private_sends), 1)
        self.assertFalse(self.i.client.followups)
        self.assertFalse(self.i.client.public_sends)
        await swap_screen(self.i, d, 19)
        self.assert_components_valid(session(self.i).view)

    async def test_paired_people_excluded_and_pair_registration_stays_on_screen(self):
        d = draft(pairs=4)
        await formation_screen(self.i, d, "pairs")
        view = session(self.i).view
        picker = next(w for w in view.widgets if isinstance(w, discord.ui.Select))
        self.assertEqual({o.value for o in picker.options}, {"9", "10"})
        picker._values = ["9", "10"]
        j = self.next_click(view, picker)
        await picker.callback(j)
        self.assertEqual(len(d.pairs), 5)
        self.assertEqual(view.panel.current.args[1], "pairs")
        self.assertIn("미지정 0명", view.panel.content)
        self.assertEqual(len(self.i.client.private_sends), 1)

    async def test_cross_page_pair_selection(self):
        d = draft(30, 0)
        await formation_screen(self.i, d, "pairs")
        view = session(self.i).view
        select = next(w for w in view.widgets if isinstance(w, discord.ui.Select))
        select._values = ["1"]
        await select.callback(self.next_click(view, select))
        await formation_screen(self.i, d, "pairs", 1, first="1")
        view = session(self.i).view
        select = next(w for w in view.widgets if isinstance(w, discord.ui.Select))
        select._values = ["30"]
        await select.callback(self.next_click(view, select))
        self.assertEqual(d.pairs, [["1", "30"]])

    async def test_confirmation_public_once_then_edits_same_result(self):
        d, _ = self.i.client.service.open_formation(Actor("1", "1"))
        d.set_members(draft().participants)
        for pair in draft().pairs:
            d.add_pair(pair)
        d.form()
        await formation_screen(self.i, d, "result")
        await confirm_formation(self.i, d)
        self.assertEqual(len(self.i.client.public_sends), 1)
        with self.assertRaises(RuleError):
            await confirm_formation(self.i, d)
        message_id = self.i.client.service.result("s:" + d.id)["message_id"]
        original = self.i.client.messages[int(message_id)]
        d.form()
        await confirm_formation(self.i, d)
        self.assertEqual(self.i.client.service.result("s:" + d.id)["message_id"], message_id)
        self.assertEqual(len(self.i.client.public_sends), 1)
        self.assertTrue(all(field.inline for field in original.edits[-1]["embed"].fields))
        self.assertFalse(self.i.client.followups)

    async def test_simultaneous_duplicate_click_applies_only_once(self):
        calls = []

        @screen("동시 클릭")
        async def render(i):
            view = Menu(i)

            async def update(j):
                await asyncio.sleep(0)
                calls.append(1)
                await render(j)

            view.button("변경", update)
            await view.panel.show(i, view, "테스트")

        await render(self.i)
        view = session(self.i).view
        button = view.widgets[0]
        j, k = self.next_click(view, button), self.next_click(view, button)
        await asyncio.gather(button.callback(j), button.callback(k))
        self.assertEqual(calls, [1])
        self.assertFalse(self.i.client.followups)

    async def test_owner_guard(self):
        d = draft()
        await formation_screen(self.i, d)
        view = session(self.i).view
        j = Interaction(self.i.client, user=2, message=self.i.original)
        self.assertFalse(await view.interaction_check(j))
        self.assertEqual(d.participants, draft().participants)

    async def test_expiry_and_stale_modal_do_not_mutate(self):
        d = draft()
        await formation_screen(self.i, d)
        panel = session(self.i)
        called = []

        async def submit(i, values):
            called.append(values)

        modal = Form(self.i, "팀 설정", [("count", "팀 개수", 2, True, 2)], submit)
        await formation_screen(self.i, d, "settings")
        with self.assertRaises(RuleError):
            await modal.on_submit(self.i)
        self.assertFalse(called)
        panel.touched = time.monotonic() - 601
        item = panel.view.widgets[0]
        j = self.next_click(panel.view, item)
        await handle_panel_interaction(j)
        self.assertTrue(extras(j)["panel_expired_handled"])
        self.assertTrue(panel.closed)
        self.assertFalse(await panel.view.interaction_check(j))

    async def test_entire_ten_player_interaction_flow(self):
        await open_formation(self.i)
        panel = session(self.i)
        view = panel.view
        user_select = next(w for w in view.widgets if isinstance(w, discord.ui.UserSelect))
        user_select._values = [self.i.guild.get_member(n) for n in range(1, 11)] + [self.i.guild.me]
        await user_select.callback(self.next_click(view, user_select))
        d = panel.formation
        self.assertEqual(len(d.participants), 10)
        self.assertEqual(d.effective_size, 5)
        await formation_screen(self.i, d, "pairs")
        for n in range(1, 10, 2):
            view = panel.view
            picker = next(w for w in view.widgets if isinstance(w, discord.ui.Select))
            picker._values = [str(n), str(n + 1)]
            await picker.callback(self.next_click(view, picker))
        view = panel.view
        generate = next(
            w for w in view.widgets if isinstance(w, discord.ui.Button) and w.label == "맞밸 편성하기"
        )
        await generate.callback(self.next_click(view, generate))
        self.assertEqual(list(map(len, d.teams)), [5, 5])
        self.assertFalse(self.i.client.public_sends)
        view = panel.view
        confirm = next(
            w for w in view.widgets if isinstance(w, discord.ui.Button) and w.label == "팀 확정 · 전체 공개"
        )
        await confirm.callback(self.next_click(view, confirm))
        self.assertTrue(d.confirmed)
        self.assertEqual(len(self.i.client.public_sends), 1)
        self.assertEqual(len(self.i.client.private_sends), 1)
        self.i.guild.create_voice_channel.assert_not_called()
        for n in range(1, 11):
            self.i.guild.get_member(n).move_to.assert_not_called()

    async def test_recruitment_entry_atomic_save_and_voice_assignment(self):
        from pathlib import Path
        from tempfile import TemporaryDirectory

        from partynyang.db import Database
        from partynyang.domain import Actor, has_confirmed_teams
        from partynyang.formation_voice import save_voice
        from partynyang.menus import open_party_menu
        from partynyang.service import Service

        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        db = Database(f"sqlite:///{Path(temp.name) / 'bot.sqlite3'}")
        self.addCleanup(db.engine.dispose)
        db.migrate()
        service = Service(db)
        self.i.client.service = service
        owner = Actor("1", "1")
        p = service.create(owner, "100", "게임", "내전", 10, host_join=False)
        for n in range(1, 11):
            p = service.execute(p.id, owner, "add", user=str(n))
        await open_party_menu(self.i, p.id, tab="teams")
        d = session(self.i).formation
        d.add_pair(["1", "2"])
        d.form()
        self.assertFalse(service.get(p.id).teams)
        await confirm_formation(self.i, d)
        self.assertTrue(has_confirmed_teams(service.get(p.id)))
        self.assertEqual(service.get(p.id).participants, p.participants)
        await save_voice(Interaction(self.i.client), d, "0", "1001")
        await save_voice(Interaction(self.i.client), d, "1", "1002")
        saved = service.get(p.id)
        self.assertEqual(saved.voice, {"0": "1001", "1": "1002"})
        self.assertEqual(d.party_revision, saved.revision)

    async def test_auto_voice_import_failure_leaves_manual_selection_available(self):
        self.i.user.voice = type(
            "Voice", (), {"channel": voice_channel(7, self.i.guild, view_channel=False)}
        )()
        await open_formation(self.i)
        panel = session(self.i)
        self.assertFalse(panel.formation.participants)
        self.assertTrue(any(isinstance(w, discord.ui.UserSelect) for w in panel.view.widgets))
        self.assertIn("검색", panel.notice)

    async def test_public_snapshot_preview_delete_and_end_recovery(self):
        from partynyang.team_results import ResultPresenter, result_payload

        service = self.i.client.service
        d, _ = service.open_formation(Actor("1", "1"))
        d.set_members([str(n) for n in range(1, 11)])
        d.form()
        await formation_screen(self.i, d, "result")
        await confirm_formation(self.i, d)
        key = "s:" + d.id
        original = service.result(key)
        d.form()
        await formation_screen(self.i, d, "result")
        pending = service.result(key)
        self.assertFalse(pending["valid"])
        self.assertEqual(pending["snapshot"]["teams"], original["snapshot"]["teams"])
        self.assertIn("재확정", result_payload(key, pending)["embed"].title)
        service.result_deleted("1", {original["message_id"]})
        self.i.client.messages.pop(int(original["message_id"]))
        await ResultPresenter(self.i.client).sync(key, channel=self.i.channel)
        self.assertNotEqual(service.result(key)["message_id"], original["message_id"])
        service.end_formation(Actor("1", "1"), d.id, d.stored_revision)
        payload = result_payload(key, service.result(key))
        self.assertTrue(payload["view"].children[0].item.disabled)
        self.assertIn("종료", payload["embed"].title)

    async def test_expired_panel_resume_keeps_formation(self):
        await open_formation(self.i)
        panel = session(self.i)
        d = panel.formation
        d.set_members(["1", "2", "3", "4"])
        d.form()
        await formation_screen(self.i, d, "result")
        await panel.close()
        j = Interaction(self.i.client)
        await open_formation(j)
        self.assertEqual(session(j).formation.id, d.id)
        self.assertEqual(session(j).formation.teams, d.teams)

    async def test_management_screens_follow_component_limits(self):
        from partynyang.formation_members import member_management, team_names_screen
        from partynyang.settings_menu import channels_menu

        d = draft(500, 0)
        d.configure(25, None, "random", True)
        d.form()
        d.confirmed = True
        await formation_screen(self.i, d, "match", 6)
        self.assert_components_valid(session(self.i).view)
        await member_management(self.i, d, page=19)
        self.assert_components_valid(session(self.i).view)
        await team_names_screen(self.i, d, 24)
        self.assert_components_valid(session(self.i).view)
        self.i.user.guild_permissions.administrator = True
        await channels_menu(self.i, "default_voice", "24", 1)
        self.assert_components_valid(session(self.i).view)

    async def test_publish_crash_recovers_message_after_restart_without_duplicate(self):
        from unittest.mock import patch

        from partynyang.team_results import ResultPresenter

        service = self.i.client.service
        d, _ = service.open_formation(Actor("1", "1"))
        d.set_members(["1", "2", "3", "4"])
        d.form()
        await formation_screen(self.i, d, "result")
        original = service.result_state

        def fail_record(key, **values):
            if values.get("message_id"):
                raise RuntimeError("database unavailable after send")
            return original(key, **values)

        with patch.object(service, "result_state", side_effect=fail_record):
            with self.assertRaises(RuntimeError):
                await confirm_formation(self.i, d)
        self.assertEqual(len(self.i.client.public_sends), 1)
        key = "s:" + d.id
        self.assertIsNotNone(service.result(key)["sending_at"])
        service.restore()
        await ResultPresenter(self.i.client).sync(key, channel=self.i.channel)
        self.assertEqual(len(self.i.client.public_sends), 1)
        self.assertIsNotNone(service.result(key)["message_id"])
        self.assertFalse(service.result(key)["pending"])

    async def test_public_buttons_restore_and_block_other_owner(self):
        import re

        from partynyang.team_results import ResultButton

        service = self.i.client.service
        d, _ = service.open_formation(Actor("1", "1"))
        d.set_members(["1", "2", "3", "4"])
        d.form()
        await formation_screen(self.i, d, "result")
        await confirm_formation(self.i, d)
        data = service.result("s:" + d.id)
        message = self.i.client.messages[int(data["message_id"])]
        identifier = f"pn:result:s:{d.id}:manage:0"
        restored = await ResultButton.from_custom_id(
            self.i, None, re.fullmatch(ResultButton.__discord_ui_compiled_template__, identifier)
        )
        j = Interaction(self.i.client, user=2, message=message)
        await restored.callback(j)
        self.assertNotIn("panel", j.extras)
        k = Interaction(self.i.client, message=message)
        await restored.callback(k)
        self.assertEqual(session(k).formation.id, d.id)
        self.assertEqual(len(self.i.client.public_sends), 1)

    async def test_readiness_changes_do_not_block_recruitment_voice_operations(self):
        from partynyang.formation_voice import authorize_voice

        service = self.i.client.service
        owner = Actor("1", "1")
        p = service.create(owner, "1000", "게임", "내전", 4)
        for user in ["2", "3", "4"]:
            p = service.execute(p.id, owner, "add", user=user)
        d = Formation.from_party(p, "1")
        d.form()
        await formation_screen(self.i, d, "result")
        await confirm_formation(self.i, d)
        p = service.execute(p.id, owner, "ready_start")
        p = service.execute(p.id, Actor("2", "1"), "ready")
        latest = await authorize_voice(self.i, d)
        self.assertEqual(latest.revision, d.party_revision)
        self.assertTrue(d.confirmed)
        p = service.execute(p.id, owner, "remove", user="4")
        with self.assertRaises(RuleError):
            await authorize_voice(self.i, d)

    async def test_end_before_first_publication_closes_session_and_panel(self):
        await open_formation(self.i)
        panel = session(self.i)
        d = panel.formation
        await formation_screen(self.i, d, "match")
        view = panel.view
        end = next(w for w in view.widgets if isinstance(w, discord.ui.Button) and w.label == "편성 종료")
        await end.callback(self.next_click(view, end))
        confirm = panel.view.widgets[0]
        await confirm.callback(self.next_click(panel.view, confirm))
        self.assertFalse(self.i.client.service.get_formation(d.id).active)
        self.assertTrue(panel.closed)
        self.assertFalse(self.i.client.public_sends)

    async def test_team_editors_reopen_after_team_count_reduction(self):
        from partynyang.formation_members import member_management, team_names_screen

        d = draft(50, 0)
        d.configure(25, None, "random", True)
        await member_management(self.i, d, team=24)
        d.configure(2, None, "random", True)
        await member_management(self.i, d, team=24)
        self.assert_components_valid(session(self.i).view)
        await team_names_screen(self.i, d, team=24)
        self.assert_components_valid(session(self.i).view)
