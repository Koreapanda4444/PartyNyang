import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import discord
import pytest

from partyping.domain import Actor, RuleError
from partyping.reminder_menu import safe_subscription_role
from partyping.ui import Menu


@pytest.mark.parametrize(
    "action",
    [
        "edit",
        "capacity",
        "add",
        "remove",
        "queue",
        "deputy_add",
        "deputy_remove",
        "transfer",
        "team_form",
        "group_add",
        "group_remove",
        "team_reset",
        "team_confirm",
        "team_name",
        "team_lock",
        "team_move",
        "voice",
        "voice_clear",
        "ready_start",
        "ready_cancel",
        "reminder",
        "instant",
        "close",
        "reopen",
        "start",
        "end",
        "cancel",
        "delete",
        "adopt",
    ],
)
def test_all_management_actions_reject_unauthorized(service, party, action):
    with pytest.raises(RuleError):
        service.execute(party.id, Actor("900", "10"), action)


def test_guild_isolation(service, host, party):
    other = Actor("1", "99", admin=True)
    service.configure(other, {"max_capacity": 20})
    service.game_edit(other, "게임", "123")
    assert service.settings("10")["max_capacity"] == 100
    assert service.game_list("10") == []
    assert service.list("99") == []
    with pytest.raises(RuleError, match="다른 서버"):
        service.execute(party.id, other, "delete")
    with pytest.raises(RuleError, match="다른 서버"):
        service.get(party.id, "99")


def test_manager_role_can_operate_but_cannot_transfer_or_cancel(service, host, party):
    admin = Actor("999", "10", admin=True)
    service.configure(admin, {"manager_roles": ["77"]})
    manager = Actor("2", "10", roles=("77",))
    service.execute(party.id, manager, "edit", title="수정")
    service.execute(party.id, manager, "close")
    for action in ["delete", "cancel", "deputy_add", "transfer"]:
        with pytest.raises(RuleError):
            service.execute(party.id, manager, action)


def test_ephemeral_menu_rechecks_revoked_role(service, party, monkeypatch):
    service.configure(Actor("9", "10", admin=True), {"manager_roles": ["77"]})
    current_actor = [Actor("2", "10", roles=("77",))]
    monkeypatch.setattr("partyping.ui.actor", lambda i: current_actor[0])
    errors = AsyncMock()
    monkeypatch.setattr("partyping.ui.report_error", errors)

    async def run():
        i = SimpleNamespace(user=SimpleNamespace(id=2), client=SimpleNamespace(service=service))
        menu = Menu(i, party.id)
        assert await menu.interaction_check(i)
        current_actor[0] = Actor("2", "10")
        assert not await menu.interaction_check(i)
        assert errors.await_count == 1

    asyncio.run(run())


def test_self_ready_and_deputy_relinquishment(service, host, party):
    service.execute(party.id, host, "ready_start")
    with pytest.raises(RuleError):
        service.execute(party.id, Actor("2", "10"), "ready")
    service.execute(party.id, Actor("2", "10"), "join")
    service.execute(party.id, host, "deputy_add", user="2")
    p = service.execute(party.id, Actor("2", "10"), "resign")
    assert p.deputies == []
    service.execute(party.id, host, "deputy_add", user="2")
    p = service.execute(party.id, host, "remove", user="2")
    assert p.deputies == []


def test_orphan_adoption_and_transfer(service, host, party):
    service.member_departed("10", "1")
    with pytest.raises(RuleError):
        service.execute(party.id, Actor("2", "10"), "adopt")
    admin = Actor("9", "10", admin=True)
    p = service.execute(party.id, admin, "adopt")
    assert p.leader == "9"
    service.execute(party.id, admin, "join")
    service.execute(party.id, Actor("2", "10"), "join")
    p = service.execute(party.id, admin, "transfer", user="2", keep=True)
    assert p.leader == "2" and p.deputies == ["9"]


class Role:
    managed = False
    guild = SimpleNamespace(channels=[])

    def __init__(self, **permissions):
        self.permissions = discord.Permissions(**permissions)

    def __lt__(self, other):
        return True

    def is_default(self):
        return False


@pytest.mark.parametrize(
    "permission",
    ["administrator", "manage_guild", "manage_roles", "manage_threads", "mute_members", "view_audit_log"],
)
def test_privileged_subscription_roles_are_blocked(permission):
    with pytest.raises(RuleError, match="관리 권한"):
        safe_subscription_role(Role(**{permission: True}), SimpleNamespace(top_role=object()))


def test_plain_subscription_role_is_allowed():
    safe_subscription_role(Role(), SimpleNamespace(top_role=object()))
