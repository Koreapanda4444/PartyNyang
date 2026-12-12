from __future__ import annotations

import asyncio

import discord

from .domain import check_teams, require
from .interactions import actor, perform, reply
from .panels import acknowledge, screen
from .ui import Menu


async def authorize_voice(i, d, *, teams=True):
    require(
        str(i.user.id) == d.owner and str(i.guild_id) == d.guild_id, "이 세션의 진행자만 조작할 수 있습니다."
    )
    if teams:
        require(d.confirmed, "팀을 확정한 뒤 팀별 이동을 사용하세요.")
        check_teams(d.as_party())
    if d.party_id:
        p = await asyncio.to_thread(i.client.service.get, d.party_id, d.guild_id)
        s = await asyncio.to_thread(i.client.service.settings, d.guild_id)
        i.client.service.authorize(p, actor(i), "voice", s)
        require(p.active, "종료된 모집입니다.")
        require(
            not teams or p.revision == d.party_revision and p.team_confirmed,
            "모집 편성이 변경되었습니다. 최신 명단으로 다시 편성하세요.",
        )
        return p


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
    return await move_formation(i, d, target="teams")


async def gather_lobby(i, d):
    return await move_formation(i, d, target="common")


async def move_formation(i, d, *, target):
    from .voice import move_members, transfer_members

    p = await authorize_voice(i, d, teams=target == "teams")
    if d.party_id:
        return await move_members(i, p, target=target)
    require(i.user.guild_permissions.move_members, "진행자의 멤버 이동 권한이 필요합니다.")
    async with i.client.presenter.locks[f"formation:{d.guild_id}:{d.owner}"]:
        await authorize_voice(i, d, teams=target == "teams")
        revision = d.revision
        voice = dict(d.voice)

        async def validate(user, key):
            await authorize_voice(i, d, teams=target == "teams")
            require(
                user in d.participants and d.revision == revision and d.voice == voice,
                "참가자·팀 또는 통화방 설정이 변경되었습니다. 다시 실행하세요.",
            )
            require(i.user.guild_permissions.move_members, "진행자의 멤버 이동 권한이 변경되었습니다.")

        return await transfer_members(i, d.as_party(), target=target, validate=validate)
