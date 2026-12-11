from concurrent.futures import ThreadPoolExecutor

import pytest

from partyping.domain import Actor, RuleError


def test_capacity_and_queue(service, host, party):
    for u in range(1, 7):
        service.execute(party.id, Actor(str(u), "10"), "join")
    p = service.execute(party.id, host, "capacity", capacity=2, keep=["3", "4"])
    assert p.participants == ["3", "4"]
    assert p.waiting == ["1", "2", "5", "6"]
    p = service.execute(party.id, host, "capacity", capacity=6)
    assert p.participants == ["3", "4", "1", "2", "5", "6"]


def test_concurrent_join(service, party):
    def join(u):
        return service.execute(party.id, Actor(str(u), "10"), "join")

    with ThreadPoolExecutor(max_workers=12) as pool:
        list(pool.map(join, range(1, 41)))
    p = service.get(party.id)
    assert len(p.participants) == 4
    assert len(p.waiting) == 36
    assert len(set(p.participants + p.waiting)) == 40


def test_permissions_and_departure(service, host, party):
    second = Actor("2", "10")
    with pytest.raises(RuleError):
        service.execute(party.id, second, "end")
    service.execute(party.id, second, "join")
    service.execute(party.id, host, "deputy_add", user="2")
    for action in ["delete", "cancel", "transfer", "deputy_add"]:
        with pytest.raises(RuleError):
            service.execute(party.id, second, action)
    service.member_departed("10", "1")
    assert service.get(party.id).leader == "2"


def test_request_dedup_and_revision(service, host, party):
    p = service.execute(party.id, host, "join", request_id="req")
    assert service.execute(party.id, host, "join", request_id="req").participants == ["1"]
    with pytest.raises(RuleError):
        service.execute(party.id, host, "edit", title="stale", expected_revision=p.revision - 1)


def test_playing_reopen_keeps_phase(service, host, party):
    p = service.execute(party.id, host, "start", confirmed=True)
    assert p.status == "게임 진행 중" and not p.accepting
    p = service.execute(party.id, host, "reopen")
    assert p.phase == "playing" and p.remindable
    service.execute(party.id, host, "end")
    with pytest.raises(RuleError):
        service.execute(party.id, host, "join")
