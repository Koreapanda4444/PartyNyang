from __future__ import annotations

import asyncio

import discord
from discord import app_commands
from discord.ext import commands

from .domain import VoiceConflict, parse_time, require
from .interactions import actor, report_error
from .menus import open_party_menu
from .reminder_menu import safe_subscription_role
from .settings_menu import channels_menu, settings_menu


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
        participate="모집장참가",
    )
    @app_commands.describe(
        starts="한국 시간: 내일 오후 9시, 23:30, 30분 뒤, YYYY-MM-DD HH:MM",
        closes="한국 시간: 내일 오후 9시, 23:30, 30분 뒤, YYYY-MM-DD HH:MM",
        interval="분 단위, 최소 5분. 생략하면 서버 기본값",
        participate="모집장이 게임에 자동 참가합니다. 운영만 할 경우 해제하세요.",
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
        participate: bool = True,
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
        now = self.bot.service.clock()
        options = {"description": description}
        if starts:
            options["starts_at"] = parse_time(starts, now=now)
        if closes:
            options["closes_at"] = parse_time(closes, now=now)
        options["immediate_start"] = bool(starts and starts.strip() == "지금")
        options["immediate_close"] = bool(closes and closes.strip() == "지금")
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
        if role:
            options["mention_role"] = str(role.id)

        async def create_for(interaction, *, shared=False):
            if shared:
                from .voice import get_voice

                channel = await get_voice(interaction, options["voice"]["common"])
                require(
                    channel.permissions_for(interaction.user).view_channel
                    and channel.permissions_for(interaction.user).connect,
                    "통화방 접근 권한이 변경되었습니다.",
                )
            p = await asyncio.to_thread(
                self.bot.service.create,
                actor(interaction),
                channel_id,
                game,
                title,
                capacity,
                request_id=str(i.id),
                host_join=participate,
                allow_shared_voice=shared,
                **options,
            )
            await self.bot.presenter.refresh(p.id)
            p = await asyncio.to_thread(self.bot.service.get, p.id)
            require(
                p.message_id is not None, "모집은 저장했지만 게시하지 못했습니다. 채널 권한을 확인하세요."
            )
            return p

        try:
            await create_for(i)
        except VoiceConflict as conflict:
            from .panels import acknowledge, session
            from .ui import confirm_task
            from .voice import voice_warning

            options["voice"] = {"common": conflict.channel_id}

            async def confirm_creation(j):
                await acknowledge(j)
                await create_for(j, shared=True)
                await session(j).close(j)

            await confirm_task(i, voice_warning(i, conflict), confirm_creation)
            return
        await i.delete_original_response()

    @app_commands.command(name="목록", description="현재 서버의 활성 모집을 확인합니다.")
    @app_commands.guild_only()
    async def active(self, i: discord.Interaction):
        from .catalog import public_list

        await public_list(i)

    @app_commands.command(
        name="팀편성", description="음성 채널·사용자 선택으로 랜덤 또는 맞밸 팀을 편성합니다."
    )
    @app_commands.guild_only()
    async def teams(self, i: discord.Interaction):
        from .formation_menu import open_formation

        await open_formation(i)

    @app_commands.command(name="내모집", description="내 모집과 참가·대기 현황을 확인합니다.")
    @app_commands.guild_only()
    async def mine(self, i: discord.Interaction):
        from .catalog import browse

        await browse(i, kind="mine")

    @app_commands.command(name="알림", description="게임별 알림 구독을 관리합니다.")
    @app_commands.guild_only()
    @app_commands.rename(game="게임", subscribe="구독")
    @app_commands.autocomplete(game=games_autocomplete)
    async def subscribe(self, i: discord.Interaction, game: str | None = None, subscribe: bool | None = None):
        from .catalog import change_subscription, subscriptions

        if game is not None and subscribe is not None:
            await change_subscription(i, game, subscribe)
        await subscriptions(i, game)

    @app_commands.command(name="설정", description="서버별 모집·알림·권한을 설정합니다.")
    @app_commands.guild_only()
    @app_commands.default_permissions(administrator=True)
    async def settings(self, i: discord.Interaction):
        require(actor(i).admin, "서버 관리자만 사용할 수 있습니다.")
        await settings_menu(i)

    @app_commands.command(name="게임관리", description="게임과 알림 역할을 한 패널에서 관리합니다.")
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
        from .catalog import games_panel

        require(actor(i).admin, "서버 관리자만 사용할 수 있습니다.")
        if action != "list":
            from .panels import acknowledge

            await acknowledge(i)
            require(game is not None, "게임 이름을 입력하세요.")
            require(action != "rename" or bool(new_name), "새 이름을 입력하세요.")
            if role:
                safe_subscription_role(role, i.guild.me)
            role_id = str(role.id) if role else None
            if action == "rename" and role is None:
                rows = await asyncio.to_thread(self.bot.service.game_list, str(i.guild_id))
                row = next((r for r in rows if r["name"] == game), None)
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
        await games_panel(i, new_name if action == "rename" else game)

    @app_commands.command(name="채널관리", description="모집·알림·통화방 채널을 설정합니다.")
    @app_commands.guild_only()
    @app_commands.default_permissions(administrator=True)
    async def channels(self, i: discord.Interaction):
        require(actor(i).admin, "서버 관리자만 사용할 수 있습니다.")
        await channels_menu(i)

    @app_commands.command(name="모집관리", description="서버의 활성 모집을 관리합니다.")
    @app_commands.guild_only()
    @app_commands.rename(party_id="모집아이디")
    async def moderation(self, i: discord.Interaction, party_id: str | None = None):
        from .catalog import browse

        a = actor(i)
        settings = await asyncio.to_thread(self.bot.service.settings, a.guild_id)
        require(self.bot.service.is_manager(a, settings), "서버 관리자 또는 관리 역할이 필요합니다.")
        if party_id:
            await open_party_menu(i, party_id)
        else:
            await browse(i, kind="moderate")

    @app_commands.command(name="도움말", description="파티냥 사용 방법을 확인합니다.")
    @app_commands.guild_only()
    async def help(self, i: discord.Interaction):
        from .catalog import public_help

        await public_help(i)
