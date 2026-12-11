import pytest

from partyping.domain import Actor, RuleError, check_teams


def fill(service, party, count):
    for u in range(1, count + 1):
        service.execute(party.id, Actor(str(u), "10"), "join")


def test_balance_multiteam_and_locks(service, host, party):
    service.execute(party.id, host, "capacity", capacity=9)
    fill(service, party, 9)
    for group in [["1", "2", "3"], ["4", "5", "6"], ["7", "8", "9"]]:
        service.execute(party.id, host, "group_add", users=group)
    for _ in range(20):
        p = service.execute(party.id, host, "team_form", count=3, size=3, mode="balance")
        check_teams(p)
        for group in p.groups:
            assert len({next(n for n, t in enumerate(p.teams) if u in t) for u in group}) == 3
    locked_team = next(n for n, t in enumerate(p.teams) if "1" in t)
    service.execute(party.id, host, "team_lock", user="1", team=locked_team)
    for _ in range(20):
        p = service.execute(party.id, host, "team_form")
        assert "1" in p.teams[locked_team]
        check_teams(p)


def test_unsatisfiable_overlap_rolls_back(service, host, party):
    fill(service, party, 4)
    for pair in [["1", "2"], ["2", "3"], ["1", "3"]]:
        service.execute(party.id, host, "group_add", users=pair)
    old = service.get(party.id).dump()
    with pytest.raises(RuleError, match="同時|동시에"):
        service.execute(party.id, host, "team_form", count=2, size=2, mode="balance")
    assert service.get(party.id).dump() == old


def test_explicit_target_subset_and_mismatch(service, host, party):
    fill(service, party, 4)
    with pytest.raises(RuleError, match="일치"):
        service.execute(party.id, host, "team_form", count=2, size=1)
    p = service.execute(party.id, host, "team_form", count=2, size=1, targets=["1", "2"])
    assert set(sum(p.teams, [])) == {"1", "2"}
    assert p.participants == ["1", "2", "3", "4"]


def test_stale_team_reconfirmation(service, host, party):
    fill(service, party, 4)
    service.execute(party.id, host, "team_form", count=2, size=2)
    service.execute(party.id, host, "team_confirm")
    service.execute(party.id, Actor("4", "10"), "leave")
    with pytest.raises(RuleError, match="변경"):
        service.execute(party.id, host, "team_confirm")
    p = service.execute(party.id, host, "edit", game="다른 게임")
    assert p.teams == [] and p.groups == [] and p.locks == {}


def test_swap_respects_locks(service, host, party):
    fill(service, party, 4)
    p = service.execute(party.id, host, "team_form", count=2, size=2)
    a, b = p.teams[0][0], p.teams[1][0]
    service.execute(party.id, host, "team_lock", user=a, team=0)
    with pytest.raises(RuleError, match="고정"):
        service.execute(party.id, host, "team_move", user=a, team=1, swap=b)
    service.execute(party.id, host, "team_lock", user=a, team=None)
    p = service.execute(party.id, host, "team_move", user=a, team=1, swap=b)
    assert a in p.teams[1] and b in p.teams[0]
    check_teams(p)


def test_replace_member_and_reconfirm_without_reshuffle(service, host, party):
    fill(service, party, 4)
    p = service.execute(party.id, host, "team_form", count=2, size=2)
    team = next(n for n, t in enumerate(p.teams) if "4" in t)
    service.execute(party.id, host, "team_confirm")
    service.execute(party.id, Actor("4", "10"), "leave")
    service.execute(party.id, Actor("5", "10"), "join")
    service.execute(party.id, host, "team_move", user="5", team=team)
    p = service.execute(party.id, host, "team_confirm")
    assert "5" in p.teams[team] and p.team_confirmed
    check_teams(p)
