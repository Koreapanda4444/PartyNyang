from __future__ import annotations

import uuid
from copy import deepcopy

from sqlalchemy import insert, select, update

from .db import receipts, team_results, team_sessions
from .domain import RuleError, check_teams, default_voice_map, has_confirmed_teams, require, validate_pairs
from .formation import Formation


class TeamStore:
    def get_formation(self, session_id, guild_id=None, conn=None):
        if conn is None:
            with self.db.engine.connect() as c:
                return self.get_formation(session_id, guild_id, c)
        data = conn.execute(
            select(team_sessions.c.data).where(team_sessions.c.id == session_id)
        ).scalar_one_or_none()
        require(data is not None, "편성을 찾을 수 없습니다.")
        d = Formation.load(data)
        require(guild_id is None or d.guild_id == str(guild_id), "다른 서버의 편성입니다.")
        return d

    def list_formations(self, guild_id=None, *, active=True):
        with self.db.engine.connect() as c:
            query = select(team_sessions.c.data)
            if guild_id is not None:
                query = query.where(team_sessions.c.guild_id == str(guild_id))
            if active:
                query = query.where(team_sessions.c.active.is_(True))
            return [Formation.load(data) for data in c.execute(query).scalars()]

    def open_formation(self, actor, *, new=False, expected=None):
        with self.db.transaction() as c:
            data = c.execute(
                select(team_sessions.c.data).where(
                    team_sessions.c.guild_id == actor.guild_id,
                    team_sessions.c.owner_id == actor.id,
                    team_sessions.c.active.is_(True),
                )
            ).scalar_one_or_none()
            if data:
                d = Formation.load(data)
                if not new:
                    return d, False
                require(
                    expected is None or expected == (d.id, d.stored_revision),
                    "편성이 변경되었습니다. 최신 편성을 확인한 뒤 새로 시작하세요.",
                )
                d.active, d.ended_at = False, self.clock()
                d.stored_revision += 1
                self.write_formation(c, d)
            d = Formation(actor.guild_id, actor.id, id=uuid.uuid4().hex[:16], created_at=self.clock())
            settings = self.settings(actor.guild_id, c)
            d.voice_defaults = default_voice_map(settings)
            d.voice = default_voice_map(settings, d.count)
            c.execute(
                insert(team_sessions).values(
                    id=d.id, guild_id=d.guild_id, owner_id=d.owner, active=True, data=d.dump()
                )
            )
            return d, True

    def write_formation(self, c, d):
        c.execute(
            update(team_sessions).where(team_sessions.c.id == d.id).values(active=d.active, data=d.dump())
        )
        self.queue_result(
            c,
            "s:" + d.id,
            d.as_party(),
            active=d.active,
            valid=d.confirmed,
            ready_active=d.ready_active,
            ready=d.ready,
        )

    def save_formation(self, actor, draft, *, publish_channel=None):
        require(draft.party_id is None and draft.id, "독립 편성만 저장할 수 있습니다.")
        incoming = draft
        draft = Formation.load(draft.dump())
        with self.db.transaction() as c:
            current = self.get_formation(draft.id, actor.guild_id, c)
            require(current.owner == actor.id == draft.owner, "편성 진행자만 변경할 수 있습니다.")
            require(current.active, "종료된 편성입니다. 새 편성을 시작하세요.")
            require(
                current.stored_revision == draft.stored_revision,
                "다른 화면에서 편성이 변경되었습니다. /팀편성으로 최신 편성을 다시 여세요.",
            )
            require(draft.guild_id == current.guild_id and draft.active, "편성 정보가 변경되었습니다.")
            if current.ready_round == draft.ready_round:
                draft.ready = list(current.ready)
            self.validate_formation(draft)
            draft.stored_revision += 1
            self.write_formation(c, draft)
            if publish_channel:
                require(draft.confirmed, "먼저 팀을 확정하세요.")
                self.queue_result(
                    c,
                    "s:" + draft.id,
                    draft.as_party(),
                    channel_id=str(publish_channel),
                    active=True,
                    valid=True,
                )
        incoming.__dict__.update(draft.__dict__)
        return incoming

    def validate_formation(self, d):
        require(2 <= d.count <= 25 and d.mode in {"random", "balance"}, "팀 설정을 확인하세요.")
        require(d.size is None or type(d.size) is int and 1 <= d.size <= 250, "팀당 인원을 확인하세요.")
        require(d.mode != "balance" or d.count == 2, "맞밸 편성은 2팀에서 사용할 수 있습니다.")
        require(
            len(d.participants) <= 500
            and len(d.participants) == len(set(d.participants))
            and all(isinstance(u, str) and u.isdecimal() for u in d.participants),
            "참가자 명단을 확인하세요.",
        )
        validate_pairs(d.pairs, d.participants)
        require(
            all(u in d.participants and type(t) is int and 0 <= t < d.count for u, t in d.locks.items()),
            "팀 고정 조건을 확인하세요.",
        )
        if d.mode == "balance":
            require(
                all(a not in d.locks or b not in d.locks or d.locks[a] != d.locks[b] for a, b in d.pairs),
                "맞밸과 팀 고정 조건이 충돌합니다.",
            )
        require(
            len(d.team_names) <= d.count
            and all(
                isinstance(name, str)
                and 0 < len(name.strip()) <= 50
                and "\n" not in name
                and "\r" not in name
                for name in d.team_names
            ),
            "팀 이름을 확인하세요.",
        )
        require(
            all(
                (k == "common" or k.isdecimal() and str(int(k)) == k and int(k) < d.count)
                and isinstance(v, str)
                and v.isdecimal()
                for k, v in d.voice.items()
            ),
            "통화방 설정을 확인하세요.",
        )
        if d.teams:
            d.check_layout(d.as_party())
        if d.confirmed:
            check_teams(d.as_party())

    def restore_formations(self, c):
        for data in c.execute(select(team_sessions.c.data)).scalars().all():
            d = Formation.load(data)
            if d.confirmed:
                try:
                    self.validate_formation(d)
                except RuleError:
                    d.confirmed = False
                    d.stored_revision += 1
            self.write_formation(c, d)

        for key, data in c.execute(select(team_results.c.id, team_results.c.data)).all():
            data["pending"] = True
            c.execute(update(team_results).where(team_results.c.id == key).values(data=data))

    def result(self, key, guild_id=None, conn=None):
        if conn is None:
            with self.db.engine.connect() as c:
                return self.result(key, guild_id, c)
        row = conn.execute(select(team_results).where(team_results.c.id == key)).mappings().first()
        require(row is not None, "공개 결과를 찾을 수 없습니다.")
        require(guild_id is None or row["guild_id"] == str(guild_id), "다른 서버의 결과입니다.")
        return deepcopy(row["data"])

    def queue_result(
        self, c, key, p, *, channel_id=None, active=None, valid=None, ready_active=None, ready=None
    ):
        old = c.execute(select(team_results.c.data).where(team_results.c.id == key)).scalar_one_or_none()
        if old is None and channel_id is None:
            return
        data = (
            deepcopy(old)
            if old
            else dict(
                channel_id=channel_id, message_id=None, version=0, pending=True, sending_at=None, page=0
            )
        )
        valid = has_confirmed_teams(p) if valid is None else valid
        if valid:
            snapshot = p.dump()
            snapshot["team_confirmed"] = True
            data["snapshot"] = snapshot
        data.update(
            active=p.active if active is None else active,
            valid=valid,
            ready_active=p.ready_active if ready_active is None else ready_active,
            ready=p.ready if ready is None else list(ready),
            ready_round=p.ready_round,
        )
        if not valid and "snapshot" in data:
            data["snapshot"]["voice"] = dict(p.voice)
        require("snapshot" in data, "확정된 결과만 공개할 수 있습니다.")
        if old == data:
            return
        data["version"] += 1
        data["pending"] = True
        if old:
            c.execute(update(team_results).where(team_results.c.id == key).values(data=data))
        else:
            c.execute(insert(team_results).values(id=key, guild_id=p.guild_id, data=data))

    def result_state(self, key, *, expected=None, **values):
        with self.db.transaction() as c:
            data = self.result(key, conn=c)
            if expected is not None and data["version"] != expected:
                values.pop("pending", None)
            data.update(values)
            c.execute(update(team_results).where(team_results.c.id == key).values(data=data))
            return data

    def result_list(self, *, pending=False):
        with self.db.engine.connect() as c:
            return [
                (key, data)
                for key, data in c.execute(select(team_results.c.id, team_results.c.data))
                if not pending or data["pending"]
            ]

    def result_deleted(self, guild_id, ids):
        with self.db.transaction() as c:
            for key, data in c.execute(
                select(team_results.c.id, team_results.c.data).where(team_results.c.guild_id == str(guild_id))
            ).all():
                if data["message_id"] in ids:
                    data.update(message_id=None, pending=True, sending_at=None)
                    c.execute(update(team_results).where(team_results.c.id == key).values(data=data))

    def end_formation(self, actor, session_id, expected_revision):
        with self.db.transaction() as c:
            d = self.get_formation(session_id, actor.guild_id, c)
            require(d.owner == actor.id, "편성 진행자만 종료할 수 있습니다.")
            require(d.stored_revision == expected_revision, "편성이 변경되었습니다. 다시 확인하세요.")
            if d.active:
                d.active, d.ended_at = False, self.clock()
                d.stored_revision += 1
                self.write_formation(c, d)
            return d

    def formation_member_departed(self, guild_id, user):
        with self.db.transaction() as c:
            rows = (
                c.execute(
                    select(team_sessions.c.data).where(
                        team_sessions.c.guild_id == str(guild_id), team_sessions.c.active.is_(True)
                    )
                )
                .scalars()
                .all()
            )
            for data in rows:
                d = Formation.load(data)
                if str(user) in d.participants:
                    d.set_members([u for u in d.participants if u != str(user)])
                    d.stored_revision += 1
                    self.write_formation(c, d)

    def formation_channel_deleted(self, guild_id, channel_id):
        with self.db.transaction() as c:
            rows = (
                c.execute(
                    select(team_sessions.c.data).where(
                        team_sessions.c.guild_id == str(guild_id), team_sessions.c.active.is_(True)
                    )
                )
                .scalars()
                .all()
            )
            for data in rows:
                d = Formation.load(data)
                voice = {k: v for k, v in d.voice.items() if v != str(channel_id)}
                defaults = {k: v for k, v in d.voice_defaults.items() if v != str(channel_id)}
                if voice != d.voice or defaults != d.voice_defaults:
                    d.voice = voice
                    d.voice_defaults = defaults
                    d.stored_revision += 1
                    self.write_formation(c, d)

    def formation_voice_conflicts(self, c, session_id, guild_id, channel_id, team):
        conflicts = []
        for data in c.execute(
            select(team_sessions.c.data).where(
                team_sessions.c.guild_id == str(guild_id), team_sessions.c.active.is_(True)
            )
        ).scalars():
            d = Formation.load(data)
            for key, value in d.voice.items():
                if value == str(channel_id) and not (d.id == session_id and key == team):
                    conflicts.append(
                        dict(
                            source_channel="0",
                            title="독립 팀 편성",
                            own=d.id == session_id,
                            team="공용 대기실" if key == "common" else d.as_party().team_names[int(key)],
                        )
                    )
        return conflicts

    def formation_ready(self, actor, session_id, request_id, round_id):
        request_id = "team-ready:" + str(request_id)
        with self.db.transaction() as c:
            d = self.get_formation(session_id, actor.guild_id, c)
            require(
                d.active and d.confirmed and d.ready_active and d.ready_round == round_id,
                "준비 확인이 종료되거나 새로 시작되었습니다. 최신 버튼을 사용하세요.",
            )
            require(actor.id in d.participants, "편성 참가자만 준비 상태를 변경할 수 있습니다.")
            if c.execute(select(receipts.c.id).where(receipts.c.id == request_id)).first():
                return d
            if actor.id in d.ready:
                d.ready.remove(actor.id)
            else:
                d.ready.append(actor.id)
            self.write_formation(c, d)
            c.execute(insert(receipts).values(id=request_id, party_id="s:" + d.id, created=self.clock()))
            return d
