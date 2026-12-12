from __future__ import annotations

import asyncio

import discord

from .domain import check_teams, require
from .interactions import actor, perform, reply
from .panels import acknowledge, screen
from .ui import Menu


async def authorize_voice(i, d):
    require(
        str(i.user.id) == d.owner and str(i.guild_id) == d.guild_id, "이 세션의 진행자만 조작할 수 있습니다."
    )
    require(d.confirmed, "팀을 확정한 뒤 음성 채널을 설정하세요.")
    check_teams(d.as_party())
    if d.party_id:
        p = await asyncio.to_thread(i.client.service.get, d.party_id, d.guild_id)
        s = await asyncio.to_thread(i.client.service.settings, d.guild_id)
        i.client.service.authorize(p, actor(i), "voice", s)
        require(
            p.revision == d.party_revision and p.team_confirmed,
            "모집 편성이 변경되었습니다. 최신 명단으로 다시 편성하세요.",
        )


async def selected_channel(i, channel_id):
    channel = i.guild.get_channel(int(channel_id))
    require(
        isinstance(channel, discord.VoiceChannel),
        "선택한 음성 채널이 삭제되었거나 일반 음성 채널이 아닙니다.",
    )
    require(channel.permissions_for(i.user).view_channel, "이 채널을 볼 수 없습니다.")
    permissions = channel.permissions_for(i.guild.me)
    require(permissions.view_channel and permissions.connect, "봇의 대상 채널 보기·연결 권한을 확인하세요.")
    return channel


async def save_voice(i, d, team, channel_id):
    require(
        channel_id not in [v for k, v in d.voice.items() if k != team],
        "각 팀에는 서로 다른 음성 채널을 지정하세요.",
    )
    if d.party_id:
        p = await perform(
            i, d.party_id, "voice", team=team, channel=channel_id, expected_revision=d.party_revision
        )
        d.party_revision = p.revision
    d.voice[team] = channel_id


@screen("팀별 음성 채널")
async def formation_voice(i, d, team=0, notice=""):
    await authorize_voice(i, d)
    view = Menu(i, d.party_id)

    async def choose(j, value):
        await formation_voice(j, d, int(value))

    view.select(
        [(str(n), name) for n, name in enumerate(d.as_party().team_names)], choose, "음성 채널을 지정할 팀"
    )
    channel_select = discord.ui.ChannelSelect(
        placeholder=f"{team + 1}팀의 기존 음성 채널", channel_types=[discord.ChannelType.voice]
    )

    async def assign(j):
        await acknowledge(j)
        await authorize_voice(j, d)
        channel = await selected_channel(j, channel_select.values[0].id)
        settings = await asyncio.to_thread(j.client.service.settings, d.guild_id)
        require(
            not settings["voice_channels"] or str(channel.id) in settings["voice_channels"],
            "서버에서 허용한 음성 채널을 선택하세요.",
        )
        await save_voice(j, d, str(team), str(channel.id))
        await formation_voice(j, d, team, "음성 채널을 지정했습니다. 참가자는 이동하지 않았습니다.")

    channel_select.callback = assign
    view.add_item(channel_select)

    async def create(j):
        await acknowledge(j)
        await authorize_voice(j, d)
        result = await create_channels(j, d)
        await formation_voice(j, d, team, result)

    async def move(j):
        await acknowledge(j)
        await authorize_voice(j, d)
        result = await move_teams(j, d)
        await formation_voice(j, d, team, result)

    view.button("팀별 채널 생성", create)
    view.button("접속 중인 팀원 이동", move, style=discord.ButtonStyle.primary)
    from .formation_menu import formation_screen

    view.button("편성 결과로", lambda j: formation_screen(j, d, "result"))
    lines = [
        f"**{name}** · " + (f"<#{d.voice[str(n)]}>" if str(n) in d.voice else "미지정")
        for n, name in enumerate(d.as_party().team_names)
    ]
    await reply(
        i,
        "## 팀별 음성 채널\n"
        + "\n".join(lines)
        + "\n\n채널 생성·지정은 이동하지 않습니다. 이동 버튼을 선택한 경우에만 접속 중인 팀원을 옮깁니다."
        + ("\n\n" + notice if notice else ""),
        view=view,
    )


async def create_channels(i, d):
    await authorize_voice(i, d)
    require(
        i.user.guild_permissions.manage_channels, "팀별 채널 생성에는 진행자의 채널 관리 권한이 필요합니다."
    )
    require(
        i.guild.me.guild_permissions.manage_channels,
        "봇의 채널 관리 권한이 필요합니다. 기존 채널 지정도 사용할 수 있습니다.",
    )
    settings = await asyncio.to_thread(i.client.service.settings, d.guild_id)
    require(
        not settings["voice_channels"],
        "서버의 허용 음성 채널 목록이 설정되어 있습니다. 기존 허용 채널을 지정하세요.",
    )
    source = i.user.voice.channel if i.user.voice else None
    category = source.category if source else None
    if category:
        require(
            category.permissions_for(i.guild.me).manage_channels, "봇의 카테고리 채널 관리 권한이 필요합니다."
        )
    created = 0
    for n, name in enumerate(d.as_party().team_names):
        key = str(n)
        if key in d.voice and i.guild.get_channel(int(d.voice[key])) is not None:
            await save_voice(i, d, key, d.voice[key])
            continue
        try:
            channel = await i.guild.create_voice_channel(
                name=f"파티냥 · {name}"[:100],
                category=category,
                reason=f"파티냥 팀 편성 · 진행자 {d.owner}",
            )
            # Keep partial progress so a retry never creates the same team's channel twice.
            d.voice[key] = str(channel.id)
            created += 1
            await save_voice(i, d, key, str(channel.id))
        except (discord.HTTPException, ValueError):
            return f"생성 {created}개 · {n + 1}팀 설정 중 실패했습니다. 생성된 채널은 목록에 유지됩니다. 권한과 채널 제한을 확인하세요."
    return f"팀별 채널 {created}개를 생성했습니다. 참가자는 이동하지 않았습니다. 생성한 채널은 자동 삭제하지 않습니다."


async def move_teams(i, d):
    await authorize_voice(i, d)
    require(i.user.guild_permissions.move_members, "진행자의 멤버 이동 권한이 필요합니다.")
    require(set(d.voice) >= {str(n) for n in range(d.count)}, "모든 팀의 음성 채널을 먼저 지정하세요.")
    require(len(set(d.voice.values())) == d.count, "각 팀에는 서로 다른 음성 채널을 지정하세요.")
    channels = {key: await selected_channel(i, value) for key, value in d.voice.items()}
    moved = skipped = failed = 0
    for n, team in enumerate(d.teams):
        target = channels[str(n)]
        for user in team:
            try:
                member = i.guild.get_member(int(user)) or await i.guild.fetch_member(int(user))
                if not member.voice or not member.voice.channel or member.voice.channel.id == target.id:
                    skipped += 1
                    continue
                src = member.voice.channel.permissions_for(i.guild.me)
                dest = target.permissions_for(i.guild.me)
                participant = target.permissions_for(member)
                require(
                    src.move_members and dest.move_members and dest.view_channel and dest.connect,
                    "봇의 이동·접근 권한이 부족합니다.",
                )
                require(
                    participant.view_channel and participant.connect, "참가자의 채널 접근 권한이 부족합니다."
                )
                await member.move_to(target, reason=f"파티냥 확정 팀 이동 · 진행자 {d.owner}")
                moved += 1
            except (discord.HTTPException, ValueError):
                failed += 1
    return f"이동 {moved}명 · 미접속/이미 대상 채널 {skipped}명 · 권한 부족/실패 {failed}명"
