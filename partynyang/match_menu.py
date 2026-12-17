from __future__ import annotations

import asyncio
from math import ceil

import discord

from .components import safe
from .domain import Party, RuleError, require
from .formation_session import persist, validate_live
from .interactions import actor, perform
from .messages import voice_text
from .panels import acknowledge, session
from .ui import confirm_task


async def match_controls(i, view, d, page):
    from .formation_menu import formation_screen, generate, pager, people_text, swap_screen
    from .formation_voice import formation_voice, move_formation
    from .team_results import results_for
    from .voice import request_movement

    p = d.as_party()
    if not d.confirmed and (d.party_id or d.id):
        key = "p:" + d.party_id if d.party_id else "s:" + d.id
        try:
            published = await asyncio.to_thread(i.client.service.result, key, d.guild_id)
            p = Party.load(published["snapshot"])
        except RuleError:
            pass
    pages = max(1, ceil(len(p.teams) / 4))
    page = min(max(0, page), pages - 1)
    if d.party_id:
        current = await asyncio.to_thread(i.client.service.get, d.party_id, d.guild_id)
        d.ready_active, d.ready, d.ready_round = (
            current.ready_active,
            [u for u in current.ready if u in d.participants],
            current.ready_round,
        )

    async def move(j, target):
        await acknowledge(j)
        await validate_live(j, d)

        async def apply(k, sources):
            result = await move_formation(k, d, target=target, approved_sources=sources)
            session(k).notice = result
            await formation_screen(k, d, "match", page)

        await request_movement(j, d.as_party(), target=target, callback=apply)

    async def ready(j):
        await acknowledge(j)
        require(d.confirmed, "팀을 확정한 뒤 준비 확인을 시작하세요.")
        if d.party_id:
            saved = await perform(
                j,
                d.party_id,
                "ready_cancel" if d.ready_active else "ready_start",
                expected_revision=d.party_revision,
            )
            d.party_revision = saved.revision
            d.party_basis = d.basis(saved)
            d.ready_active, d.ready, d.ready_round = saved.ready_active, saved.ready, saved.ready_round
        else:
            d.ready_active, d.ready = not d.ready_active, []
            d.ready_round += 1
            await persist(j, d)
        key = "p:" + d.party_id if d.party_id else "s:" + d.id
        await results_for(j.client).sync(key, channel=j.channel)
        await formation_screen(j, d, "match", page)

    async def finish(j):
        async def end(k):
            if d.party_id:
                await perform(k, d.party_id, "end", expected_revision=d.party_revision)
            else:
                await asyncio.to_thread(k.client.service.end_formation, actor(k), d.id, d.stored_revision)
            key = "p:" + d.party_id if d.party_id else "s:" + d.id
            await results_for(k.client).sync(key, channel=k.channel)
            await session(k).close(k)

        await confirm_task(
            j,
            "전체 모집을 종료할까요? 다음 판도 진행하려면 공용 집결을 사용하세요."
            if d.party_id
            else "이 편성을 종료할까요? 다음 판도 진행하려면 공용 집결을 사용하세요.",
            end,
            danger=True,
        )

    view.button("팀별 통화방으로 이동", lambda j: move(j, "teams"), style=discord.ButtonStyle.primary)
    view.button("공용 통화방으로 집결", lambda j: move(j, "common"), style=discord.ButtonStyle.primary)
    view.button("통화방 설정", lambda j: formation_voice(j, d))
    view.button("다시 편성", lambda j: generate(j, d))
    view.button("팀원 교환", lambda j: swap_screen(j, d))
    view.button("준비 확인 중단" if d.ready_active else "준비 확인", ready)
    view.button("모집 종료" if d.party_id else "편성 종료", finish, style=discord.ButtonStyle.danger)
    view.button("편성 결과", lambda j: formation_screen(j, d, "result"))
    pager(view, page, pages, lambda j, n: formation_screen(j, d, "match", n))
    body = (
        "## 현재 확정 팀\n"
        if d.confirmed
        else "## 마지막 확정 팀 · 재확정 필요\n팀 변경은 결과 탭에서 확인 후 확정하세요.\n"
    )
    body += "\n\n".join(
        f"**{safe(p.team_names[n])}** · {len(team)}명\n{people_text(team[:20])}"
        + (f" 외 {len(team) - 20}명 · 전체 명단은 결과 탭" if len(team) > 20 else "")
        for n, team in enumerate(p.teams)
        if page * 4 <= n < (page + 1) * 4
    )
    body += "\n\n## 통화방\n" + voice_text(p, guild=i.guild, assigned_only=True)
    if d.ready_active:
        body += f"\n\n**준비 {len(d.ready)}/{len(d.participants)}명**\n미준비: " + people_text(
            [u for u in d.participants if u not in d.ready][:20]
        )
    return body + "\n\n공용 집결 후 같은 팀을 유지하거나 다시 편성하여 다음 판을 진행할 수 있습니다."
