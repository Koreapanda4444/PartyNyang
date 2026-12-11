"""소유자와 현재 권한을 매번 재검증하는 짧은 ephemeral 메뉴."""

from __future__ import annotations

import asyncio

import discord

from .domain import require
from .interactions import actor, perform, reply, report_error


class Menu(discord.ui.View):
    def __init__(self, interaction, party_id=None, *, admin=False, timeout=600):
        super().__init__(timeout=timeout)
        self.owner = interaction.user.id
        self.party_id, self.admin = party_id, admin

    async def interaction_check(self, interaction):
        try:
            require(interaction.user.id == self.owner, "이 메뉴를 연 사용자만 조작할 수 있습니다.")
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
        super().__init__(title=title, timeout=600)
        self.owner, self.submit = interaction.user.id, callback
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
        require(interaction.user.id == self.owner, "이 입력 창을 연 사용자만 제출할 수 있습니다.")
        await self.submit(interaction, {k: str(v).strip() for k, v in self.inputs.items()})

    async def on_error(self, interaction, error):
        await report_error(interaction, error)


async def confirm(interaction, p, action, label, **args):
    view = Menu(interaction, p.id)

    async def yes(i):
        await perform(i, p.id, action, expected_revision=p.revision, **args)
        for item in view.children:
            item.disabled = True
        if i.message:
            await i.message.edit(view=view)
        await reply(i, "반영했습니다.")

    async def no(i):
        await i.response.edit_message(content="작업을 취소했습니다.", view=None)

    view.button("확인", yes, style=discord.ButtonStyle.danger)
    view.button("돌아가기", no)
    await reply(interaction, label, view=view)


async def user_pick(interaction, p, title, callback, minimum=1, maximum=1):
    view = Menu(interaction, p.id)
    item = discord.ui.UserSelect(placeholder=title, min_values=minimum, max_values=maximum)

    async def chosen(i):
        users = [str(u.id) for u in item.values]
        # Discord가 반환한 현재 서버의 멤버 데이터로 확인하여 모달 응답을 지연시키지 않는다.
        for user in users:
            member = next(u for u in item.values if str(u.id) == user)
            require(
                isinstance(member, discord.Member) and member.guild.id == i.guild.id,
                "서버 멤버를 선택하세요.",
            )
            require(not member.bot, "봇은 게임 참가자로 지정할 수 없습니다.")
        await callback(i, users)

    item.callback = chosen
    view.add_item(item)
    await reply(interaction, title, view=view)


async def channel_pick(interaction, p, title, callback, *, voice=True, maximum=1, admin=False, minimum=1):
    view = Menu(interaction, p.id if p else None, admin=admin)
    item = discord.ui.ChannelSelect(
        placeholder=title,
        min_values=minimum,
        max_values=maximum,
        channel_types=[discord.ChannelType.voice] if voice else [discord.ChannelType.text],
    )

    async def chosen(i):
        await i.response.defer(ephemeral=True, thinking=True)
        channels = []
        for value in item.values:
            channel = i.guild.get_channel(value.id) or await i.guild.fetch_channel(value.id)
            require(channel.guild.id == i.guild.id, "같은 서버의 채널만 선택하세요.")
            require(channel.permissions_for(i.user).view_channel, "접근할 수 없는 채널입니다.")
            perms = channel.permissions_for(i.guild.me)
            require(
                perms.view_channel
                and (perms.connect if voice else perms.send_messages and perms.embed_links),
                "봇의 채널 접근·연결·메시지 권한을 확인하세요.",
            )
            channels.append(str(channel.id))
        await callback(i, channels)

    item.callback = chosen
    view.add_item(item)
    await reply(interaction, title, view=view)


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
