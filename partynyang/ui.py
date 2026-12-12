from __future__ import annotations

import asyncio
import time

import discord

from .components import Card
from .domain import require
from .interactions import actor, perform, reply, report_error
from .panels import acknowledge, extras, screen, session, store


class Menu(Card):
    def __init__(self, interaction, party_id=None, *, admin=False, timeout=600):
        super().__init__(timeout=timeout)
        self.owner = interaction.user.id
        self.party_id, self.admin = party_id, admin
        self.panel = session(interaction) or store(interaction.client).acquire(
            interaction, "party:" + party_id if party_id else "menu"
        )
        extras(interaction)["panel"] = self.panel
        self.panel.sequence += 1
        self.generation = self.panel.sequence
        self.widgets = []
        self.tab_rows = []
        self.counter = 0
        self.navigation = None
        self.close_id = None

    def identify(self, item):
        items = item.children if isinstance(item, discord.ui.ActionRow) else [item]
        for child in items:
            if hasattr(child, "custom_id") and not (isinstance(child, discord.ui.Button) and child.url):
                child.custom_id = f"pn:panel:{self.panel.id}:{self.generation}:{self.counter}"
                self.counter += 1
                original = child.callback

                async def guarded(i, callback=original):
                    async with self.panel.action_lock:
                        if not await self.interaction_check(i):
                            return
                        await callback(i)

                child.callback = guarded
        return item

    def add_item(self, item):
        self.widgets.append(self.identify(item))
        return self

    def tabs(self, options, selected, callback):
        for start in range(0, len(options), 3):
            buttons = []
            for value, label in options[start : start + 3]:
                item = discord.ui.Button(
                    label=label,
                    style=discord.ButtonStyle.primary if value == selected else discord.ButtonStyle.secondary,
                )

                async def clicked(i, value=value):
                    await callback(i, value)

                item.callback = clicked
                buttons.append(item)
            self.tab_rows.append(self.identify(discord.ui.ActionRow(*buttons)))

    def compose(self, content, notice=""):
        self.box.clear_items()
        title = self.panel.current.title if self.panel.current else "파티냥"
        self.text("# " + title, limit=150)
        self.controls(*self.tab_rows)
        if notice:
            self.text("**" + notice + "**", limit=500)
        self.text(content or "", limit=3000)
        self.controls(*self.widgets)
        if self.navigation is None:
            self.navigation = []

            async def back(i):
                self.panel.notice = ""
                if self.panel.history:
                    target = self.panel.history.pop()
                    self.panel.current = None
                    await target.run(i)
                else:
                    await self.panel.refresh(i)

            async def home(i):
                self.panel.notice = ""
                self.panel.history.clear()
                await self.panel.home.run(i)

            async def refresh(i):
                self.panel.notice = ""
                await self.panel.refresh(i)

            for label, callback in [
                ("뒤로", back),
                ("홈", home),
                ("새로고침", refresh),
                ("닫기", self.panel.close),
            ]:
                item = discord.ui.Button(label=label, style=discord.ButtonStyle.secondary)
                item.callback = callback
                self.identify(item)
                self.navigation.append(item)
            self.close_id = self.navigation[-1].custom_id
        self.controls(discord.ui.ActionRow(*self.navigation))
        return self

    async def interaction_check(self, interaction):
        try:
            if extras(interaction).get("panel_expired_handled"):
                return False
            require(
                interaction.user.id == self.owner and str(interaction.guild_id) == self.panel.guild_id,
                "이 패널을 연 서버와 사용자만 조작할 수 있습니다.",
            )
            require(
                not self.panel.closed
                and time.monotonic() - self.panel.touched < 600
                and (self.panel.view is None or self.panel.view is self),
                "화면이 변경되거나 만료되었습니다. 패널을 다시 열어 주세요.",
            )
            extras(interaction)["panel"] = self.panel
            if (interaction.data or {}).get("custom_id") == self.close_id:
                return True
            a = actor(interaction)
            if self.admin:
                require(a.admin, "서버 관리자만 사용할 수 있습니다.")
            if self.party_id:
                service = interaction.client.service
                p = await asyncio.to_thread(service.get, self.party_id, a.guild_id)
                s = await asyncio.to_thread(service.settings, a.guild_id)
                service.authorize(p, a, "manage", s)
            return True
        except Exception as exc:
            await report_error(interaction, exc)
            return False

    async def on_timeout(self):
        if self.panel.view is self:
            await self.panel.close()

    async def on_error(self, interaction, error, item):
        await report_error(interaction, error)

    def button(self, label, callback, *, style=discord.ButtonStyle.secondary):
        item = discord.ui.Button(label=label, style=style)
        item.callback = callback
        self.add_item(item)
        return item

    def select(self, options, callback, placeholder="작업 선택"):
        item = discord.ui.Select(
            placeholder=placeholder,
            options=[discord.SelectOption(label=label, value=value) for value, label in options],
        )

        async def chosen(interaction):
            await callback(interaction, item.values[0])

        item.callback = chosen
        self.add_item(item)
        return item


class Form(discord.ui.Modal):
    def __init__(self, interaction, title, fields, callback):
        panel = session(interaction)
        super().__init__(
            title=title,
            timeout=600,
            **({"custom_id": f"pn:modal:{panel.id}:{panel.sequence}"} if panel else {}),
        )
        self.owner, self.submit = interaction.user.id, callback
        self.panel = session(interaction)
        self.generation = self.panel.sequence if self.panel else None
        self.return_frame = self.panel.current if self.panel else None
        if (
            self.panel
            and self.panel.history
            and self.return_frame
            and self.return_frame.callback.__name__ in {"user_pick", "channel_pick", "role_pick"}
        ):
            self.return_frame = self.panel.history[-1]
        self.inputs = {}
        for key, label, default, required, max_length in fields:
            field = discord.ui.TextInput(
                label=label,
                default=str(default if default is not None else ""),
                required=required,
                max_length=max_length,
                style=discord.TextStyle.paragraph if max_length > 200 else discord.TextStyle.short,
            )
            self.inputs[key] = field
            self.add_item(field)

    async def on_submit(self, interaction):
        if self.panel:
            async with self.panel.action_lock:
                require(
                    self.generation == self.panel.sequence and time.monotonic() - self.panel.touched < 600,
                    "입력 창이 만료되거나 화면이 변경되었습니다. 최신 화면에서 다시 여세요.",
                )
                return await self.submit_values(interaction)
        await self.submit_values(interaction)

    async def submit_values(self, interaction):
        if extras(interaction).get("panel_expired_handled"):
            return
        require(interaction.user.id == self.owner, "이 입력 창을 연 사용자만 제출할 수 있습니다.")
        if self.panel:
            require(str(interaction.guild_id) == self.panel.guild_id, "이 패널을 연 서버에서 제출하세요.")
            require(not self.panel.closed, "이 패널은 만료되었습니다. 다시 열어 주세요.")
            extras(interaction)["panel"] = self.panel
            self.panel.current = self.return_frame
        await self.submit(interaction, {k: str(v).strip() for k, v in self.inputs.items()})

    async def on_error(self, interaction, error):
        await report_error(interaction, error)


@screen("확인")
async def confirm(interaction, p, action, label, **args):
    view = Menu(interaction, p.id)

    async def yes(i):
        await perform(i, p.id, action, expected_revision=p.revision, **args)
        if action == "resign" and not actor(i).admin:
            await session(i).close(i)
            return
        if session(i) and session(i).history:
            session(i).current = session(i).history.pop()
        await reply(i, "반영했습니다.")

    async def no(i):
        if session(i) and session(i).history:
            session(i).current = session(i).history.pop()
        await reply(i, "작업을 취소했습니다.")

    view.button(
        "확인", yes, style=discord.ButtonStyle.success if action == "start" else discord.ButtonStyle.danger
    )
    view.button("돌아가기", no)
    await reply(interaction, label, view=view)


@screen("사용자 선택")
async def user_pick(interaction, p, title, callback, minimum=1, maximum=1):
    view = Menu(interaction, p.id)
    item = discord.ui.UserSelect(placeholder=title, min_values=minimum, max_values=maximum)

    async def chosen(i):
        users = [str(u.id) for u in item.values]

        for member in item.values:
            require(
                isinstance(member, discord.Member) and member.guild.id == i.guild.id,
                "서버 멤버를 선택하세요.",
            )
            require(not member.bot, "봇은 게임 참가자로 지정할 수 없습니다.")
        await callback(i, users)

    item.callback = chosen
    view.add_item(item)
    await reply(interaction, title, view=view)


def channel_selector(title, callback, *, voice=True, maximum=1, minimum=1):
    item = discord.ui.ChannelSelect(
        placeholder=title,
        min_values=minimum,
        max_values=maximum,
        channel_types=[discord.ChannelType.voice] if voice else [discord.ChannelType.text],
    )

    async def chosen(i):
        await acknowledge(i)
        channels = []
        for value in item.values:
            channel = i.guild.get_channel(value.id) or await i.guild.fetch_channel(value.id)
            require(
                channel.guild.id == i.guild.id and channel.permissions_for(i.user).view_channel,
                "접근할 수 있는 같은 서버의 채널을 선택하세요.",
            )
            permissions = channel.permissions_for(i.guild.me)
            require(
                permissions.view_channel
                and (permissions.connect if voice else permissions.send_messages and permissions.embed_links),
                "봇의 채널 접근·연결·메시지 권한을 확인하세요.",
            )
            channels.append(str(channel.id))
        await callback(i, channels)

    item.callback = chosen
    return item


@screen("채널 선택")
async def channel_pick(interaction, p, title, callback, *, voice=True, maximum=1, admin=False, minimum=1):
    view = Menu(interaction, p.id if p else None, admin=admin)
    view.add_item(channel_selector(title, callback, voice=voice, maximum=maximum, minimum=minimum))
    await reply(interaction, title, view=view)


@screen("역할 선택")
async def role_pick(interaction, title, callback, *, minimum=0, maximum=25):
    view = Menu(interaction, admin=True)
    item = discord.ui.RoleSelect(placeholder=title, min_values=minimum, max_values=maximum)

    async def chosen(i):
        require(all(not r.is_default() for r in item.values), "@everyone 역할은 지정할 수 없습니다.")
        await callback(i, [str(r.id) for r in item.values])

    item.callback = chosen
    view.add_item(item)
    await reply(interaction, title, view=view)


def ids(text):
    import re

    values = re.findall(r"\d+", text)
    require(len(values) == len(set(values)), "사용자를 중복 지정했습니다.")
    return values


@screen("작업 확인")
async def confirm_task(i, text, callback, *, danger=False):
    panel = session(i)
    target = panel.history[-1] if panel.history else panel.home
    view = Menu(i)

    async def yes(j):
        panel.current = target
        await callback(j)

    async def no(j):
        if target and target.callback.__name__ == "confirm_task" and not panel.history:
            await panel.close(j)
            return
        panel.current = target
        await reply(j, "작업을 취소했습니다.")

    view.button("확인", yes, style=discord.ButtonStyle.danger if danger else discord.ButtonStyle.success)
    view.button("취소", no)
    await reply(i, text, view=view)
