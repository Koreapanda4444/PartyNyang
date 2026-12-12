from __future__ import annotations

import asyncio
import logging
import re

import discord

from .components import Card, matches_source, safe
from .domain import Actor, RuleError, has_confirmed_teams, require
from .messages import jump, names, stamp, voice_text
from .panels import acknowledge, session

log = logging.getLogger(__name__)


def actor(interaction):
    if not interaction.guild or not isinstance(interaction.user, discord.Member):
        raise RuleError("서버에서 사용하세요.")
    return Actor(
        str(interaction.user.id),
        str(interaction.guild_id),
        interaction.user.guild_permissions.administrator,
        tuple(str(r.id) for r in interaction.user.roles),
        interaction.user.guild_permissions.mention_everyone,
        tuple(str(r.id) for r in interaction.guild.roles if r.mentionable and not r.is_default()),
    )


async def reply(interaction, content=None, **kwargs):
    panel = session(interaction)
    view = kwargs.get("view")
    if panel and hasattr(view, "compose"):
        return await panel.show(interaction, view, content)
    if panel and view is None and content is not None:
        return await panel.note(interaction, content)
    kwargs.setdefault("ephemeral", True)
    kwargs.setdefault("allowed_mentions", discord.AllowedMentions.none())
    if interaction.response.is_done():
        if (
            getattr(interaction.response, "type", None)
            == discord.InteractionResponseType.deferred_channel_message
        ):
            kwargs.pop("ephemeral", None)
            return await interaction.edit_original_response(content=content, **kwargs)
        return await interaction.followup.send(content, **kwargs)
    return await interaction.response.send_message(content, **kwargs)


async def report_error(interaction, error):
    if isinstance(error, (RuleError, ValueError)):
        text = str(error) if isinstance(error, RuleError) else "입력 형식을 확인하세요."
    elif isinstance(error, discord.Forbidden):
        text = "봇 또는 사용자의 채널·역할 권한을 확인하세요."
    elif isinstance(error, discord.NotFound):
        text = "메시지, 채널 또는 사용자를 찾을 수 없습니다. 메뉴를 다시 열어 주세요."
    else:
        log.error("상호작용 실패", exc_info=(type(error), error, error.__traceback__))
        text = "처리 중 오류가 발생했습니다. 잠시 후 다시 시도하세요."
    panel = session(interaction)
    if panel and panel.view:
        await panel.note(interaction, text, error=True)
    else:
        await reply(interaction, view=Card("안내").text(text))


async def perform(interaction, party_id, action, *, receipt_key=None, **args):
    await acknowledge(interaction)
    bot = interaction.client
    async with bot.presenter.locks[party_id]:
        await check_source(interaction, party_id)
        p = await asyncio.to_thread(
            bot.service.execute,
            party_id,
            actor(interaction),
            action,
            request_id=str(interaction.id) + (f":{receipt_key}" if receipt_key else ""),
            **args,
        )
    await bot.presenter.refresh(p.id)
    return p


async def check_source(interaction, party_id):
    message = getattr(interaction, "message", None)
    if message and matches_source(message, party_id):
        p = await asyncio.to_thread(interaction.client.service.get, party_id, str(interaction.guild_id))
        require(
            str(message.id) == p.message_id, "모집 위치가 변경되었습니다. /목록에서 최신 원본을 열어 주세요."
        )


async def bump(interaction, party_id):
    await acknowledge(interaction)
    message = getattr(interaction, "message", None)
    source_id = str(message.id) if message and matches_source(message, party_id) else None
    await interaction.client.presenter.bump(
        party_id, actor(interaction), request_id=str(interaction.id), source_message_id=source_id
    )
    if session(interaction):
        await session(interaction).refresh(interaction)


class ActionButton(
    discord.ui.DynamicItem[discord.ui.Button],
    template=r"pp:(?P<party>[a-f0-9]{16}):(?P<action>[a-z_]+)(?::(?P<source>[a-f0-9]{20}))?",
):
    def __init__(self, party_id, action, label=None, disabled=False, *, source_token=None):
        self.party_id, self.action = party_id, action
        style = {
            "join": discord.ButtonStyle.success,
            "ready": discord.ButtonStyle.success,
            "start": discord.ButtonStyle.success,
            "leave": discord.ButtonStyle.danger,
            "end": discord.ButtonStyle.danger,
            "teams": discord.ButtonStyle.primary,
            "voice": discord.ButtonStyle.primary,
        }.get(action, discord.ButtonStyle.secondary)
        super().__init__(
            discord.ui.Button(
                label=label or action,
                custom_id=f"pp:{party_id}:{action}" + (f":{source_token}" if source_token else ""),
                disabled=disabled,
                style=style,
            )
        )

    @classmethod
    async def from_custom_id(cls, interaction, item, match: re.Match):
        return cls(match["party"], match["action"], item.label, source_token=match["source"])

    async def callback(self, interaction):
        try:
            if self.action != "roster":
                await check_source(interaction, self.party_id)
            if self.action == "bump":
                await bump(interaction, self.party_id)
            elif self.action in {"join", "leave", "ready"}:
                await perform(interaction, self.party_id, self.action)
            elif self.action in {"start", "end"}:
                from .menus import public_control

                await public_control(interaction, self.party_id, self.action)
            else:
                from .menus import open_party_menu

                await open_party_menu(
                    interaction,
                    self.party_id,
                    self.action,
                    tab="lifecycle" if self.action == "ready_manage" else "basic",
                )
        except Exception as exc:
            await report_error(interaction, exc)


def party_view(p, *, mention=None, source_token=None):
    colors = {
        "모집 중": 0x8B5CF6,
        "모집 완료": 0x4F9D82,
        "모집 마감": 0x94A3B8,
        "게임 진행 중": 0x6D56C4,
        "모집 종료": 0x64748B,
        "모집 취소": 0xC75B7A,
    }
    view = Card(p.title, color=colors.get(p.status, 0x8B5CF6))
    state = p.status + (" · 재모집 중" if p.phase == "playing" and p.accepting else "")
    view.text(
        f"## {state}\n## {len(p.participants)}/{p.capacity}명 · 남은 자리 {max(0, p.capacity - len(p.participants))}명"
    )
    details = []
    if p.game.strip().casefold() != p.title.strip().casefold():
        details.append("**게임** " + safe(p.game))
    details.append("**시작** " + stamp(p.starts_at))
    if p.closes_at:
        details.append("**마감** " + stamp(p.closes_at))
    details.append(f"모집장 <@{p.leader}>" if p.leader else "서버 관리자 인수 필요")
    if p.deputies:
        details.append("부모집장 " + " · ".join(f"<@{u}>" for u in p.deputies[:8]))
    view.text("\n".join(details))
    if p.phase == "lobby" and p.starts_overdue:
        view.text("**예정 시작 시간이 지났습니다. 관리자가 실제 게임 시작을 결정합니다.**", limit=180)
    if p.description:
        view.text(safe(p.description), limit=450)
    if mention:
        view.text(f"<@&{mention}>")
    view.section("참가자", names(p.participants, 400), limit=450)
    if p.waiting:
        view.section(f"대기 {len(p.waiting)}명", names(p.waiting, 220), limit=270)
    if has_confirmed_teams(p):
        for index, team in enumerate(p.teams[:4]):
            view.section(safe(p.team_names[index]), names(team, 200), limit=260)
        if len(p.teams) > 4:
            view.text(f"전체 {len(p.teams)}팀 · 전체 명단에서 나머지 팀을 확인하세요.", limit=120)
    elif p.teams:
        view.text(
            "**팀 재편성·재확정 필요**" if p.team_stale else "팀 편성 미리보기 중 · 확정 후 공개됩니다.",
            limit=150,
        )
    if p.voice:
        view.text("## 통화방\n" + voice_text(p, assigned_only=True, compact=True), limit=1150)
    if p.ready_active:
        view.section(
            f"준비 {len(p.ready)}/{len(p.participants)}명",
            "미준비: " + names([u for u in p.participants if u not in p.ready], 180),
            limit=260,
        )
    if p.started_at or p.ended_at:
        view.text(f"실제 시작 {stamp(p.started_at)}\n종료 {stamp(p.ended_at)}")
    view.text("-# 파티냥")
    buttons = []
    if p.active:
        if p.accepting:
            buttons.append(
                ActionButton(p.id, "join", "대기열 참가" if len(p.participants) >= p.capacity else "참가하기")
            )
        buttons += [ActionButton(p.id, "leave", "참가 취소"), ActionButton(p.id, "teams", "팀 편성")]
        if p.voice and ("common" in p.voice or has_confirmed_teams(p)):
            buttons.append(ActionButton(p.id, "voice", "통화방 입장"))
        if p.ready_active:
            buttons.append(ActionButton(p.id, "ready", "준비 완료 / 취소"))
        elif len(p.participants) >= p.capacity:
            buttons.append(ActionButton(p.id, "ready_manage", "준비 확인"))
        if p.phase == "playing":
            buttons.append(ActionButton(p.id, "end", "게임 종료"))
        elif len(p.participants) >= p.capacity:
            buttons.append(ActionButton(p.id, "start", "게임 시작"))
        buttons += [ActionButton(p.id, "bump", "끌어올리기"), ActionButton(p.id, "manage", "모집 관리")]
    buttons.append(ActionButton(p.id, "roster", "전체 명단", source_token=source_token or p.source_token))
    view.controls(*buttons)
    return view


def reminder_view(p, *, mention=None):
    view = Card(p.title)
    if p.game.strip().casefold() != p.title.strip().casefold():
        view.text("**게임** " + safe(p.game))
    view.text(
        f"## {len(p.participants)}/{p.capacity}명 · 남은 자리 {max(0, p.capacity - len(p.participants))}명\n시작 {stamp(p.starts_at)}"
    )
    if mention:
        view.text(f"<@&{mention}>")
    view.controls(
        ActionButton(
            p.id,
            "join",
            "대기열 참가" if len(p.participants) >= p.capacity else "참가하기",
            not p.active or not p.accepting,
        )
    )
    if url := jump(p):
        view.controls(discord.ui.Button(label="원본 모집 보기", url=url))
    return view
