from __future__ import annotations

import asyncio

from .domain import default_voice_map, require
from .interactions import actor, reply
from .panels import acknowledge, screen
from .ui import Form, Menu, channel_selector, confirm_task, role_pick


async def configure(i, patch, *, expected=None):
    if not i.response.is_done():
        await acknowledge(i)
    await asyncio.to_thread(i.client.service.configure, actor(i), patch, expected=expected)
    await reply(i, "서버 설정을 변경했습니다.")


@screen("서버 설정")
async def settings_menu(i, tab="base"):
    require(actor(i).admin, "서버 관리자만 사용할 수 있습니다.")
    s = await asyncio.to_thread(i.client.service.settings, str(i.guild_id))
    view = Menu(i, admin=True)

    async def changed(j, value):
        await settings_menu(j, value)

    view.tabs(
        [("base", "기본 설정"), ("permissions", "권한"), ("recruitment", "모집"), ("notifications", "알림")],
        tab,
        changed,
    )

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
                    ("bump_cooldown", "끌어올리기 대기시간 (초, 1~86400)", 5),
                    ("before_start_minutes", "게임 시작 몇 분 전 알림", 5),
                ]
            )

            async def submit(k, values):
                await configure(
                    k,
                    {key: int(value) for key, value in values.items()},
                    expected={key: s[key] for key in values},
                )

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

    options = {
        "base": [],
        "permissions": [
            ("creator_roles", "모집 생성 가능 역할"),
            ("manager_roles", "서버 전체 모집 관리 역할"),
        ],
        "recruitment": [
            ("limits", "모집 인원·생성 제한·자동 마감"),
            ("reminder_enabled", "기본 주기적 모집 알림 전환"),
        ],
        "notifications": [
            ("notification", "알림 간격·대기시간·시작 전 알림"),
            ("delete_previous", "이전 알림 자동 삭제 전환"),
            ("repeat_mentions", "반복 역할 멘션 전환"),
            ("events", "이벤트별 알림"),
        ],
    }[tab]
    if options:
        view.select(options, selected)
    else:

        async def channels(j):
            await channels_menu(j)

        view.button("채널 설정", channels)

    def roles(values, fallback):
        return " · ".join(f"<@&{r}>" for r in values) or fallback

    if tab == "permissions":
        text = f"## 모집 생성\n{roles(s['creator_roles'], '모든 서버 멤버')}\n\n## 서버 전체 모집 관리\n{roles(s['manager_roles'], '서버 관리자만')}"
    else:
        text = (
            f"## 모집 기본값\n최대 {s['max_capacity']}명 · 사용자별 활성 모집 {s['concurrent_limit']}개\n"
            f"자동 마감 {s['auto_close_minutes']}분 (0: 해제)\n\n## 알림 기본값\n"
            f"기본 {s['reminder_minutes']}분 / 최소 {s['min_reminder_minutes']}분\n"
            f"즉시 알림 대기 {s['instant_cooldown']}초 · 시작 {s['before_start_minutes']}분 전 알림\n"
            f"끌어올리기 대기 {s['bump_cooldown']}초 (모집별 공유)\n"
            f"주기적 알림 {'켜짐' if s['reminder_enabled'] else '꺼짐'} · 이전 알림 삭제 {'켜짐' if s['delete_previous'] else '꺼짐'}\n"
            f"반복 역할 멘션 {'켜짐' if s['repeat_mentions'] else '꺼짐'}"
        )
    await reply(i, text, view=view)


@screen("채널 관리")
async def channels_menu(i, tab="recruitment_channel", slot="common", page=0):
    require(actor(i).admin, "서버 관리자만 사용할 수 있습니다.")
    s = await asyncio.to_thread(i.client.service.settings, str(i.guild_id))
    view = Menu(i, admin=True)

    async def changed(j, value):
        await channels_menu(j, value)

    labels = [
        ("recruitment_channel", "모집 채널"),
        ("notification_channel", "알림 채널"),
        ("voice_channels", "통화방"),
        ("default_voice", "기본 통화방"),
    ]
    view.tabs(labels, tab, changed)
    if tab == "default_voice":
        options = [("common", "공용 대기실")] + [(str(n), f"{n + 1}팀 통화방") for n in range(25)]
        page = min(max(page, 0), 1)
        view.select(
            options[page * 25 : (page + 1) * 25],
            lambda j, value: channels_menu(j, tab, value, page),
            "설정할 기본 통화방",
        )

        async def assign(j, channels, shared=False):
            from .formation_voice import selected_channel

            fresh = await asyncio.to_thread(j.client.service.settings, str(j.guild_id))
            rooms = default_voice_map(fresh)
            channel = channels[0] if channels else None
            if channel:
                await selected_channel(j, channel)
                require(
                    not fresh["voice_channels"] or channel in fresh["voice_channels"],
                    "허용된 통화방을 선택하세요.",
                )
                if not shared and any(k != slot and v == channel for k, v in rooms.items()):
                    return await confirm_task(
                        j,
                        "다른 기본 통화방과 같은 채널입니다. 중복 지정할까요?",
                        lambda k: assign(k, channels, True),
                    )
                rooms[slot] = channel
            else:
                rooms.pop(slot, None)
            patch = dict(default_voice=rooms.pop("common", None), default_team_voice=rooms)
            await configure(j, patch, expected={key: fresh[key] for key in patch})

        view.add_item(channel_selector(dict(options)[slot] + " 선택 · 비우면 해제", assign, minimum=0))
        view.button(
            "다음 통화방" if page == 0 else "이전 통화방", lambda j: channels_menu(j, tab, slot, 1 - page)
        )
        rooms = default_voice_map(s)
        body = "\n".join(
            f"**{label}** " + (f"<#{rooms[key]}>" if key in rooms else "미지정")
            for key, label in options[page * 25 : (page + 1) * 25]
        )
        await reply(i, body + "\n\n새 모집·편성에 적용합니다. 진행 중인 설정은 유지합니다.", view=view)
        return

    async def chosen(j, channels):
        patch = {tab: channels if tab == "voice_channels" else (channels[0] if channels else None)}
        fresh = await asyncio.to_thread(j.client.service.settings, str(j.guild_id))
        if tab == "voice_channels" and channels and fresh["default_voice"] not in channels:
            patch["default_voice"] = None
        if tab == "voice_channels" and channels:
            patch["default_team_voice"] = {
                k: v for k, v in fresh["default_team_voice"].items() if v in channels
            }
        if tab == "default_voice" and channels:
            require(
                not fresh["voice_channels"] or channels[0] in fresh["voice_channels"],
                "허용된 통화방을 선택하세요.",
            )
        await configure(j, patch)

    view.add_item(
        channel_selector(
            "채널 선택 (비우면 기본값)",
            chosen,
            voice=tab in {"voice_channels", "default_voice"},
            maximum=25 if tab == "voice_channels" else 1,
            minimum=0,
        )
    )
    value = s[tab]
    text = (
        (" · ".join(f"<#{v}>" for v in value) or "모든 음성 채널")
        if tab == "voice_channels"
        else (f"<#{value}>" if value else "지정 안 함")
    )
    await reply(i, "## 현재 설정\n" + text + "\n아래에서 채널을 선택하면 바로 저장됩니다.", view=view)
