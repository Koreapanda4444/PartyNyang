from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass, field, fields
from math import ceil

from .domain import Party, check_teams, require, reroll_teams, validate_pairs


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
            voice=dict(p.voice),
            voice_defaults=dict(p.voice_defaults),
            confirmed=p.team_confirmed,
        )
        if pairs != p.groups or p.team_stale:
            result.teams = []
            result.confirmed = False
        return result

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
        self.pairs = pairs
        self.mode = "balance"
        self.changed()

    def configure(self, count, size, mode, uneven):
        require(type(count) is int and 2 <= count <= 25, "팀 개수는 2~25개입니다.")
        require(size is None or type(size) is int and 1 <= size <= 250, "팀당 인원은 1~250명입니다.")
        require(mode in {"random", "balance"}, "편성 방식을 확인하세요.")
        require(mode != "balance" or count == 2, "맞밸 편성은 2팀에서 사용할 수 있습니다.")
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
            id=self.party_id or "standalone",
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
        check_teams(candidate)
        self.teams = candidate.teams
        self.changed(clear=False)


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
