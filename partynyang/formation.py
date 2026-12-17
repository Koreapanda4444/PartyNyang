from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass, field, fields
from math import ceil

from .domain import Party, check_teams, require, reroll_teams, team_capacities, validate_pairs


@dataclass
class Formation:
    guild_id: str
    owner: str
    participants: list[str] = field(default_factory=list)
    pairs: list[list[str]] = field(default_factory=list)
    count: int = 2
    size: int | None = None
    uneven: bool = True
    mode: str = "random"
    teams: list[list[str]] = field(default_factory=list)
    locks: dict[str, int] = field(default_factory=dict)
    team_names: list[str] = field(default_factory=list)
    party_id: str | None = None
    party_revision: int | None = None
    party_basis: dict = field(default_factory=dict)
    voice_source: str | None = None
    voice_members: list[str] = field(default_factory=list)
    voice: dict[str, str] = field(default_factory=dict)
    voice_defaults: dict[str, str] = field(default_factory=dict)
    confirmed: bool = False
    public_message: object = None
    revision: int = 0
    id: str | None = None
    stored_revision: int = 0
    active: bool = True
    created_at: float = 0
    ended_at: float | None = None
    ready_active: bool = False
    ready: list[str] = field(default_factory=list)
    ready_round: int = 0

    def dump(self):
        return {f.name: deepcopy(getattr(self, f.name)) for f in fields(self) if f.name != "public_message"}

    @classmethod
    def load(cls, data):
        return cls(**deepcopy(data))

    @classmethod
    def from_party(cls, p, owner):
        targets = list(p.targets or p.participants)
        # Old overlapping/multi-person groups remain in the DB until the host saves new pairs.
        pairs, used = [], set()
        for group in p.groups:
            if len(group) == 2 and set(group) <= set(targets) and not used.intersection(group):
                pairs.append(group.copy())
                used.update(group)
        result = cls(
            p.guild_id,
            owner,
            targets,
            pairs,
            count=p.team_count,
            size=p.team_size or None,
            uneven=p.team_uneven if p.teams else True,
            mode=p.team_mode if len(p.teams) <= 2 else "random",
            teams=deepcopy(p.teams),
            locks=dict(p.locks),
            team_names=p.team_names.copy(),
            party_id=p.id,
            party_revision=p.revision,
            party_basis=cls.basis(p),
            voice=dict(p.voice),
            voice_defaults=dict(p.voice_defaults),
            confirmed=p.team_confirmed,
            ready_active=p.ready_active,
            ready=list(p.ready),
            ready_round=p.ready_round,
        )
        if pairs != p.groups or p.team_stale:
            result.teams = []
            result.confirmed = False
        return result

    @staticmethod
    def basis(p):
        return {
            key: deepcopy(getattr(p, key))
            for key in (
                "participants",
                "targets",
                "groups",
                "teams",
                "locks",
                "team_names",
                "team_size",
                "team_mode",
                "team_uneven",
                "team_confirmed",
                "team_stale",
                "team_count",
            )
        }

    @property
    def effective_size(self):
        return self.size if self.size is not None else max(1, ceil(len(self.participants) / self.count))

    @property
    def unpaired(self):
        assigned = {u for pair in self.pairs for u in pair}
        return [u for u in self.participants if u not in assigned]

    def changed(self, *, clear=True):
        self.revision += 1
        self.confirmed = False
        self.ready_active, self.ready = False, []
        self.ready_round += 1
        if clear:
            self.teams = []

    def set_members(self, users):
        users = list(dict.fromkeys(map(str, users)))
        require(len(users) <= 500, "한 세션에는 최대 500명을 선택할 수 있습니다.")
        if users == self.participants:
            return
        self.participants = users
        self.pairs = [pair for pair in self.pairs if set(pair) <= set(users)]
        self.locks = {u: t for u, t in self.locks.items() if u in users}
        self.changed()

    def add_pair(self, users, *, index=None):
        pairs = deepcopy(self.pairs)
        if index is None:
            pairs.append(list(users))
        else:
            require(0 <= index < len(pairs), "수정할 맞밸 쌍이 변경되었습니다.")
            pairs[index] = list(users)
        validate_pairs(pairs, self.participants)
        require(self.count == 2, "맞밸을 지정하려면 팀 개수를 2개로 설정하세요.")
        for left, right in pairs:
            require(
                left not in self.locks or right not in self.locks or self.locks[left] != self.locks[right],
                "같은 팀에 고정된 두 사람입니다. 먼저 팀 고정을 해제하세요.",
            )
        self.pairs = pairs
        self.mode = "balance"
        self.changed()

    def configure(self, count, size, mode, uneven):
        require(type(count) is int and 2 <= count <= 25, "팀 개수는 2~25개입니다.")
        require(size is None or type(size) is int and 1 <= size <= 250, "팀당 인원은 1~250명입니다.")
        require(mode in {"random", "balance"}, "편성 방식을 확인하세요.")
        require(mode != "balance" or count == 2, "맞밸 편성은 2팀에서 사용할 수 있습니다.")
        require(all(t < count for t in self.locks.values()), "사라질 팀의 고정을 먼저 해제하세요.")
        capacity = size or max(1, ceil(len(self.participants) / count))
        require(
            all(list(self.locks.values()).count(t) <= capacity for t in range(count)),
            "팀당 인원보다 고정된 참가자가 많습니다. 고정을 해제하거나 인원을 늘리세요.",
        )
        if mode == "balance":
            require(
                all(
                    a not in self.locks or b not in self.locks or self.locks[a] != self.locks[b]
                    for a, b in self.pairs
                ),
                "맞밸과 팀 고정 조건이 충돌합니다.",
            )
        previous_count = self.count
        self.count, self.size, self.mode, self.uneven = count, size, mode, uneven
        self.locks = {u: t for u, t in self.locks.items() if t < count}
        self.voice = {k: v for k, v in self.voice.items() if k == "common" or int(k) < count}
        for n in range(previous_count, count):
            if str(n) in self.voice_defaults:
                self.voice[str(n)] = self.voice_defaults[str(n)]
        self.team_names = self.team_names[:count]
        self.changed()

    def as_party(self):
        defaults = ["BLUE TEAM", "RED TEAM"] if self.count == 2 else [f"{i + 1}팀" for i in range(self.count)]
        names = [self.team_names[n] if n < len(self.team_names) else name for n, name in enumerate(defaults)]
        return Party(
            id=self.party_id or self.id or "standalone",
            guild_id=self.guild_id,
            channel_id="",
            leader=self.owner,
            game="내전",
            title="팀 편성",
            capacity=500,
            participants=self.participants.copy(),
            targets=self.participants.copy(),
            groups=deepcopy(self.pairs),
            locks=dict(self.locks),
            teams=deepcopy(self.teams),
            team_names=names,
            team_size=self.effective_size,
            team_mode=self.mode,
            team_uneven=self.uneven,
            team_confirmed=self.confirmed,
            voice=dict(self.voice),
            voice_defaults=dict(self.voice_defaults),
            team_count=self.count,
            ready_active=self.ready_active,
            ready=list(self.ready),
            ready_round=self.ready_round,
        )

    def form(self):
        p = self.as_party()
        teams, repeated = reroll_teams(
            p, self.count, self.effective_size, self.participants, self.mode, uneven=self.uneven
        )
        self.changed(clear=False)
        self.teams = teams
        return repeated

    def swap(self, users):
        require(len(users) == 2 and len(set(users)) == 2, "서로 교체할 두 사람을 선택하세요.")
        candidate = self.as_party()
        locations = [next((n for n, t in enumerate(candidate.teams) if u in t), None) for u in users]
        require(None not in locations and locations[0] != locations[1], "서로 다른 팀의 참가자를 선택하세요.")
        a, b = locations
        candidate.teams[a].remove(users[0])
        candidate.teams[b].remove(users[1])
        candidate.teams[a].append(users[1])
        candidate.teams[b].append(users[0])
        self.check_layout(candidate)
        self.teams = candidate.teams
        self.changed(clear=False)

    @property
    def unassigned(self):
        assigned = {u for team in self.teams for u in team}
        return [u for u in self.participants if u not in assigned]

    def check_layout(self, candidate):
        flat = [u for team in candidate.teams for u in team]
        require(len(candidate.teams) == self.count, "팀 개수가 변경되었습니다.")
        require(
            len(flat) == len(set(flat)) and set(flat) <= set(self.participants),
            "중복 또는 잘못된 참가자입니다.",
        )
        capacities = team_capacities(
            self.count, self.effective_size, len(self.participants), uneven=self.uneven
        )
        base, extra = divmod(len(self.participants), self.count)
        require(
            all(len(team) <= max(capacities) for team in candidate.teams)
            and sum(len(team) > base for team in candidate.teams) <= extra,
            "대상 팀의 정원이 부족하거나 팀별 인원 균형을 맞출 수 없습니다.",
        )
        for user, team in candidate.locks.items():
            require(0 <= team < self.count and user in candidate.teams[team], "팀 고정을 먼저 해제하세요.")
        if self.mode == "balance":
            validate_pairs(self.pairs, self.participants)
            for pair in self.pairs:
                positions = [n for n, team in enumerate(candidate.teams) for u in pair if u in team]
                require(len(positions) == len(set(positions)), "이 배치는 맞밸 조건과 충돌합니다.")
        if set(flat) == set(self.participants):
            check_teams(candidate)

    def assign(self, users, team):
        users = list(map(str, users))
        require(
            users and len(users) == len(set(users)) and set(users) <= set(self.participants),
            "배치할 참가자를 선택하세요.",
        )
        require(team is None or type(team) is int and 0 <= team < self.count, "대상 팀을 확인하세요.")
        candidate = self.as_party()
        if not candidate.teams:
            candidate.teams = [[] for _ in range(self.count)]
        candidate.teams = [[u for u in group if u not in users] for group in candidate.teams]
        if team is not None:
            candidate.teams[team].extend(users)
        self.check_layout(candidate)
        self.teams = candidate.teams
        self.changed(clear=False)

    def set_locks(self, users, *, locked=True):
        require(users and set(users) <= set(self.participants), "고정할 참가자를 선택하세요.")
        candidate = self.as_party()
        for user in users:
            if locked:
                team = next((n for n, group in enumerate(candidate.teams) if user in group), None)
                require(team is not None, "현재 팀에 배치된 참가자만 고정할 수 있습니다.")
                candidate.locks[user] = team
            else:
                candidate.locks.pop(user, None)
        self.check_layout(candidate)
        self.locks = candidate.locks
        self.revision += 1
        if self.party_id:
            self.confirmed = False

    def unlock_all(self):
        self.locks.clear()
        self.revision += 1
        if self.party_id:
            self.confirmed = False

    def rename(self, team, name=None):
        require(type(team) is int and 0 <= team < self.count, "변경할 팀을 확인하세요.")
        defaults = ["BLUE TEAM", "RED TEAM"] if self.count == 2 else [f"{n + 1}팀" for n in range(self.count)]
        name = defaults[team] if name is None else name.strip()
        require(
            0 < len(name) <= 50 and "\n" not in name and "\r" not in name,
            "팀 이름은 줄바꿈 없이 1~50자로 입력하세요.",
        )
        self.team_names = self.as_party().team_names
        self.team_names[team] = name
        self.revision += 1
        if self.party_id:
            self.confirmed = False


def aligned_rows(p):
    """Pair rows first, then each team's remaining members; never infer a role."""
    require(len(p.teams) == 2, "2팀 결과만 나란히 표시할 수 있습니다.")
    rows, used = [], set()
    if p.team_mode == "balance":
        for pair in p.groups:
            if len(pair) != 2:
                continue
            left = next((u for u in pair if u in p.teams[0]), None)
            right = next((u for u in pair if u in p.teams[1]), None)
            if left and right:
                rows.append((left, right))
                used.update(pair)
    remaining = [[u for u in team if u not in used] for team in p.teams]
    for i in range(max(map(len, remaining), default=0)):
        rows.append(tuple(team[i] if i < len(team) else None for team in remaining))
    return rows
