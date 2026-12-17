from __future__ import annotations

import uuid

from sqlalchemy import insert, select, update

from .db import team_sessions
from .domain import require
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

    def open_formation(self, actor, *, new=False):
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
                d.active, d.ended_at = False, self.clock()
                d.stored_revision += 1
                self.write_formation(c, d)
            d = Formation(actor.guild_id, actor.id, id=uuid.uuid4().hex[:16], created_at=self.clock())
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

    def save_formation(self, actor, draft):
        require(draft.party_id is None and draft.id, "독립 편성만 저장할 수 있습니다.")
        with self.db.transaction() as c:
            current = self.get_formation(draft.id, actor.guild_id, c)
            require(current.owner == actor.id == draft.owner, "편성 진행자만 변경할 수 있습니다.")
            require(current.active, "종료된 편성입니다. 새 편성을 시작하세요.")
            require(
                current.stored_revision == draft.stored_revision,
                "다른 화면에서 편성이 변경되었습니다. /팀편성으로 최신 편성을 다시 여세요.",
            )
            require(draft.guild_id == current.guild_id and draft.active, "편성 정보가 변경되었습니다.")
            draft.stored_revision += 1
            self.write_formation(c, draft)
        return draft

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
                if voice != d.voice:
                    d.voice = voice
                    d.stored_revision += 1
                    self.write_formation(c, d)
