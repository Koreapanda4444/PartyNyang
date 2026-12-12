from __future__ import annotations

import asyncio

import discord

from .domain import EVENTS, require
from .interactions import bump, perform, reply
from .menus import current, management_tabs
from .panels import acknowledge, screen
from .ui import Form, Menu, channel_pick

EVENT_NAMES = dict(
    zip(
        EVENTS,
        [
            "모집 생성",
            "모집 완료",
            "인원 변경",
            "시작 시간 변경",
            "대기열 충원",
            "시작 임박",
            "팀 확정",
            "전체 준비",
            "모집 취소",
        ],
    )
)


def safe_subscription_role(role, me):
    require(
        not role.is_default() and not role.managed and role < me.top_role,
        "봇이 부여할 수 있는 일반 역할을 선택하세요.",
    )
    dangerous = {
        "administrator",
        "ban_members",
        "kick_members",
        "moderate_members",
        "mention_everyone",
        "move_members",
        "mute_members",
        "deafen_members",
        "view_audit_log",
        "pin_messages",
        "bypass_slowmode",
    }

    def privileged(permissions):
        return any(value and (name.startswith("manage_") or name in dangerous) for name, value in permissions)

    require(not privileged(role.permissions), "관리 권한이 있는 역할은 알림 구독 역할로 사용할 수 없습니다.")
    for channel in role.guild.channels:
        allow, _ = channel.overwrites_for(role).pair()
        require(not privileged(allow), "채널 관리 권한을 부여하는 역할은 알림 구독에 사용할 수 없습니다.")


@screen("알림 관리")
async def reminder_menu(i, p):
    view = Menu(i, p.id)
    management_tabs(view, p, "reminders")

    async def mode_changed(j, mode):
        await perform(
            j,
            p.id,
            "reminder",
            reminder_enabled=mode != "off",
            **({"reminder_mode": mode} if mode != "off" else {}),
        )
        await reply(j, "자동 알림 방식을 변경했습니다.")

    view.select(
        [
            ("off", "사용 안 함"),
            ("reminder", "간단한 리마인더 전송"),
            ("bump", "전체 모집 메시지 끌어올리기"),
        ],
        mode_changed,
        "자동 알림 방식",
    )

    async def selected(j, action):
        latest = await current(j, p.id)
        if action == "interval":
            await interval_menu(j, latest)
        elif action == "channel":

            async def chosen(k, channels):
                await perform(k, p.id, "reminder", reminder_channel=channels[0] if channels else p.channel_id)
                await reply(k, "알림 채널을 변경했습니다.")

            await channel_pick(j, latest, "알림 채널 (비우면 원본 모집 채널)", chosen, voice=False, minimum=0)
        elif action == "auto_role":
            await perform(j, p.id, "reminder", mention_role_source="auto")
            await reply(j, "게임에 등록된 기본 알림 역할을 사용합니다.")
        elif action == "role":
            rv = Menu(j, p.id)
            item = discord.ui.RoleSelect(
                placeholder="알림 역할 (비우면 멘션 안 함)", min_values=0, max_values=1
            )

            async def chosen(k):
                role = item.values[0] if item.values else None
                require(
                    role is None or not role.is_default(), "@everyone은 알림 대상으로 사용할 수 없습니다."
                )
                await perform(k, p.id, "reminder", mention_role=str(role.id) if role else None)
                await reply(k, "알림 대상을 변경했습니다.")

            item.callback = chosen
            rv.add_item(item)
            await reply(j, "역할 멘션은 모집 생성 및 반복 멘션을 켠 리마인더에 적용됩니다.", view=rv)
        elif action == "events":
            await event_menu(j, p=latest)
        else:
            field = {"toggle": "reminder_enabled", "delete": "delete_previous", "mention": "repeat_mentions"}[
                action
            ]
            await perform(j, p.id, "reminder", **{field: not getattr(latest, field)})
            await reply(j, "알림 설정을 변경했습니다.")

    view.select(
        [
            ("toggle", "주기적 알림 켜기 / 끄기"),
            ("interval", "알림 간격"),
            ("channel", "알림 채널"),
            ("role", "알림 대상 역할"),
            ("auto_role", "게임 기본 알림 역할 사용"),
            ("delete", "이전 리마인더 자동 삭제 전환"),
            ("mention", "반복 역할 멘션 전환"),
            ("events", "이벤트별 알림"),
        ],
        selected,
    )
    role = await asyncio.to_thread(i.client.service.effective_role, p)

    async def instant(j):
        await perform(j, p.id, "instant")
        await reply(j, "즉시 알림을 예약했습니다.")

    view.button("즉시 알림", instant)
    view.button("즉시 끌어올리기", lambda j: bump(j, p.id))
    source = {"auto": "게임 기본 역할", "custom": "직접 지정", "legacy": "기존 설정"}[p.mention_role_source]
    role_text = f"<@&{role}>" if role else "멘션 안 함"
    mode_text = (
        "사용 안 함"
        if not p.reminder_enabled
        else {"reminder": "간단한 리마인더", "bump": "전체 모집 끌어올리기"}[p.reminder_mode]
    )
    await reply(
        i,
        f"알림 대상: {role_text} · {source}\n"
        f"## 자동 알림: {mode_text}\n간격 {p.reminder_minutes}분\n"
        f"이전 리마인더 삭제 {'켜짐' if p.delete_previous else '꺼짐'} · 반복 역할 멘션 {'켜짐' if p.repeat_mentions else '꺼짐'}\n"
        "끌어올리기는 원본 모집 채널에 게시하며 별도 리마인더를 보내지 않습니다."
        + ("\n이전 끌어올리기 작업을 복구·정리 중입니다." if p.bump_job else ""),
        view=view,
    )


@screen("알림 간격")
async def interval_menu(i, p):
    view = Menu(i, p.id)

    async def selected(j, value):
        if value == "custom":

            async def submit(k, fields):
                await perform(
                    k, p.id, "reminder", reminder_minutes=int(fields["minutes"]), reminder_enabled=True
                )
                await reply(k, "알림 간격을 변경하고 활성화했습니다.")

            await j.response.send_modal(
                Form(
                    j,
                    "알림 간격",
                    [("minutes", "알림 간격 (분, 최소 5분)", p.reminder_minutes, True, 5)],
                    submit,
                )
            )
        else:
            await perform(j, p.id, "reminder", reminder_minutes=int(value), reminder_enabled=True)
            await reply(j, "알림 간격을 변경하고 활성화했습니다.")

    view.select([(str(v), f"{v}분") for v in [5, 10, 15, 30, 60]] + [("custom", "직접 지정")], selected)
    await reply(i, "서버에서 지정한 최소 간격 이상으로 선택하세요.", view=view)


@screen("이벤트 알림")
async def event_menu(i, p=None):
    from .interactions import actor

    service = i.client.service
    settings = await asyncio.to_thread(service.settings, str(i.guild_id))
    view = Menu(i, p.id if p else None, admin=p is None)
    values = p.events if p else settings["events"]

    async def selected(j, event):
        if p:
            latest = await current(j, p.id)
            events = dict(latest.events)
            events[event] = not events.get(event, True)
            await perform(j, p.id, "reminder", events=events, expected_revision=latest.revision)
        else:
            await acknowledge(j)
            fresh = await asyncio.to_thread(service.settings, str(j.guild_id))
            previous = dict(fresh["events"])
            events = dict(previous)
            events[event] = not events.get(event, True)
            await asyncio.to_thread(
                service.configure, actor(j), {"events": events}, expected={"events": previous}
            )
        await reply(j, "이벤트 알림을 변경했습니다.")

    view.select(
        [
            (event, f"{EVENT_NAMES[event]}: {'켜짐' if values.get(event, True) else '꺼짐'}")
            for event in EVENTS
        ],
        selected,
    )
    await reply(
        i,
        "변경할 이벤트를 선택하세요. 서버에서 비활성화한 알림은 모집에서 켜도 전송하지 않습니다.",
        view=view,
    )
