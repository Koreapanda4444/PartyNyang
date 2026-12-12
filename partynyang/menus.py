from __future__ import annotations

import asyncio

import discord

from .domain import parse_time, require
from .interactions import actor, bump, perform, reply
from .messages import names, stamp
from .panels import Frame, extras, screen, store
from .ui import Form, Menu, confirm, ids, user_pick


async def current(interaction, party_id):
    return await asyncio.to_thread(interaction.client.service.get, party_id, str(interaction.guild_id))


MANAGEMENT_TABS = [
    ("basic", "기본 정보"),
    ("people", "참가자·권한"),
    ("teams", "팀 편성"),
    ("voice", "통화방"),
    ("reminders", "알림"),
    ("lifecycle", "진행 관리"),
]


def management_tabs(view, p, selected):
    async def switch(i, tab):
        await open_party_menu(i, p.id, tab=tab)

    view.tabs(MANAGEMENT_TABS, selected, switch)


@screen("모집 관리")
async def open_party_menu(interaction, party_id, action="manage", *, tab="basic"):
    p = await current(interaction, party_id)
    if action == "roster":
        return await roster(interaction, p)
    if action == "voice":
        from .voice import voice_links

        return await voice_links(interaction, p)
    s = await asyncio.to_thread(interaction.client.service.settings, p.guild_id)
    a = actor(interaction)
    interaction.client.service.authorize(p, a, "manage", s)
    if action == "teams":
        tab = "teams"
    if not p.active:
        view = Menu(interaction)

        async def remove(i):
            await confirm(i, p, "delete", "이 모집의 원본과 리마인더를 삭제할까요?")

        if a.id == p.leader or a.admin:
            view.button("모집 삭제", remove, style=discord.ButtonStyle.danger)
        return await reply(interaction, f"## {p.status}\n이 모집은 종료되어 수정할 수 없습니다.", view=view)
    if tab == "teams":
        from .team_menu import open_teams

        return await open_teams(interaction, p)
    if tab == "voice":
        from .voice import voice_menu

        return await voice_menu(interaction, p)
    if tab == "reminders":
        from .reminder_menu import reminder_menu

        return await reminder_menu(interaction, p)
    view = Menu(interaction, p.id)
    management_tabs(view, p, tab)
    view.button("끌어올리기", lambda j: bump(j, p.id))
    if tab == "basic":
        options = [("edit", "게임·제목·설명 수정"), ("schedule", "시작·마감 시간 수정")]
        body = f"## {discord.utils.escape_markdown(p.title)}\n{discord.utils.escape_markdown(p.game)} · {p.status}\n### {len(p.participants)}/{p.capacity}명 · 남은 자리 {p.capacity - len(p.participants)}명\n시작 {stamp(p.starts_at)}\n마감 {stamp(p.closes_at)}\n\n{discord.utils.escape_markdown(p.description)}"
    elif tab == "people":
        options = [("people", "참가자·대기 순서 변경"), ("capacity", "모집 인원 변경")]
        if a.id == p.leader or a.admin:
            options += [("deputies", "부모집장 임명·해임"), ("transfer", "모집장 위임")]
        if a.id in p.deputies:
            options.append(("resign", "부모집장 권한 반납"))
        if not p.leader and a.admin:
            options.append(("adopt", "모집장 인수"))
        body = f"## 참가자 {len(p.participants)}/{p.capacity}명\n{names(p.participants, 1000)}\n\n## 대기 {len(p.waiting)}명\n{names(p.waiting, 600)}\n\n부모집장: {names(p.deputies, 250)}"
    else:
        options = [
            ("ready", "준비 확인 시작·초기화·취소"),
            ("close" if p.accepting else "reopen", "모집 마감" if p.accepting else "모집 재개"),
            ("end", "모집 종료"),
        ]
        if p.phase == "lobby":
            options.append(("start", "게임 시작"))
        if a.id == p.leader or a.admin:
            options += [("cancel", "모집 취소"), ("delete", "모집 삭제")]
        body = f"## {p.status}\n참가 {len(p.participants)}/{p.capacity}명 · 준비 {len(p.ready)}/{len(p.participants)}명\n시작 {stamp(p.starts_at)}\n\n미준비\n{names([u for u in p.participants if u not in p.ready], 1000)}"

    async def selected(i, value):
        latest = await current(i, p.id)
        if value in {"edit", "schedule", "capacity"}:
            await edit_form(i, latest, value)
        elif value == "people":
            await people(i, latest)
        elif value == "deputies":
            await deputies(i, latest)
        elif value == "transfer":

            async def picked(j, users):
                await transfer_confirmation(j, await current(j, p.id), users[0])

            await user_pick(i, latest, "새 모집장 선택", picked)
        elif value == "ready":
            await ready_menu(i, latest)
        elif value in {"cancel", "delete", "end", "start", "resign", "adopt"}:
            descriptions = {
                "cancel": "모집을 취소하고 참가자에게 알릴까요?",
                "delete": "원본과 리마인더를 삭제할까요?",
                "end": "모집을 정상 종료할까요? 종료 후 수정은 차단됩니다.",
                "start": f"현재 {len(latest.participants)}/{latest.capacity}명입니다. 준비 상태와 관계없이 게임을 시작할까요?",
                "resign": "부모집장 권한을 반납할까요?",
                "adopt": "이 모집의 모집장을 인수할까요?",
            }
            await confirm(
                i, latest, value, descriptions[value], **({"confirmed": True} if value == "start" else {})
            )
        else:
            await perform(i, p.id, value)
            await reply(i, "반영했습니다.")

    view.select(options, selected, "변경할 항목")
    await reply(interaction, body, view=view)


async def public_control(i, party_id, action):
    p = await current(i, party_id)
    service = i.client.service
    service.authorize(p, actor(i), action, await asyncio.to_thread(service.settings, p.guild_id))
    panel = store(i.client).acquire(i, "party:" + p.id)
    extras(i)["panel"] = panel
    target = Frame(open_party_menu, (p.id,), {"tab": "lifecycle"}, "모집 관리")
    panel.current = panel.home = target
    panel.history = []
    await confirm(
        i,
        p,
        action,
        "게임을 시작할까요?" if action == "start" else "게임을 정상 종료할까요?",
        **({"confirmed": True} if action == "start" else {}),
    )


async def edit_form(i, p, kind):
    if kind == "edit":
        fields = [
            ("game", "게임", p.game, True, 100),
            ("title", "제목", p.title, True, 100),
            ("description", "설명", p.description, False, 1500),
        ]
    elif kind == "schedule":
        from datetime import datetime
        from zoneinfo import ZoneInfo

        def fmt(t):
            return (
                datetime.fromtimestamp(t, ZoneInfo("Asia/Seoul")).isoformat(timespec="minutes") if t else ""
            )

        fields = [
            ("starts_at", "시작 · 내일 오후 9시 / 지금 / 미정", fmt(p.starts_at), False, 40),
            ("closes_at", "마감 · 30분 뒤 / 날짜와 시각 / 미정", fmt(p.closes_at), False, 40),
        ]
    else:
        fields = [
            ("capacity", "최대 참가 인원", p.capacity, True, 3),
            ("keep", "우선 유지할 참가자 ID 또는 멘션 (선택)", "", False, 2000),
        ]

    async def submit(j, values):
        if kind == "schedule":
            raw = values
            now = j.client.service.clock()
            values = {
                key: getattr(p, key) if value == fmt(getattr(p, key)) else parse_time(value, now=now)
                for key, value in raw.items()
            }
            values["immediate_start"] = raw["starts_at"] == "지금"
            values["immediate_close"] = raw["closes_at"] == "지금"
        if kind == "capacity":
            values = {
                "capacity": int(values["capacity"]),
                "keep": ids(values["keep"]) if values["keep"] else None,
            }
        await perform(
            j, p.id, "capacity" if kind == "capacity" else "edit", expected_revision=p.revision, **values
        )
        await reply(j, "모집을 수정했습니다.")

    await i.response.send_modal(Form(i, "모집 수정", fields, submit))


@screen("참가자 관리")
async def people(i, p):
    view = Menu(i, p.id)

    async def picked(j, action):
        async def chosen(k, users):
            if action == "queue":
                latest = await current(k, p.id)
                require(users[0] in latest.waiting, "대기 중인 사용자를 선택하세요.")

                async def submit(m, values):
                    position = int(values["position"]) - 1
                    require(0 <= position < len(latest.waiting), "대기 순서 범위를 확인하세요.")
                    ordered = latest.waiting.copy()
                    ordered.remove(users[0])
                    ordered.insert(position, users[0])
                    await perform(m, p.id, "queue", users=ordered, expected_revision=latest.revision)
                    await reply(m, "대기 순서를 변경했습니다.")

                await k.response.send_modal(
                    Form(k, "대기 순서 변경", [("position", "새 대기 순서 (1부터)", "1", True, 5)], submit)
                )
            else:
                await perform(k, p.id, action, user=users[0])
                await reply(k, "참가자 정보를 변경했습니다.")

        await user_pick(j, p, "사용자 선택", chosen)

    view.select(
        [("add", "참가자 추가"), ("remove", "참가자·대기자 제외"), ("queue", "대기 순서 변경")], picked
    )
    await reply(i, "참가·대기 명단은 원본의 전체 명단 버튼에서 확인할 수 있습니다.", view=view)


@screen("부모집장 관리")
async def deputies(i, p):
    view = Menu(i, p.id)

    async def picked(j, action):
        async def chosen(k, users):
            await perform(k, p.id, action, user=users[0])
            await reply(k, "부모집장 권한을 변경했습니다.")

        await user_pick(j, p, "부모집장으로 관리할 참가자 선택", chosen)

    view.select([("deputy_add", "부모집장 임명"), ("deputy_remove", "부모집장 해임")], picked)
    await reply(i, "현재 부모집장:\n" + names(p.deputies), view=view)


@screen("모집장 위임")
async def transfer_confirmation(i, p, user):
    view = Menu(i, p.id)

    async def apply(j, keep):
        result = await perform(j, p.id, "transfer", user=user, keep=keep, expected_revision=p.revision)
        a = actor(j)
        s = await asyncio.to_thread(j.client.service.settings, result.guild_id)
        if a.id not in result.deputies and not j.client.service.is_manager(a, s):
            await view.panel.close(j)
            return
        await reply(j, "모집장 권한을 위임했습니다.")

    async def keep(j):
        await apply(j, True)

    async def drop(j):
        await apply(j, False)

    view.button("위임 · 기존 모집장은 부모집장 유지", keep, style=discord.ButtonStyle.danger)
    view.button("위임 · 기존 모집장 권한 해제", drop, style=discord.ButtonStyle.danger)
    await reply(i, f"<@{user}>에게 모집장을 위임합니다. 확인할 방식을 선택하세요.", view=view)


@screen("준비 확인")
async def ready_menu(i, p):
    view = Menu(i, p.id)

    async def selected(j, action):
        await perform(j, p.id, action)
        await reply(j, "준비 확인을 변경했습니다.")

    async def start(j):
        await selected(j, "ready_start")

    async def cancel(j):
        await selected(j, "ready_cancel")

    view.button("준비 확인 시작 / 초기화", start, style=discord.ButtonStyle.success)
    view.button("준비 확인 취소", cancel, style=discord.ButtonStyle.danger)
    await reply(
        i,
        f"## 준비 {len(p.ready)}/{len(p.participants)}명\n\n완료: {names(p.ready, 500)}\n\n미준비:\n"
        + names([u for u in p.participants if u not in p.ready], 1400),
        view=view,
    )


@screen("전체 명단")
async def roster(i, p, page=0):
    pages = []
    for title, users in [("참가자", p.participants), ("대기자", p.waiting)]:
        for start in range(0, max(1, len(users)), 40):
            pages.append(
                (
                    f"**{title} {start + 1}~{min(start + 40, len(users))}**\n"
                    if users
                    else f"**{title} 0명**\n없음"
                )
                + "\n".join(f"{idx + 1}. <@{u}>" for idx, u in enumerate(users[start : start + 40], start))
            )
    if p.description:
        description = discord.utils.escape_markdown(p.description)
        for start in range(0, len(description), 1400):
            pages.append("## 모집 설명\n" + description[start : start + 1400])
    if p.teams:
        for index, team in enumerate(p.teams):
            for start in range(0, len(team), 40):
                pages.append(
                    f"## {discord.utils.escape_markdown(p.team_names[index])} · {'확정' if p.team_confirmed else '미확정'}\n"
                    + names(team[start : start + 40], 1500)
                )
    if p.groups:
        for idx, group in enumerate(p.groups):
            pages.append("**맞밸 그룹 " + str(idx + 1) + "**\n" + " ↔ ".join(f"<@{u}>" for u in group))
    page = max(0, min(page, len(pages) - 1))
    view = Menu(i)

    async def previous(j):
        await roster(j, p, page - 1)

    async def following(j):
        await roster(j, p, page + 1)

    if page:
        view.button("이전", previous)
    if page + 1 < len(pages):
        view.button("다음", following)
    await reply(i, f"{pages[page][:1850]}\n\n{page + 1}/{len(pages)}쪽", view=view)
