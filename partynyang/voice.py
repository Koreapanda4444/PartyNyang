from __future__ import annotations

import asyncio

import discord

from .domain import check_teams, require
from .interactions import actor, perform, reply
from .menus import current, management_tabs
from .panels import screen
from .team_menu import choose_team
from .ui import Menu, channel_pick


async def get_voice(interaction, channel_id):
    channel = interaction.guild.get_channel(int(channel_id)) or await interaction.guild.fetch_channel(
        int(channel_id)
    )
    require(isinstance(channel, discord.VoiceChannel), "선택한 음성 채널을 찾을 수 없습니다.")
    return channel


@screen("통화방 입장")
async def voice_links(i, p):
    if not i.response.is_done():
        await i.response.defer(ephemeral=True, thinking=True)
    require(p.active, "종료된 모집입니다.")
    if "common" not in p.voice:
        require(p.team_confirmed, "팀별 통화방은 편성을 확정한 뒤 사용할 수 있습니다.")
        check_teams(p)
    view = Menu(i)
    inaccessible = 0
    for key, channel_id in p.voice.items():
        try:
            channel = await get_voice(i, channel_id)
        except (discord.NotFound, discord.Forbidden):
            inaccessible += 1
            continue
        perms = channel.permissions_for(i.user)
        bot_perms = channel.permissions_for(i.guild.me)
        if not perms.view_channel or not perms.connect or not bot_perms.view_channel:
            inaccessible += 1
            continue
        label = "공용 통화방" if key == "common" else p.team_names[int(key)]
        view.add_item(
            discord.ui.Button(label=label, url=f"https://discord.com/channels/{p.guild_id}/{channel_id}")
        )
    require(bool(view.widgets), "접근 가능한 통화방이 없습니다. 관리자에게 설정을 요청하세요.")
    await reply(
        i,
        "버튼으로 음성 채널을 여세요. 클라이언트에서 자동 연결되지 않으면 채널의 ‘음성 연결’을 누르세요."
        + (f"\n삭제되었거나 접근할 수 없는 통화방 {inaccessible}개가 있습니다." if inaccessible else ""),
        view=view,
    )


@screen("통화방 관리")
async def voice_menu(i, p):
    view = Menu(i, p.id)
    management_tabs(view, p, "voice")

    async def selected(j, action):
        latest = await current(j, p.id)
        if action == "set":

            async def picked(k, team):
                async def channel_chosen(m, channels):
                    await perform(m, p.id, "voice", team=team, channel=channels[0])
                    await reply(m, "통화방을 지정했습니다.")

                await channel_pick(k, latest, "사용할 음성 채널", channel_chosen)

            await choose_team(j, latest, picked, common=True)
        elif action == "clear":
            await perform(j, p.id, "voice_clear")
            await reply(j, "통화방 지정을 해제했습니다.")
        elif action == "move":
            await j.response.defer(ephemeral=True, thinking=True)
            result = await move_members(j, latest)
            await reply(j, result)

    view.select(
        [
            ("set", "공용·팀별 통화방 지정"),
            ("clear", "모든 통화방 지정 해제"),
            ("move", "접속 중인 참가자 일괄 이동"),
        ],
        selected,
    )
    await reply(i, "기존 음성 채널을 사용합니다. 채널 자체나 접근 권한은 변경하지 않습니다.", view=view)


async def move_members(i, p):
    service = i.client.service
    latest = await current(i, p.id)
    s = await asyncio.to_thread(service.settings, latest.guild_id)
    service.authorize(latest, actor(i), "voice", s)
    require(latest.active and latest.voice, "이동할 통화방을 먼저 지정하세요.")
    if "common" not in latest.voice:
        require(latest.team_confirmed, "팀별 이동 전에 편성을 확정하세요.")
        check_teams(latest)
    moved, skipped, failed = [], [], []
    for user in latest.participants:
        try:
            member = i.guild.get_member(int(user)) or await i.guild.fetch_member(int(user))
            if not member.voice or not member.voice.channel:
                skipped.append(user)
                continue
            key = (
                "common"
                if "common" in latest.voice
                else next((str(n) for n, team in enumerate(latest.teams) if user in team), None)
            )
            require(key in latest.voice, "팀별 통화방이 지정되지 않았습니다.")
            channel = await get_voice(i, latest.voice[key])
            source_perms = member.voice.channel.permissions_for(i.guild.me)
            target_perms = channel.permissions_for(i.guild.me)
            require(
                source_perms.move_members
                and target_perms.move_members
                and target_perms.view_channel
                and target_perms.connect,
                "봇의 이동·접근·연결 권한이 부족합니다.",
            )
            member_perms = channel.permissions_for(member)
            require(
                member_perms.view_channel and member_perms.connect,
                "참가자가 대상 통화방에 접근할 수 없습니다.",
            )
            if member.voice.channel.id == channel.id:
                skipped.append(user)
                continue
            await member.move_to(channel, reason=f"파티냥 모집 {p.id}")
            moved.append(user)
        except (discord.HTTPException, ValueError) as exc:
            failed.append(f"<@{user}>: {str(exc)[:100]}")
    return f"이동 {len(moved)}명 · 미접속/이미 대상 채널 {len(skipped)}명 · 실패 {len(failed)}명" + (
        "\n" + "\n".join(failed)[:1600] if failed else ""
    )
