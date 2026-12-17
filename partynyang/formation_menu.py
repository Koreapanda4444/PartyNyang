from __future__ import annotations

import asyncio
from math import ceil

import discord

from .components import clipped, safe
from .domain import RuleError, check_teams, require
from .formation import Formation, aligned_rows
from .formation_session import persist, rebase_party
from .interactions import actor, perform, reply
from .panels import acknowledge, screen, session
from .ui import Form, Menu

TABS = [
    ("members", "참가자"),
    ("settings", "팀 설정"),
    ("pairs", "맞밸"),
    ("result", "결과"),
    ("match", "내전 운영"),
]
PAGE_SIZE = 20


def member_label(i, user):
    member = i.guild.get_member(int(user))
    return clipped(member.display_name if member else f"참가자 {user[-6:]}", 80)


def people_text(users):
    return " · ".join(f"<@{u}>" for u in users) or "없음"


async def open_formation(i, *, party=None, session_id=None, new=False, expected=None):
    await acknowledge(i)
    restored = None
    if session_id:
        restored = await asyncio.to_thread(i.client.service.get_formation, session_id, str(i.guild_id))
        require(
            restored.active and restored.owner == str(i.user.id), "종료되었거나 다른 진행자의 편성입니다."
        )
    # A single panel owns the draft; no changes reach recruitment until confirmation.
    panel = session(i)
    if panel is None:
        from .panels import extras, store

        panel = store(i.client).acquire(i, "formation")
        extras(i)["panel"] = panel
    draft = getattr(panel, "formation", None)
    party_id = party.id if party else None
    created = False
    if party is None:
        if restored:
            draft = restored
        else:
            draft, created = await asyncio.to_thread(
                i.client.service.open_formation, actor(i), new=new, expected=expected
            )
        panel.formation = draft
        panel.notice = "새 편성을 시작했습니다." if created else "진행 중인 편성을 이어갑니다."
    if party is not None and (
        draft is None or draft.party_id != party_id or draft.party_basis != Formation.basis(party)
    ):
        draft = (
            Formation.from_party(party, str(i.user.id))
            if party
            else Formation(str(i.guild_id), str(i.user.id))
        )
        panel.formation = draft
        if party and draft.pairs != party.groups:
            panel.notice = "기존의 중복·다인 맞밸 그룹은 새 쌍으로 다시 지정하세요."
    if created and i.user.voice and i.user.voice.channel:
        try:
            await import_voice(i, draft, i.user.voice.channel)
        except RuleError as error:
            panel.notice = str(error) + " 사용자 검색으로 참가자를 추가할 수 있습니다."
    await formation_screen(i, draft, "match" if draft.confirmed else "result" if draft.teams else "members")


async def set_members(i, draft, users):
    if draft.party_id:
        p = await asyncio.to_thread(i.client.service.get, draft.party_id, draft.guild_id)
        require(
            set(users) <= set(p.participants),
            "모집 참가자만 편성할 수 있습니다. 독립 내전은 /팀편성을 사용하세요.",
        )
        # Do not silently accept a newer revision while retaining an old preview.
        require(
            p.revision == draft.party_revision,
            "모집이 변경되었습니다. '파티 모집에서 불러오기'로 최신 참가자를 확인하세요.",
        )
    draft.set_members(users)


async def import_voice(i, draft, channel, *, refresh=False):
    require(isinstance(channel, discord.VoiceChannel), "일반 음성 채널을 선택하세요.")
    require(channel.guild.id == i.guild_id, "현재 서버의 음성 채널을 선택하세요.")
    require(channel.permissions_for(i.user).view_channel, "이 음성 채널을 볼 수 없습니다.")
    require(i.client.intents.voice_states, "봇의 음성 상태 인텐트가 꺼져 있습니다.")
    users = [str(m.id) for m in channel.members if not m.bot]
    old = set(draft.voice_members) if refresh else set()
    selected = [u for u in draft.participants if u not in old] + users
    await set_members(i, draft, list(dict.fromkeys(selected)))
    draft.voice_source, draft.voice_members = str(channel.id), users


def add_select(view, options, callback, placeholder, *, minimum=1, maximum=1):
    if not options:
        return
    item = discord.ui.Select(
        options=[discord.SelectOption(value=value, label=clipped(label, 100)) for value, label in options],
        placeholder=placeholder,
        min_values=minimum,
        max_values=min(maximum, len(options)),
    )

    async def selected(i):
        await callback(i, list(item.values))

    item.callback = selected
    view.add_item(item)


@screen("팀 편성")
async def formation_screen(i, draft, tab="members", page=0, editing=None, first=None):
    require(
        str(i.user.id) == draft.owner and str(i.guild_id) == draft.guild_id,
        "이 세션의 진행자만 변경할 수 있습니다.",
    )
    await rebase_party(i, draft)
    await persist(i, draft)
    view = Menu(i, draft.party_id)

    async def switch(j, value):
        await formation_screen(j, draft, value)

    view.tabs(TABS, tab, switch)
    if tab == "members":
        body = await members_controls(i, view, draft, page)
    elif tab == "settings":
        body = await settings_controls(i, view, draft)
    elif tab == "pairs":
        body = await pair_controls(i, view, draft, page, editing, first)
    elif tab == "match":
        from .match_menu import match_controls

        body = await match_controls(i, view, draft, page)
    else:
        body = await result_controls(i, view, draft, page)
    await reply(i, body, view=view)


def pager(view, page, pages, callback):
    if page > 0:

        async def previous(i):
            await callback(i, page - 1)

        view.button("이전 페이지", previous)
    if page + 1 < pages:

        async def following(i):
            await callback(i, page + 1)

        view.button("다음 페이지", following)


async def members_controls(i, view, d, page):
    pages = max(1, ceil(len(d.participants) / 25))
    page = min(max(0, page), pages - 1)
    shown = d.participants[page * 25 : (page + 1) * 25]
    picker = discord.ui.UserSelect(
        placeholder="검색하여 참가자 추가 · 한 번에 최대 25명", min_values=1, max_values=25
    )

    async def add(j):
        await acknowledge(j)
        users = []
        for member in picker.values:
            require(
                isinstance(member, discord.Member) and member.guild.id == j.guild_id,
                "서버 멤버를 선택하세요.",
            )
            if not member.bot:
                users.append(str(member.id))
        await set_members(j, d, list(dict.fromkeys(d.participants + users)))
        await formation_screen(j, d, "members", page)

    picker.callback = add
    view.add_item(picker)

    async def remove(j, users):
        await set_members(j, d, [u for u in d.participants if u not in users])
        await formation_screen(j, d, "members", page)

    add_select(view, [(u, member_label(i, u)) for u in shown], remove, "선택한 참가자 제외", maximum=25)

    async def action(j, value):
        await acknowledge(j)
        if value == "current":
            require(j.user.voice and j.user.voice.channel, "현재 음성 채널에 접속해 있지 않습니다.")
            await import_voice(j, d, j.user.voice.channel)
        elif value == "other":
            return await voice_source_screen(j, d)
        elif value == "refresh":
            require(d.voice_source is not None, "먼저 음성 채널에서 참가자를 불러오세요.")
            channel = j.guild.get_channel(int(d.voice_source))
            require(channel is not None, "불러온 음성 채널이 삭제되었습니다. 다른 채널을 선택하세요.")
            await import_voice(j, d, channel, refresh=True)
        elif value == "party":
            return await recruitment_screen(j, d)
        else:
            await set_members(j, d, [])
            d.voice_source, d.voice_members = None, []
        await formation_screen(j, d, "members")

    view.select(
        [
            ("current", "현재 음성 채널 불러오기"),
            ("other", "다른 음성 채널 불러오기"),
            ("party", "파티 모집에서 불러오기"),
            ("refresh", "불러온 음성 참가자 새로고침"),
            ("clear", "참가자 목록 초기화"),
        ],
        action,
        "참가자 불러오기·새로고침·초기화",
    )

    view.button("맞밸 지정", lambda j: formation_screen(j, d, "pairs"))
    view.button("편성하기", lambda j: generate(j, d), style=discord.ButtonStyle.success)
    pager(view, page, pages, lambda j, n: formation_screen(j, d, "members", n))
    sizing = (
        f"{d.count}팀 · 팀당 최대 {d.effective_size}명"
        if len(d.participants) % d.count
        else f"{d.count}팀 · {len(d.participants) // d.count}명씩"
    )
    return f"## 참가자 {len(d.participants)}명\n{people_text(shown)}\n\n**{sizing}** · {'자동 인원' if d.size is None else '직접 지정'}\n페이지 {page + 1}/{pages}\n선택은 누적됩니다. 봇과 중복은 제외합니다."


@screen("음성 참가자 불러오기")
async def voice_source_screen(i, d):
    view = Menu(i, d.party_id)
    item = discord.ui.ChannelSelect(
        placeholder="참가자를 불러올 음성 채널", channel_types=[discord.ChannelType.voice]
    )

    async def selected(j):
        await acknowledge(j)
        channel = j.guild.get_channel(item.values[0].id)
        require(channel is not None, "음성 채널을 찾을 수 없습니다.")
        await import_voice(j, d, channel)
        await formation_screen(j, d, "members")

    item.callback = selected
    view.add_item(item)
    await reply(i, "음성 채널을 선택하면 참가자를 추가합니다.", view=view)


@screen("파티 참가자 불러오기")
async def recruitment_screen(i, d, page=0):
    await acknowledge(i)
    parties = await asyncio.to_thread(i.client.service.list, d.guild_id, active=True)
    visible = []
    for p in parties:
        channel = i.guild.get_channel(int(p.channel_id))
        if (
            channel
            and channel.permissions_for(i.user).view_channel
            and (d.party_id is None or p.id == d.party_id)
        ):
            visible.append(p)
    view = Menu(i, d.party_id)
    pages = max(1, ceil(len(visible) / 25))
    page = min(page, pages - 1)

    async def selected(j, party_id):
        await acknowledge(j)
        p = await asyncio.to_thread(j.client.service.get, party_id, d.guild_id)
        channel = j.guild.get_channel(int(p.channel_id))
        require(
            p.active and channel and channel.permissions_for(j.user).view_channel,
            "현재 접근할 수 있는 활성 모집을 선택하세요.",
        )
        users = []
        for user in p.participants:
            member = j.guild.get_member(int(user))
            if member is None:
                try:
                    member = await j.guild.fetch_member(int(user))
                except discord.NotFound:
                    continue
            if not member.bot:
                users.append(user)
        if d.party_id:
            d.party_revision = p.revision
            d.party_basis = Formation.basis(p)
            d.set_members(users)
            # A same-roster refresh must also invalidate a preview after other recruitment edits.
            d.changed()
        else:
            d.set_members(d.participants + users)
        await formation_screen(j, d, "members")

    if visible:
        view.select(
            [
                (p.id, clipped(f"{p.title} · {len(p.participants)}명", 100))
                for p in visible[page * 25 : (page + 1) * 25]
            ],
            selected,
            "모집 참가자 불러오기",
        )
    pager(view, page, pages, lambda j, n: recruitment_screen(j, d, n))
    await reply(
        i,
        "모집을 선택하세요.\n모집 연동에서는 현재 명단으로 갱신하며, 독립 편성에서는 참가자를 추가합니다."
        if visible
        else "접근 가능한 활성 모집이 없습니다. 음성 채널이나 사용자 검색으로 추가하세요.",
        view=view,
    )


async def settings_controls(i, view, d):
    if not d.party_id:
        from .ui import confirm_task

        async def fresh(j):
            await confirm_task(
                j,
                "현재 편성을 종료하고 새 편성을 시작할까요?",
                lambda k: open_formation(k, new=True, expected=(d.id, d.stored_revision)),
            )

        async def finish(j):
            async def end(k):
                await asyncio.to_thread(k.client.service.end_formation, actor(k), d.id, d.stored_revision)
                await session(k).close(k)

            await confirm_task(
                j, "현재 편성을 종료할까요? 저장된 결과는 종료 상태로 남습니다.", end, danger=True
            )

        view.button("새 편성 시작", fresh)
        view.button("현재 편성 종료", finish, style=discord.ButtonStyle.danger)

    async def mode(j, value):
        d.configure(d.count, d.size, value, d.uneven)
        await formation_screen(j, d, "settings")

    view.select([("random", "랜덤 편성"), ("balance", "맞밸 편성 · 2팀")], mode, "편성 방식 선택")

    async def numbers(j):
        async def submitted(k, values):
            d.configure(
                int(values["count"]), int(values["size"]) if values["size"] else None, d.mode, d.uneven
            )
            await formation_screen(k, d, "settings")

        await j.response.send_modal(
            Form(
                j,
                "팀 인원 설정",
                [
                    ("count", "팀 개수 · 2~25", d.count, True, 2),
                    ("size", "팀당 최대 인원 · 비우면 자동", d.size, False, 3),
                ],
                submitted,
            )
        )

    async def automatic(j):
        d.configure(d.count, None, d.mode, d.uneven)
        await formation_screen(j, d, "settings")

    async def uneven(j):
        d.configure(d.count, d.size, d.mode, not d.uneven)
        await formation_screen(j, d, "settings")

    view.button("팀 개수·인원 변경", numbers)
    view.button("인원 자동 계산", automatic)
    view.button("불균등 편성 " + ("끄기" if d.uneven else "허용"), uneven)
    if d.locks:

        async def unlock(j):
            d.unlock_all()
            await formation_screen(j, d, "settings")

        view.button("기존 팀 고정 해제", unlock)
    view.button("편성하기", lambda j: generate(j, d), style=discord.ButtonStyle.success)
    from .formation_members import team_names_screen

    view.button("팀 이름 변경", lambda j: team_names_screen(j, d))
    return f"## {'맞밸' if d.mode == 'balance' else '랜덤'} 편성\n참가자 {len(d.participants)}명 · {d.count}팀 · 팀당 최대 {d.effective_size}명\n인원 {'자동 계산' if d.size is None else '직접 지정'} · 불균등 {'허용 (팀 간 최대 1명 차이)' if d.uneven else '불가 (모든 팀 정원 충족)'}\n\n맞밸은 진행자가 지정한 두 사람이 서로 다른 팀에 배치되는 방식입니다.\n기존 팀 고정 {len(d.locks)}명"


async def pair_controls(i, view, d, page, editing, first):
    require(d.count == 2, "맞밸은 2팀에서 사용합니다. 팀 설정에서 2팀을 선택하세요.")
    if editing is not None:
        require(0 <= editing < len(d.pairs), "맞밸 쌍이 변경되었습니다. 다시 선택하세요.")
    candidates = d.unpaired + (d.pairs[editing] if editing is not None else [])
    candidates = [u for u in candidates if u != first]
    pages = max(1, ceil(len(candidates) / 25), ceil(len(d.pairs) / 25))
    page = min(max(0, page), pages - 1)
    shown = candidates[page * 25 : (page + 1) * 25]

    async def picked(j, users):
        if first is None and len(users) == 1:
            return await formation_screen(j, d, "pairs", 0, editing, users[0])
        d.add_pair(([first] + users) if first else users, index=editing)
        # Stay here with the next unpaired participants, without a confirmation screen.
        await formation_screen(j, d, "pairs", page)

    add_select(
        view,
        [(u, member_label(i, u)) for u in shown],
        picked,
        "맞밸 상대 한 명 선택" if first else "두 명을 선택하면 맞밸 등록 · 한 명 선택 후 다음 페이지도 가능",
        maximum=1 if first else 2,
    )
    if d.pairs:
        pair_pages = max(1, ceil(len(d.pairs) / 25))
        pair_page = min(page, pair_pages - 1)

        async def edit(j, value):
            await formation_screen(j, d, "pairs", 0, int(value))

        view.select(
            [
                (str(n), clipped(f"{n + 1}. {member_label(i, a)} ↔ {member_label(i, b)}", 100))
                for n, (a, b) in enumerate(d.pairs[pair_page * 25 : (pair_page + 1) * 25], pair_page * 25)
            ],
            edit,
            "기존 맞밸 쌍 선택 · 수정·삭제",
        )
        # Pair pages must remain reachable even if every participant has a pair.
        pages = max(pages, pair_pages)
    if editing is not None:

        async def remove(j):
            d.pairs.pop(editing)
            d.changed()
            await formation_screen(j, d, "pairs")

        view.button("선택 쌍 삭제", remove, style=discord.ButtonStyle.danger)
    if first or editing is not None:
        view.button("선택 취소", lambda j: formation_screen(j, d, "pairs"))
    if d.pairs:

        async def clear(j):
            d.pairs.clear()
            d.changed()
            await formation_screen(j, d, "pairs")

        view.button("맞밸 전체 초기화", clear, style=discord.ButtonStyle.danger)
    view.button("맞밸 편성하기", lambda j: generate(j, d, mode="balance"), style=discord.ButtonStyle.success)
    pager(view, page, pages, lambda j, n: formation_screen(j, d, "pairs", n, editing, first))
    lines = [
        f"**{n + 1}.** <@{a}> ↔ <@{b}>"
        for n, (a, b) in enumerate(d.pairs[page * 25 : (page + 1) * 25], page * 25)
    ]
    return (
        f"## 맞밸 {len(d.pairs)}쌍 · 미지정 {len(d.unpaired)}명\n"
        + ("\n".join(lines) or "아직 지정한 쌍이 없습니다.")
        + f"\n\n미지정: {people_text(d.unpaired[page * 25 : (page + 1) * 25])}\n"
        + (f"첫 번째: <@{first}> · 상대를 선택하세요.\n" if first else "")
        + (f"**{editing + 1}번 쌍 수정 중**\n" if editing is not None else "")
        + f"페이지 {page + 1}/{pages} · 미지정 참가자는 남은 정원에 무작위 배치합니다."
    )


async def generate(i, d, *, mode=None):
    await acknowledge(i)
    candidate = Formation.load(d.dump())
    if mode and mode != candidate.mode:
        candidate.configure(candidate.count, candidate.size, mode, candidate.uneven)
    repeated = candidate.form()
    d.__dict__.update(candidate.__dict__)
    session(i).notice = (
        "조건을 만족하는 다른 조합을 찾지 못했습니다. 팀 방향은 무작위입니다."
        if repeated
        else "편성했습니다. 확인 후 팀을 확정하세요."
    )
    await formation_screen(i, d, "result")


def result_pages(p):
    if len(p.teams) == 2:
        return max(1, ceil(len(aligned_rows(p)) / PAGE_SIZE))
    return max(1, ceil(len(p.teams) / 4)) * member_pages(p)


def member_pages(p):
    return max(1, ceil(max(map(len, p.teams), default=0) / PAGE_SIZE))


def multi_team_slices(p, page):
    block, roster_page = divmod(page, member_pages(p))
    return [
        (n, team[roster_page * PAGE_SIZE : (roster_page + 1) * PAGE_SIZE])
        for n, team in enumerate(p.teams[block * 4 : (block + 1) * 4], block * 4)
    ]


def result_embed(p, page=0):
    page = min(max(0, page), result_pages(p) - 1)
    embed = discord.Embed(title="팀 편성 확정" if p.team_confirmed else "팀 편성 미리보기", color=0x8B5CF6)
    if len(p.teams) == 2:
        rows = aligned_rows(p)[page * PAGE_SIZE : (page + 1) * PAGE_SIZE]
        for t in range(2):
            embed.add_field(
                name=p.team_names[t],
                value="\n".join(
                    f"**{n + 1}.** <@{row[t]}>" if row[t] else f"**{n + 1}.** —"
                    for n, row in enumerate(rows, page * PAGE_SIZE)
                )
                or "없음",
                inline=True,
            )
    else:
        for n, team in multi_team_slices(p, page):
            embed.add_field(name=p.team_names[n], value=people_text(team), inline=False)
    embed.set_footer(
        text=f"{page + 1}/{result_pages(p)} · 참가자 {len(p.targets)}명 · {'맞밸' if p.team_mode == 'balance' else '랜덤'}"
    )
    return embed


async def confirm_formation(i, d):
    await acknowledge(i)
    require(not d.confirmed, "이미 확정했습니다. 결과를 변경한 뒤 다시 확정할 수 있습니다.")
    await rebase_party(i, d)
    p = d.as_party()
    check_teams(p)
    perms = i.channel.permissions_for(i.guild.me)
    require(
        perms.view_channel and perms.send_messages and perms.embed_links,
        "확정 결과를 공개할 채널의 메시지 전송·링크 첨부 권한이 필요합니다.",
    )
    if d.party_id:
        saved = await perform(
            i,
            d.party_id,
            "team_apply",
            expected_revision=d.party_revision,
            targets=p.targets,
            pairs=p.groups,
            teams=p.teams,
            size=p.team_size,
            mode=p.team_mode,
            uneven=p.team_uneven,
            locks=p.locks,
            names=p.team_names,
            result_channel=str(i.channel_id),
        )
        d.party_revision = saved.revision
        d.party_basis = Formation.basis(saved)
        d.ready_active, d.ready, d.ready_round = saved.ready_active, saved.ready, saved.ready_round
        d.voice = dict(saved.voice)
    d.confirmed = True
    if not d.party_id:
        try:
            await asyncio.to_thread(
                i.client.service.save_formation, actor(i), d, publish_channel=str(i.channel_id)
            )
        except Exception:
            current = await asyncio.to_thread(i.client.service.get_formation, d.id, d.guild_id)
            d.__dict__.update(current.__dict__)
            raise
    from .team_results import results_for

    key = ("p:" + d.party_id) if d.party_id else ("s:" + d.id)
    await results_for(i.client).sync(key, channel=i.channel)
    await formation_screen(i, d, "match")


async def result_controls(i, view, d, page):
    from .formation_members import member_management
    from .formation_voice import formation_voice

    view.button("수동 배치 · 팀 고정", lambda j: member_management(j, d))
    if not d.teams:
        view.button("편성하기", lambda j: generate(j, d), style=discord.ButtonStyle.success)
        view.button("통화방 관리", lambda j: formation_voice(j, d))
        return "## 편성 준비\n참가자와 팀 설정을 확인하고 편성하세요. 맞밸이 필요하면 맞밸 탭에서 두 사람씩 지정하세요."
    p = d.as_party()
    pages = result_pages(p)
    page = min(max(0, page), pages - 1)
    if d.count == 2:
        rows = aligned_rows(p)[page * PAGE_SIZE : (page + 1) * PAGE_SIZE]
        body = f"## {safe(p.team_names[0])}　↔　{safe(p.team_names[1])}\n" + "\n".join(
            f"**{n + 1}.** " + (f"<@{a}>" if a else "—") + "　↔　" + (f"<@{b}>" if b else "—")
            for n, (a, b) in enumerate(rows, page * PAGE_SIZE)
        )
    else:
        body = "\n\n".join(
            f"## {safe(p.team_names[n])}\n{people_text(team)}" for n, team in multi_team_slices(p, page)
        )
    view.button("다시 편성", lambda j: generate(j, d))
    view.button("인원 교체", lambda j: swap_screen(j, d))
    if d.count == 2:
        view.button("맞밸 수정", lambda j: formation_screen(j, d, "pairs"))
    view.button("팀 설정 변경", lambda j: formation_screen(j, d, "settings"))
    if not d.confirmed:
        view.button(
            "팀 확정 · 전체 공개", lambda j: confirm_formation(j, d), style=discord.ButtonStyle.success
        )
    view.button("통화방 관리", lambda j: formation_voice(j, d), style=discord.ButtonStyle.primary)

    async def cancel(j):
        await session(j).close(j)

    view.button("취소", cancel, style=discord.ButtonStyle.danger)
    pager(view, page, pages, lambda j, n: formation_screen(j, d, "result", n))
    return (
        body
        + f"\n\n**{'확정 · 전체 공개됨' if d.confirmed else '미리보기 · 진행자에게만 보임'}** · {page + 1}/{pages}"
        + (f"\n미배치 {len(d.unassigned)}명 · 팀 고정 {len(d.locks)}명")
        + ("\n맞밸 상대는 같은 줄에 표시합니다." if d.mode == "balance" else "\n랜덤 편성 결과입니다.")
    )


@screen("팀 인원 교체")
async def swap_screen(i, d, page=0, first=None):
    require(bool(d.teams), "먼저 팀을 편성하세요.")
    view = Menu(i, d.party_id)
    source = next((n for n, team in enumerate(d.teams) if first in team), None)
    candidates = [
        (u, f"{n + 1}팀 · {member_label(i, u)}")
        for n, team in enumerate(d.teams)
        for u in team
        if source is None or n != source
    ]
    pages = max(1, ceil(len(candidates) / 25))
    page = min(page, pages - 1)

    async def selected(j, users):
        if not first and len(users) == 1:
            return await swap_screen(j, d, first=users[0])
        d.swap([first] + users if first else users)
        await formation_screen(j, d, "result")

    add_select(
        view,
        candidates[page * 25 : (page + 1) * 25],
        selected,
        "서로 다른 팀의 두 사람 선택" if not first else "교체할 상대 선택",
        maximum=1 if first else 2,
    )
    pager(view, page, pages, lambda j, n: swap_screen(j, d, n, first))
    await reply(
        i,
        (
            f"<@{first}>와 교체할 상대를 선택하세요."
            if first
            else "두 사람을 선택하세요. 맞밸이나 기존 팀 고정이 깨지는 교체는 거절합니다."
        ),
        view=view,
    )
