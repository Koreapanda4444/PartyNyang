from __future__ import annotations

import random
import re
import time
from dataclasses import asdict, dataclass, field
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo


class RuleError(ValueError):
    pass


class VoiceConflict(RuleError):
    def __init__(self, channel_id, conflicts):
        super().__init__("다른 모집 또는 팀이 사용 중인 통화방입니다. 중복 사용을 확인한 뒤 지정하세요.")
        self.channel_id, self.conflicts = str(channel_id), conflicts


def require(condition, message):
    if not condition:
        raise RuleError(message)


def parse_time(value: str, *, now=None, allow_past=False) -> float | None:
    text = value.strip()
    if text in {"", "-", "미정"}:
        return None
    zone = ZoneInfo("Asia/Seoul")
    if isinstance(now, datetime):
        base = now.replace(tzinfo=zone) if now.tzinfo is None else now.astimezone(zone)
    else:
        base = datetime.fromtimestamp(now, zone) if now is not None else datetime.now(zone)
    if text == "지금":
        return base.timestamp()
    relative = re.fullmatch(r"(?:(\d+)\s*시간)?\s*(?:(\d+)\s*분)?\s*(?:뒤|후)", text)
    if relative and any(relative.groups()):
        minutes = int(relative[1] or 0) * 60 + int(relative[2] or 0)
        require(0 < minutes <= 525600, "상대 시간은 1분~1년 범위로 입력하세요.")
        return (base + timedelta(minutes=minutes)).timestamp()
    clock = re.fullmatch(
        r"(?:(오늘|내일)\s*)?(?:(오전|오후)\s*)?(\d{1,2})(?:(시)(?:\s*(\d{1,2})분?)?|:(\d{2}))", text
    )
    try:
        if clock:
            day, period, hour, korean, minute, colon_minute = clock.groups()
            hour, minute = int(hour), int(minute or colon_minute or 0)
            if period:
                require(1 <= hour <= 12, "오전·오후 시각은 1~12시로 입력하세요.")
                hour = hour % 12 + (12 if period == "오후" else 0)
            elif korean and 1 <= hour <= 12:
                raise RuleError("오전·오후를 지정하거나 24시간 형식(예: 23:30)으로 입력하세요.")
            require(0 <= hour <= 23 and 0 <= minute <= 59, "시각은 00:00~23:59 범위여야 합니다.")
            date = base.date() + timedelta(days=1 if day == "내일" else 0)
            dt = datetime.combine(date, datetime.min.time(), zone).replace(hour=hour, minute=minute)
            if not allow_past and dt < base and day is None:
                raise RuleError("오늘의 해당 시각은 이미 지났습니다. '내일 23:30'처럼 날짜를 지정하세요.")
        else:
            dt = datetime.fromisoformat(text)
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=zone)
        require(
            allow_past or dt.timestamp() >= base.timestamp(),
            "이미 지난 일정입니다. 미래 시간이나 '지금'을 입력하세요.",
        )
        return dt.timestamp()
    except ValueError as error:
        if isinstance(error, RuleError):
            raise
        raise RuleError("시간을 확인하세요. 예: 내일 오후 9시, 23:30, 30분 뒤, YYYY-MM-DD HH:MM") from error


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
        default_team_voice={},
        creator_roles=[],
        manager_roles=[],
        max_capacity=100,
        concurrent_limit=3,
        auto_close_minutes=0,
        reminder_enabled=False,
        reminder_minutes=10,
        min_reminder_minutes=5,
        instant_cooldown=60,
        bump_cooldown=60,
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
    source_token: str | None = None
    last_bump: float | None = None
    bump_job: dict | None = None
    linked_messages: dict[str, dict] = field(default_factory=dict)
    source_links_indexed: bool = False
    deputies: list[str] = field(default_factory=list)
    participants: list[str] = field(default_factory=list)
    waiting: list[str] = field(default_factory=list)
    phase: str = "lobby"
    accepting: bool = True
    starts_at: float | None = None
    starts_overdue: bool = False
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
    team_uneven: bool = False
    team_confirmed: bool = False
    team_stale: bool = False
    reroll_repeated: bool = False
    voice: dict[str, str] = field(default_factory=dict)
    voice_defaults: dict[str, str] = field(default_factory=dict)
    team_count: int = 2
    ready_active: bool = False
    ready: list[str] = field(default_factory=list)
    ready_round: int = 0
    reminder_enabled: bool = False
    reminder_mode: str = "reminder"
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
        data.setdefault("team_count", len(data.get("teams", [])) or 2)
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
        self.team_count = len(teams) or self.team_count
        self.team_names = [
            (self.team_names[i] if i < len(self.team_names) else f"{i + 1}팀") for i in range(self.team_count)
        ]
        self.voice = {
            k: v
            for k, v in self.voice.items()
            if k == "common" or (k.isdecimal() and int(k) < self.team_count)
        }
        if changed and teams:
            self.team_confirmed, self.team_stale = False, True
        if self.team_confirmed and not has_confirmed_teams(self):
            self.team_confirmed, self.team_stale = False, True
        if not self.remindable:
            self.next_reminder = None


def validate_settings(s):
    require(isinstance(s["default_team_voice"], dict), "기본 팀 통화방 설정을 확인하세요.")
    require(
        all(
            k.isdecimal() and 0 <= int(k) < 25 and str(int(k)) == k and isinstance(v, str) and v.isdecimal()
            for k, v in s["default_team_voice"].items()
        ),
        "기본 팀 통화방은 1~25팀의 음성 채널입니다.",
    )
    require(
        all(not s["voice_channels"] or v in s["voice_channels"] for v in default_voice_map(s).values()),
        "기본 통화방은 허용된 음성 채널이어야 합니다.",
    )
    for key, low, high in [
        ("max_capacity", 1, 500),
        ("concurrent_limit", 1, 100),
        ("auto_close_minutes", 0, 525600),
        ("reminder_minutes", 5, 10080),
        ("min_reminder_minutes", 5, 10080),
        ("instant_cooldown", 60, 86400),
        ("bump_cooldown", 1, 86400),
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
    require(p.reminder_mode in {"reminder", "bump"}, "지원하지 않는 모집 알림 방식입니다.")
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


def team_capacities(count, size, total, *, uneven=False):
    require(2 <= count <= 25 and 1 <= size <= 250, "팀 개수는 2~25, 팀당 인원은 1~250명입니다.")
    require(total >= count, f"최소 {count}명이 필요합니다. 참가자를 추가하거나 팀 개수를 줄이세요.")
    require(total <= count * size, "팀 정원을 초과했습니다. 인원을 늘리거나 참가자를 제외하세요.")
    require(uneven or total == count * size, "인원이 부족합니다. 자동 인원 또는 불균등 편성을 선택하세요.")
    base, extra = divmod(total, count)
    return [base + (i < extra) for i in range(count)]


def default_voice_map(settings, count=25):
    rooms = {
        k: v for k, v in settings.get("default_team_voice", {}).items() if k.isdecimal() and int(k) < count
    }
    if settings.get("default_voice"):
        rooms["common"] = settings["default_voice"]
    return rooms


def validate_pairs(pairs, targets):
    seen = set()
    for pair in pairs:
        require(len(pair) == 2 and len(set(pair)) == 2, "서로 다른 두 사람을 맞밸로 지정하세요.")
        require(set(pair) <= set(targets), "맞밸 상대는 편성 참가자여야 합니다.")
        require(not seen.intersection(pair), "이미 맞밸로 지정된 참가자입니다. 기존 쌍을 수정하세요.")
        seen.update(pair)


def form_teams(p: Party, count: int, size: int, targets: list[str], mode: str, *, uneven=False):
    capacities = team_capacities(count, size, len(targets), uneven=uneven)
    require(
        len(set(targets)) == len(targets) and set(targets) <= set(p.participants),
        "편성 대상은 현재 참가자여야 합니다.",
    )
    require(mode in {"random", "balance"}, "지원하지 않는 편성 방식입니다.")
    groups = p.groups if mode == "balance" else []
    if mode == "balance":
        require(count == 2, "맞밸 편성은 2팀에서 사용할 수 있습니다. 다중 팀은 랜덤 편성을 선택하세요.")
        validate_pairs(groups, targets)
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
    base, extra = divmod(len(targets), count)
    larger = [t for t, team in enumerate(teams) if len(team) > base]
    require(len(larger) <= extra, "팀 고정과 불균등 편성 정원이 충돌합니다.")
    larger += [t for t in range(count) if t not in larger][: extra - len(larger)]
    capacities = [base + (t in larger) for t in range(count)]
    for t, team in enumerate(teams):
        require(len(team) <= capacities[t], "고정된 팀원이 팀별 정원을 초과합니다. 고정을 해제하세요.")
    pending = list(groups)
    random.shuffle(pending)
    # Locked pairs go first so a free pair cannot consume a required slot.
    pending.sort(key=lambda pair: sum(u not in assigned for u in pair))
    for left, right in pending:
        if left in assigned and right in assigned:
            continue
        if left in assigned:
            a, b, t = left, right, assigned[left]
        elif right in assigned:
            a, b, t = right, left, assigned[right]
        else:
            a, b, t = left, right, random.randrange(2)
        for user, dest in ((a, t), (b, 1 - t)):
            if user in assigned:
                continue
            require(len(teams[dest]) < capacities[dest], "맞밸과 팀 고정 조건이 정원과 충돌합니다.")
            teams[dest].append(user)
            assigned[user] = dest
    remaining = [u for u in targets if u not in assigned]
    random.shuffle(remaining)
    for t, team in enumerate(teams):
        while len(team) < capacities[t]:
            team.append(remaining.pop())
    return teams


def check_teams(p: Party):
    require(bool(p.teams), "먼저 팀을 편성하세요.")
    require(p.team_mode in {"random", "balance"}, "지원하지 않는 편성 방식입니다.")
    require(2 <= len(p.teams) <= 25 and p.team_size >= 1, "팀 개수와 팀당 인원을 확인하세요.")
    flat = [u for t in p.teams for u in t]
    require(
        not p.team_stale and set(flat) == set(p.targets) and set(flat) <= set(p.participants),
        "참가자가 변경되었습니다. 대상을 확인하여 재편성하세요.",
    )
    capacities = team_capacities(len(p.teams), p.team_size, len(p.targets), uneven=p.team_uneven)
    require(
        len(set(flat)) == len(flat) and sorted(map(len, p.teams)) == sorted(capacities),
        "팀별 인원을 확인하세요.",
    )
    for u, t in p.locks.items():
        require(0 <= t < len(p.teams) and u in p.teams[t], "팀 고정 조건에 맞지 않습니다.")
    if p.team_mode == "balance":
        require(len(p.teams) == 2, "맞밸 편성은 2팀에서 사용할 수 있습니다.")
        validate_pairs(p.groups, p.targets)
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


def team_signature(teams, *, labelled=False):
    return (
        tuple(frozenset(team) for team in teams) if labelled else frozenset(frozenset(team) for team in teams)
    )


def reroll_teams(p, count, size, targets, mode, *, uneven=False):
    deadline = time.monotonic() + 0.5
    original = team_signature(p.teams, labelled=bool(p.locks))
    candidate = None
    for _ in range(24):
        try:
            teams = form_teams(p, count, size, targets, mode, uneven=uneven)
        except RuleError:
            if candidate is None:
                raise
            break
        if not p.teams or team_signature(teams, labelled=bool(p.locks)) != original:
            return teams, False
        candidate = teams
        if time.monotonic() >= deadline:
            break
    return candidate, True
