"""独立于旧版逐层败队缓存的本地战斗记录。只保存标准化字段。"""
from dataclasses import fields
from hashlib import sha256
import json
from math import isfinite
from time import time

from module.logger import log
from utils import runs
from utils.data_files import atomic_json, data_lock
from .catalog import CATALOG, read_json

ALGO_VERSION = "smart-team-3"
HISTORY_LIMIT = 100
NEGATIVE_FEEDBACK_TTL_SECONDS = 24 * 3600
POSITIVE_WIN_RECALL_TTL_SECONDS = 7 * 24 * 3600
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


def _battle_key(row):
    return row["run_id"], row["mode"], row["floor"], row["attempt"]


def _strings(value):
    return isinstance(value, list) and all(isinstance(x, str) for x in value)


def _standard_record(row):
    # 即使代理字符位于将被移除的扩展字段，也不保留这条损坏记录。
    json.dumps(row, ensure_ascii=False, allow_nan=False).encode("utf-8")
    clean = {k: row[k] for k in (
        "schema_version", "run_id", "account_fingerprint", "mode", "algo_version", "catalog_version",
        "roster_fingerprint", "intel_fingerprint", "floor", "attempt", "timestamp", "outcome_status")}
    for key in ("build_sha", "failure_reason", "room", "cycles", "stars", "node_scores"):
        if key in row:
            clean[key] = row[key]
    if any(not isinstance(clean[k], str) for k in ("account_fingerprint", "algo_version", "catalog_version",
                                                   "roster_fingerprint", "intel_fingerprint", "outcome_status")):
        return None
    if any(clean.get(k) is not None and not isinstance(clean[k], str) for k in ("build_sha", "failure_reason")):
        return None
    if any(clean.get(k) is not None and type(clean[k]) is not int for k in ("room", "cycles", "stars")):
        return None
    duration = row.get("duration_s")
    if duration is not None:
        if type(duration) not in (float, int) or duration < 0 or not isfinite(duration):
            return None
        duration = float(duration)
    clean["duration_s"] = duration
    scores = clean.get("node_scores")
    if scores is not None and (not isinstance(scores, (list, tuple)) or len(scores) > 3
                               or any(s is not None and type(s) is not int for s in scores)):
        return None
    if scores is not None:
        clean["node_scores"] = list(scores)
    intel, teams = row["intel"], row["chosen_teams"]
    if not isinstance(intel, dict) or not isinstance(teams, list) or not 2 <= len(teams) <= 3:
        return None
    if "weaknesses" not in intel:
        return None
    clean["intel"] = {}
    for key in ("weaknesses", "buffs", "selected_buffs"):
        if key in intel:
            values = intel[key]
            if not isinstance(values, list) or len(values) != len(teams):
                return None
            if not (_strings(values) if key == "selected_buffs" else all(map(_strings, values))):
                return None
            clean["intel"][key] = values
    clean["chosen_teams"] = []
    for team in teams:
        if not isinstance(team, dict) or not _strings(team.get("members")) or not 1 <= len(team["members"]) <= 4:
            return None
        item = {"members": team["members"]}
        for key in ("display_score", "rank_score", "rank"):
            if key in team:
                if type(team[key]) not in (int, float):
                    return None
                item[key] = team[key]
        clean["chosen_teams"].append(item)
    return clean


def recent_records(records, account):
    """按结算类型应用有效期，同一场战斗只保留最后一次有效结算。"""
    latest = {}
    now = time()
    for row in records:
        if not isinstance(row, dict) or row.get("account_fingerprint") != account:
            continue
        stamp = row.get("timestamp")
        ttl = (POSITIVE_WIN_RECALL_TTL_SECONDS if row.get("outcome_status") == "confirmed_win"
               else NEGATIVE_FEEDBACK_TTL_SECONDS)
        if (type(row.get("schema_version")) is not int or row["schema_version"] != 1
                or not runs.is_valid_run_id(row.get("run_id")) or row.get("mode") not in ("MOC", "AS", "PF")
                or any(type(row.get(k)) is not int or row[k] < 0 for k in ("floor", "attempt"))
                or type(stamp) not in (float, int) or not now - ttl < stamp <= now):
            continue
        try:
            clean = _standard_record(row)
        except (KeyError, TypeError, ValueError, RecursionError, OverflowError):
            continue
        if clean:
            key = _battle_key(clean)
            latest.pop(key, None)
            latest[key] = clean
    return list(latest.values())[-HISTORY_LIMIT:]


def history(path, account):
    try:
        if path.is_file() and not path.is_symlink():
            data = read_json(path)
            if (isinstance(data, dict) and data.get("account_fingerprint") == account
                    and type(data.get("schema_version")) is int and data["schema_version"] == 1
                    and isinstance(data.get("records"), list)):
                return recent_records(data["records"], account)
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
               cycles=game.cycles, stars=game.stars, duration_s=getattr(game, "duration_s", None))
    try:
        with data_lock(path.parent, timeout=1, name=".challenge.lock"):
            if path.is_symlink():
                return
            previous = [r for r in history(path, account) if _battle_key(r) != _battle_key(row)]
            game.check_team_owner()
            try:
                clean = _standard_record(row)
                if not clean:
                    raise ValueError("战绩格式错误")
                atomic_json(path, dict(schema_version=1, account_fingerprint=account,
                                       records=[*previous, clean][-HISTORY_LIMIT:]))
            except (UnicodeError, ValueError, TypeError, KeyError, RecursionError, OverflowError) as exc:
                log.warning(f"未能序列化本地实战记录：{type(exc).__name__}")
    except OSError as exc:
        log.warning(f"未能保存本地实战记录：{type(exc).__name__}")
