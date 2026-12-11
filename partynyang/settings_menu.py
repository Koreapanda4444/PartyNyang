from __future__ import annotations

import asyncio

from .interactions import actor, reply
from .panels import screen
from .ui import Form, Menu, channel_pick, role_pick


async def configure(i, patch):
    if not i.response.is_done():
        await i.response.defer(ephemeral=True, thinking=True)
    await asyncio.to_thread(i.client.service.configure, actor(i), patch)
    await reply(i, "서버 설정을 변경했습니다.")


@screen("서버 설정")
async def settings_menu(i):
    s = await asyncio.to_thread(i.client.service.settings, str(i.guild_id))
    view = Menu(i, admin=True)

    async def selected(j, action):
        if action in {"limits", "notification"}:
            fields = (
                [
                    ("max_capacity", "최대 모집 인원", 3),
                    ("concurrent_limit", "사용자별 동시 모집 제한", 3),
                    ("auto_close_minutes", "자동 마감 (분, 0이면 사용 안 함)", 6),
                ]
                if action == "limits"
                else [
                    ("reminder_minutes", "기본 알림 간격 (분)", 5),
                    ("min_reminder_minutes", "최소 알림 간격 (분, 최소 5)", 5),
                    ("instant_cooldown", "즉시 알림 대기시간 (초, 최소 60)", 5),
                    ("before_start_minutes", "게임 시작 몇 분 전 알림", 5),
                ]
            )

            async def submit(k, values):
                await configure(k, {key: int(value) for key, value in values.items()})

            await j.response.send_modal(
                Form(
                    j,
                    "서버 모집·알림 설정",
                    [(key, label, s[key], True, length) for key, label, length in fields],
                    submit,
                )
            )
        elif action in {"creator_roles", "manager_roles"}:

            async def chosen(k, roles):
                await configure(k, {action: roles})

            await role_pick(j, "지정할 역할 (비우면 제한 해제)", chosen)
        elif action == "events":
            from .reminder_menu import event_menu

            await event_menu(j)
        else:
            fresh = await asyncio.to_thread(j.client.service.settings, str(j.guild_id))
            await configure(j, {action: not fresh[action]})

    view.select(
        [
            ("limits", "모집 인원·생성 제한·자동 마감"),
            ("notification", "기본·최소 알림 간격 및 시작 전 알림"),
            ("creator_roles", "모집 생성 가능 역할"),
            ("manager_roles", "서버 전체 모집 관리 역할"),
            ("reminder_enabled", "신규 모집의 기본 주기적 알림 전환"),
            ("delete_previous", "기본 이전 알림 자동 삭제 전환"),
            ("repeat_mentions", "기본 반복 역할 멘션 전환"),
            ("events", "이벤트별 알림"),
        ],
        selected,
    )
    text = (
        f"최대 인원 {s['max_capacity']}명 · 사용자별 활성 모집 {s['concurrent_limit']}개\n"
        f"자동 마감 {s['auto_close_minutes']}분 (0: 해제)\n"
        f"알림 기본 {s['reminder_minutes']}분 / 최소 {s['min_reminder_minutes']}분\n"
        f"즉시 알림 대기 {s['instant_cooldown']}초 · 시작 {s['before_start_minutes']}분 전 알림\n"
        f"주기적 알림 기본 {'켜짐' if s['reminder_enabled'] else '꺼짐'} · 이전 알림 삭제 {'켜짐' if s['delete_previous'] else '꺼짐'}\n"
        f"반복 역할 멘션 {'켜짐' if s['repeat_mentions'] else '꺼짐'}"
    )
    await reply(i, text, view=view)


@screen("채널 관리")
async def channels_menu(i):
    s = await asyncio.to_thread(i.client.service.settings, str(i.guild_id))
    view = Menu(i, admin=True)

    async def selected(j, action):
        async def chosen(k, channels):
            patch = {action: channels if action == "voice_channels" else (channels[0] if channels else None)}
            fresh = await asyncio.to_thread(k.client.service.settings, str(k.guild_id))
            if action == "voice_channels" and channels and fresh["default_voice"] not in channels:
                patch["default_voice"] = None
            if action == "default_voice" and channels:
                from .domain import require

                require(
                    not fresh["voice_channels"] or channels[0] in fresh["voice_channels"],
                    "허용한 음성 채널을 선택하세요.",
                )
            await configure(k, patch)

        await channel_pick(
            j,
            None,
            "채널 선택 (비우면 기본값)",
            chosen,
            voice=action in {"voice_channels", "default_voice"},
            maximum=25 if action == "voice_channels" else 1,
            admin=True,
            minimum=0,
        )

    view.select(
        [
            ("recruitment_channel", "모집 게시 채널"),
            ("notification_channel", "기본 알림 채널"),
            ("voice_channels", "사용 가능한 음성 채널"),
            ("default_voice", "기본 공용 통화방"),
        ],
        selected,
    )

    def channel(value):
        return f"<#{value}>" if value else "지정 안 함"

    await reply(
        i,
        f"모집 채널: {channel(s['recruitment_channel'])}\n알림 채널: {channel(s['notification_channel'])}\n"
        f"기본 통화방: {channel(s['default_voice'])}\n허용 통화방: "
        + (", ".join(f"<#{v}>" for v in s["voice_channels"]) or "모든 음성 채널"),
        view=view,
    )
