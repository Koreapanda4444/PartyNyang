from __future__ import annotations

import asyncio

import discord

from .domain import RuleError, VoiceConflict, has_confirmed_teams, require
from .interactions import actor, perform, reply
from .menus import current, management_tabs
from .messages import voice_text
from .panels import acknowledge, screen, session
from .ui import Menu, confirm_task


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


def sync_voice_draft(i, expected_revision, p):
    panel = session(i)
    draft = getattr(panel, "formation", None)
    if draft and draft.party_id == p.id:
        draft.voice = dict(p.voice)
        if draft.party_revision == expected_revision:
            draft.party_revision = p.revision


async def managed_voice_party(i, party_id):
    p = await current(i, party_id)
    settings = await asyncio.to_thread(i.client.service.settings, p.guild_id)
    i.client.service.authorize(p, actor(i), "voice", settings)
    require(p.active, "종료된 모집입니다.")
    return p


@screen("통화방 관리")
async def voice_menu(i, p, result=None):
    await acknowledge(i)
    p = await managed_voice_party(i, p.id)
    view = Menu(i, p.id)
    management_tabs(view, p, "voice")

    async def move(j, target):
        await acknowledge(j)

        async def apply(k, sources):
            result = await move_members(k, p, target=target, approved_sources=sources)
            await voice_menu(k, await current(k, p.id), result)

        await request_movement(j, await current(j, p.id), target=target, callback=apply)

    async def configure(j):
        await voice_settings(j, await current(j, p.id))

    async def clear(j):
        updated = await perform(j, p.id, "voice_clear", expected_revision=p.revision)
        sync_voice_draft(j, p.revision, updated)
        await voice_menu(j, updated, "모든 통화방 지정을 해제했습니다.")

    async def create(j):
        from .formation import Formation
        from .formation_voice import create_channels

        await acknowledge(j)
        latest = await managed_voice_party(j, p.id)
        panel = session(j)
        draft = getattr(panel, "voice_creation", None)
        if (
            draft is None
            or draft.party_id != p.id
            or draft.party_revision != latest.revision
            or draft.teams != latest.teams
        ):
            draft = Formation.from_party(latest, str(j.user.id))
            panel.voice_creation = draft
        draft.confirmed = has_confirmed_teams(latest)
        result = await create_channels(j, draft)
        updated = await current(j, p.id)
        if updated.revision == draft.party_revision:
            sync_voice_draft(j, latest.revision, updated)
        await voice_menu(j, updated, result)

    view.button("팀별 통화방으로 이동", lambda j: move(j, "teams"), style=discord.ButtonStyle.primary)
    view.button("공용 통화방으로 집결", lambda j: move(j, "common"), style=discord.ButtonStyle.primary)
    view.button("통화방 설정", configure)
    view.button("전체 지정 해제", clear, style=discord.ButtonStyle.danger)
    view.button("팀별 채널 생성", create)

    async def restore(j):
        from .formation import Formation
        from .formation_voice import restore_defaults

        await restore_defaults(j, Formation.from_party(await current(j, p.id), str(j.user.id)))

    view.button("서버 기본값으로 복원", restore)
    await reply(
        i,
        "## 통화방 지정\n"
        + voice_text(p, guild=i.guild)
        + "\n\n집결은 모집을 종료하지 않습니다. 팀별 이동은 유효한 편성 확정 후 사용할 수 있습니다."
        + ("\n\n## 이동·설정 결과\n" + result if result else ""),
        view=view,
    )


@screen("통화방 설정")
async def voice_settings(i, p, key="common", page=0):
    await acknowledge(i)
    p = await managed_voice_party(i, p.id)
    view = Menu(i, p.id)
    management_tabs(view, p, "voice")
    options = [("common", "공용 통화방 (대기실)")] + [(str(n), name) for n, name in enumerate(p.team_names)]
    require(key in dict(options), "설정할 팀이 변경되었습니다. 통화방 관리를 다시 여세요.")
    pages = (len(options) + 24) // 25
    page = min(max(page, 0), pages - 1)

    async def chosen(j, value):
        await voice_settings(j, await current(j, p.id), value, page)

    view.select(options[page * 25 : (page + 1) * 25], chosen, "설정할 공용 대기실 또는 팀")
    picker = discord.ui.ChannelSelect(
        placeholder=dict(options)[key] + "의 음성 채널", channel_types=[discord.ChannelType.voice]
    )

    async def assign(j):
        await acknowledge(j)
        await assign_voice(j, p.id, key, str(picker.values[0].id), expected_revision=p.revision)

    async def remove(j):
        await assign_voice(j, p.id, key, None, expected_revision=p.revision)

    picker.callback = assign
    view.add_item(picker)
    view.button("선택한 통화방 지정 해제", remove)
    view.button("통화방 관리로", lambda j: voice_menu(j, p))
    if page:
        view.button("이전 통화방", lambda j: voice_settings(j, p, key, page - 1))
    if page + 1 < pages:
        view.button("다음 통화방", lambda j: voice_settings(j, p, key, page + 1))
    await reply(
        i,
        "## "
        + discord.utils.escape_markdown(dict(options)[key])
        + " 설정\n"
        + voice_text(p, guild=i.guild)
        + "\n\n각 통화방은 독립적으로 지정·변경·해제합니다. 지정만으로 참가자를 이동하지 않습니다.",
        view=view,
    )


async def move_members(i, p, *, target, approved_sources=None):
    service = i.client.service
    async with i.client.presenter.locks[p.id]:
        latest = await current(i, p.id)
        settings = await asyncio.to_thread(service.settings, latest.guild_id)
        service.authorize(latest, actor(i), "voice", settings)
        require(latest.active, "종료된 모집에서는 이동할 수 없습니다.")
        require(i.user.guild_permissions.move_members, "실행자의 멤버 이동 권한이 필요합니다.")
        require(
            latest.voice == p.voice and (target != "teams" or latest.teams == p.teams),
            "통화방 또는 팀이 변경되었습니다. 이동 대상을 다시 확인하세요.",
        )

        async def validate(user, key):
            fresh = await current(i, p.id)
            settings = await asyncio.to_thread(service.settings, fresh.guild_id)
            service.authorize(fresh, actor(i), "voice", settings)
            require(fresh.active and user in fresh.participants, "모집 상태 또는 참가자가 변경되었습니다.")
            require(
                not settings["voice_channels"] or latest.voice[key] in settings["voice_channels"],
                "서버에서 허용하지 않은 통화방입니다.",
            )
            require(
                fresh.voice.get(key) == latest.voice.get(key),
                "대상 통화방이 변경되었습니다. 다시 실행하세요.",
            )
            if target == "teams":
                require(has_confirmed_teams(fresh), "팀 편성이 변경되었습니다. 다시 확정하세요.")
                require(user in fresh.teams[int(key)], "참가자의 팀이 변경되었습니다. 다시 실행하세요.")

        return await transfer_members(
            i, latest, target=target, validate=validate, approved_sources=approved_sources
        )


async def transfer_members(i, p, *, target, validate=None, approved_sources=None):
    require(target in {"teams", "common"}, "팀별 이동 또는 공용 집결을 선택하세요.")
    require(p.active, "종료된 모집에서는 이동할 수 없습니다.")
    if target == "teams":
        require(has_confirmed_teams(p), "팀별 이동 전에 유효한 팀 편성을 확정하세요.")
        assigned = {u: str(n) for n, team in enumerate(p.teams) for u in team}
    else:
        require("common" in p.voice, "공용 대기실을 먼저 지정하세요.")
        assigned = {u: "common" for u in p.participants}
    channels = {}
    moved = already = offline = 0
    failed = []
    for user in dict.fromkeys(p.participants):
        try:
            member = i.guild.get_member(int(user)) or await i.guild.fetch_member(int(user))
            if not member.voice or not member.voice.channel:
                offline += 1
                continue
            key = assigned.get(user)
            require(key in p.voice, "참가자의 팀 통화방이 지정되지 않았습니다.")
            if key not in channels:
                try:
                    channels[key] = await get_voice(i, p.voice[key])
                except (discord.HTTPException, RuleError) as error:
                    channels[key] = error
            channel = channels[key]
            if isinstance(channel, Exception):
                raise channel
            if validate:
                await validate(user, key)
            source = member.voice.channel if member.voice else None
            if source is None:
                offline += 1
                continue
            if source.id == channel.id:
                already += 1
                continue
            if approved_sources is not None:
                require(
                    str(source.id) in set(p.voice.values()) or approved_sources.get(user) == str(source.id),
                    "이동 확인 후 다른 통화방에 접속했습니다. 대상을 다시 확인하세요.",
                )
            source_perms = source.permissions_for(i.guild.me)
            target_perms = channel.permissions_for(i.guild.me)
            require(
                source_perms.view_channel
                and source_perms.move_members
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
            await member.move_to(
                channel, reason=f"파티냥 {'공용 집결' if target == 'common' else '팀별 이동'} · {p.id}"
            )
            moved += 1
        except (discord.HTTPException, ValueError) as error:
            failed.append(f"<@{user}>: {str(error)[:100]}")
    return f"이동 {moved}명 · 이미 대상 채널 {already}명 · 미접속 {offline}명 · 실패 {len(failed)}명" + (
        "\n" + "\n".join(failed)[:1200] if failed else ""
    )


def voice_warning(i, conflict):
    lines = [f"## 통화방 중복 사용\n<#{conflict.channel_id}>을 이미 사용 중입니다."]
    for row in conflict.conflicts[:8]:
        channel = i.guild.get_channel(int(row["source_channel"]))
        visible = row.get("own") or channel and channel.permissions_for(i.user).view_channel
        title = row["title"] if visible else "다른 활성 모집·편성"
        team = row["team"] if visible else "지정된 통화방"
        lines.append(discord.utils.escape_markdown(title) + " · " + discord.utils.escape_markdown(team))
    lines.append("의도한 공유라면 확인하세요. 기존 채널 권한은 유지됩니다.")
    return "\n".join(lines)


async def assign_voice(i, party_id, team, channel_id, *, shared=False, expected_revision=None):
    if channel_id is not None:
        channel = await get_voice(i, channel_id)
        for member in (i.user, i.guild.me):
            permissions = channel.permissions_for(member)
            require(
                permissions.view_channel and permissions.connect, "통화방 접근·연결 권한이 변경되었습니다."
            )
    try:
        updated = await perform(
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
    sync_voice_draft(i, expected_revision, updated)
    await reply(i, "통화방을 지정했습니다." if channel_id else "선택한 통화방 지정을 해제했습니다.")


async def request_movement(i, p, *, target, callback):
    require(i.user.guild_permissions.move_members, "실행자의 멤버 이동 권한이 필요합니다.")
    if target == "teams":
        require(has_confirmed_teams(p), "유효한 팀을 확정한 뒤 이동하세요.")
        destinations = {u: p.voice.get(str(n)) for n, team in enumerate(p.teams) for u in team}
    else:
        require("common" in p.voice, "공용 대기실을 먼저 지정하세요.")
        destinations = {u: p.voice["common"] for u in p.participants}
    sources, outside = {}, []
    for user in p.participants:
        member = i.guild.get_member(int(user))
        source = member.voice.channel if member and member.voice else None
        if source is None:
            continue
        sources[user] = str(source.id)
        destination = destinations.get(user)
        if destination and str(source.id) not in set(p.voice.values()):
            source_name = f"<#{source.id}>" if source.permissions_for(i.user).view_channel else "다른 통화방"
            outside.append(f"<@{user}> · {source_name} → <#{destination}>")
    if outside:
        return await confirm_task(
            i,
            f"## 다른 통화방에서 이동 · {len(outside)}명\n"
            + "\n".join(outside[:12])
            + "\n\n표시한 대상과 나머지 접속 참가자를 이동할까요?",
            lambda j: callback(j, sources),
        )
    await callback(i, sources)
