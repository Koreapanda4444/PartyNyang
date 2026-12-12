from __future__ import annotations

import asyncio

import discord

from .components import Card, safe
from .domain import require
from .interactions import actor, reply
from .menus import open_party_menu, roster
from .messages import jump, stamp
from .panels import acknowledge, screen
from .reminder_menu import safe_subscription_role
from .ui import Form, Menu, confirm_task, role_pick

FILTERS = [("all", "전체"), ("open", "모집 중"), ("full", "모집 완료"), ("playing", "게임 진행 중")]
MINE = [("created", "내가 생성"), ("deputy", "부모집장"), ("joined", "참가 중"), ("waiting", "대기 중")]
HELP = [("basic", "기본 사용법"), ("commands", "명령어"), ("teams", "팀 편성"), ("manage", "모집 관리")]
HELP_TEXT = {
    "basic": "`/모집`에서 게임·제목·인원으로 모집하세요. 참가 버튼으로 신청하고 만석이면 대기열에 들어갑니다.\n준비·팀 편성·통화방은 필요한 모집에서 선택적으로 사용합니다.",
    "commands": "**모집·팀** · `/모집` `/목록` `/내모집` `/팀편성`\n**개인 알림** · `/알림`\n**서버 관리** · `/설정` `/게임관리` `/채널관리` `/모집관리`\n**안내** · `/도움말`",
    "teams": "/팀편성 또는 모집 관리의 팀 편성 탭에서 음성 채널·모집·사용자 검색으로 참가자를 선택하세요. 10명은 자동 5대5입니다.\n맞밸 탭에서 두 사람씩 지정하면 서로 다른 팀의 같은 줄에 표시합니다. 확정 후 전체 공개하며, 팀별 음성 채널 생성·이동은 선택 사항입니다.",
    "manage": "원본의 모집 관리 버튼에서 기본 정보·참가자와 권한·팀·통화방·알림·진행을 변경합니다.\n모집장과 부모집장이 운영하며 위임·부모집장 지정·취소·삭제는 모집장 또는 서버 관리자만 가능합니다.\n게임 시작과 종료는 관리자가 결정합니다.",
}


class Portal(discord.ui.DynamicItem[discord.ui.Button], template=r"pn:portal:(?P<kind>list|help)"):
    def __init__(self, kind):
        self.kind = kind
        super().__init__(
            discord.ui.Button(
                label="개인 탐색 열기" if kind == "list" else "자세한 도움말",
                style=discord.ButtonStyle.primary,
                custom_id="pn:portal:" + kind,
            )
        )

    @classmethod
    async def from_custom_id(cls, interaction, item, match):
        return cls(match["kind"])

    async def callback(self, interaction):
        from .interactions import report_error

        try:
            await (browse(interaction) if self.kind == "list" else help_panel(interaction))
        except Exception as error:
            await report_error(interaction, error)


async def visible_parties(i, *, active=True, public=False):
    items = await asyncio.to_thread(i.client.service.list, str(i.guild_id), active=active)
    result = []
    for p in items:
        lookup = getattr(i.guild, "get_channel_or_thread", i.guild.get_channel)
        channel = lookup(int(p.channel_id))
        if channel and channel.permissions_for(i.user).view_channel:
            if public and channel.id != i.channel_id:
                if not channel.permissions_for(i.guild.default_role).view_channel:
                    continue
            result.append(p)
    return sorted(result, key=lambda p: p.created_at, reverse=True)


async def public_list(i):
    if not i.response.is_done():
        await i.response.defer(thinking=True)
    items = await visible_parties(i, public=True)
    card = Card("현재 모집")
    card.text(f"활성 모집 {len(items)}개 · 필터와 상세 탐색은 개인 패널에서 사용할 수 있습니다.")
    for p in items[:5]:
        card.section(
            safe(p.title),
            f"{safe(p.game)} · {p.status}\n**{len(p.participants)}/{p.capacity}명** · 시작 {stamp(p.starts_at)}\n[원본 모집 보기]({jump(p)})"
            if jump(p)
            else f"{p.status} · 게시 대기",
            limit=500,
        )
    if not items:
        card.text("현재 활성 모집이 없습니다. `/모집`으로 새 모집을 만드세요.")
    card.controls(Portal("list"))
    await reply(i, view=card, ephemeral=False)
    message = await i.original_response()
    for p in items[:5]:
        if p.message_id:
            await asyncio.to_thread(
                i.client.service.record_source_link, p.id, str(message.id), str(i.channel_id), p.message_id
            )


async def public_help(i):
    card = Card("파티냥 도움말")
    card.text(HELP_TEXT["basic"])
    card.section("명령어", HELP_TEXT["commands"])
    card.controls(Portal("help"))
    await reply(i, view=card, ephemeral=False)


@screen("모집 탐색")
async def browse(i, *, kind="all", category="all", page=0):
    a = actor(i)
    service = i.client.service
    s = await asyncio.to_thread(service.settings, a.guild_id)
    if kind == "moderate":
        require(service.is_manager(a, s), "서버 관리자 또는 관리 역할이 필요합니다.")
    items = await visible_parties(i, active=kind != "mine")
    if kind == "mine":
        if category == "all":
            category = "created"
        tests = {
            "created": lambda p: p.leader == a.id,
            "deputy": lambda p: a.id in p.deputies,
            "joined": lambda p: a.id in p.participants,
            "waiting": lambda p: a.id in p.waiting,
        }
        items = [p for p in items if tests[category](p)]
    else:
        items = [
            p
            for p in items
            if category == "all"
            or (
                category == "open" and p.phase == "lobby" and p.accepting and len(p.participants) < p.capacity
            )
            or (category == "full" and p.status == "모집 완료")
            or (category == "playing" and p.phase == "playing")
        ]
    pages = max(1, (len(items) + 4) // 5)
    page = max(0, min(page, pages - 1))
    shown = items[page * 5 : (page + 1) * 5]
    view = Menu(i)

    async def filter_changed(j, value):
        await browse(j, kind=kind, category=value)

    view.tabs(MINE if kind == "mine" else FILTERS, category, filter_changed)
    if shown:

        async def selected(j, party_id):
            p = await asyncio.to_thread(service.get, party_id, str(j.guild_id))
            fresh = actor(j)
            settings = await asyncio.to_thread(service.settings, fresh.guild_id)
            if fresh.id == p.leader or fresh.id in p.deputies or service.is_manager(fresh, settings):
                await open_party_menu(j, p.id)
            else:
                await roster(j, p)

        view.select([(p.id, p.title[:95]) for p in shown], selected, "모집 선택")
    if page:

        async def previous(j):
            await browse(j, kind=kind, category=category, page=page - 1)

        view.button("이전 페이지", previous)
    if page + 1 < pages:

        async def following(j):
            await browse(j, kind=kind, category=category, page=page + 1)

        view.button("다음 페이지", following)
    text = "\n\n".join(
        f"## {safe(p.title)}\n{safe(p.game)} · {p.status}\n**{len(p.participants)}/{p.capacity}명** · 남은 자리 {p.capacity - len(p.participants)}명\n시작 {stamp(p.starts_at)}\n"
        + (f"[원본 모집]({jump(p)})" if jump(p) else "게시 대기")
        for p in shown
    )
    await reply(i, (text or "해당하는 모집이 없습니다.") + f"\n\n{page + 1}/{pages}쪽", view=view)


@screen("파티냥 도움말")
async def help_panel(i, tab="basic"):
    view = Menu(i)

    async def changed(j, value):
        await help_panel(j, value)

    view.tabs(HELP, tab, changed)
    await reply(i, HELP_TEXT[tab], view=view)


async def change_subscription(i, game, subscribe):
    await acknowledge(i)
    actor(i)
    rows = await asyncio.to_thread(i.client.service.game_list, str(i.guild_id))
    row = next((g for g in rows if g["name"] == game), None)
    require(row and row["role_id"], "알림 역할이 등록된 게임을 선택하세요.")
    role = i.guild.get_role(int(row["role_id"]))
    require(role is not None, "알림 역할이 삭제되었습니다. 관리자에게 확인하세요.")
    require(i.guild.me.guild_permissions.manage_roles, "봇의 역할 관리 권한이 필요합니다.")
    member = await i.guild.fetch_member(i.user.id)
    if subscribe:
        safe_subscription_role(role, i.guild.me)
        await member.add_roles(role, reason="게임 모집 알림 구독")
    else:
        await member.remove_roles(role, reason="게임 모집 알림 구독 해제")


@screen("게임 알림 구독")
async def subscriptions(i, selected=None, page=0):
    await acknowledge(i)
    rows = await asyncio.to_thread(i.client.service.game_list, str(i.guild_id))
    member = await i.guild.fetch_member(i.user.id)
    roles = {str(r.id) for r in member.roles}
    view = Menu(i)
    shown = rows[page * 10 : (page + 1) * 10]
    if shown:

        async def pick(j, name):
            await subscriptions(j, name, page)

        view.select([(r["name"], r["name"]) for r in shown], pick, "게임 선택")
    row = next((r for r in rows if r["name"] == selected), None)
    if row and row["role_id"]:
        subscribed = row["role_id"] in roles

        async def toggle(j):
            await change_subscription(j, row["name"], not subscribed)
            await reply(j, "구독을 해제했습니다." if subscribed else "알림을 구독했습니다.")

        view.button(
            "구독 해제" if subscribed else "구독",
            toggle,
            style=discord.ButtonStyle.danger if subscribed else discord.ButtonStyle.success,
        )
    if page:

        async def previous(j):
            await subscriptions(j, selected, page - 1)

        view.button("이전", previous)
    if (page + 1) * 10 < len(rows):

        async def following(j):
            await subscriptions(j, selected, page + 1)

        view.button("다음", following)
    text = "\n".join(
        f"**{safe(r['name'])}** · "
        + ("구독 중" if r["role_id"] in roles else "구독 가능" if r["role_id"] else "역할 미지정")
        for r in shown
    )
    await reply(
        i,
        ("선택: " + safe(selected) + "\n\n" if selected else "") + (text or "등록된 게임이 없습니다."),
        view=view,
    )


@screen("게임 관리")
async def games_panel(i, selected=None, page=0):
    require(actor(i).admin, "서버 관리자만 게임을 관리할 수 있습니다.")
    service = i.client.service
    rows = await asyncio.to_thread(service.game_list, str(i.guild_id))
    pages = max(1, (len(rows) + 9) // 10)
    page = min(max(0, page), pages - 1)
    shown = rows[page * 10 : (page + 1) * 10]
    view = Menu(i, admin=True)
    if shown:

        async def pick(j, name):
            await games_panel(j, name, page)

        view.select([(r["name"], r["name"]) for r in shown], pick, "관리할 게임")

    async def add(j):
        async def submit(k, values):
            await acknowledge(k)
            existing = await asyncio.to_thread(service.game_list, str(k.guild_id))
            require(not any(r["name"] == values["name"] for r in existing), "이미 등록된 게임입니다.")
            await asyncio.to_thread(service.game_edit, actor(k), values["name"])
            await games_panel(k, values["name"], page)

        await j.response.send_modal(Form(j, "게임 추가", [("name", "게임 이름", "", True, 100)], submit))

    view.button("게임 추가", add, style=discord.ButtonStyle.success)
    row = next((r for r in rows if r["name"] == selected), None)
    if row:

        async def rename(j):
            async def submit(k, values):
                await acknowledge(k)
                current = await asyncio.to_thread(service.game_list, str(k.guild_id))
                fresh = next((r for r in current if r["name"] == row["name"]), None)
                require(fresh is not None, "게임 설정이 변경되었습니다. 새로고침하세요.")
                await asyncio.to_thread(
                    service.game_edit, actor(k), row["name"], fresh["role_id"], new_name=values["name"]
                )
                await games_panel(k, values["name"], page)

            await j.response.send_modal(
                Form(j, "게임 이름 변경", [("name", "새 이름", row["name"], True, 100)], submit)
            )

        async def role(j):
            async def chosen(k, values):
                await acknowledge(k)
                chosen_role = k.guild.get_role(int(values[0])) if values else None
                if chosen_role:
                    safe_subscription_role(chosen_role, k.guild.me)
                await asyncio.to_thread(
                    service.game_edit, actor(k), row["name"], str(chosen_role.id) if chosen_role else None
                )
                await reply(k, "게임 알림 역할을 변경했습니다.")

            await role_pick(j, "알림 역할 (비우면 연결 해제)", chosen, maximum=1)

        async def remove(j):
            async def apply(k):
                await acknowledge(k)
                await asyncio.to_thread(service.game_edit, actor(k), row["name"], remove=True)
                await reply(k, "게임을 삭제했습니다.")

            await confirm_task(j, safe(row["name"]) + " 게임을 삭제할까요?", apply, danger=True)

        view.button("이름 변경", rename)
        view.button("알림 역할", role)
        view.button("게임 삭제", remove, style=discord.ButtonStyle.danger)
    if page:

        async def previous(j):
            await games_panel(j, selected, page - 1)

        view.button("이전", previous)
    if page + 1 < pages:

        async def following(j):
            await games_panel(j, selected, page + 1)

        view.button("다음", following)
    text = "\n".join(
        f"**{safe(r['name'])}** · " + (f"<@&{r['role_id']}>" if r["role_id"] else "역할 없음") for r in shown
    )
    await reply(
        i,
        ("선택: " + safe(row["name"]) + "\n\n" if row else "")
        + (text or "게임을 추가해 주세요.")
        + f"\n\n{page + 1}/{pages}쪽",
        view=view,
    )
