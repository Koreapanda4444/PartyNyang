from __future__ import annotations

from .domain import require
from .interactions import reply
from .panels import screen
from .ui import Menu


async def open_teams(i, p, page=0):
    from .formation_menu import open_formation

    await open_formation(i, party=p)


@screen("팀 선택")
async def choose_team(i, p, callback, common=False):
    require(bool(p.teams) or common, "팀을 먼저 편성하세요.")
    view = Menu(i, p.id)
    options = [(str(n), name) for n, name in enumerate(p.team_names)]
    if common:
        options = [("common", "공용 통화방")] + options

    if len(options) > 25:

        async def common_chosen(j):
            await callback(j, "common")

        view.button("공용 통화방", common_chosen)
        options = options[1:]
    view.select(options, callback, "팀 선택")
    await reply(i, "팀을 선택하세요.", view=view)
