from concurrent.futures import ThreadPoolExecutor

import pytest
from sqlalchemy import select

from partyping.db import Database, outbox
from partyping.domain import Actor, RuleError
from partyping.service import Service


def test_two_database_clients_share_capacity_lock(service, party):
    other_db = Database(service.db.url)
    other = Service(other_db, service.clock)

    def join(n):
        target = service if n % 2 else other
        return target.execute(party.id, Actor(str(n), "10"), "join")

    try:
        with ThreadPoolExecutor(max_workers=16) as pool:
            list(pool.map(join, range(1, 65)))
        p = other.get(party.id)
        assert len(p.participants) == 4 and len(p.waiting) == 60
        assert len(set(p.participants + p.waiting)) == 64
    finally:
        other_db.engine.dispose()


def test_concurrent_modals_allow_one_revision(service, host, party):
    def edit(n):
        try:
            return service.execute(party.id, host, "edit", expected_revision=0, title=str(n))
        except RuleError:
            return None

    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(edit, range(8)))
    assert sum(result is not None for result in results) == 1
    assert service.get(party.id).revision == 1


def test_concurrent_create_respects_user_limit(service, host):
    def create(n):
        try:
            return service.create(host, "20", "게임", str(n), 4)
        except RuleError:
            return None

    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(create, range(8)))
    assert sum(result is not None for result in results) == 3


def test_create_interaction_is_idempotent(service, host):
    def create(n):
        return service.create(host, "20", "게임", "모집", 4, request_id="same-request")

    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(create, range(8)))
    assert len({p.id for p in results}) == 1
    assert len(service.list("10")) == 1


def test_replayed_ready_request_does_not_toggle(service, host, party):
    service.execute(party.id, host, "join")
    service.execute(party.id, host, "ready_start")

    def ready(n):
        return service.execute(party.id, host, "ready", request_id="same-ready")

    with ThreadPoolExecutor(max_workers=8) as pool:
        list(pool.map(ready, range(8)))
    assert service.get(party.id).ready == ["1"]


def test_instant_cooldown_and_outbox_claims_are_atomic(service, host, party):
    def instant(n):
        try:
            return service.execute(party.id, host, "instant")
        except RuleError:
            return None

    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(instant, range(8)))
    assert sum(result is not None for result in results) == 1
    with service.db.engine.connect() as c:
        ids = set(c.execute(select(outbox.c.id)).scalars())
    with ThreadPoolExecutor(max_workers=8) as pool:
        claims = list(pool.map(lambda n: service.claim_event(), range(8)))
    claimed = [row["id"] for row in claims if row]
    assert len(set(claimed)) == len(claimed)
    assert set(claimed) == ids


def test_server_limit_changes_do_not_break_existing_participation(service, host, party):
    service.configure(
        Actor("9", "10", admin=True), {"max_capacity": 2, "min_reminder_minutes": 15, "reminder_minutes": 15}
    )
    assert service.execute(party.id, host, "join").participants == ["1"]
    with pytest.raises(RuleError):
        service.create(host, "20", "게임", "신규 모집", 4)
    with pytest.raises(RuleError):
        service.execute(party.id, host, "reminder", reminder_minutes=5)
