from __future__ import annotations

import asyncio

import discord

from .domain import RuleError, VoiceConflict, check_teams, has_confirmed_teams, require
from .interactions import actor, perform, reply
from .menus import current, management_tabs
from .panels import acknowledge, screen
from .team_menu import choose_team
from .ui import Menu, channel_pick, confirm_task


async def get_voice(interaction, channel_id):
    channel = interaction.guild.get_channel(int(channel_id)) or await interaction.guild.fetch_channel(
        int(channel_id)
    )
    require(
        isinstance(channel, discord.VoiceChannel) and channel.guild.id == interaction.guild_id,
        "현재 서버의 음성 채널을 찾을 수 없습니다.",
    )
    return channel


def preferred_voice_keys(p, a, settings, *, all_teams=False):
    keys = ["common"] if "common" in p.voice else []
    if not has_confirmed_teams(p):
        require(keys, "팀별 통화방은 유효한 팀 편성을 확정한 뒤 사용할 수 있습니다.")
        return keys
    own = next((str(n) for n, team in enumerate(p.teams) if a.id in team), None)
    manager = (
        a.id == p.leader
        or a.id in p.deputies
        or a.admin
        or bool(set(a.roles) & set(settings["manager_roles"]))
    )
    require(keys or own is not None or manager, "아직 팀에 배정되지 않았습니다. 모집장에게 확인해 주세요.")
    if own in p.voice:
        keys.append(own)
    if manager or all_teams and own is not None:
        keys += [str(n) for n in range(len(p.teams)) if str(n) in p.voice and str(n) != own]
    require(keys, "공용 대기실 또는 내 팀의 통화방이 아직 지정되지 않았습니다.")
    return keys


@screen("통화방 입장")
async def voice_links(i, p, all_teams=False, page=0):
    await acknowledge(i)
    require(p.active, "종료된 모집입니다.")
    a = actor(i)
    settings = await asyncio.to_thread(i.client.service.settings, p.guild_id)
    keys = preferred_voice_keys(p, a, settings, all_teams=all_teams)
    view = Menu(i)
    inaccessible = 0
    own = next((str(n) for n, team in enumerate(p.teams) if a.id in team), None)
    for key in keys[page * 10 : (page + 1) * 10]:
        channel_id = p.voice[key]
        try:
            channel = await get_voice(i, channel_id)
        except (discord.NotFound, discord.Forbidden, RuleError):
            inaccessible += 1
            continue
        permissions = channel.permissions_for(i.user)
        if (
            not permissions.view_channel
            or not permissions.connect
            or not channel.permissions_for(i.guild.me).view_channel
        ):
            inaccessible += 1
            continue
        label = (
            "공용 통화방 입장"
            if key == "common"
            else ("내 팀 통화방 입장" if key == own else p.team_names[int(key)] + " 통화방 입장")
        )
        view.add_item(
            discord.ui.Button(label=label, url=f"https://discord.com/channels/{p.guild_id}/{channel_id}")
        )
    if (
        has_confirmed_teams(p)
        and own is not None
        and not all_teams
        and any(str(n) in p.voice and str(n) not in keys for n in range(len(p.teams)))
    ):

        async def others(j):
            await voice_links(j, await current(j, p.id), True)

        view.button("권한이 허용된 다른 통화방", others)
    if page:

        async def previous(j):
            await voice_links(j, await current(j, p.id), all_teams, page - 1)

        view.button("이전", previous)
    if (page + 1) * 10 < len(keys):

        async def following(j):
            await voice_links(j, await current(j, p.id), all_teams, page + 1)

        view.button("다음", following)
    text = "공용 대기실과 내 팀 통화방을 함께 표시합니다. 팀별 입장은 편성 확정 후 사용할 수 있습니다. 채널 링크를 연 뒤 필요하면 ‘음성 연결’을 누르세요."
    if inaccessible:
        text += f"\n현재 페이지에서 삭제되었거나 접근할 수 없는 통화방 {inaccessible}개가 있습니다."
    await reply(i, text, view=view)


@screen("통화방 관리")
async def voice_menu(i, p, result=None):
    view = Menu(i, p.id)
    management_tabs(view, p, "voice")

    async def selected(j, action):
        latest = await current(j, p.id)
        if action == "set":

            async def picked(k, team):
                async def channel_chosen(m, channels):
                    await assign_voice(m, p.id, team, channels[0], expected_revision=latest.revision)

                await channel_pick(k, latest, "사용할 음성 채널", channel_chosen)

            await choose_team(j, latest, picked, common=True)
        elif action == "clear":
            await perform(j, p.id, "voice_clear")
            await reply(j, "통화방 지정을 해제했습니다.")
        elif action == "move":
            await acknowledge(j)
            result = await move_members(j, latest)
            await voice_menu(j, await current(j, p.id), result)

    view.select(
        [
            ("set", "공용·팀별 통화방 지정"),
            ("clear", "모든 통화방 지정 해제"),
            ("move", "접속 중인 참가자 일괄 이동"),
        ],
        selected,
    )
    channels = (
        "\n".join(
            ("공용" if k == "common" else p.team_names[int(k)]) + f": <#{v}>" for k, v in p.voice.items()
        )
        or "통화방 미지정"
    )
    await reply(
        i, "## 현재 통화방\n" + channels + ("\n\n## 이동 결과\n" + result if result else ""), view=view
    )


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


def voice_warning(i, conflict):
    lines = [f"## 통화방 중복 사용\n<#{conflict.channel_id}>을 이미 사용 중입니다."]
    for row in conflict.conflicts[:8]:
        channel = i.guild.get_channel(int(row["source_channel"]))
        title = row["title"] if channel and channel.permissions_for(i.user).view_channel else "다른 활성 모집"
        lines.append(
            discord.utils.escape_markdown(title) + " · " + discord.utils.escape_markdown(row["team"])
        )
    lines.append("의도한 공유라면 확인하세요. 기존 채널 권한은 유지됩니다.")
    return "\n".join(lines)


async def assign_voice(i, party_id, team, channel_id, *, shared=False, expected_revision=None):
    channel = await get_voice(i, channel_id)
    for member in (i.user, i.guild.me):
        permissions = channel.permissions_for(member)
        require(permissions.view_channel and permissions.connect, "통화방 접근·연결 권한이 변경되었습니다.")
    try:
        await perform(
            i,
            party_id,
            "voice",
            team=team,
            channel=channel_id,
            allow_shared=shared,
            expected_revision=expected_revision,
        )
    except VoiceConflict as conflict:

        async def accept(j):
            await assign_voice(
                j, party_id, team, channel_id, shared=True, expected_revision=expected_revision
            )

        await confirm_task(i, voice_warning(i, conflict), accept)
        return
    await reply(i, "통화방을 지정했습니다.")
