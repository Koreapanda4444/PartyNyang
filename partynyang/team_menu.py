from __future__ import annotations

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
            await perform(j, p.id, "team_form", targets=latest.targets or latest.participants)
            await reply(j, "조건을 유지하여 팀 미리보기를 갱신했습니다.")
        elif action == "group_add":

            async def picked(k, users):
                await perform(k, p.id, "group_add", users=users)
                await reply(k, "맞밸 그룹을 추가했습니다. 맞밸 편성 또는 조건 유지 재편성을 실행하세요.")

            await user_pick(j, latest, "서로 다른 팀에 배치할 참가자", picked, minimum=2, maximum=25)
        elif action == "group_remove":
            await group_removal(j, latest)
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
                        k, p.id, "team_lock", user=users[0], team=team if action == "lock" else None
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

    options = [("random", "자동 무작위 편성"), ("balance", "맞밸 편성"), ("group_add", "맞밸 그룹 추가")]
    if p.groups:
        options.append(("group_remove", "맞밸 그룹 제거"))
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
async def group_removal(i, p, page=0):
    require(bool(p.groups), "등록된 맞밸 그룹이 없습니다.")
    view = Menu(i, p.id)

    async def selected(j, index):
        await perform(j, p.id, "group_remove", index=int(index), expected_revision=p.revision)
        await reply(j, "맞밸 그룹을 제거했습니다.")

    view.select(
        [
            (str(idx), f"{idx + 1}번 그룹 ({len(g)}명)")
            for idx, g in enumerate(p.groups[page * 25 : (page + 1) * 25], page * 25)
        ],
        selected,
    )
    if (page + 1) * 25 < len(p.groups):

        async def following(j):
            await group_removal(j, p, page + 1)

        view.button("다음", following)
    text = "\n".join(
        f"{idx + 1}. " + " ↔ ".join(f"<@{u}>" for u in g)
        for idx, g in enumerate(p.groups[page * 25 : (page + 1) * 25], page * 25)
    )
    await reply(i, text[:1850], view=view)
