from __future__ import annotations

import unittest
from types import SimpleNamespace

import discord

from partynyang.domain import RuleError, check_teams
from partynyang.formation_menu import import_voice
from partynyang.formation_voice import create_channels, move_teams, save_voice
from tests.fakes import Interaction, permissions, voice_channel
from tests.test_formation import draft


class VoiceTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.i = Interaction()
        self.d = draft(4, 2)
        self.d.form()
        self.d.confirmed = True
        self.created = []

        async def create(**kwargs):
            channel = voice_channel(100 + len(self.created), self.i.guild)
            self.created.append(channel)
            self.i.guild.channels_map[channel.id] = channel
            return channel

        self.i.guild.create_voice_channel.side_effect = create

    async def test_create_is_explicit_and_retry_reuses_channels(self):
        self.i.guild.create_voice_channel.assert_not_called()
        result = await create_channels(self.i, self.d)
        self.assertIn("2개", result)
        self.assertEqual(len(self.d.voice), 2)
        await create_channels(self.i, self.d)
        self.assertEqual(len(self.created), 2)
        for user in self.d.participants:
            self.i.guild.get_member(int(user)).move_to.assert_not_called()

    async def test_create_failure_retains_partial_progress(self):
        original = self.i.guild.create_voice_channel.side_effect
        calls = []

        async def fail_second(**kwargs):
            calls.append(1)
            if len(calls) == 2:
                raise discord.Forbidden(SimpleNamespace(status=403, reason="Forbidden"), "no permission")
            return await original(**kwargs)

        self.i.guild.create_voice_channel.side_effect = fail_second
        result = await create_channels(self.i, self.d)
        self.assertIn("실패", result)
        self.assertEqual(len(self.created), 1)
        self.assertIn("0", self.d.voice)
        self.i.guild.create_voice_channel.side_effect = original
        await create_channels(self.i, self.d)
        self.assertEqual(len(self.created), 2)

    async def test_missing_permission_does_not_invalidate_formation(self):
        self.i.guild.me.guild_permissions = permissions(manage_channels=False)
        with self.assertRaises(RuleError):
            await create_channels(self.i, self.d)
        self.i.guild.create_voice_channel.assert_not_called()
        check_teams(self.d.as_party())
        self.assertTrue(self.d.confirmed)

    async def test_moves_only_connected_members_to_their_team(self):
        await create_channels(self.i, self.d)
        source = voice_channel(80, self.i.guild)
        offline = self.d.teams[0][0]
        already_there = self.d.teams[1][0]
        for n, team in enumerate(self.d.teams):
            for user in team:
                member = self.i.guild.get_member(int(user))
                member.voice = (
                    None
                    if user == offline
                    else SimpleNamespace(channel=self.created[n] if user == already_there else source)
                )
        result = await move_teams(self.i, self.d)
        self.assertIn("이동 2명", result)
        self.assertIn("이미 대상 채널 1명", result)
        self.assertIn("미접속 1명", result)
        for n, team in enumerate(self.d.teams):
            for user in team:
                mock = self.i.guild.get_member(int(user)).move_to
                if user in {offline, already_there}:
                    mock.assert_not_called()
                else:
                    self.assertEqual(mock.call_args.args[0].id, int(self.d.voice[str(n)]))

    async def test_per_member_permission_failures_are_reported(self):
        await create_channels(self.i, self.d)
        source = voice_channel(80, self.i.guild, move_members=False)
        for user in self.d.participants:
            self.i.guild.get_member(int(user)).voice = SimpleNamespace(channel=source)
        result = await move_teams(self.i, self.d)
        self.assertIn("실패 4명", result)
        for user in self.d.participants:
            self.i.guild.get_member(int(user)).move_to.assert_not_called()
        check_teams(self.d.as_party())

    async def test_duplicate_destination_and_unconfirmed_moves_rejected(self):
        await save_voice(self.i, self.d, "0", "100")
        with self.assertRaises(RuleError):
            await save_voice(self.i, self.d, "1", "100")
        self.d.confirmed = False
        with self.assertRaises(RuleError):
            await move_teams(self.i, self.d)

    async def test_import_hidden_channel_does_not_change_members(self):
        channel = voice_channel(10, self.i.guild, [self.i.user], view_channel=False)
        before = self.d.participants.copy()
        with self.assertRaises(RuleError):
            await import_voice(self.i, self.d, channel)
        self.assertEqual(self.d.participants, before)

    async def test_voice_permissions_of_initiator_required(self):
        self.i.user.guild_permissions = permissions(manage_channels=False, move_members=False)
        with self.assertRaises(RuleError):
            await create_channels(self.i, self.d)
        with self.assertRaises(RuleError):
            await move_teams(self.i, self.d)
        check_teams(self.d.as_party())

    async def test_unrelated_voice_requires_confirmation_and_detects_source_change(self):
        from unittest.mock import AsyncMock

        from partynyang.panels import session
        from partynyang.voice import request_movement, transfer_members

        await create_channels(self.i, self.d)
        source = voice_channel(80, self.i.guild)
        self.i.guild.get_member(1).voice = SimpleNamespace(channel=source)
        callback = AsyncMock()
        await request_movement(self.i, self.d.as_party(), target="teams", callback=callback)
        callback.assert_not_called()
        panel = session(self.i)
        self.assertIn("→", panel.content)
        button = panel.view.widgets[0]
        click = Interaction(self.i.client, message=self.i.original)
        click.extras["panel"] = panel
        click.data = {"custom_id": button.custom_id}
        await button.callback(click)
        callback.assert_awaited_once()
        self.i.guild.get_member(1).voice = SimpleNamespace(channel=voice_channel(81, self.i.guild))
        result = await transfer_members(
            self.i, self.d.as_party(), target="teams", approved_sources={"1": "80"}
        )
        self.assertIn("실패 1명", result)
        self.i.guild.get_member(1).move_to.assert_not_called()

    async def test_repeated_team_distribution_and_gather_preserve_configuration(self):
        from copy import deepcopy

        from partynyang.formation_voice import gather_lobby

        await create_channels(self.i, self.d)
        lobby = voice_channel(200, self.i.guild)
        self.i.guild.channels_map[200] = lobby
        await save_voice(self.i, self.d, "common", "200")
        before = deepcopy((self.d.participants, self.d.pairs, self.d.teams, self.d.voice))
        for user in self.d.participants:
            member = self.i.guild.get_member(int(user))
            member.voice = SimpleNamespace(channel=lobby)

            async def moved(channel, *, reason, member=member):
                member.voice = SimpleNamespace(channel=channel)

            member.move_to.side_effect = moved
        for _ in range(3):
            self.assertIn("이동 4명", await move_teams(self.i, self.d))
            self.assertIn("이동 4명", await gather_lobby(self.i, self.d))
        self.assertEqual((self.d.participants, self.d.pairs, self.d.teams, self.d.voice), before)
        self.assertTrue(self.d.confirmed)

    async def test_shared_voice_warning_hides_private_session_details(self):
        from partynyang.domain import VoiceConflict
        from partynyang.voice import voice_warning

        conflict = VoiceConflict(
            "100", [dict(source_channel="0", own=False, title="비공개 편성 제목", team="비공개 팀 이름")]
        )
        warning = voice_warning(self.i, conflict)
        self.assertNotIn("비공개", warning)
        self.assertIn("중복 사용", warning)
