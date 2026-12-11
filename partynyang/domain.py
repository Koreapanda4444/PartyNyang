from __future__ import annotations

import random
from dataclasses import asdict, dataclass, field
from datetime import datetime
from zoneinfo import ZoneInfo


class RuleError(ValueError):
    pass


def require(condition, message):
    if not condition:
        raise RuleError(message)


def parse_time(value: str) -> float | None:
    if not value.strip() or value.strip() == "-":
        return None
    try:
        dt = datetime.fromisoformat(value.strip())
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=ZoneInfo("Asia/Seoul"))
        return dt.timestamp()
    except ValueError as exc:
        raise RuleError("시간은 2026-12-20 21:00 형식으로 입력하세요. 기본 시간대는 한국입니다.") from exc


@dataclass
class Actor:
    id: str
    guild_id: str
    admin: bool = False
    roles: tuple[str, ...] = ()
    mention_everyone: bool = False
    mention_roles: tuple[str, ...] = ()


EVENTS = ["created", "full", "capacity", "schedule", "promoted", "soon", "teams", "ready", "cancelled"]


def default_settings():
    return dict(
        recruitment_channel=None,
        notification_channel=None,
        voice_channels=[],
        default_voice=None,
        creator_roles=[],
        manager_roles=[],
        max_capacity=100,
        concurrent_limit=3,
        auto_close_minutes=0,
        reminder_enabled=False,
        reminder_minutes=10,
        min_reminder_minutes=5,
        instant_cooldown=60,
        delete_previous=True,
        repeat_mentions=False,
        before_start_minutes=10,
        events={event: True for event in EVENTS},
    )


@dataclass
class Party:
    id: str
    guild_id: str
    channel_id: str
    leader: str
    game: str
    title: str
    capacity: int
    description: str = ""
    message_id: str | None = None
    deputies: list[str] = field(default_factory=list)
    participants: list[str] = field(default_factory=list)
    waiting: list[str] = field(default_factory=list)
    phase: str = "lobby"
    accepting: bool = True
    starts_at: float | None = None
    closes_at: float | None = None
    started_at: float | None = None
    ended_at: float | None = None
    created_at: float = 0
    teams: list[list[str]] = field(default_factory=list)
    team_names: list[str] = field(default_factory=list)
    team_size: int = 0
    targets: list[str] = field(default_factory=list)
    groups: list[list[str]] = field(default_factory=list)
    locks: dict[str, int] = field(default_factory=dict)
    team_mode: str = "random"
    team_confirmed: bool = False
    team_stale: bool = False
    voice: dict[str, str] = field(default_factory=dict)
    ready_active: bool = False
    ready: list[str] = field(default_factory=list)
    reminder_enabled: bool = False
    reminder_minutes: int = 10
    reminder_channel: str | None = None
    next_reminder: float | None = None
    reminder_message_id: str | None = None
    reminder_message_channel: str | None = None
    delete_previous: bool = True
    repeat_mentions: bool = False
    mention_role: str | None = None
    mention_role_source: str = "auto"
    mention_role_set_by: str | None = None
    last_instant: float | None = None
    soon_sent_for: float | None = None
    events: dict[str, bool] = field(default_factory=dict)
    revision: int = 0
    dirty: bool = True

    @classmethod
    def load(cls, data):
        data = dict(data)
        data.setdefault("mention_role_source", "legacy" if data.get("mention_role") else "auto")
        party = cls(**data)
        party.reconcile()
        return party

    def dump(self):
        return asdict(self)

    @property
    def active(self):
        return self.phase in {"lobby", "playing"}

    @property
    def status(self):
        if self.phase != "lobby":
            return {
                "playing": "게임 진행 중",
                "ended": "모집 종료",
                "cancelled": "모집 취소",
                "deleted": "삭제됨",
            }[self.phase]
        if not self.accepting:
            return "모집 마감"
        return "모집 완료" if len(self.participants) >= self.capacity else "모집 중"

    @property
    def remindable(self):
        return self.active and self.accepting and len(self.participants) < self.capacity

    def reconcile(self, old_members=None):
        members = set(self.participants)
        self.ready = [u for u in self.ready if u in members]
        self.deputies = [u for u in self.deputies if u in members]
        groups = [group for g in self.groups if len(group := [u for u in g if u in members]) >= 2]
        targets = [u for u in self.targets if u in members]
        changed_conditions = groups != self.groups or targets != self.targets
        self.groups, self.targets = groups, targets
        teams = [[u for u in team if u in members] for team in self.teams]
        changed = (
            changed_conditions
            or teams != self.teams
            or (old_members is not None and old_members != self.participants)
        )
        self.teams = teams
        self.locks = {
            u: t for u, t in self.locks.items() if u in members and type(t) is int and 0 <= t < len(teams)
        }
        self.team_names = [
            (self.team_names[i] if i < len(self.team_names) else f"{i + 1}팀") for i in range(len(teams))
        ]
        self.voice = {
            k: v for k, v in self.voice.items() if k == "common" or (k.isdecimal() and int(k) < len(teams))
        }
        if changed and teams:
            self.team_confirmed, self.team_stale = False, True
        if self.team_confirmed and not has_confirmed_teams(self):
            self.team_confirmed, self.team_stale = False, True
        if not self.remindable:
            self.next_reminder = None


def validate_settings(s):
    for key, low, high in [
        ("max_capacity", 1, 500),
        ("concurrent_limit", 1, 100),
        ("auto_close_minutes", 0, 525600),
        ("reminder_minutes", 5, 10080),
        ("min_reminder_minutes", 5, 10080),
        ("instant_cooldown", 60, 86400),
        ("before_start_minutes", 0, 10080),
    ]:
        require(type(s[key]) is int and low <= s[key] <= high, f"{key}: {low}~{high} 범위여야 합니다.")
    require(s["reminder_minutes"] >= s["min_reminder_minutes"], "기본 알림 간격이 최소 간격보다 짧습니다.")
    for key in ["reminder_enabled", "delete_previous", "repeat_mentions"]:
        require(type(s[key]) is bool, f"{key}는 true 또는 false여야 합니다.")
    require(
        set(s["events"]) <= set(EVENTS) and all(type(v) is bool for v in s["events"].values()),
        "잘못된 이벤트 설정입니다.",
    )


def validate_party(p: Party, settings):
    require(1 <= p.capacity <= 500, "모집 인원은 1~500명입니다.")
    require(0 < len(p.game.strip()) <= 100, "게임 이름은 1~100자입니다.")
    require(0 < len(p.title.strip()) <= 100, "제목은 1~100자입니다.")
    require(len(p.description) <= 1500, "설명은 최대 1500자입니다.")
    require(
        p.reminder_minutes >= 5 and p.reminder_minutes <= 10080,
        "알림 간격은 서버 최소 간격 이상, 최대 10080분입니다.",
    )
    require(
        not (p.starts_at and p.closes_at and p.closes_at > p.starts_at),
        "마감 시간은 시작 시간보다 늦을 수 없습니다.",
    )
    require(len(set(p.participants + p.waiting)) == len(p.participants + p.waiting), "참가자 중복입니다.")
    require(len(p.participants) <= p.capacity, "정원을 초과했습니다.")


def form_teams(p: Party, count: int, size: int, targets: list[str], mode: str):
    require(2 <= count <= 25 and 1 <= size <= 250, "팀 개수는 2~25, 팀당 인원은 1~250명입니다.")
    require(
        len(set(targets)) == len(targets) and set(targets) <= set(p.participants),
        "편성 대상은 현재 참가자여야 합니다.",
    )
    require(
        len(targets) == count * size,
        f"편성 대상 {len(targets)}명과 팀 정원 {count * size}명이 일치해야 합니다.",
    )
    require(mode in {"random", "balance"}, "지원하지 않는 편성 방식입니다.")
    groups = p.groups if mode == "balance" else []
    for g in groups:
        require(
            len(g) <= count and len(g) >= 2 and set(g) <= set(targets),
            "맞밸 그룹의 인원 또는 편성 대상을 확인하세요.",
        )
    require(set(p.locks) <= set(targets), "고정된 사용자가 편성 대상에 없습니다. 고정을 해제하세요.")
    for team in p.locks.values():
        require(0 <= team < count, "고정한 팀 번호가 새 팀 구성에 없습니다.")

    neighbors = {u: set() for u in targets}
    for group in groups:
        for u in group:
            neighbors[u].update(set(group) - {u})
    teams = [[] for _ in range(count)]
    assigned = {}
    for u, t in p.locks.items():
        require(len(teams[t]) < size, "고정된 팀원이 팀 정원을 초과합니다.")
        require(not any(assigned.get(v) == t for v in neighbors[u]), "맞밸 관계와 팀 고정이 충돌합니다.")
        teams[t].append(u)
        assigned[u] = t
    constrained = [u for u in targets if u not in assigned and neighbors[u]]
    random.shuffle(constrained)
    constrained.sort(key=lambda u: len(neighbors[u]), reverse=True)
    budget = 100000

    def place(index):
        nonlocal budget
        budget -= 1
        if budget < 0:
            raise RuleError(
                "조건 탐색 한도를 초과했습니다. 그룹 또는 고정 조건을 단순화하고 다시 시도하세요."
            )
        if index == len(constrained):
            return True
        u = constrained[index]
        choices = list(range(count))
        random.shuffle(choices)
        for t in choices:
            if len(teams[t]) < size and all(assigned.get(v) != t for v in neighbors[u]):
                teams[t].append(u)
                assigned[u] = t
                if place(index + 1):
                    return True
                teams[t].pop()
                del assigned[u]
        return False

    require(place(0), "팀 크기·맞밸·고정 조건을 동시에 만족하는 편성이 없습니다.")
    remaining = [u for u in targets if u not in assigned]
    random.shuffle(remaining)
    for team in teams:
        while len(team) < size:
            team.append(remaining.pop())
    return teams


def check_teams(p: Party):
    require(bool(p.teams), "먼저 팀을 편성하세요.")
    require(2 <= len(p.teams) <= 25 and p.team_size >= 1, "팀 개수와 팀당 인원을 확인하세요.")
    flat = [u for t in p.teams for u in t]
    require(
        not p.team_stale and set(flat) == set(p.targets) and set(flat) <= set(p.participants),
        "참가자가 변경되었습니다. 대상을 확인하여 재편성하세요.",
    )
    require(
        len(set(flat)) == len(flat) and all(len(t) == p.team_size for t in p.teams), "팀별 인원을 확인하세요."
    )
    for u, t in p.locks.items():
        require(0 <= t < len(p.teams) and u in p.teams[t], "팀 고정 조건에 맞지 않습니다.")
    if p.team_mode == "balance":
        for group in p.groups:
            positions = [i for u in group for i, team in enumerate(p.teams) if u in team]
            require(
                len(positions) == len(group) and len(set(positions)) == len(group),
                "맞밸 조건에 맞지 않습니다.",
            )


def has_confirmed_teams(p):
    if not p.team_confirmed:
        return False
    try:
        check_teams(p)
    except RuleError:
        return False
    return True
