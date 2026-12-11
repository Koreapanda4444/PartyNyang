from __future__ import annotations

import discord

from .domain import Party, has_confirmed_teams

BRAND_COLOR = 0x8B5CF6


def stamp(value):
    return f"<t:{int(value)}:f>" if value else "미정"


def names(users, limit=800):
    lines, used = [], 0
    for i, user in enumerate(users):
        line = f"{i + 1}. <@{user}>"
        if used + len(line) > limit:
            lines.append(f"외 {len(users) - i}명 · 전체 명단에서 확인")
            break
        lines.append(line)
        used += len(line) + 1
    return "\n".join(lines) or "없음"


def team_text(p, limit=1600, *, page=0):
    lines = []
    first = page * 4
    for i, team in enumerate(p.teams[first : first + 4], first):
        label = discord.utils.escape_markdown(p.team_names[i])
        members = ", ".join(f"<@{u}>" + (" (고정)" if u in p.locks else "") for u in team)
        if len(members) > 260:
            members = members[:230] + "… 전체 명단에서 확인"
        state = "확정" if has_confirmed_teams(p) else "미확정"
        voice = p.voice.get("common") or p.voice.get(str(i))
        lines.append(
            f"## {label} · {state}\n{members or '빈자리'}" + (f"\n통화방 <#{voice}>" if voice else "")
        )
    text = "\n\n".join(lines) or "아직 편성하지 않았습니다."
    return text[:limit]


def jump(p):
    return (
        f"https://discord.com/channels/{p.guild_id}/{p.channel_id}/{p.message_id}" if p.message_id else None
    )


def embed(p: Party):
    color = {"ended": 0x64748B, "cancelled": 0xC75B7A, "deleted": 0x64748B}.get(p.phase, BRAND_COLOR)
    result = discord.Embed(
        title=discord.utils.escape_markdown(p.title),
        description=discord.utils.escape_markdown(p.description),
        color=color,
    )
    result.add_field(
        name="게임 · 상태", value=f"{discord.utils.escape_markdown(p.game)} · {p.status}", inline=False
    )
    result.add_field(name="모집장", value=f"<@{p.leader}>" if p.leader else "서버 관리자 인수 필요")
    result.add_field(name="부모집장", value=names(p.deputies, 240))
    result.add_field(name="일정", value=f"시작 {stamp(p.starts_at)}\n마감 {stamp(p.closes_at)}", inline=False)
    result.add_field(
        name=f"참가자 {len(p.participants)}/{p.capacity}", value=names(p.participants, 700), inline=False
    )
    result.add_field(name=f"대기자 {len(p.waiting)}명", value=names(p.waiting, 400), inline=False)
    if p.phase == "playing":
        result.add_field(name="신규 참가", value="모집 재개 중" if p.accepting else "마감")
    if p.teams:
        if has_confirmed_teams(p):
            result.add_field(name="확정된 팀", value=team_text(p, 950), inline=False)
        else:
            result.add_field(
                name="팀 편성",
                value="참가자·인원이 변경되어 재편성이 필요합니다."
                if p.team_stale
                else "미리보기 상태 · 관리자가 확정해야 합니다.",
                inline=False,
            )
    if p.voice:
        voice = "\n".join(
            f"{'공용' if k == 'common' else p.team_names[int(k)]}: <#{v}>"
            for k, v in p.voice.items()
            if k == "common" or has_confirmed_teams(p)
        )
        result.add_field(
            name="통화방",
            value=voice[:950] or "팀 편성을 확정한 뒤 팀별 통화방을 사용할 수 있습니다.",
            inline=False,
        )
    if p.ready_active:
        result.add_field(
            name=f"준비 {len(p.ready)}/{len(p.participants)}",
            value="미준비: " + names([u for u in p.participants if u not in p.ready], 350),
            inline=False,
        )
    if p.started_at or p.ended_at:
        result.add_field(
            name="진행 기록", value=f"실제 시작 {stamp(p.started_at)}\n종료 {stamp(p.ended_at)}", inline=False
        )
    result.set_footer(text=recruitment_footer(p.id))
    if len(result) > 5900:
        overflow = len(result) - 5900
        result.description = (result.description or "")[
            : max(0, len(result.description or "") - overflow - 24)
        ] + "\n… 자세한 명단은 전체 명단에서 확인"
    return result


def reminder_embed(p):
    result = discord.Embed(
        title=f"{discord.utils.escape_markdown(p.game)} · 모집 알림",
        description=discord.utils.escape_markdown(p.title),
        color=BRAND_COLOR,
    )
    result.add_field(
        name="참가 인원",
        value=f"{len(p.participants)}/{p.capacity}명 · 남은 자리 {p.capacity - len(p.participants)}명",
    )
    result.add_field(name="시작", value=stamp(p.starts_at))
    result.set_footer(text=f"파티냥 · 모집 알림 · {p.id}")
    return result


def recruitment_footer(party_id):
    return f"파티냥 · {party_id}"


def matches_recruitment_footer(text, party_id):
    return text in {f"{name} · {party_id}" for name in ("파티냥", "PartyNyang", "PartyPingBot")}
