from __future__ import annotations

import discord

from .domain import has_confirmed_teams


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


def voice_text(p, *, guild=None, assigned_only=False, compact=False):
    slots = [("common", "공용 통화방 (대기실)")] + [
        (str(n), f"{n + 1}팀" if compact else name) for n, name in enumerate(p.team_names)
    ]
    lines = []
    for key, label in slots:
        channel = p.voice.get(key)
        if assigned_only and channel is None:
            continue
        value = f"<#{channel}>" if channel else "미지정"
        if channel and guild and guild.get_channel(int(channel)) is None:
            value += " · 확인 필요"
        lines.append(f"**{discord.utils.escape_markdown(label)}** {value}")
    return "\n".join(lines) or "통화방 미지정"


def team_text(p, limit=1600, *, page=0):
    lines = [f"공용 대기실 <#{p.voice['common']}>"] if "common" in p.voice else []
    first = page * 4
    for i, team in enumerate(p.teams[first : first + 4], first):
        label = discord.utils.escape_markdown(p.team_names[i])
        members = ", ".join(f"<@{u}>" + (" (고정)" if u in p.locks else "") for u in team)
        if len(members) > 260:
            members = members[:230] + "… 전체 명단에서 확인"
        state = "확정" if has_confirmed_teams(p) else "미확정"
        voice = p.voice.get(str(i))
        lines.append(
            f"## {label} · {state}\n{members or '빈자리'}" + (f"\n통화방 <#{voice}>" if voice else "")
        )
    text = "\n\n".join(lines) or "아직 편성하지 않았습니다."
    return text[:limit]


def jump(p):
    return (
        f"https://discord.com/channels/{p.guild_id}/{p.channel_id}/{p.message_id}" if p.message_id else None
    )


def matches_recruitment_footer(text, party_id):
    return text in {f"{name} · {party_id}" for name in ("파티냥", "PartyNyang", "PartyPingBot")}
