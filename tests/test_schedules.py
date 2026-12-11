from sqlalchemy import select

from partyping.db import outbox
from partyping.domain import Actor
from partyping.service import Service


def events(service, kind):
    with service.db.engine.connect() as c:
        return list(c.execute(select(outbox).where(outbox.c.kind == kind)).mappings())


def test_reminder_pause_resume_and_downtime(service, host):
    now = [2000000000.0]
    service.clock = lambda: now[0]
    p = service.create(host, "20", "게임", "모집", 1, reminder_enabled=True)
    now[0] += 36000
    service.tick()
    service.tick()
    assert len(events(service, "reminder")) == 1
    service.execute(p.id, host, "join")
    assert service.get(p.id).next_reminder is None
    service.execute(p.id, host, "leave")
    assert service.get(p.id).next_reminder == now[0] + 600
    service.execute(p.id, host, "close")
    assert service.get(p.id).next_reminder is None
    service.execute(p.id, host, "reopen")
    assert service.get(p.id).next_reminder == now[0] + 600
    service.execute(p.id, host, "start", confirmed=True)
    assert service.get(p.id).next_reminder is None
    p = service.execute(p.id, host, "reopen")
    assert p.phase == "playing" and p.next_reminder == now[0] + 600
    service.execute(p.id, host, "end")
    now[0] += 10000
    service.tick()
    assert events(service, "reminder") == []


def test_start_soon_and_autoclose(service, host):
    now = [2000000000.0]
    service.clock = lambda: now[0]
    p = service.create(host, "20", "게임", "모집", 2, starts_at=now[0] + 1000, closes_at=now[0] + 300)
    now[0] += 500
    service.tick()
    service.tick()
    p = service.get(p.id)
    assert not p.accepting
    assert len(events(service, "soon")) == 1
    service.execute(p.id, host, "edit", starts_at=now[0] + 700)
    now[0] += 200
    service.tick()
    assert len(events(service, "soon")) == 1  # 변경 전 일정의 pending 작업은 취소된다.


def test_restart_restores_buttons_and_state(service, host, party):
    service.execute(party.id, host, "join")
    service.execute(party.id, host, "ready_start")
    service.execute(party.id, host, "ready")
    row = service.claim_event()
    assert row
    restored = Service(service.db, service.clock)
    restored.restore()
    p = restored.get(party.id)
    assert p.participants == ["1"] and p.ready == ["1"] and p.dirty
    with service.db.engine.connect() as c:
        assert c.execute(select(outbox.c.state).where(outbox.c.id == row["id"])).scalar_one() == "uncertain"


def test_full_and_ready_events_only_on_transition(service, host):
    p = service.create(host, "20", "게임", "모집", 1)
    service.execute(p.id, host, "join")
    service.execute(p.id, host, "ready_start")
    service.execute(p.id, host, "ready")
    service.execute(p.id, host, "edit", title="수정")
    assert len(events(service, "full")) == 1
    assert len(events(service, "ready")) == 1
    service.execute(p.id, host, "capacity", capacity=2)
    service.execute(p.id, Actor("2", "10"), "join")
    assert len(events(service, "full")) == 1  # 같은 pending 이벤트는 최신 상태로 합친다.
    assert service.get(p.id).ready == ["1"]
