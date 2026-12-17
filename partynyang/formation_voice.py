from __future__ import annotations

import asyncio

import discord

from .domain import VoiceConflict, check_teams, default_voice_map, require
from .formation_session import persist, rebase_party, validate_live
from .interactions import actor, perform, reply
from .messages import voice_text
from .panels import acknowledge, screen
from .ui import Menu, confirm_task


async def authorize_voice(i, d, *, teams=True):
    await validate_live(i, d)
    require(
        str(i.user.id) == d.owner and str(i.guild_id) == d.guild_id, "이 세션의 진행자만 조작할 수 있습니다."
    )
    if teams:
        require(d.confirmed, "팀을 확정한 뒤 팀별 이동을 사용하세요.")
        check_teams(d.as_party())
    if d.party_id:
        p = await rebase_party(i, d)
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
        isinstance(channel, discord.VoiceChannel) and channel.guild.id == i.guild_id,
        "선택한 음성 채널이 삭제되었거나 일반 음성 채널이 아닙니다.",
    )
    user_permissions = channel.permissions_for(i.user)
    require(
        user_permissions.view_channel and user_permissions.connect, "이 통화방에 접근·연결할 수 없습니다."
    )
    permissions = channel.permissions_for(i.guild.me)
    require(permissions.view_channel and permissions.connect, "봇의 대상 채널 보기·연결 권한을 확인하세요.")
    return channel


async def save_voice(i, d, team, channel_id, *, shared=False):
    await authorize_voice(i, d, teams=False)
    team = str(team)
    require(team == "common" or team.isdecimal() and int(team) < d.count, "설정할 통화방을 확인하세요.")
    if d.party_id:
        p = await perform(
            i,
            d.party_id,
            "voice",
            receipt_key=f"voice:{team}",
            team=team,
            channel=channel_id,
            expected_revision=d.party_revision,
            allow_shared=shared,
        )
        d.party_revision = p.revision
        d.party_basis = d.basis(p)
        d.voice = dict(p.voice)
    else:
        if channel_id and not shared:
            conflicts = [
                dict(
                    source_channel=str(i.channel_id),
                    title="현재 팀 편성",
                    own=True,
                    team="공용 대기실" if k == "common" else d.as_party().team_names[int(k)],
                )
                for k, value in d.voice.items()
                if k != team and value == channel_id
            ]
            if d.id:
                conflicts.extend(
                    await asyncio.to_thread(
                        i.client.service.voice_conflicts, d.id, d.guild_id, channel_id, team=team
                    )
                )
            if conflicts:
                raise VoiceConflict(channel_id, conflicts)
        if channel_id:
            d.voice[team] = str(channel_id)
        else:
            d.voice.pop(team, None)
        await persist(i, d)


async def formation_voice(i, d, team="common", notice="", page=0):
    p = await authorize_voice(i, d, teams=False)
    if d.party_id:
        from .voice import voice_menu

        return await voice_menu(i, p, notice)
    await draft_voice_screen(i, d, str(team), notice, page)


@screen("통화방 관리")
async def draft_voice_screen(i, d, team="common", notice="", page=0):
    await acknowledge(i)
    await persist(i, d)
    await authorize_voice(i, d, teams=False)
    view = Menu(i)
    options = [("common", "공용 통화방 (대기실)")] + [
        (str(n), name) for n, name in enumerate(d.as_party().team_names)
    ]
    require(team in dict(options), "팀 설정이 변경되었습니다. 통화방 관리를 다시 여세요.")
    pages = (len(options) + 24) // 25
    page = min(max(page, 0), pages - 1)

    async def choose(j, value):
        await draft_voice_screen(j, d, value, page=page)

    view.select(options[page * 25 : (page + 1) * 25], choose, "설정할 공용 대기실 또는 팀")
    picker = discord.ui.ChannelSelect(
        placeholder=dict(options)[team] + "의 음성 채널", channel_types=[discord.ChannelType.voice]
    )

    async def assign(j):
        await acknowledge(j)
        await authorize_voice(j, d, teams=False)
        channel = await selected_channel(j, picker.values[0].id)
        permissions = channel.permissions_for(j.user)
        require(permissions.connect, "이 통화방에 연결할 권한이 없습니다.")
        settings = await asyncio.to_thread(j.client.service.settings, d.guild_id)
        require(
            not settings["voice_channels"] or str(channel.id) in settings["voice_channels"],
            "서버에서 허용한 음성 채널을 선택하세요.",
        )

        async def apply(k, shared=False):
            await selected_channel(k, channel.id)
            settings = await asyncio.to_thread(k.client.service.settings, d.guild_id)
            require(
                not settings["voice_channels"] or str(channel.id) in settings["voice_channels"],
                "서버에서 허용한 음성 채널을 선택하세요.",
            )
            await save_voice(k, d, team, str(channel.id), shared=shared)
            await draft_voice_screen(k, d, team, "통화방을 지정했습니다. 참가자는 이동하지 않았습니다.", page)

        try:
            await apply(j)
        except VoiceConflict as conflict:
            from .voice import voice_warning

            await confirm_task(j, voice_warning(j, conflict), lambda k: apply(k, True))

    async def remove(j):
        await save_voice(j, d, team, None)
        await draft_voice_screen(j, d, team, "선택한 통화방 지정을 해제했습니다.", page)

    async def clear(j):
        await authorize_voice(j, d, teams=False)
        d.voice.clear()
        await draft_voice_screen(j, d, team, "모든 통화방 지정을 해제했습니다.", page)

    async def create(j):
        await acknowledge(j)
        result = await create_channels(j, d)
        await draft_voice_screen(j, d, team, result, page)

    async def move(j, target):
        await acknowledge(j)
        from .voice import request_movement

        async def apply(k, sources):
            result = await move_formation(k, d, target=target, approved_sources=sources)
            await draft_voice_screen(k, d, team, result, page)

        await request_movement(j, d.as_party(), target=target, callback=apply)

    picker.callback = assign
    view.add_item(picker)
    view.button("팀별 통화방으로 이동", lambda j: move(j, "teams"), style=discord.ButtonStyle.primary)
    view.button("공용 통화방으로 집결", lambda j: move(j, "common"), style=discord.ButtonStyle.primary)
    view.button("선택한 통화방 지정 해제", remove)
    view.button("전체 지정 해제", clear, style=discord.ButtonStyle.danger)
    view.button("팀별 채널 생성", create)
    view.button("서버 기본값으로 복원", lambda j: restore_defaults(j, d))
    from .formation_menu import formation_screen

    view.button("편성 결과로", lambda j: formation_screen(j, d, "result"))
    if page:
        view.button("이전 통화방", lambda j: draft_voice_screen(j, d, team, notice, page - 1))
    if page + 1 < pages:
        view.button("다음 통화방", lambda j: draft_voice_screen(j, d, team, notice, page + 1))
    await reply(
        i,
        "## 공용 대기실·팀별 통화방\n"
        + voice_text(d.as_party(), guild=i.guild)
        + "\n\n설정 대상: **"
        + discord.utils.escape_markdown(dict(options)[team])
        + "**"
        + "\n집결은 편성 확정 전에도 가능합니다. 팀별 이동은 확정 후 선택하세요."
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
            if d.party_id:
                latest = await authorize_voice(i, d, teams=False)
                if latest.voice.get(key) != d.voice[key]:
                    await save_voice(i, d, key, d.voice[key])
            continue
        try:
            await authorize_voice(i, d)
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


async def move_formation(i, d, *, target, approved_sources=None):
    from .voice import move_members, transfer_members

    p = await authorize_voice(i, d, teams=target == "teams")
    if d.party_id:
        return await move_members(i, p, target=target, approved_sources=approved_sources)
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
            settings = await asyncio.to_thread(i.client.service.settings, d.guild_id)
            require(
                not settings["voice_channels"] or d.voice[key] in settings["voice_channels"],
                "서버에서 허용하지 않은 통화방입니다.",
            )

        return await transfer_members(
            i, d.as_party(), target=target, validate=validate, approved_sources=approved_sources
        )


async def restore_defaults(i, d, *, shared=False):
    await acknowledge(i)
    await authorize_voice(i, d, teams=False)
    settings = await asyncio.to_thread(i.client.service.settings, d.guild_id)
    rooms = default_voice_map(settings, d.count)
    for channel in set(rooms.values()):
        await selected_channel(i, channel)
    if d.party_id:
        try:
            updated = await perform(
                i, d.party_id, "voice_restore", expected_revision=d.party_revision, allow_shared=shared
            )
        except VoiceConflict as conflict:
            from .voice import voice_warning

            return await confirm_task(
                i, voice_warning(i, conflict), lambda j: restore_defaults(j, d, shared=True)
            )
        d.voice, d.voice_defaults, d.party_revision = (
            dict(updated.voice),
            dict(updated.voice_defaults),
            updated.revision,
        )
    else:
        if not shared:
            for key, channel in rooms.items():
                conflicts = await asyncio.to_thread(
                    i.client.service.voice_conflicts, d.id, d.guild_id, channel, team=key
                )
                if conflicts or sum(v == channel for v in rooms.values()) > 1:
                    return await confirm_task(
                        i,
                        "다른 모집·편성 또는 팀에서 사용 중인 통화방이 포함되어 있습니다. 기본값으로 복원할까요?",
                        lambda j: restore_defaults(j, d, shared=True),
                    )
        d.voice, d.voice_defaults = rooms, default_voice_map(settings)
        await persist(i, d)
    await formation_voice(i, d, notice="서버 기본 통화방을 불러왔습니다.")
