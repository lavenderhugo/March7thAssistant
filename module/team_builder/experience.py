"""Local, opt-in evidence. Only raw confirmed room facts survive a restart."""
from collections import Counter, defaultdict
from dataclasses import asdict, dataclass, field
from time import time

from utils import paths
from utils.data_files import atomic_json, data_lock
from .catalog import digest, read_json
from .models import Mode

LIMIT = 100
UNCONFIRMED_SEASON_WINDOW = 24 * 60 * 60


def build_key(entry):
    return digest([entry.id, entry.level, entry.trace_ratio, entry.eidolon, sorted(entry.stats),
                   entry.cone.id if entry.cone else entry.cone_name, entry.cone_empty,
                   entry.cone_level, entry.cone_rank])


def intel_key(config):
    intel = config.intel
    return digest([config.season_id, sorted(config.weaknesses), intel.boss, sorted(intel.effects),
                   [[sorted(enemy) for enemy in wave] for wave in intel.waves]])


@dataclass(frozen=True)
class Room:
    members: tuple[str, ...]
    build: str
    intel: str
    cleared: bool | None
    score: int | None

    def signal(self, mode):
        if mode == Mode.PF:
            # Half the 30k clear benchmark. Never credit a room for its partner's score.
            return (self.score - 15000) / (25000 if self.score >= 15000 else 15000)
        if mode == Mode.AS and self.score is not None:
            return (self.score - 2000) / 4000 + (.5 if self.cleared else -.5)
        return 1. if self.cleared else -1.


@dataclass(frozen=True)
class BattleRecord:
    run_id: str
    mode: Mode
    floor: int
    attempt: int
    catalog_version: str
    state: str
    rooms: tuple[Room, ...]
    recorded_at: int | None = None

    @property
    def key(self):
        return self.run_id, self.mode, self.floor, self.attempt

    @classmethod
    def from_result(cls, run_id, attempt, version, request, teams, outcome, node):
        if outcome.conflict or outcome.state not in ("confirmed_win", "confirmed_loss") or node not in (1, 2):
            return None
        config = request.encounters[0]
        scores = outcome.scores
        won = outcome.state == "confirmed_win"
        if (won and node != 2) or (scores and len(scores) != node):
            return None
        if config.mode == Mode.AS and not won and node == 2 and (not scores or None in scores):
            # Reaching the final settlement does not identify which boss fell.
            return None
        rooms = []
        for i in range(node):
            members = sorted(teams[i].members, key=lambda m: m.id)
            score = scores[i] if scores else None
            cleared = won or i + 1 < node
            if config.mode == Mode.PF:
                cleared = None
            elif config.mode == Mode.AS and score is not None:
                cleared = score >= 2000
            rooms.append(Room(tuple(m.id for m in members), digest([build_key(m) for m in members]),
                              intel_key(request.encounters[i]), cleared, score))
        return cls(run_id, config.mode, config.level, attempt, version, outcome.state,
                   tuple(rooms), recorded_at=int(time()))

    @classmethod
    def parse(cls, row):
        if not 1 <= len(row["rooms"]) <= 2:
            raise ValueError("Invalid room count")
        rooms = tuple(Room(**dict(r, members=tuple(r["members"]))) for r in row["rooms"])
        record = cls(**dict(row, mode=Mode(row["mode"]), rooms=rooms))
        won = record.state == "confirmed_win"
        if not (record.state in ("confirmed_win", "confirmed_loss")
                and (not won or len(rooms) == 2)
                and type(record.floor) is int and type(record.attempt) is int and record.attempt > 0
                and (record.recorded_at is None
                     or (type(record.recorded_at) is int and record.recorded_at > 0))
                and isinstance(record.run_id, str) and 0 < len(record.run_id) <= 128
                and isinstance(record.catalog_version, str) and len(record.catalog_version) == 64):
            raise ValueError("Invalid battle")
        seen = set()
        for i, room in enumerate(rooms):
            if not (len(set(room.members)) == len(room.members) == 4 and seen.isdisjoint(room.members)
                    and all(isinstance(k, str) and 0 < len(k) <= 64 for k in room.members)
                    and all(isinstance(k, str) and len(k) == 64 for k in (room.build, room.intel))):
                raise ValueError("Invalid team")
            seen.update(room.members)
            if record.mode == Mode.PF:
                valid = room.cleared is None and (room.score is None or
                                                  type(room.score) is int and 0 <= room.score <= 40000)
            elif record.mode == Mode.AS and room.score is not None:
                valid = (type(room.score) is int and 0 <= room.score <= 4000
                         and room.cleared is (room.score >= 2000))
            else:
                valid = room.score is None and room.cleared is (won or i + 1 < len(rooms))
            if not valid:
                raise ValueError("Invalid result")
        if record.mode == Mode.AS and all(r.cleared for r in rooms) != won:
            raise ValueError("Conflicting boss result")
        return record


@dataclass
class History:
    wins: list = field(default_factory=list)
    best: dict = field(default_factory=dict)
    adjustments: dict = field(default_factory=dict)

    def delta(self, index, members):
        return self.adjustments.get((index, tuple(sorted(members))), 0.0)


class ExperienceStore:
    def __init__(self, owner, *, enabled=True):
        self.enabled = enabled and bool(owner)
        self.storage = paths.layout().storage
        self.path = self.storage / "team_builder" / (digest(owner) + ".json")

    def _read(self):
        if not self.path.exists():
            return []
        data = read_json(self.path)
        if (data["schema"] != 1 or not isinstance(data["records"], list)
                or len(data["records"]) > LIMIT * len(Mode)):
            raise ValueError("Invalid history")
        records = [BattleRecord.parse(row) for row in data["records"]]
        if any(count > LIMIT for count in Counter(r.mode for r in records).values()):
            raise ValueError("Too many battles")
        if len({r.key for r in records}) != len(records):
            raise ValueError("Duplicate history")
        return records

    def records(self):
        if self.enabled:
            try:
                return self._read()
            except (OSError, ValueError, KeyError, TypeError, OverflowError, RecursionError):
                pass
        return []

    def save(self, record):
        if not self.enabled or record is None:
            return False
        try:
            record = BattleRecord.parse(asdict(record))
            with data_lock(self.storage, timeout=1, name=".team-builder.lock"):
                records = self._read()
                if any(r.key == record.key for r in records):
                    return False
                same = [r for r in records if r.mode == record.mode]
                if len(same) >= LIMIT:
                    records.remove(same[0])
                records.append(record)
                atomic_json(self.path, {"schema": 1, "records": [asdict(r) for r in records]})
            return True
        except (OSError, ValueError, KeyError, TypeError, OverflowError, RecursionError):
            return False

    def clear(self):
        if not self.enabled:
            return False
        try:
            with data_lock(self.storage, timeout=1, name=".team-builder.lock"):
                self.path.unlink(missing_ok=True)
            return True
        except OSError:
            return False

    def recall(self, request, version):
        history = History()
        records = self.records()
        if not records:
            return history
        builds = {entry.id: build_key(entry) for entry in request.roster}
        keys = [intel_key(c) for c in request.encounters]
        samples = defaultdict(list)
        best = {}
        now = int(time())
        for record in reversed(records):
            if record.catalog_version != version:
                continue
            if (record.mode == Mode.AS and record.state == "confirmed_loss" and len(record.rooms) == 2
                    and any(room.score is None for room in record.rooms)):
                # Ignore older records that inferred final-loss attribution from the node index.
                continue
            recent = (record.recorded_at is not None
                      and 0 <= now - record.recorded_at < UNCONFIRMED_SEASON_WINDOW)
            matched = []
            for i, (room, config) in enumerate(zip(record.rooms, request.encounters)):
                # The intel key already requires an exact season match, including an empty ID.
                if (not config.season_id and not recent
                        or record.mode != config.mode or record.floor != config.level or room.intel != keys[i]
                        or room.build != digest([builds.get(k) for k in room.members])):
                    continue
                matched.append(room.members)
                # A confirmed PF result without a score split can recall a win,
                # but cannot credit or penalize either room.
                if record.mode == Mode.PF and room.score is None:
                    continue
                signal = room.signal(record.mode)
                samples[i, room.members].append(signal)
                if signal > best.get(i, -2):
                    best[i] = signal
                    history.best[i] = room.members
            if record.state == "confirmed_win" and len(matched) == len(request.encounters) == 2:
                history.wins.append(tuple(matched))
                for i, members in enumerate(matched):
                    history.adjustments[i, members] = 0.0
        # Newest first per lineup. Two neutral pseudo-observations shrink isolated results.
        for key, values in samples.items():
            weights = [.9 ** age for age in range(len(values))]
            mean = sum(w * v for w, v in zip(weights, values)) / (2 + sum(weights))
            history.adjustments[key] = max(-6., min(6., 6 * mean))
        return history
