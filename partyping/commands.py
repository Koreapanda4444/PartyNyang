from __future__ import annotations

import asyncio

import discord
from discord import app_commands
from discord.ext import commands

from .domain import parse_time, require
from .interactions import actor, reply, report_error
from .menus import open_party_menu
from .messages import jump, stamp
from .reminder_menu import safe_subscription_role
from .settings_menu import channels_menu, settings_menu
from .ui import Menu


class Commands(commands.Cog):
    def __init__(self, bot):
        self.bot = bot

    async def cog_app_command_error(self, interaction, error):
        await report_error(interaction, getattr(error, "original", error))

    async def games_autocomplete(self, interaction, current):
        games = await asyncio.to_thread(self.bot.service.game_list, str(interaction.guild_id))
        return [
            app_commands.Choice(name=row["name"], value=row["name"])
            for row in games
            if current.casefold() in row["name"].casefold()
        ][:25]

    @app_commands.command(name="모집", description="게임 모집을 생성합니다.")
    @app_commands.guild_only()
    @app_commands.rename(
        game="게임",
        title="제목",
        capacity="인원",
        description="설명",
        starts="시작",
        closes="마감",
        role="알림대상",
        interval="알림간격",
        voice="통화방",
    )
    @app_commands.describe(
        starts="한국 시간 YYYY-MM-DD HH:MM",
        closes="한국 시간 YYYY-MM-DD HH:MM",
        interval="분 단위, 최소 5분. 생략하면 서버 기본값",
    )
    @app_commands.autocomplete(game=games_autocomplete)
    async def recruit(
        self,
        i: discord.Interaction,
        game: app_commands.Range[str, 1, 100],
        title: app_commands.Range[str, 1, 100],
        capacity: app_commands.Range[int, 1, 500],
        description: app_commands.Range[str, 0, 1500] = "",
        starts: str | None = None,
        closes: str | None = None,
        role: discord.Role | None = None,
        interval: app_commands.Range[int, 5, 10080] | None = None,
        voice: discord.VoiceChannel | None = None,
    ):
        await i.response.defer(ephemeral=True, thinking=True)
        a = actor(i)
        s = await asyncio.to_thread(self.bot.service.settings, a.guild_id)
        channel_id = s["recruitment_channel"] or str(i.channel_id)
        channel = await self.bot.presenter.channel(channel_id, a.guild_id)
        require(channel.permissions_for(i.user).view_channel, "모집 채널에 접근할 수 없습니다.")
        perms = channel.permissions_for(i.guild.me)
        require(
            perms.view_channel and perms.send_messages and perms.embed_links and perms.read_message_history,
            "봇에 채널 보기·메시지 전송·링크 첨부·기록 읽기 권한이 필요합니다.",
        )
        options = {"description": description}
        if starts:
            options["starts_at"] = parse_time(starts)
        if closes:
            options["closes_at"] = parse_time(closes)
        if interval is not None:
            options.update(reminder_minutes=interval, reminder_enabled=True)
        if voice:
            require(
                not s["voice_channels"] or str(voice.id) in s["voice_channels"],
                "서버가 허용한 통화방을 선택하세요.",
            )
            require(
                voice.permissions_for(i.user).connect
                and voice.permissions_for(i.guild.me).connect
                and voice.permissions_for(i.guild.me).view_channel,
                "통화방 연결·접근 권한을 확인하세요.",
            )
            options["voice"] = {"common": str(voice.id)}
        games = await asyncio.to_thread(self.bot.service.game_list, a.guild_id)
        registered = next((row for row in games if row["name"] == game), None)
        if role:
            require(not role.is_default(), "@everyone은 알림 대상으로 지정할 수 없습니다.")
        options["mention_role"] = str(role.id) if role else registered["role_id"] if registered else None
        p = await asyncio.to_thread(
            self.bot.service.create, a, channel_id, game, title, capacity, request_id=str(i.id), **options
        )
        await self.bot.presenter.refresh(p.id)
        p = await asyncio.to_thread(self.bot.service.get, p.id)
        await reply(
            i,
            f"모집을 생성했습니다. 모집장도 참가하려면 참가하기를 눌러 주세요.\n{jump(p) or '게시 권한을 확인해 주세요.'}",
        )

    @app_commands.command(name="목록", description="현재 서버의 활성 모집을 확인합니다.")
    @app_commands.guild_only()
    async def active(self, i: discord.Interaction):
        await listing(i)

    @app_commands.command(name="내모집", description="내가 만들거나 참가한 모집을 확인합니다.")
    @app_commands.guild_only()
    async def mine(self, i: discord.Interaction):
        await listing(i, mine=True)

    @app_commands.command(name="알림", description="게임 모집 알림 역할을 구독하거나 해제합니다.")
    @app_commands.guild_only()
    @app_commands.rename(game="게임", subscribe="구독")
    @app_commands.autocomplete(game=games_autocomplete)
    async def subscribe(self, i: discord.Interaction, game: str, subscribe: bool):
        await i.response.defer(ephemeral=True, thinking=True)
        actor(i)
        games = await asyncio.to_thread(self.bot.service.game_list, str(i.guild_id))
        row = next((g for g in games if g["name"] == game), None)
        require(row and row["role_id"], "알림 역할이 등록된 게임을 선택하세요.")
        role = i.guild.get_role(int(row["role_id"]))
        require(role is not None, "알림 역할이 삭제되었습니다. 관리자에게 확인하세요.")
        if subscribe:
            safe_subscription_role(role, i.guild.me)
        require(i.guild.me.guild_permissions.manage_roles, "봇의 역할 관리 권한이 필요합니다.")
        if subscribe:
            await i.user.add_roles(role, reason="게임 모집 알림 구독")
        else:
            await i.user.remove_roles(role, reason="게임 모집 알림 구독 해제")
        await reply(i, "알림을 구독했습니다." if subscribe else "알림 구독을 해제했습니다.")

    @app_commands.command(name="설정", description="서버별 모집·알림·권한을 설정합니다.")
    @app_commands.guild_only()
    @app_commands.default_permissions(administrator=True)
    async def settings(self, i: discord.Interaction):
        require(actor(i).admin, "서버 관리자만 사용할 수 있습니다.")
        await settings_menu(i)

    @app_commands.command(name="게임관리", description="서버 게임 목록과 알림 역할을 관리합니다.")
    @app_commands.guild_only()
    @app_commands.default_permissions(administrator=True)
    @app_commands.rename(action="작업", game="게임", role="알림역할", new_name="새이름")
    @app_commands.choices(
        action=[
            app_commands.Choice(name="목록", value="list"),
            app_commands.Choice(name="추가·역할변경", value="save"),
            app_commands.Choice(name="이름변경", value="rename"),
            app_commands.Choice(name="삭제", value="delete"),
        ]
    )
    @app_commands.autocomplete(game=games_autocomplete)
    async def games(
        self,
        i: discord.Interaction,
        action: str = "list",
        game: str | None = None,
        role: discord.Role | None = None,
        new_name: str | None = None,
    ):
        require(actor(i).admin, "서버 관리자만 사용할 수 있습니다.")
        await i.response.defer(ephemeral=True, thinking=True)
        if action == "list":
            return await games_list(i)
        require(game is not None, "게임 이름을 입력하세요.")
        require(action != "rename" or bool(new_name), "새 게임 이름을 입력하세요.")
        if role:
            safe_subscription_role(role, i.guild.me)
        role_id = str(role.id) if role else None
        if action == "rename" and not role:
            existing = await asyncio.to_thread(self.bot.service.game_list, str(i.guild_id))
            row = next((g for g in existing if g["name"] == game), None)
            require(row is not None, "등록된 게임을 선택하세요.")
            role_id = row["role_id"]
        await asyncio.to_thread(
            self.bot.service.game_edit,
            actor(i),
            game,
            role_id,
            new_name=new_name if action == "rename" else None,
            remove=action == "delete",
        )
        await reply(i, "게임 목록을 변경했습니다.")

    @app_commands.command(name="채널관리", description="모집·알림·통화방 채널을 설정합니다.")
    @app_commands.guild_only()
    @app_commands.default_permissions(administrator=True)
    async def channels(self, i: discord.Interaction):
        require(actor(i).admin, "서버 관리자만 사용할 수 있습니다.")
        await channels_menu(i)

    @app_commands.command(name="모집관리", description="관리 권한이 있는 서버 모집을 확인합니다.")
    @app_commands.guild_only()
    @app_commands.rename(party_id="모집아이디")
    async def moderation(self, i: discord.Interaction, party_id: str | None = None):
        a = actor(i)
        s = await asyncio.to_thread(self.bot.service.settings, a.guild_id)
        require(self.bot.service.is_manager(a, s), "서버 관리자 또는 지정 관리 역할이 필요합니다.")
        if party_id:
            await open_party_menu(i, party_id)
        else:
            await listing(i, moderate=True)

    @app_commands.command(name="도움말", description="모집 생성과 참가·관리 방법을 안내합니다.")
    @app_commands.guild_only()
    async def help(self, i: discord.Interaction):
        await reply(
            i,
            "**PartyPingBot 사용법**\n"
            "`/모집 게임 제목 인원`으로 모집을 만드세요. 시간은 `YYYY-MM-DD HH:MM` 한국 시간으로 입력합니다.\n"
            "참가하기를 누르면 참가하고, 만석이면 대기열에 들어갑니다. 빈자리는 대기 순서대로 충원됩니다.\n"
            "모집장도 참가하기 버튼으로 게임 참가 여부를 정합니다.\n"
            "관리 버튼에서 내용·인원·시간·참가자·부모집장·팀·통화방·알림·진행 상태를 변경합니다.\n"
            "팀 편성은 선택 기능입니다. 맞밸 그룹 구성원은 서로 다른 팀에 배치됩니다.\n"
            "준비 확인이 켜지면 참가자는 자신의 준비 버튼을 누르세요.\n"
            "`/목록` 활성 모집 · `/내모집` 내 모집 · `/알림` 게임 알림 구독\n"
            "`/설정` 서버 설정 · `/게임관리` 게임·역할 · `/채널관리` 채널 · `/모집관리` 서버 모집 관리\n"
            "모집이 꽉 차도 자동 시작하지 않습니다. 관리자가 시작·종료를 결정합니다.",
        )


async def listing(i, *, mine=False, moderate=False, page=0):
    if not i.response.is_done():
        await i.response.defer(ephemeral=True, thinking=True)
    uid = str(i.user.id)
    parties = await asyncio.to_thread(i.client.service.list, str(i.guild_id), active=not mine)
    if mine:
        parties = [p for p in parties if uid == p.leader or uid in p.participants + p.waiting + p.deputies]
    visible = []
    for p in parties:
        channel = i.guild.get_channel(int(p.channel_id))
        if channel and channel.permissions_for(i.user).view_channel:
            visible.append(p)
    parties = sorted(visible, key=lambda p: p.created_at, reverse=True)
    page_count = max(1, (len(parties) + 4) // 5)
    page = min(max(page, 0), page_count - 1)
    shown = parties[page * 5 : (page + 1) * 5]
    view = Menu(i)
    lines = []
    for p in shown:
        lines.append(
            f"**{discord.utils.escape_markdown(p.title)}** · {discord.utils.escape_markdown(p.game)}\n"
            f"{p.status} · {len(p.participants)}/{p.capacity}명 · {stamp(p.starts_at)}\n{jump(p) or '게시 대기'}"
        )
    manageable = []
    s = await asyncio.to_thread(i.client.service.settings, str(i.guild_id))
    for p in shown:
        a = actor(i)
        if a.id == p.leader or a.id in p.deputies or i.client.service.is_manager(a, s):
            manageable.append(p)
    if manageable:

        async def selected(j, party_id):
            await open_party_menu(j, party_id)

        view.select([(p.id, p.title[:95]) for p in manageable], selected, "모집 관리")
    if page:

        async def previous(j):
            await listing(j, mine=mine, moderate=moderate, page=page - 1)

        view.button("이전", previous)
    if page + 1 < page_count:

        async def following(j):
            await listing(j, mine=mine, moderate=moderate, page=page + 1)

        view.button("다음", following)
    # 링크와 100자 제목 10개도 2000자를 넘을 수 있어 Embed description을 사용한다.
    result = discord.Embed(
        title="내 모집" if mine else "현재 모집",
        description="\n\n".join(lines) or "해당하는 모집이 없습니다.",
    )
    result.set_footer(text=f"{page + 1}/{page_count}쪽")
    await reply(i, embed=result, view=view)


async def games_list(i, page=0):
    rows = await asyncio.to_thread(i.client.service.game_list, str(i.guild_id))
    view = Menu(i, admin=True)
    if page:

        async def previous(j):
            await games_list(j, page - 1)

        view.button("이전", previous)
    if (page + 1) * 10 < len(rows):

        async def following(j):
            await games_list(j, page + 1)

        view.button("다음", following)
    text = "\n".join(
        discord.utils.escape_markdown(row["name"])
        + (f" · <@&{row['role_id']}>" if row["role_id"] else " · 역할 없음")
        for row in rows[page * 10 : (page + 1) * 10]
    )
    await reply(i, text or "등록된 게임이 없습니다.", view=view)
