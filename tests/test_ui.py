import asyncio
from types import SimpleNamespace

from partyping.bot import PartyPingBot
from partyping.commands import Commands
from partyping.domain import Party
from partyping.interactions import ActionButton, party_view, reminder_view
from partyping.messages import embed
from partyping.ui import Form


def test_exact_nine_registered_commands(service):
    async def run():
        bot = PartyPingBot(service.db)
        await bot.add_cog(Commands(bot))
        commands = bot.tree.get_commands()
        assert {c.name for c in commands} == {
            "모집",
            "목록",
            "내모집",
            "알림",
            "설정",
            "게임관리",
            "채널관리",
            "모집관리",
            "도움말",
        }
        for command in commands:
            payload = command.to_dict(bot.tree)
            assert len(payload.get("options", [])) <= 25
            assert payload.get("dm_permission") is False
        await bot.close()

    asyncio.run(run())


def test_embed_and_component_limits():
    async def run():
        p = Party(
            "a" * 16,
            "10",
            "20",
            "1",
            "*" * 100,
            "*" * 100,
            500,
            description="*" * 1500,
            participants=[str(10**18 + n) for n in range(500)],
            waiting=[str(20**18 + n) for n in range(500)],
            deputies=[str(10**18 + n) for n in range(100)],
            team_names=["*" * 50] * 25,
            teams=[[str(10**18 + n)] for n in range(25)],
            voice={str(n): str(10**18 + n) for n in range(25)},
            team_confirmed=True,
            ready_active=True,
            ready=[],
        )
        result = embed(p)
        assert len(result) <= 6000
        assert len(result.title) <= 256 and len(result.description) <= 4096
        assert len(result.fields) <= 25
        assert all(len(field.value) <= 1024 and len(field.name) <= 256 for field in result.fields)
        for view in [party_view(p), reminder_view(p)]:
            payload = view.to_components()
            assert len(payload) <= 5
            assert all(len(row["components"]) <= 5 for row in payload)
        p.phase = "ended"
        assert all(
            x.item.disabled
            for x in party_view(p).children
            if isinstance(x, ActionButton) and x.action != "roster"
        )

    asyncio.run(run())


def test_form_zero_defaults():
    async def run():
        async def callback(i, values):
            pass

        form = Form(
            SimpleNamespace(user=SimpleNamespace(id=1)), "설정", [("value", "숫자", 0, True, 5)], callback
        )
        assert form.inputs["value"].default == "0"

    asyncio.run(run())
