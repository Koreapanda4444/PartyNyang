from __future__ import annotations

import discord

from .domain import require
from .interactions import perform, reply
from .menus import current, management_tabs
from .messages import team_text
from .panels import screen
from .ui import Form, Menu, confirm, ids, user_pick


@screen("팀 편성")
async def open_teams(i, p, page=0):
    view = Menu(i, p.id)
    management_tabs(view, p, "teams")

    async def selected(j, action):
        latest = await current(j, p.id)
        if action in {"random", "balance"}:

            async def submit(k, values):
                targets = ids(values["targets"]) if values["targets"] else latest.participants
                await perform(
                    k,
                    p.id,
                    "team_form",
                    count=int(values["count"]),
                    size=int(values["size"]),
                    targets=targets,
                    mode=action,
                    expected_revision=latest.revision,
                )
                await reply(k, "팀 편성 미리보기를 갱신했습니다. 확인 후 확정하세요.")

            fields = [
                ("count", "팀 개수", len(latest.teams) or 2, True, 2),
                ("size", "팀당 인원", latest.team_size or max(1, len(latest.participants) // 2), True, 3),
                ("targets", "편성 대상 ID·멘션 (비우면 전원)", "", False, 3000),
            ]
            await j.response.send_modal(
                Form(j, "자동 팀 편성" if action == "random" else "맞밸 팀 편성", fields, submit)
            )
        elif action == "reroll":
            result = await perform(j, p.id, "team_form", targets=latest.targets or latest.participants)
            await reply(
                j,
                "탐색 범위에서 다른 조합을 찾지 못해 동일한 편성입니다."
                if result.reroll_repeated
                else "조건을 유지하여 다른 조합으로 재편성했습니다.",
            )
        elif action == "groups":
            await groups_screen(j, latest)
        elif action in {"swap", "move", "lock", "unlock"}:

            async def picked(k, users):
                actual = await current(k, p.id)
                if action == "swap":
                    dest = next((n for n, team in enumerate(actual.teams) if users[1] in team), None)
                    require(dest is not None, "팀원을 선택하세요.")
                    await perform(
                        k,
                        p.id,
                        "team_move",
                        user=users[0],
                        team=dest,
                        swap=users[1],
                        expected_revision=actual.revision,
                    )
                    await reply(k, "팀원을 교환했습니다. 편성을 다시 확정하세요.")
                elif action == "move":

                    async def chosen(m, t):
                        await perform(
                            m,
                            p.id,
                            "team_move",
                            user=users[0],
                            team=int(t),
                            expected_revision=actual.revision,
                        )
                        await reply(m, "팀원을 이동했습니다.")

                    await choose_team(k, actual, chosen)
                else:
                    team = next((n for n, t in enumerate(actual.teams) if users[0] in t), None)
                    require(action == "unlock" or team is not None, "편성된 팀원을 선택하세요.")
                    await perform(
                        k,
                        p.id,
                        "team_lock",
                        user=users[0],
                        team=team if action == "lock" else None,
                        expected_revision=actual.revision,
                    )
                    await reply(k, "팀 고정 설정을 변경했습니다.")

            await user_pick(
                j,
                latest,
                "팀원 선택",
                picked,
                minimum=2 if action == "swap" else 1,
                maximum=2 if action == "swap" else 1,
            )
        elif action == "name":

            async def chosen(k, t):
                async def submit(m, values):
                    await perform(
                        m,
                        p.id,
                        "team_name",
                        team=int(t),
                        name=values["name"],
                        expected_revision=latest.revision,
                    )
                    await reply(m, "팀 이름을 변경했습니다.")

                await k.response.send_modal(
                    Form(
                        k, "팀 이름 변경", [("name", "팀 이름", latest.team_names[int(t)], True, 50)], submit
                    )
                )

            await choose_team(j, latest, chosen)
        elif action == "reset":
            await confirm(j, latest, "team_reset", "팀 편성·맞밸 그룹·고정 정보를 초기화합니다.")
        elif action == "confirm":
            await perform(j, p.id, "team_confirm", expected_revision=p.revision)
            await reply(j, "팀 편성을 확정했습니다.")
        elif action == "preview":
            await open_teams(j, latest, page)

    options = [("random", "자동 무작위 편성"), ("balance", "맞밸 편성"), ("groups", "맞밸 그룹 조회·수정")]
    if p.teams:
        options += [
            ("preview", "미리보기"),
            ("reroll", "조건 유지 재편성"),
            ("swap", "팀원 교환"),
            ("move", "팀원 이동"),
            ("lock", "현재 팀에 고정"),
            ("unlock", "팀 고정 해제"),
            ("name", "팀 이름 변경"),
            ("confirm", "편성 확정"),
            ("reset", "팀 편성 초기화"),
        ]
    view.select(options, selected)
    if page:

        async def previous(j):
            await open_teams(j, await current(j, p.id), page - 1)

        view.button("이전 팀", previous)
    if (page + 1) * 4 < len(p.teams):

        async def following(j):
            await open_teams(j, await current(j, p.id), page + 1)

        view.button("다음 팀", following)
    mode = "맞밸" if p.team_mode == "balance" else "자동 무작위"
    await reply(
        i,
        f"현재 방식: {mode} · 맞밸 그룹 {len(p.groups)}개 · 고정 {len(p.locks)}명\n"
        + team_text(p, page=page),
        view=view,
    )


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


@screen("맞밸 그룹")
async def groups_screen(i, p, page=0, selected=None):
    view = Menu(i, p.id)
    management_tabs(view, p, "teams")
    pages = max(1, (len(p.groups) + 3) // 4)
    page = min(max(0, page), pages - 1)
    first = page * 4
    shown = p.groups[first : first + 4]
    if shown:

        async def pick(j, value):
            await groups_screen(j, await current(j, p.id), page, int(value))

        view.select(
            [(str(n), f"{n + 1}번 그룹 · {len(g)}명") for n, g in enumerate(shown, first)],
            pick,
            "수정할 그룹",
        )

    async def add(j):
        async def chosen(k, users):
            await perform(k, p.id, "group_add", users=users)
            await reply(k, "맞밸 그룹을 추가했습니다.")

        await user_pick(j, p, "서로 다른 팀에 배치할 참가자", chosen, minimum=2, maximum=25)

    view.button("그룹 추가", add, style=discord.ButtonStyle.success)
    if selected is not None and 0 <= selected < len(p.groups):

        async def edit(j):
            async def chosen(k, users):
                await perform(
                    k, p.id, "group_edit", index=selected, users=users, expected_revision=p.revision
                )
                await reply(k, "맞밸 그룹을 수정했습니다.")

            await user_pick(j, p, f"{selected + 1}번 그룹의 새 참가자", chosen, minimum=2, maximum=25)

        async def remove(j):
            await perform(j, p.id, "group_remove", index=selected, expected_revision=p.revision)
            await reply(j, "맞밸 그룹을 삭제했습니다.")

        view.button("선택 그룹 수정", edit)
        view.button("선택 그룹 삭제", remove, style=discord.ButtonStyle.danger)
    if p.groups:

        async def clear(j):
            await confirm(j, p, "group_clear", "맞밸 그룹을 모두 초기화할까요? 팀 고정은 유지됩니다.")

        view.button("모든 그룹 초기화", clear, style=discord.ButtonStyle.danger)
    if page:

        async def previous(j):
            await groups_screen(j, await current(j, p.id), page - 1)

        view.button("이전 그룹", previous)
    if page + 1 < pages:

        async def following(j):
            await groups_screen(j, await current(j, p.id), page + 1)

        view.button("다음 그룹", following)
    lines = [
        f"## {n + 1}번 그룹"
        + (" · 선택됨" if n == selected else "")
        + "\n"
        + " ↔ ".join(f"<@{u}>" for u in g)
        for n, g in enumerate(shown, first)
    ]
    await reply(
        i,
        ("\n\n".join(lines) or "아직 맞밸 그룹이 없습니다.")
        + f"\n\n{page + 1}/{pages}쪽 · 그룹 구성원은 서로 다른 팀에 배치됩니다.",
        view=view,
    )
