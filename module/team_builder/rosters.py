"""智能配队共享角色库。旧文件只读，按账号和区服分开发布新快照。"""
from datetime import datetime, timedelta, timezone
from hashlib import sha256
import json
import os
from pathlib import Path
from typing import NamedTuple
from zipfile import ZIP_DEFLATED, ZipFile

from module.accounts import runtime
from module.accounts.errors import AccountError
from module.accounts.layers import bound_client, claim_matches, parse_shared_state_claim, roster_scope_key
from module.config import platform
from utils import paths, runs
from utils.data_files import atomic_json, data_lock
from .adapter import RosterReport, parse_roster
from .models import PATHS_ZH
from .catalog import CONE_PASSIVES, INPUT_ERRORS, load_catalog, read_json


ROSTER_CACHE_TTL_SECONDS = 7 * 24 * 3600


def verified_login(cfg):
    if platform.get_control_backend(cfg) != 'local':
        return None
    client = bound_client(cfg)
    if client and (client[1] != cfg.game_path or runtime.server_for_path(cfg.game_path) != client[0]):
        raise AccountError("account_server_mismatch", "游戏路径与绑定账号的区服不一致，请检查账号设置。")
    runtime.check_client(cfg.game_path, require_running=True)
    uid = runtime.current_login(cfg.game_path, strict=True)
    if cfg.bound_account and str(uid) != str(cfg.bound_account):
        raise AccountError("account_mismatch", "游戏登录账号与助手绑定账号不一致，请确认账号后重试。")
    runs.note_verified_account(uid, runtime.server_for_path(cfg.game_path))
    return uid


def identity(cfg):
    if client := bound_client(cfg):
        return cfg.bound_account, client[0]
    game = cfg.get_value("game_path", "")
    uid = cfg.bound_account
    if not uid and game:
        try:
            if platform.get_control_backend(cfg) == "local":
                uid = runtime.current_login(game, strict=False)
        except Exception:
            uid = None
    return uid, runtime.server_for_path(game) if game else None


def _stamp(path):
    try:
        stat = path.stat()
        return path, stat.st_ino, stat.st_size, stat.st_mtime_ns
    except FileNotFoundError:
        return None


class Revision(NamedTuple):
    manual: tuple | None
    partial: tuple | None
    auto: tuple | None
    target: tuple | None
    incomplete: tuple | None
    scope: Path | None
    candidates: tuple | None = None


class RosterStore:
    def __init__(self, uid=None, server=None):
        self.uid, self.server = uid, server
        self.manual = Path(paths.characters_path())
        self.partial = Path(paths.characters_path(partial=True))
        self.auto = self.manual.with_name("characters.auto.json")
        self.target = None
        if key := roster_scope_key(uid, server):
            self.target = self.manual.with_name(f"characters.{key}.json")

    @property
    def incomplete(self):
        return self.target.with_suffix(".incomplete.json") if self.target else None

    @property
    def candidates(self):
        return self.target.with_suffix(".candidates.json") if self.target else None

    def revision(self):
        return Revision(_stamp(self.manual), _stamp(self.partial), _stamp(self.auto),
                        _stamp(self.target) if self.target else None,
                        _stamp(self.incomplete) if self.target else None, self.target,
                        _stamp(self.candidates) if self.target else None)

    def matches(self, claim):
        parsed = parse_shared_state_claim(claim)
        return bool(self.target and parsed and parsed[1] == self.server and claim_matches(claim, self.uid))

    def select(self, catalog, gender=None, *, for_challenge=False):
        revision = self.revision()
        available = [item for item in (revision.target, revision.incomplete, revision.manual, revision.auto, revision.candidates)
                     if item]
        fallback = (None, RosterReport(error="未找到角色导出，请先导出角色。"))
        # 手动预览优先保留原库，自动挑战可使用独立的新候选快照。
        available.sort(key=lambda item: item[-1], reverse=True)
        if not for_challenge:
            available.sort(key=lambda item: item[0] == self.candidates)
        for path, _, _, modified in available:
            try:
                data = read_json(path)
                partial = revision.partial
                newer = bool(partial and partial[-1] > modified)
                if newer:
                    try:
                        claim = read_json(self.partial).get("account_claim")
                        if self.target and parse_shared_state_claim(claim) and not self.matches(claim):
                            newer = False
                    except INPUT_ERRORS:
                        pass
                report = parse_roster(data, catalog, gender=gender, newer_partial=newer)
            except INPUT_ERRORS:
                data, report = None, RosterReport(error="角色文件已损坏或无法读取，请重新导出。")
            if path == self.candidates and (not isinstance(data, dict) or data.get("scan_mode") != "candidates"
                                            or not self.matches(report.account_claim)):
                continue
            if self.matches(report.account_claim):
                # 快速命中必须整份有效。保留原始数据供增量扫描逐行复用。
                if for_challenge and not cache_fresh(data, report):
                    report.entries = []
                return data, report
            if path == self.manual:
                if self.server:
                    report = RosterReport(error="无法核对旧文件的账号或区服，请重新扫描。")
                fallback = (None, report)
            elif path in (self.target, self.incomplete):
                return None, RosterReport(error="当前账号的角色库已损坏，请重新扫描。")
        return fallback

    def publish(self, data, revision):
        if not self.matches(data.get("account_claim")):
            raise ValueError("无法核对当前账号和区服，已取消写入。")
        # 和 atomic_json 保持相同排版，确保落盘后仍能在 8 MiB 上限内读取。
        payload = json.dumps(data, ensure_ascii=False, allow_nan=False, indent=2)
        if len(payload.replace("\n", os.linesep).encode()) > 8_388_608:
            raise ValueError("角色文件超过 8 MiB。")
        with data_lock(self.target.parent, timeout=1, name=".roster.lock"):
            if self.revision() != revision:
                raise ValueError("角色文件已变化，请刷新后重试。")
            if data.get("scan_mode") == "candidates":
                if data.get("complete") is not False:
                    raise ValueError("精读候选不能替代完整角色库。")
                atomic_json(self.candidates, data)
            else:
                atomic_json(self.target if data.get("complete") is True else self.incomplete, data)

    def check_import(self, path):
        data = read_json(path)
        catalog = load_catalog()
        if (not catalog or not isinstance(data, dict) or not isinstance(data.get("characters"), list)
                or len(data["characters"]) > 512):
            raise ValueError("角色文件格式或数量无效。")
        report = parse_roster(data, catalog)
        if report.error or not self.matches(report.account_claim):
            raise ValueError("文件格式无效，或无法核对当前账号和区服。")
        if (data.get("scan_mode") == "candidates" or not report.complete or report.failed or report.invalid_count or not report.entries
                or not valid_time(report) or data.get("failed") != [] or data.get("walk_complete", True) is not True):
            raise ValueError("只支持本助手完整、无失败且时间有效的角色文件。")
        for row in data["characters"]:
            warnings = row.get("warnings", [])
            if (not isinstance(warnings, list) or len(warnings) > 128
                    or not all(isinstance(w, str) and len(w) <= 4096 for w in warnings)):
                raise ValueError("角色警告格式错误。")
            relics = row.get("relics", {})
            if (not isinstance(relics, dict) or not isinstance(relics.get("pieces", []), list)
                    or len(relics.get("pieces", [])) > 6 or not isinstance(row.get("stats") or {}, dict)):
                raise ValueError("遗器或属性数据格式错误。")
        return data


def character_key(row):
    # 开拓者昵称可能读不到，按命途核对同一形态。
    return (None if row.get("is_trailblazer") else row["name"], row.get("path", ""))


def detail_targets(rows, catalog, mode, nodes):
    from .candidates import shortlist
    from .models import Role

    pool = parse_roster(dict(schema_version=1, characters=rows), catalog)
    chosen = shortlist(pool.entries, mode, nodes)
    support = {Role.BUFFER, Role.DEBUFFER, Role.SUSTAIN}
    chosen.update(e.id for e in pool.entries if e.level >= 70 and support.intersection(e.spec.roles))
    targets = set()
    for row in rows:
        spec = catalog.resolve(row["name"], path=row["path"], trailblazer=row["is_trailblazer"])
        if row["level"] == 80 or (spec and spec.id in chosen):
            targets.add(character_key(row))
    return targets


def recent_time(stamp):
    try:
        age = datetime.now(timezone.utc) - datetime.fromisoformat(stamp)
        return timedelta() <= age < timedelta(seconds=ROSTER_CACHE_TTL_SECONDS)
    except (ValueError, TypeError, OverflowError):
        return False


def details_fresh(rows):
    return all(isinstance(row, dict) and recent_time(row.get("checked_at")) for row in rows)


def cache_fresh(data, report):
    if data.get("walk_complete", data.get("complete")) is not True or not recent_time(data.get("exported_at")):
        return False
    if data.get("scan_mode") not in ("smart", "candidates"):
        return True
    if any(isinstance(r, dict) and r.get("reason") == "identity" for r in report.failed):
        return False
    return details_fresh(data["characters"])


def covers_candidates(data, catalog, mode, nodes):
    # 旧 multi_mode 只表示预留了其他模式的少数名额，无法证明覆盖。
    index = data.get("roster_index")
    if (data.get("walk_complete") is not True or data.get("failed") != []
            or not isinstance(index, list) or not 0 < len(index) <= 512):
        return False
    details_report = parse_roster(data, catalog)
    if details_report.error or details_report.invalid_count or not cache_fresh(data, details_report):
        return False
    pool = parse_roster(dict(schema_version=1, characters=index), catalog)
    if pool.invalid_count or any(not isinstance(r.get("name"), str) or not isinstance(r.get("path"), str)
                                 or type(r.get("is_trailblazer")) is not bool for r in index):
        return False
    details = {character_key(r): r["level"] for r in data["characters"]}
    for row in index:
        statuses = ("detailed", "reused") if character_key(row) in details else ("summary_only",)
        if row.get("scan_status") not in statuses:
            return False
    known = {character_key(r): r["level"] for r in index}
    if len(known) != len(index) or not details.items() <= known.items():
        return False
    required = detail_targets(index, catalog, mode, nodes)
    return bool(required) and required <= details.keys()


def valid_time(report):
    try:
        return datetime.fromisoformat(report.exported_at) <= datetime.now(timezone.utc)
    except (ValueError, TypeError):
        return False


def diagnostics(data):
    # 不复制原始日志、截图、昵称或任意 OCR 文本，仅输出本次快照可验证的结构和固定分类。
    catalog = load_catalog()
    rows = []
    labels = ("攻击力", "防御力", "生命值", "速度", "暴击率", "暴击伤害", "头部", "手部", "躯干",
              "脚部", "位面球", "连结绳", "数值未识别", "实际读到", "遗器", "光锥", "属性", "技能")

    def character_id(row):
        if not isinstance(row, dict) or not isinstance(row.get("name"), str):
            return "unknown"
        spec = catalog.resolve(row["name"], path=row.get("path", ""), trailblazer=row.get("is_trailblazer", False))
        return spec.id if spec else "unknown"

    for row in data["characters"]:
        if not isinstance(row, dict):
            continue
        relics = row.get("relics") or {}
        slots = [piece.get("slot") for piece in relics.get("pieces", []) if isinstance(piece, dict)]
        ms = row.get("scan_ms")
        rows.append(dict(id=character_id(row), cone=bool(row.get("light_cone")),
                         stats=bool(row.get("stats")), pieces=len(slots),
                         slots=[s for s in ("头部", "手部", "躯干", "脚部", "位面球", "连结绳") if s in slots],
                         scan_ms=ms if type(ms) is int and 0 <= ms <= 600000 else None,
                         warnings=[[key for key in labels if key in warning] or ["其他"]
                                   for warning in row.get("warnings", []) if isinstance(warning, str)]))
    return dict(complete=data.get("complete") is True, failed=[character_id(r) for r in data.get("failed", [])],
                characters=rows)


def export_file(path, data, diagnostic=False):
    # 仅创建新文件，不允许覆盖角色库或用户已有文件。
    with path.open("xb") as stream:
        try:
            if diagnostic:
                with ZipFile(stream, "w", ZIP_DEFLATED) as bundle:
                    report = diagnostics(data)
                    bundle.writestr("scan.json", json.dumps(report, ensure_ascii=False, indent=2))
                    lines = []
                    for i, row in enumerate(report["characters"], 1):
                        elapsed = f"{row['scan_ms']} ms" if row["scan_ms"] is not None else "耗时未知"
                        lines.append(f"[{i}] {row['id']} {elapsed} 遗器 {row['pieces']} 件")
                        lines.extend("  警告 " + " / ".join(tags) for tags in row["warnings"])
                    lines.extend(f"读取失败 {key}" for key in report["failed"])
                    bundle.writestr("scan.log", "\n".join(lines))
            else:
                stream.write(json.dumps(data, ensure_ascii=False, allow_nan=False).encode())
        except Exception:
            stream.close()
            path.unlink(missing_ok=True)
            raise


def scan_token(store, revision, repair, *, full=False):
    # GUI 和任务进程分别核对同一份快照，不把路径或明文 UID 交给命令行。
    if not store.target:
        raise ValueError("请先登录游戏，确认账号和区服。")
    key = repr((store.target.name, revision)).encode()
    return ("repair-" if repair else "full-" if full else "scan-") + sha256(key).hexdigest()


def secondary_refresh_candidates(teams, limit=4):
    """仅从首选及相差三分内的替补中选取，优先补读有竞争的输出和专辅。"""
    ranked = sorted(teams, key=lambda t: -t.rank_score)
    if not ranked:
        return {}
    close = [t for t in ranked if t.rank_score >= ranked[0].rank_score - 3]
    common = set.intersection(*({c.id for c in t.members} for t in close))
    entries = {c.id: c for t in close for c in t.members if c.missing_stats}

    def priority(c):
        key = any(k in c.missing_stats for k in ("effect_hit_rate", "break_effect"))
        return c.id in common, not key, "HYPERCARRY_DPS" not in c.spec.roles, c.id

    return {c.id: c.missing_stats for c in sorted(entries.values(), key=priority)[:max(0, min(limit, 4))]}


def _scan_details(row, sets):
    """仅收录固定字段及有界数值。未知装备名、昵称和任意 OCR 字符串不随包导出。"""
    from tasks.character_export.parser import ALL_STATS, RELIC_SLOTS, SKILL_TYPES

    keys = set(ALL_STATS.values()) | {
        "base", "advanced", "damage", "total", "extra", "level", "max_level", "superimposition",
        "stats", "pieces", "sets", "main_stat", "sub_stats", "value", "percent", "slot", "stat",
        "set", "type",
    }
    labels = {"slot": RELIC_SLOTS, "stat": ALL_STATS.values(), "set": sets, "type": SKILL_TYPES}

    def clean(value, depth=0):
        if depth > 6:
            return None
        if isinstance(value, list):
            return [clean(v, depth + 1) for v in value[:24]]
        if isinstance(value, dict):
            return {k: v if isinstance(v, str) and v in labels.get(k, ()) else clean(v, depth + 1)
                    for k, v in value.items() if k in keys}
        if type(value) in (int, float, bool) and -100000 <= value <= 100000:
            return value
        return None

    cone = row.get("light_cone")
    totals = row.get("totals") or {}
    panel = {k: totals[k] for k, key in ALL_STATS.items()
             if key in ("hp", "atk", "def", "spd", "crit_rate", "crit_dmg", "effect_hit_rate",
                        "energy_regen", "break_effect", "outgoing_healing") or key.endswith("_dmg")
             if isinstance(totals, dict) and type(totals.get(k)) in (int, float) and 0 <= totals[k] <= 100000}
    equipment = None
    if isinstance(cone, dict) and cone and cone.get("equipped") is not False:
        equipment = clean(cone) or {"equipped": True}
        path, name = cone.get("path"), cone.get("name")
        if isinstance(path, str) and (path in PATHS_ZH or path in PATHS_ZH.values()):
            equipment["path"] = path
        if isinstance(name, str) and name in CONE_PASSIVES and ("path" not in cone or "path" in equipment):
            equipment["name"] = name
    return dict(**({"cone_empty": True} if row.get("cone_empty") is True else {}),
                **({"totals": panel} if panel else {}), stats=clean(row.get("stats")), relics=clean(row.get("relics")),
                skills=clean(row.get("skills") or []),
                **({"light_cone": equipment}
                   if "light_cone" in row else {}))


def record_scan(data, source, mode=None):
    """只记录本次使用的脱敏扫描摘要与求解输入，不复制账号、昵称或原始 OCR。"""
    from utils import edition, runs
    session = runs._current_session
    if not edition.SMART_TEAM or session is None or session._finished or not runs.is_valid_run_id(session.run_id):
        return
    try:
        if mode is not None and mode not in runs.SCAN_MODES:
            raise ValueError("未知的扫描模式")
        suffix = f".{mode}" if mode else ""
        field = f"scan_{mode}_sha256" if mode else "scan_sha256"
        if session.record.get(field):
            runs.publish_progress(**{field: None})
        from tasks.character_export.reader import load_relic_sets
        sets = load_relic_sets()
        scan = diagnostics(data)
        scan["source"] = source
        rows = []
        for row, summary in zip(data["characters"], scan["characters"], strict=True):
            if summary["id"] == "unknown":
                continue
            level, eidolon = row.get("level"), row.get("eidolon", 0)
            if type(level) is int and 1 <= level <= 80 and type(eidolon) is int and 0 <= eidolon <= 6:
                rows.append(dict(name=summary["id"], level=level, eidolon=eidolon, **_scan_details(row, sets)))
        replay = dict(schema_version=1, characters=rows, complete=scan["complete"], failed=scan["failed"])
        if data.get("scan_mode") == "candidates":
            replay["scan_mode"] = "candidates"
        payload = dict(run_id=session.run_id, mode=mode, scan=scan, replay=replay)
        path = Path(runs.run_file(session.run_id, suffix + ".scan"))
        if len(json.dumps(payload, ensure_ascii=False, indent=2).encode()) > 8_388_608:
            raise ValueError("诊断快照过大")
        atomic_json(path, payload)
        with path.open("rb") as stream:
            runs.publish_progress(**{field: sha256(stream.read(8_388_609)).hexdigest()})
    except Exception:
        # 记录失败不应中断挑战，也不得回退到读取其他扫描文件。
        from module.logger import log
        log.warning("未能保存本次扫描的诊断摘要，任务继续。")
