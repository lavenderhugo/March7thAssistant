from dataclasses import dataclass
from enum import StrEnum
from typing import TYPE_CHECKING, Protocol, Mapping

if TYPE_CHECKING:
    from .experience import ExperienceStore


class Mode(StrEnum):
    MOC = "MOC"
    PF = "PF"
    AS = "AS"


class Element(StrEnum):
    Physical = "Physical"
    Fire = "Fire"
    Ice = "Ice"
    Lightning = "Lightning"
    Wind = "Wind"
    Quantum = "Quantum"
    Imaginary = "Imaginary"


class Path(StrEnum):
    Destruction = "Destruction"
    Hunt = "Hunt"
    Erudition = "Erudition"
    Harmony = "Harmony"
    Nihility = "Nihility"
    Preservation = "Preservation"
    Abundance = "Abundance"
    Remembrance = "Remembrance"
    Elation = "Elation"


class Role(StrEnum):
    HYPERCARRY_DPS = "HYPERCARRY_DPS"
    SUB_DPS = "SUB_DPS"
    BUFFER = "BUFFER"
    DEBUFFER = "DEBUFFER"
    SUSTAIN = "SUSTAIN"


class Tag(StrEnum):
    BREAK_DPS = "BREAK_DPS"
    SUPER_BREAK_ENABLER = "SUPER_BREAK_ENABLER"
    BREAK_SUPPORT = "BREAK_SUPPORT"
    FUA_DPS = "FUA_DPS"
    FUA_BUFFER = "FUA_BUFFER"
    FUA_SUB_DPS = "FUA_SUB_DPS"
    DOT_DPS = "DOT_DPS"
    DOT_DETONATOR = "DOT_DETONATOR"
    DEBUFF_DPS = "DEBUFF_DPS"
    ACTION_ADVANCE = "ACTION_ADVANCE"
    MEMOSPRITE_DPS = "MEMOSPRITE_DPS"
    SUMMON_BUFFER = "SUMMON_BUFFER"
    DUAL_DPS_SUPPORT = "DUAL_DPS_SUPPORT"
    WEAKNESS_IMPLANT = "WEAKNESS_IMPLANT"
    COLORLESS_BREAK = "COLORLESS_BREAK"
    BASIC = "BASIC"
    ULTIMATE = "ULTIMATE"
    ELATION = "ELATION"
    ENEMY_ACTION_DEBUFF = "ENEMY_ACTION_DEBUFF"


PATHS_ZH = dict(zip("毁灭 巡猎 智识 同谐 虚无 存护 丰饶 记忆 欢愉".split(), Path, strict=True))


@dataclass(frozen=True)
class Requirement:
    kind: str
    target: Path | Tag
    count: int
    bonus: float
    penalty: float


@dataclass(frozen=True)
class StrategySpec:
    roles: tuple[Role, ...]
    tags: tuple[Tag, ...]
    stat_profile: str
    sp_delta: float
    mode_scores: Mapping[Mode, float]
    partners: tuple[str, ...]
    requirements: tuple[Requirement, ...]
    eidolon_overrides: Mapping[int, Mapping]


@dataclass(frozen=True)
class CharacterSpec:
    id: str
    name: str
    element: Element
    path: Path
    rarity: int
    form_group: str
    skins: tuple[str, ...]
    strategy: StrategySpec


@dataclass(frozen=True)
class LightConeSpec:
    id: str
    name: str
    path: Path
    rarity: int
    lookup_key: str
    passives: tuple[str, ...]


@dataclass(frozen=True)
class RosterEntry:
    spec: CharacterSpec
    level: int = 80
    trace_ratio: float = 0.8
    eidolon: int = 0
    stats: tuple[tuple[str, float], ...] = ()
    cone: LightConeSpec | None = None
    cone_empty: bool = False
    cone_level: int | None = None
    cone_rank: int = 1
    cone_name: str = ""
    avatar_id: str | None = None

    @property
    def id(self):
        return self.spec.id

    @property
    def cone_state(self):
        if self.cone_empty:
            return "empty"
        return "equipped" if self.cone or self.cone_name else "unknown"


@dataclass(frozen=True)
class RosterExport:
    entries: tuple[RosterEntry, ...]
    skipped: tuple[str | None, ...]
    complete: bool = True
    failed_count: int = 0
    unresolved_trailblazer: bool = False


@dataclass(frozen=True)
class EnemyIntel:
    boss: str = ""
    effects: tuple[str, ...] = ()
    waves: tuple[tuple[frozenset[Element], ...], ...] = ()


@dataclass(frozen=True)
class EncounterConfig:
    mode: Mode = Mode.MOC
    weaknesses: frozenset[Element] = frozenset()
    locked_ids: frozenset[str] = frozenset()
    excluded_ids: frozenset[str] = frozenset()
    allow_sustainless: bool = False
    intel: EnemyIntel = EnemyIntel()
    level: int = 0
    season_id: str = ""


@dataclass(frozen=True)
class Reason:
    code: str
    params: Mapping
    value: float


@dataclass(frozen=True)
class TeamScore:
    score: float
    rank_score: float
    reasons: tuple[Reason, ...]


@dataclass(frozen=True)
class TeamResult(TeamScore):
    members: tuple[RosterEntry, ...]


@dataclass(frozen=True)
class TeamRequest:
    roster: tuple[RosterEntry, ...]
    encounters: tuple[EncounterConfig, ...]
    prefer_ready: bool = True
    experience_store: "ExperienceStore | None" = None


@dataclass(frozen=True)
class TeamPlan:
    teams: tuple[TeamResult, ...] = ()
    error: str | None = None


class TeamProvider(Protocol):
    def plan(self, request: TeamRequest) -> TeamPlan: ...
