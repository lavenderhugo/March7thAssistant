"""独立于旧版逐层败队缓存的本地战斗记录。只保存标准化字段。"""
from dataclasses import fields
from hashlib import sha256
import json
from time import time

from module.logger import log
from utils import runs
from utils.data_files import atomic_json, data_lock
from .catalog import CATALOG, read_json

ALGO_VERSION = "smart-team-3"
HISTORY_LIMIT = 100
_EFFECTS = frozenset("追加攻击 持续伤害 击破 终结技 欢愉 普攻 清召唤物 破韧易伤 受击灼烧 全队行动提前 高能量上限回能 同属性增伤".split())


def roster_fingerprint(entries):
    builds = [[x.id, *(getattr(x, f.name) for f in fields(x) if f.name != "spec")]
              for x in sorted(entries, key=lambda x: x.id)]
    return sha256(json.dumps(builds, separators=(",", ":")).encode()).hexdigest()


def context(account, entries, encounters):
    with CATALOG.open("rb") as stream:
        catalog = sha256(stream.read(8_388_608)).hexdigest()
    return dict(schema_version=1, account_fingerprint=account, mode=encounters[0].mode.value,
                algo_version=ALGO_VERSION, catalog_version=catalog, roster_fingerprint=roster_fingerprint(entries))


def history(path, account):
    try:
        if path.is_file() and not path.is_symlink():
            data = read_json(path)
            if isinstance(data, dict) and data.get("account_fingerprint") == account:
                rows = data.get("records")
                if isinstance(rows, list):
                    return [r for r in rows[-HISTORY_LIMIT:] if isinstance(r, dict)
                            and r.get("account_fingerprint") == account]
    except (OSError, ValueError, RecursionError):
        log.warning("本地实战记录不可用，跳过历史校准")
    return []


def decision(context, game, encounters, result, ranks):
    session = runs._current_session
    run_id = session.run_id if session and not session._finished else None
    buffs = []
    for node in encounters:
        effects = list(node.optional_buffs)
        if node.intel:
            effects.extend(node.intel.effects)
            if node.intel.basic_boost:
                effects.append("普攻")
        buffs.append(sorted(set(effects) & _EFFECTS))
    return dict(context, run_id=run_id if runs.is_valid_run_id(run_id) else runs.new_run_id(),
                build_sha=runs.build_sha(), floor=game.floor, attempt=game.attempt,
                intel=dict(weaknesses=[sorted(e.weaknesses) for e in encounters], buffs=buffs,
                           selected_buffs=[t.buff if t.buff in _EFFECTS else "" for t in result.teams]),
                chosen_teams=[dict(members=[x.id for x in t.members], display_score=t.score,
                                   rank_score=t.rank_score, rank=ranks[i])
                              for i, t in enumerate(result.teams)])


def save(path, record, game):
    account = record["account_fingerprint"]
    row = dict(record, timestamp=time(), outcome_status=game.outcome, failure_reason=game.failure_reason,
               room=game.room, node_scores=game.node_scores or game.joint_retry,
               cycles=game.cycles, stars=game.stars)
    try:
        with data_lock(path.parent, timeout=1, name=".challenge.lock"):
            if path.is_symlink():
                return
            previous = history(path, account)
            game.check_team_owner()
            atomic_json(path, dict(schema_version=1, account_fingerprint=account,
                                   records=[*previous, row][-HISTORY_LIMIT:]))
    except OSError as exc:
        log.warning(f"未能保存本地实战记录：{type(exc).__name__}")
