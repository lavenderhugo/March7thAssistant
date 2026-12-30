from dataclasses import dataclass
from enum import StrEnum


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


PATHS_ZH = dict(zip("毁灭 巡猎 智识 同谐 虚无 存护 丰饶 记忆 欢愉".split(), Path, strict=True))


@dataclass(frozen=True)
class CharacterSpec:
    id: str
    name_zh: str
    name_en: str
    element: Element
    path: Path
    rarity: int
    aliases: tuple[str, ...]
    exclusivity_group: str
    roles: tuple[Role, ...]
    tags: tuple[Tag, ...]
    sp_delta: float
    mode_scores: dict[Mode, float]
    synergy_partners: tuple[str, ...]
    default_technique_count: int
    optional_basic: bool = False

    @property
    def primary_break(self):
        return Tag.BREAK_DPS in self.tags and Tag.FUA_DPS not in self.tags


@dataclass(frozen=True)
class RosterEntry:
    spec: CharacterSpec
    level: int = 80
    trace_ratio: float = 0.8
    eidolon: int = 0
    lc_score: float = 0.8
    avatar_id: str = ""
    durability: float = 0.0
    cone_unconfirmed: bool = False
    cone_empty: bool = False
    panel: float = 0.
    passive: str = ""
    panel_known: bool = False
    speed: float = 0.
    missing_stats: tuple[str, ...] = ()
    cone_details_unknown: bool = False

    @property
    def fragile(self):
        # 与 _durability 共用有效生命近似值，缺失面板不判作低生存。
        return self.durability <= -4

    @property
    def id(self):
        return self.spec.id


@dataclass(frozen=True)
class EnemyIntel:
    waves: tuple[tuple[frozenset[Element], ...], ...] = ()
    boss: str = ""
    basic_boost: bool = False
    effects: tuple[str, ...] = ()


@dataclass(frozen=True)
class EncounterConfig:
    mode: Mode = Mode.MOC
    weaknesses: frozenset[Element] = frozenset()
    allow_sustainless: bool = False
    locked_ids: frozenset[str] = frozenset()
    excluded_ids: frozenset[str] = frozenset()
    team_size: int = 4
    intel: EnemyIntel | None = None
    optional_buffs: tuple[str, ...] = ()  # 按弹窗顺序，每项为一个已识别的机制名


@dataclass(frozen=True)
class TeamRecommendation:
    members: tuple[RosterEntry, ...]
    score: float
    components: dict[str, float]
    sp_rating: str
    reasons: tuple[str, ...]
    rank_adjustment: float = 0.
    buff: str = ""

    @property
    def rank_score(self):
        return self.score + self.rank_adjustment

    @property
    def groups(self):
        return frozenset(c.spec.exclusivity_group for c in self.members)


@dataclass(frozen=True)
class MultiNodeRecommendation:
    teams: tuple[TeamRecommendation, ...]
    total_score: float
    min_node_score: float

    @property
    def rank_score(self):
        return round(sum(t.rank_score for t in self.teams), 8)
