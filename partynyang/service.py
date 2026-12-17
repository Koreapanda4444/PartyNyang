from __future__ import annotations

import time
import uuid

from sqlalchemy import delete, insert, select, update

from .db import games, guilds, outbox, parties, receipts, reminders
from .domain import (
    Actor,
    Party,
    VoiceConflict,
    check_teams,
    default_settings,
    default_voice_map,
    has_confirmed_teams,
    require,
    reroll_teams,
    validate_pairs,
    validate_party,
    validate_settings,
)
from .team_store import TeamStore


class Service(TeamStore):
    def __init__(self, db, clock=time.time):
        self.db, self.clock = db, clock

    def settings(self, guild_id, conn=None):
        if conn is None:
            with self.db.engine.connect() as c:
                return self.settings(str(guild_id), c)
        data = conn.execute(
            select(guilds.c.settings).where(guilds.c.id == str(guild_id))
        ).scalar_one_or_none()
        result = default_settings()
        result.update(data or {})
        return result

    def is_manager(self, actor, settings):
        return actor.admin or bool(set(actor.roles) & set(settings["manager_roles"]))

    def authorize(self, p, actor, action, settings):
        require(p.guild_id == actor.guild_id, "다른 서버의 모집에는 접근할 수 없습니다.")
        if action in {"join", "leave", "ready", "resign"}:
            return
        if action == "adopt":
            require(actor.admin and not p.leader, "모집장이 없는 모집만 서버 관리자가 인수할 수 있습니다.")
            return
        if action in {"deputy_add", "deputy_remove", "transfer", "cancel", "delete"}:
            require(actor.id == p.leader or actor.admin, "모집장 또는 서버 관리자만 사용할 수 있습니다.")
        else:
            require(
                actor.id == p.leader or actor.id in p.deputies or self.is_manager(actor, settings),
                "모집장, 부모집장 또는 서버 관리 권한이 필요합니다.",
            )

    def configure(self, actor, patch, *, expected=None):
        require(actor.admin, "서버 관리자만 설정을 변경할 수 있습니다.")
        with self.db.transaction() as c:
            s = self.settings(actor.guild_id, c)
            require(
                expected is None or all(s.get(key) == value for key, value in expected.items()),
                "서버 설정이 변경되었습니다. 새로고침한 뒤 다시 수정하세요.",
            )
            require(set(patch) <= set(s), "지원하지 않는 설정 항목입니다.")
            s.update(patch)
            validate_settings(s)
            c.execute(delete(guilds).where(guilds.c.id == actor.guild_id))
            c.execute(insert(guilds).values(id=actor.guild_id, settings=s))
        return s

    def get(self, party_id, guild_id=None, conn=None):
        if conn is None:
            with self.db.engine.connect() as c:
                return self.get(party_id, guild_id, c)
        data = conn.execute(select(parties.c.data).where(parties.c.id == party_id)).scalar_one_or_none()
        require(data is not None, "모집을 찾을 수 없습니다.")
        p = Party.load(data)
        require(guild_id is None or p.guild_id == str(guild_id), "다른 서버의 모집에는 접근할 수 없습니다.")
        return p

    def list(self, guild_id=None, active=False, *, include_deleted=False):
        with self.db.engine.connect() as c:
            query = select(parties.c.data)
            if guild_id is not None:
                query = query.where(parties.c.guild_id == str(guild_id))
            rows = [Party.load(row) for row in c.execute(query).scalars()]
            return [p for p in rows if (not active or p.active) and (include_deleted or p.phase != "deleted")]

    def save(self, c, p):
        p.revision += 1
        p.dirty = True
        c.execute(update(parties).where(parties.c.id == p.id).values(data=p.dump()))
        self.queue_result(c, "p:" + p.id, p)

    def emit(self, c, p, kind, payload=None):
        if kind != "promoted":
            pending = c.execute(
                select(outbox.c.id, outbox.c.payload).where(
                    outbox.c.party_id == p.id, outbox.c.kind == kind, outbox.c.state == "pending"
                )
            ).first()
            if pending:
                if kind == "reminder" and payload and payload.get("manual"):
                    c.execute(update(outbox).where(outbox.c.id == pending.id).values(payload=payload))
                return
        c.execute(
            insert(outbox).values(
                party_id=p.id,
                kind=kind,
                payload=payload or {},
                created=self.clock(),
                state="pending",
                attempts=0,
            )
        )

    def game_list(self, guild_id):
        with self.db.engine.connect() as c:
            return list(
                c.execute(
                    select(games).where(games.c.guild_id == str(guild_id)).order_by(games.c.name)
                ).mappings()
            )

    def game_edit(self, actor, name, role_id=None, *, new_name=None, remove=False):
        name = name.strip()
        new_name = new_name.strip() if new_name is not None else None
        require(actor.admin, "서버 관리자만 게임을 관리할 수 있습니다.")
        require(0 < len(name) <= 100, "게임 이름은 1~100자입니다.")
        with self.db.transaction() as c:
            if remove:
                c.execute(delete(games).where(games.c.guild_id == actor.guild_id, games.c.name == name))
                return
            target = new_name or name
            require(0 < len(target) <= 100, "게임 이름은 1~100자입니다.")
            if new_name and new_name != name:
                require(
                    c.execute(
                        select(games).where(games.c.guild_id == actor.guild_id, games.c.name == target)
                    ).first()
                    is None,
                    "이미 등록된 게임 이름입니다.",
                )
            c.execute(delete(games).where(games.c.guild_id == actor.guild_id, games.c.name == name))
            c.execute(insert(games).values(guild_id=actor.guild_id, name=target, role_id=role_id))

    def game_role(self, p, conn=None):
        if conn is None:
            with self.db.engine.connect() as c:
                return self.game_role(p, c)
        return conn.execute(
            select(games.c.role_id).where(games.c.guild_id == p.guild_id, games.c.name == p.game)
        ).scalar_one_or_none()

    def effective_role(self, p):
        return self.game_role(p) if p.mention_role_source == "auto" else p.mention_role

    def assign_mention(self, c, p, actor, role=None, *, automatic=False):
        registered = self.game_role(p, c)
        role = registered if automatic else (str(role) if role is not None else None)
        require(
            role is None or (role.isdecimal() and role != p.guild_id),
            "서버 전체 역할은 알림 대상으로 지정할 수 없습니다.",
        )
        require(
            automatic
            or role is None
            or role == registered
            or actor.admin
            or actor.mention_everyone
            or role in actor.mention_roles,
            "직접 멘션할 권한이 있는 역할이나 등록된 게임 알림 역할을 선택하세요.",
        )
        p.mention_role = role
        p.mention_role_source = "auto" if automatic else "custom"
        p.mention_role_set_by = actor.id if not automatic and role else None

    def create(
        self,
        actor: Actor,
        channel_id,
        game,
        title,
        capacity,
        *,
        request_id=None,
        immediate_start=False,
        immediate_close=False,
        host_join=True,
        allow_shared_voice=False,
        **options,
    ):
        now = self.clock()
        with self.db.transaction() as c:
            s = self.settings(actor.guild_id, c)
            if request_id:
                existing_id = c.execute(
                    select(receipts.c.party_id).where(receipts.c.id == str(request_id))
                ).scalar_one_or_none()
                if existing_id:
                    return self.get(existing_id, actor.guild_id, c)
            require(
                not s["creator_roles"] or actor.admin or bool(set(actor.roles) & set(s["creator_roles"])),
                "모집 생성 역할이 필요합니다.",
            )
            existing = [
                Party.load(x)
                for x in c.execute(
                    select(parties.c.data).where(parties.c.guild_id == actor.guild_id)
                ).scalars()
            ]
            require(
                sum(p.active and p.leader == actor.id for p in existing) < s["concurrent_limit"],
                "동시 모집 생성 제한에 도달했습니다.",
            )
            p = Party(
                id=uuid.uuid4().hex[:16],
                guild_id=actor.guild_id,
                channel_id=str(channel_id),
                leader=actor.id,
                game=game.strip(),
                title=title.strip(),
                capacity=capacity,
                created_at=now,
                reminder_enabled=s["reminder_enabled"],
                reminder_minutes=s["reminder_minutes"],
                delete_previous=s["delete_previous"],
                repeat_mentions=s["repeat_mentions"],
            )
            self.assign_mention(c, p, actor, automatic=True)
            p.voice_defaults = default_voice_map(s)
            p.voice = default_voice_map(s, p.team_count)
            p.reconcile()
            if s["auto_close_minutes"]:
                p.closes_at = now + s["auto_close_minutes"] * 60
            for key, value in options.items():
                require(
                    key
                    in {
                        "description",
                        "starts_at",
                        "closes_at",
                        "mention_role",
                        "reminder_minutes",
                        "reminder_enabled",
                        "voice",
                    },
                    "잘못된 생성 옵션입니다.",
                )
                if key == "mention_role":
                    self.assign_mention(c, p, actor, value)
                elif key == "voice":
                    p.voice.update(value)
                else:
                    setattr(p, key, value)
            if immediate_start:
                p.starts_at = now
            if immediate_close:
                p.closes_at = now
                p.accepting = False
            for team, channel in p.voice.items():
                conflicts = self.voice_conflicts(p.id, p.guild_id, channel, team=team, conn=c)
                if conflicts and not allow_shared_voice:
                    raise VoiceConflict(channel, conflicts)
            require(p.capacity <= s["max_capacity"], "서버 최대 모집 인원을 초과했습니다.")
            require(p.reminder_minutes >= s["min_reminder_minutes"], "서버 최소 알림 간격을 확인하세요.")
            if host_join:
                p.participants.append(actor.id)
            validate_party(p, s)
            require(not p.closes_at or p.closes_at >= now, "마감 시간은 미래여야 합니다.")
            require(not p.starts_at or p.starts_at >= now, "시작 시간은 미래여야 합니다.")
            if p.reminder_enabled and p.remindable:
                p.next_reminder = now + p.reminder_minutes * 60
            c.execute(insert(parties).values(id=p.id, guild_id=p.guild_id, data=p.dump()))
            self.emit(c, p, "created")
            if len(p.participants) == p.capacity:
                self.emit(c, p, "full")
            if request_id:
                c.execute(insert(receipts).values(id=str(request_id), party_id=p.id, created=now))
        return p

    def execute(self, party_id, actor, action, *, expected_revision=None, request_id=None, **args):
        now = self.clock()
        with self.db.transaction() as c:
            p = self.get(party_id, actor.guild_id, c)
            s = self.settings(p.guild_id, c)
            self.authorize(p, actor, action, s)
            if (
                request_id
                and c.execute(select(receipts.c.id).where(receipts.c.id == str(request_id))).first()
            ):
                return p
            require(p.active or action == "delete", "종료·취소된 모집은 변경할 수 없습니다.")
            if expected_revision is not None:
                require(
                    p.revision == expected_revision,
                    "다른 관리자가 먼저 변경했습니다. 메뉴를 다시 열어 주세요.",
                )
            old_members = p.participants.copy()
            was_full = len(p.participants) == p.capacity
            was_ready = p.ready_active and bool(p.participants) and set(p.ready) == set(p.participants)
            was_remindable = p.remindable
            self._apply(c, p, actor, action, args, s, now)
            promoted = []
            if p.active:
                while p.waiting and len(p.participants) < p.capacity:
                    u = p.waiting.pop(0)
                    p.participants.append(u)
                    promoted.append(u)
            p.reconcile(old_members)
            if p.reminder_enabled and p.remindable and (not was_remindable or p.next_reminder is None):
                p.next_reminder = now + p.reminder_minutes * 60
            if promoted:
                self.emit(c, p, "promoted", {"users": promoted})
            if not was_full and len(p.participants) == p.capacity and p.active:
                self.emit(c, p, "full")
            all_ready = p.ready_active and bool(p.participants) and set(p.ready) == set(p.participants)
            if all_ready and not was_ready:
                self.emit(c, p, "ready")
            validate_party(p, s)
            self.save(c, p)
            if request_id:
                c.execute(insert(receipts).values(id=str(request_id), party_id=p.id, created=now))
        return p

    def _apply(self, c, p, actor, action, a, s, now):
        handler = getattr(self, "_" + action, None)
        require(handler is not None, "지원하지 않는 작업입니다.")
        handler(c, p, actor, a, s, now)

    def _join(self, c, p, actor, a, s, now):
        require(p.accepting, "현재 신규 참가를 받지 않습니다.")
        self._add(c, p, actor, {"user": actor.id}, s, now)

    def _add(self, c, p, actor, a, s, now):
        user = str(a["user"])
        require(user not in p.participants + p.waiting, "이미 참가 또는 대기 중입니다.")
        (p.participants if len(p.participants) < p.capacity else p.waiting).append(user)

    def _leave(self, c, p, actor, a, s, now):
        self._remove(c, p, actor, {"user": actor.id}, s, now)

    def _remove(self, c, p, actor, a, s, now):
        user = str(a["user"])
        require(user in p.participants + p.waiting, "참가 또는 대기 중인 사용자가 아닙니다.")
        p.participants = [u for u in p.participants if u != user]
        p.waiting = [u for u in p.waiting if u != user]

    def _queue(self, c, p, actor, a, s, now):
        users = list(map(str, a["users"]))
        require(
            len(users) == len(set(users)) and set(users) == set(p.waiting),
            "모든 대기자를 중복 없이 지정하세요.",
        )
        p.waiting = users

    def _edit(self, c, p, actor, a, s, now):
        a = dict(a)
        if a.pop("immediate_start", False):
            a["starts_at"] = now
        if a.pop("immediate_close", False):
            a["closes_at"] = now
        allowed = {"game", "title", "description", "starts_at", "closes_at"}
        require(set(a) <= allowed, "수정할 수 없는 필드입니다.")
        for field in ("starts_at", "closes_at"):
            if field in a and a[field] is not None:
                require(
                    a[field] >= now or a[field] == getattr(p, field), "이미 지난 일정으로 변경할 수 없습니다."
                )
        if "game" in a and a["game"] != p.game:
            self._team_reset(c, p, actor, {}, s, now)
            if p.mention_role_source != "custom":
                p.game = a["game"].strip()
                self.assign_mention(c, p, actor, automatic=True)
        if "starts_at" in a and a["starts_at"] != p.starts_at:
            p.soon_sent_for = None
            p.starts_overdue = False
            c.execute(
                delete(outbox).where(
                    outbox.c.party_id == p.id, outbox.c.kind == "soon", outbox.c.state == "pending"
                )
            )
            self.emit(c, p, "schedule")
        for key, value in a.items():
            setattr(p, key, value)

    def _capacity(self, c, p, actor, a, s, now):
        capacity = int(a["capacity"])
        require(1 <= capacity <= s["max_capacity"], "서버 최대 인원을 확인하세요.")
        keep = a.get("keep")
        if keep is not None:
            keep = list(map(str, keep))
            require(
                len(keep) == len(set(keep)) and set(keep) <= set(p.participants) and len(keep) <= capacity,
                "유지할 참가자 또는 정원을 확인하세요.",
            )
            ordered = [u for u in p.participants if u in keep] + [u for u in p.participants if u not in keep]
        else:
            ordered = p.participants.copy()
        if len(ordered) > capacity:
            p.participants, overflow = ordered[:capacity], ordered[capacity:]
            p.waiting = overflow + p.waiting
        p.capacity = capacity
        if p.teams:
            p.team_confirmed = False
            p.team_stale = True
        self.emit(c, p, "capacity")

    def _deputy_add(self, c, p, actor, a, s, now):
        user = str(a["user"])
        require(user in p.participants and user != p.leader, "부모집장은 모집장 외의 현재 참가자여야 합니다.")
        require(user not in p.deputies, "이미 부모집장입니다.")
        p.deputies.append(user)

    def _deputy_remove(self, c, p, actor, a, s, now):
        require(str(a["user"]) in p.deputies, "부모집장이 아닙니다.")
        p.deputies.remove(str(a["user"]))

    def _resign(self, c, p, actor, a, s, now):
        self._deputy_remove(c, p, actor, {"user": actor.id}, s, now)

    def _transfer(self, c, p, actor, a, s, now):
        user = str(a["user"])
        require(user in p.participants and user != p.leader, "위임할 현재 참가자를 선택하세요.")
        old = p.leader
        p.leader = user
        p.deputies = [u for u in p.deputies if u != user]
        if a.get("keep", True) and old in p.participants and old not in p.deputies:
            p.deputies.append(old)

    def _adopt(self, c, p, actor, a, s, now):
        p.leader = actor.id
        p.deputies = [u for u in p.deputies if u != actor.id]

    def member_departed(self, guild_id, user):
        user = str(user)
        with self.db.transaction() as c:
            rows = (
                c.execute(select(parties.c.data).where(parties.c.guild_id == str(guild_id))).scalars().all()
            )
            for data in rows:
                p = Party.load(data)
                if not p.active or user not in [p.leader] + p.deputies + p.participants + p.waiting:
                    continue
                old = p.participants.copy()
                was_ready = p.ready_active and bool(p.participants) and set(p.ready) == set(p.participants)
                p.participants = [u for u in p.participants if u != user]
                p.waiting = [u for u in p.waiting if u != user]
                p.deputies = [u for u in p.deputies if u != user]
                if user == p.leader:
                    p.leader = p.deputies.pop(0) if p.deputies else ""
                promoted = []
                while p.waiting and len(p.participants) < p.capacity:
                    u = p.waiting.pop(0)
                    p.participants.append(u)
                    promoted.append(u)
                p.reconcile(old)
                if (
                    not was_ready
                    and p.ready_active
                    and p.participants
                    and set(p.ready) == set(p.participants)
                ):
                    self.emit(c, p, "ready")
                if promoted:
                    self.emit(c, p, "promoted", {"users": promoted})
                if p.reminder_enabled and p.remindable and p.next_reminder is None:
                    p.next_reminder = self.clock() + p.reminder_minutes * 60
                self.save(c, p)

    def _close(self, c, p, actor, a, s, now):
        p.accepting = False

    def _reopen(self, c, p, actor, a, s, now):
        p.accepting = True
        p.closes_at = None

    def _start(self, c, p, actor, a, s, now):
        require(p.phase == "lobby", "이미 게임이 시작되었습니다.")
        require(
            len(p.participants) == p.capacity or a.get("confirmed"), "정원이 부족합니다. 확인 후 시작하세요."
        )
        p.phase, p.accepting, p.started_at = "playing", False, now
        p.starts_overdue = False
        p.closes_at = None

    def _end(self, c, p, actor, a, s, now):
        p.phase, p.accepting, p.ended_at = "ended", False, now
        p.waiting, p.next_reminder, p.ready_active = [], None, False
        c.execute(delete(outbox).where(outbox.c.party_id == p.id, outbox.c.state == "pending"))

    def _cancel(self, c, p, actor, a, s, now):
        self._end(c, p, actor, a, s, now)
        p.phase = "cancelled"
        self.emit(c, p, "cancelled")

    def _delete(self, c, p, actor, a, s, now):
        self._end(c, p, actor, a, s, now)
        p.phase = "deleted"

    def _team_form(self, c, p, actor, a, s, now):
        count = int(a.get("count", len(p.teams) or 2))
        size = int(a.get("size", p.team_size or max(1, len(p.participants) // count)))
        mode = a.get("mode", p.team_mode)
        targets = a.get("targets", p.participants)
        uneven = a.get("uneven", p.team_uneven)
        teams, p.reroll_repeated = reroll_teams(p, count, size, targets, mode, uneven=uneven)
        p.teams, p.targets, p.team_size, p.team_mode = teams, list(targets), size, mode
        for n in range(p.team_count, count):
            if str(n) in p.voice_defaults:
                p.voice[str(n)] = p.voice_defaults[str(n)]
        p.team_count = count
        p.team_uneven = uneven
        p.team_names = (p.team_names + [f"{i + 1}팀" for i in range(len(p.team_names), count)])[:count]
        p.team_confirmed, p.team_stale = False, False
        p.voice = {k: v for k, v in p.voice.items() if k == "common" or int(k) < count}

    def _team_apply(self, c, p, actor, a, s, now):
        """Save a private preview atomically, without changing recruitment membership."""
        changed = p.teams != a["teams"] or p.targets != a["targets"] or p.groups != a["pairs"]
        if changed:
            p.ready_active, p.ready = False, []
            p.ready_round += 1
        p.targets = list(a["targets"])
        p.groups = [list(pair) for pair in a["pairs"]]
        validate_pairs(p.groups, p.targets)
        p.teams = [list(team) for team in a["teams"]]
        for n in range(p.team_count, len(p.teams)):
            if str(n) in p.voice_defaults:
                p.voice[str(n)] = p.voice_defaults[str(n)]
        p.team_count = len(p.teams)
        p.team_size, p.team_mode = a["size"], a["mode"]
        p.team_uneven = bool(a["uneven"])
        p.locks = dict(a["locks"])
        p.team_names = list(a["names"])
        require(len(p.team_names) == len(p.teams), "팀 이름 개수를 확인하세요.")
        require(len(p.targets) == len(set(p.targets)), "편성 참가자가 중복되었습니다.")
        p.team_stale = False
        check_teams(p)
        p.team_confirmed = True
        p.voice = {k: v for k, v in p.voice.items() if k == "common" or int(k) < len(p.teams)}
        if a.get("result_channel"):
            self.queue_result(c, "p:" + p.id, p, channel_id=str(a["result_channel"]))

    def _group_add(self, c, p, actor, a, s, now):
        users = list(map(str, a["users"]))
        validate_pairs(p.groups + [users], p.participants)
        p.groups.append(users)
        p.team_mode = "balance"
        p.team_confirmed = False

    def _group_remove(self, c, p, actor, a, s, now):
        index = int(a["index"])
        require(0 <= index < len(p.groups), "맞밸 그룹을 찾을 수 없습니다.")
        p.groups.pop(index)
        p.team_confirmed = False

    def _group_edit(self, c, p, actor, a, s, now):
        index = int(a["index"])
        users = list(map(str, a["users"]))
        require(0 <= index < len(p.groups), "맞밸 그룹이 변경되었습니다. 새로고침하세요.")
        validate_pairs([g for i, g in enumerate(p.groups) if i != index] + [users], p.participants)
        p.groups[index] = users
        p.team_confirmed = False

    def _group_clear(self, c, p, actor, a, s, now):
        p.groups = []
        p.team_confirmed = False

    def _team_reset(self, c, p, actor, a, s, now):
        p.teams, p.team_names, p.targets, p.groups, p.locks = [], [], [], [], {}
        p.team_confirmed, p.team_stale = False, False
        p.team_size = 0
        p.reroll_repeated = False

    def _team_confirm(self, c, p, actor, a, s, now):
        if p.team_stale:
            flat = [u for team in p.teams for u in team]
            require(
                set(flat) == set(p.participants) and all(len(t) == p.team_size for t in p.teams),
                "참가자가 변경되었습니다. 빈 팀 자리에 참가자를 배치하거나 재편성하세요.",
            )
            p.targets, p.team_stale = p.participants.copy(), False
        check_teams(p)
        p.team_confirmed = True
        self.emit(c, p, "teams")

    def _team_name(self, c, p, actor, a, s, now):
        index = int(a["team"])
        require(
            0 <= index < len(p.teams) and 0 < len(a["name"].strip()) <= 50, "팀 번호 또는 이름을 확인하세요."
        )
        p.team_names[index] = a["name"].strip()

    def _team_lock(self, c, p, actor, a, s, now):
        user = str(a["user"])
        if a.get("team") is None:
            p.locks.pop(user, None)
        else:
            t = int(a["team"])
            require(0 <= t < len(p.teams) and user in p.teams[t], "현재 배치된 팀에만 고정할 수 있습니다.")
            p.locks[user] = t
        p.team_confirmed = False

    def _team_move(self, c, p, actor, a, s, now):
        user, dest = str(a["user"]), int(a["team"])
        require(0 <= dest < len(p.teams), "팀 번호를 확인하세요.")
        src = next((i for i, t in enumerate(p.teams) if user in t), None)
        require(user in p.participants and src != dest, "이동할 참가자를 확인하세요.")
        swap = a.get("swap")
        require(user not in p.locks or p.locks[user] == dest, "고정된 팀원은 먼저 고정을 해제하세요.")
        if swap:
            require(src is not None, "교환할 사용자는 이미 팀에 배치되어 있어야 합니다.")
            swap = str(swap)
            require(swap in p.teams[dest], "교환할 사용자가 대상 팀에 없습니다.")
            require(swap not in p.locks or p.locks[swap] == src, "교환할 팀원의 고정을 해제하세요.")
            p.teams[dest].remove(swap)
            p.teams[src].append(swap)
        else:
            require(len(p.teams[dest]) < p.team_size, "대상 팀이 가득 찼습니다. 팀원 교환을 사용하세요.")
        if src is not None:
            p.teams[src].remove(user)
        p.teams[dest].append(user)
        if p.team_mode == "balance":
            for group in p.groups:
                positions = [i for u in group for i, t in enumerate(p.teams) if u in t]
                require(len(positions) == len(set(positions)), "이 이동은 맞밸 조건과 충돌합니다.")
        p.team_confirmed = False

    def voice_conflicts(self, party_id, guild_id, channel_id, *, team="common", conn=None):
        if conn is None:
            with self.db.engine.connect() as c:
                return self.voice_conflicts(party_id, guild_id, str(channel_id), team=str(team), conn=c)
        result = []
        for data in conn.execute(select(parties.c.data).where(parties.c.guild_id == str(guild_id))).scalars():
            other = Party.load(data)
            if not other.active:
                continue
            for key, value in other.voice.items():
                if value != str(channel_id):
                    continue
                own = other.id == party_id
                if own and key == str(team):
                    continue
                result.append(
                    {
                        "party_id": other.id,
                        "channel_id": str(channel_id),
                        "source_channel": other.channel_id,
                        "title": other.title,
                        "team": "공용" if key == "common" else other.team_names[int(key)],
                        "own": own,
                    }
                )
        result.extend(self.formation_voice_conflicts(conn, party_id, guild_id, channel_id, str(team)))
        return result

    def _voice(self, c, p, actor, a, s, now):
        key, channel = str(a.get("team", "common")), a.get("channel")
        require(key == "common" or (key.isdigit() and int(key) < p.team_count), "설정할 팀을 확인하세요.")
        if channel:
            require(
                not s["voice_channels"] or str(channel) in s["voice_channels"],
                "서버에서 허용하지 않은 통화방입니다.",
            )
            conflicts = self.voice_conflicts(p.id, p.guild_id, str(channel), team=key, conn=c)
            if conflicts and not a.get("allow_shared", False):
                raise VoiceConflict(channel, conflicts)
            p.voice[key] = str(channel)
        else:
            p.voice.pop(key, None)

    def _ready_start(self, c, p, actor, a, s, now):
        p.ready_active, p.ready = True, []
        p.ready_round += 1

    def _ready_cancel(self, c, p, actor, a, s, now):
        p.ready_active, p.ready = False, []
        p.ready_round += 1

    def _ready(self, c, p, actor, a, s, now):
        require("round_id" not in a or has_confirmed_teams(p), "편성이 변경되었습니다. 다시 확정하세요.")
        require("round_id" not in a or actor.id in p.targets, "편성에 포함된 참가자만 응답할 수 있습니다.")
        require(
            a.get("round_id", p.ready_round) == p.ready_round,
            "새 준비 확인이 시작되었습니다. 최신 버튼을 사용하세요.",
        )
        require(p.ready_active and actor.id in p.participants, "준비 확인 중인 참가자만 응답할 수 있습니다.")
        if actor.id in p.ready:
            p.ready.remove(actor.id)
        else:
            p.ready.append(actor.id)

    def _reminder(self, c, p, actor, a, s, now):
        if "reminder_minutes" in a:
            require(a["reminder_minutes"] >= s["min_reminder_minutes"], "서버 최소 알림 간격을 확인하세요.")
        allowed = {
            "reminder_enabled",
            "reminder_mode",
            "reminder_minutes",
            "reminder_channel",
            "delete_previous",
            "repeat_mentions",
            "mention_role",
            "mention_role_source",
            "events",
        }
        require(set(a) <= allowed, "지원하지 않는 알림 설정입니다.")
        if "mention_role_source" in a:
            require(a["mention_role_source"] == "auto", "게임 기본 알림 역할을 선택하세요.")
            self.assign_mention(c, p, actor, automatic=True)
        elif "mention_role" in a:
            self.assign_mention(c, p, actor, a["mention_role"])
        for key, value in a.items():
            if key not in {"mention_role", "mention_role_source"}:
                setattr(p, key, value)
        p.next_reminder = now + p.reminder_minutes * 60 if p.reminder_enabled and p.remindable else None

    def _instant(self, c, p, actor, a, s, now):
        require(p.remindable, "현재 모집 알림을 보낼 수 없는 상태입니다.")
        require(
            p.last_instant is None or now - p.last_instant >= s["instant_cooldown"],
            f"즉시 알림은 {s['instant_cooldown']}초마다 사용할 수 있습니다.",
        )
        p.last_instant = now
        self.emit(c, p, "reminder", {"manual": True, "mode": "reminder"})

    def tick(self):
        now = self.clock()
        with self.db.transaction() as c:
            for data in c.execute(select(parties.c.data)).scalars().all():
                p = Party.load(data)
                if not p.active:
                    continue
                changed = False
                if p.closes_at and p.closes_at <= now:
                    p.accepting, p.closes_at, p.next_reminder = False, None, None
                    changed = True
                if (
                    p.phase == "lobby"
                    and p.starts_at is not None
                    and now >= p.starts_at
                    and not p.starts_overdue
                ):
                    p.starts_overdue = True
                    changed = True
                s = self.settings(p.guild_id, c)
                if p.reminder_minutes < s["min_reminder_minutes"]:
                    p.reminder_minutes = s["min_reminder_minutes"]
                    if p.reminder_enabled and p.remindable:
                        p.next_reminder = now + p.reminder_minutes * 60
                    changed = True
                if (
                    p.phase == "lobby"
                    and p.starts_at
                    and now < p.starts_at
                    and now >= p.starts_at - s["before_start_minutes"] * 60
                    and p.soon_sent_for != p.starts_at
                ):
                    self.emit(c, p, "soon")
                    p.soon_sent_for = p.starts_at
                    changed = True
                if (
                    p.reminder_enabled
                    and p.remindable
                    and (p.next_reminder is None or p.next_reminder <= now)
                ):
                    self.emit(c, p, "reminder")
                    p.next_reminder = now + max(p.reminder_minutes, s["min_reminder_minutes"]) * 60
                    changed = True
                if changed:
                    self.save(c, p)

    def message_state(self, party_id, **values):
        with self.db.transaction() as c:
            p = self.get(party_id, conn=c)
            for key, value in values.items():
                require(
                    key in {"message_id", "reminder_message_id", "reminder_message_channel", "dirty"},
                    "변경할 수 없는 내부 항목입니다.",
                )
                setattr(p, key, value)
            c.execute(update(parties).where(parties.c.id == p.id).values(data=p.dump()))

    def request_bump(self, party_id, actor=None, *, request_id=None, automatic=False):
        now = self.clock()
        with self.db.transaction() as c:
            p = self.get(party_id, actor.guild_id if actor else None, c)
            s = self.settings(p.guild_id, c)
            if not automatic:
                require(actor is not None, "끌어올리기 권한이 필요합니다.")
                self.authorize(p, actor, "bump", s)
            if (
                request_id
                and c.execute(select(receipts.c.id).where(receipts.c.id == str(request_id))).first()
            ):
                return p
            if automatic and (
                not p.remindable or not p.reminder_enabled or p.reminder_mode != "bump" or p.bump_job
            ):
                return None
            require(p.active, "종료·취소·삭제된 모집은 끌어올릴 수 없습니다.")
            require(p.message_id is not None, "원본 모집 게시가 완료된 뒤 사용하세요.")
            require(p.bump_job is None, "이전 끌어올리기 작업을 복구·정리 중입니다. 잠시 후 다시 시도하세요.")
            remaining = s["bump_cooldown"] - (now - p.last_bump) if p.last_bump is not None else 0
            if automatic and remaining > 0:
                return None
            require(
                remaining <= 0, f"끌어올리기는 {max(1, int(remaining + 0.999))}초 후 다시 사용할 수 있습니다."
            )
            p.bump_job = dict(
                token=uuid.uuid4().hex[:20],
                old_message_id=p.message_id,
                new_message_id=None,
                channel_id=p.channel_id,
                state="pending",
                created=now,
                started=None,
                retry_after=0,
                automatic=automatic,
            )
            self.message_state_in(c, p)
            if request_id:
                c.execute(insert(receipts).values(id=str(request_id), party_id=p.id, created=now))
            return p

    def update_bump(self, party_id, token, **values):
        with self.db.transaction() as c:
            p = self.get(party_id, conn=c)
            require(p.bump_job and p.bump_job["token"] == token, "끌어올리기 작업이 변경되었습니다.")
            require(
                set(values) <= {"state", "new_message_id", "started", "retry_after", "links_indexed"},
                "잘못된 교체 상태입니다.",
            )
            p.bump_job = {**p.bump_job, **values}
            if values.get("links_indexed"):
                p.source_links_indexed = True
            self.message_state_in(c, p)
            return p

    def adopt_bump(self, party_id, token):
        with self.db.transaction() as c:
            p = self.get(party_id, conn=c)
            job = p.bump_job
            require(
                job and job["token"] == token and job["new_message_id"],
                "새 모집 메시지를 확인하지 못했습니다.",
            )
            if job["state"] == "cleanup":
                return p
            require(p.message_id == job["old_message_id"], "원본 모집 메시지가 이미 변경되었습니다.")
            p.message_id, p.source_token = job["new_message_id"], token
            p.last_bump, p.dirty = self.clock(), True
            p.bump_job = {**job, "state": "cleanup", "retry_after": 0}
            self.message_state_in(c, p)
            return p

    def clear_bump(self, party_id, token):
        with self.db.transaction() as c:
            p = self.get(party_id, conn=c)
            if p.bump_job and p.bump_job["token"] == token:
                p.bump_job = None
                self.message_state_in(c, p)
            return p

    def record_source_link(self, party_id, message_id, channel_id, source_id):
        with self.db.transaction() as c:
            p = self.get(party_id, conn=c)
            p.linked_messages[str(message_id)] = {"channel_id": str(channel_id), "source_id": source_id}
            self.message_state_in(c, p)

    def update_source_link(self, party_id, message_id, source_id, *, remove=False):
        with self.db.transaction() as c:
            p = self.get(party_id, conn=c)
            if message_id in p.linked_messages:
                if remove:
                    p.linked_messages.pop(message_id)
                else:
                    p.linked_messages[message_id]["source_id"] = source_id
                self.message_state_in(c, p)

    def mark_clean(self, party_id, revision):
        with self.db.transaction() as c:
            p = self.get(party_id, conn=c)
            if p.revision == revision:
                p.dirty = False
                c.execute(update(parties).where(parties.c.id == p.id).values(data=p.dump()))

    def claim_event(self, *, exclude=()):
        with self.db.transaction() as c:
            row = (
                c.execute(
                    select(outbox)
                    .where(outbox.c.state == "pending", outbox.c.id.not_in(exclude))
                    .order_by(outbox.c.id)
                    .limit(1)
                )
                .mappings()
                .first()
            )
            if row:
                c.execute(
                    update(outbox)
                    .where(outbox.c.id == row["id"])
                    .values(state="sending", attempts=row["attempts"] + 1)
                )
                return dict(row)
        return None

    def finish_event(self, event_id, state="done"):
        with self.db.transaction() as c:
            c.execute(update(outbox).where(outbox.c.id == event_id).values(state=state))

    def restore(self):
        with self.db.transaction() as c:
            c.execute(update(outbox).where(outbox.c.state == "sending").values(state="uncertain"))
            for data in c.execute(select(parties.c.data)).scalars().all():
                p = Party.load(data)
                if p.phase != "deleted":
                    p.dirty = True
                    c.execute(update(parties).where(parties.c.id == p.id).values(data=p.dump()))
                self.queue_result(c, "p:" + p.id, p)
            self.restore_formations(c)

    def _voice_clear(self, c, p, actor, a, s, now):
        p.voice = {}

    def _voice_restore(self, c, p, actor, a, s, now):
        rooms = default_voice_map(s, p.team_count)
        for key, channel in rooms.items():
            conflicts = self.voice_conflicts(p.id, p.guild_id, channel, team=key, conn=c)
            if conflicts and not a.get("allow_shared", False):
                raise VoiceConflict(channel, conflicts)
        p.voice, p.voice_defaults = rooms, default_voice_map(s)

    def channel_deleted(self, guild_id, channel_id):
        with self.db.transaction() as c:
            s = self.settings(guild_id, c)
            for key in ["recruitment_channel", "notification_channel", "default_voice"]:
                if s[key] == channel_id:
                    s[key] = None
            s["voice_channels"] = [v for v in s["voice_channels"] if v != channel_id]
            s["default_team_voice"] = {k: v for k, v in s["default_team_voice"].items() if v != channel_id}
            c.execute(delete(guilds).where(guilds.c.id == guild_id))
            c.execute(insert(guilds).values(id=guild_id, settings=s))
            for data in (
                c.execute(select(parties.c.data).where(parties.c.guild_id == guild_id)).scalars().all()
            ):
                p = Party.load(data)
                if not p.active:
                    continue
                p.voice = {k: v for k, v in p.voice.items() if v != channel_id}
                p.voice_defaults = {k: v for k, v in p.voice_defaults.items() if v != channel_id}
                if p.reminder_channel == channel_id:
                    p.reminder_channel = None
                if p.channel_id == channel_id:
                    p.phase, p.accepting, p.next_reminder = "cancelled", False, None
                    p.ended_at = self.clock()
                    p.waiting = []
                    c.execute(delete(outbox).where(outbox.c.party_id == p.id, outbox.c.state == "pending"))
                self.save(c, p)
                if p.channel_id == channel_id:
                    self.message_state_in(c, p, dirty=False)

    def message_state_in(self, c, p, **values):
        for key, value in values.items():
            setattr(p, key, value)
        c.execute(update(parties).where(parties.c.id == p.id).values(data=p.dump()))

    def role_deleted(self, guild_id, role_id):
        with self.db.transaction() as c:
            s = self.settings(guild_id, c)
            s["manager_roles"] = [r for r in s["manager_roles"] if r != role_id]
            c.execute(delete(guilds).where(guilds.c.id == guild_id))
            c.execute(insert(guilds).values(id=guild_id, settings=s))
            c.execute(
                update(games)
                .where(games.c.guild_id == guild_id, games.c.role_id == role_id)
                .values(role_id=None)
            )
            for data in (
                c.execute(select(parties.c.data).where(parties.c.guild_id == guild_id)).scalars().all()
            ):
                p = Party.load(data)
                if p.mention_role == role_id:
                    p.mention_role = None
                    self.save(c, p)

    def record_reminder(self, party_id, message_id, channel_id):
        with self.db.transaction() as c:
            p = self.get(party_id, conn=c)
            p.reminder_message_id, p.reminder_message_channel = message_id, channel_id
            self.message_state_in(c, p)
            c.execute(
                insert(reminders).values(party_id=party_id, message_id=message_id, channel_id=channel_id)
            )

    def reminder_history(self, party_id):
        with self.db.engine.connect() as c:
            return list(c.execute(select(reminders).where(reminders.c.party_id == party_id)).mappings())

    def forget_reminder(self, message_id):
        with self.db.transaction() as c:
            c.execute(delete(reminders).where(reminders.c.message_id == message_id))

    def reminder_recovery_jobs(self):
        with self.db.engine.connect() as c:
            return list(
                c.execute(
                    select(outbox).where(outbox.c.kind == "reminder", outbox.c.state == "uncertain")
                ).mappings()
            )

    def recover_reminder_ids(self, party_id, messages):
        with self.db.transaction() as c:
            p = self.get(party_id, conn=c)
            known = {
                r.message_id
                for r in c.execute(select(reminders.c.message_id).where(reminders.c.party_id == party_id))
            }
            for message_id, channel_id in messages:
                if message_id not in known:
                    c.execute(
                        insert(reminders).values(
                            party_id=party_id, message_id=message_id, channel_id=channel_id
                        )
                    )
                    known.add(message_id)
            all_rows = c.execute(select(reminders).where(reminders.c.party_id == party_id)).mappings().all()
            if all_rows:
                latest = max(all_rows, key=lambda r: int(r["message_id"]))
                p.reminder_message_id, p.reminder_message_channel = latest["message_id"], latest["channel_id"]
                self.save(c, p)
