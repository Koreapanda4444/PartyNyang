from __future__ import annotations

from math import ceil

import discord

from .formation_session import persist
from .interactions import reply
from .panels import screen
from .ui import Menu


@screen("팀 배치 · 고정")
async def member_management(i, d, action="assign", team=0, page=0):
    from .formation_menu import add_select, formation_screen, member_label, pager, people_text

    await persist(i, d)
    view = Menu(i, d.party_id)
    view.select(
        [
            ("assign", "선택한 팀으로 배치"),
            ("unassign", "미배치로 이동"),
            ("lock", "현재 팀에 고정"),
            ("unlock", "선택한 참가자 고정 해제"),
        ],
        lambda j, value: member_management(j, d, value, team),
        "배치·고정 작업",
    )
    if action == "assign":
        view.select(
            [(str(n), name) for n, name in enumerate(d.as_party().team_names)],
            lambda j, value: member_management(j, d, action, int(value), page),
            "배치할 팀",
        )
    users = (
        d.participants
        if action == "assign"
        else (list(d.locks) if action == "unlock" else [u for group in d.teams for u in group])
    )
    pages = max(1, ceil(len(users) / 25))
    page = min(max(0, page), pages - 1)
    locations = {u: d.as_party().team_names[n] for n, group in enumerate(d.teams) for u in group}

    async def selected(j, users):
        if action in {"lock", "unlock"}:
            d.set_locks(users, locked=action == "lock")
        else:
            d.assign(users, team if action == "assign" else None)
        await member_management(j, d, action, team, page)

    add_select(
        view,
        [
            (u, f"{'고정 · ' if u in d.locks else ''}{locations.get(u, '미배치')} · {member_label(i, u)}")
            for u in users[page * 25 : (page + 1) * 25]
        ],
        selected,
        "참가자 선택 · 한 번에 최대 25명",
        maximum=25,
    )

    async def unlock_all(j):
        d.locks.clear()
        d.revision += 1
        await member_management(j, d, action, team, page)

    view.button("전체 고정 해제", unlock_all)
    view.button("결과 확인", lambda j: formation_screen(j, d, "result"), style=discord.ButtonStyle.primary)
    pager(view, page, pages, lambda j, n: member_management(j, d, action, team, n))
    await reply(
        i,
        f"## 미배치 {len(d.unassigned)}명 · 팀 고정 {len(d.locks)}명\n"
        + people_text(d.unassigned[page * 25 : (page + 1) * 25])
        + "\n\n참가자를 선택하면 바로 반영합니다. 모든 참가자를 배치한 뒤 팀을 확정하세요.",
        view=view,
    )
