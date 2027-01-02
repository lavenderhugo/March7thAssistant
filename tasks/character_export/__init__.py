"""角色面板导出：遍历角色详情页，把属性、光锥、星魂、技能和遗器写成 JSON。"""
import json
import os
import sys
import time
from collections import Counter
from datetime import datetime
from tempfile import NamedTemporaryFile

from utils import paths
from module.logger import log
from module.screen import screen
from module.team_builder.rosters import character_key as _character_key, recent_time

from . import parser
from .reader import CharacterReader, PageError

OUTPUT = paths.characters_path()
PARTIAL = paths.characters_path(partial=True)
SCHEMA_VERSION = 1

MAX_PAGES = 40
MAX_RESTARTS = 8
SMART_TIME_LIMIT = 3600
MAX_BACK_DRAGS = 3
TRAILBLAZER_NAME = "开拓者"
# 同一个角色读取失败这么多次就跳过，不影响后面的角色
MAX_ATTEMPTS = 2


def _login_identity():
    if sys.platform != "win32":
        return None
    from module.config import cfg
    from module.accounts import runtime
    from module.config.platform import get_control_backend
    from module.team_builder.rosters import verified_login

    if get_control_backend(cfg) != "local":
        return None
    uid = verified_login(cfg)
    if uid is None and not cfg.bound_account:
        return None
    server = runtime.server_for_path(cfg.game_path)
    if not uid or server not in ("cn", "global"):
        raise RuntimeError("无法核对登录账号或区服，请重新登录后扫描。")
    return uid, server


def _account_metadata():
    from module.accounts.layers import make_shared_state_claim
    from module.accounts.store import masked_uid

    identity = _login_identity()
    if identity is None:
        return {}
    uid, server = identity
    return {"account_claim": make_shared_state_claim(uid, server), "account_uid_masked": masked_uid(uid)}


def _finish(pending, finish, retry):
    """解析读取结果；读不准就重读一次，还不行就把问题交给调用方写进 warnings。"""
    try:
        data, problems = finish(pending)
    except parser.ParseError as e:
        data, problems = None, [str(e)]
    if not problems:
        return data, []
    log.debug(f"重新读取：{problems}")
    try:
        return retry(data)
    except parser.ParseError as e:
        return data, [*problems, str(e)]


def _public_piece(piece):
    return {key: value for key, value in piece.items() if key != "set_count"}


class UnknownIdentity(parser.ParseError):
    def __init__(self, row, *, stable=False):
        super().__init__("角色身份未确认，请补扫核对头像、姓名和命途。")
        self.row = row
        self.stable = stable


class CharacterExport:
    def __init__(self, reader=None, output=OUTPUT, partial=PARTIAL):
        self.reader = reader or CharacterReader()
        self.output = output
        self.partial = partial
        self.walk_complete = False
        self.account = None
        self.avatar_x = None
        self.deadline = None
        self.furthest_page = 0
        self.record_timing = False
        self.smart = False
        self.catalog = None
        self.previous = {}
        self.reused = 0
        self.targets = None
        self.candidate_request = None
        self.summaries = {}
        self.collecting = False
        self.detail_ids = None
        self.characters = []
        self.seen = set()
        self.attempts = Counter()
        self.failed = []
        self.failed_keys = set()
        self.failed_slots = {}
        self.summary_restarts = set()
        self.page = 1
        self.succeeded = set()

    def configure_smart(self, previous=None):
        from module.team_builder import load_catalog
        from module.team_builder.adapter import valid_cone_details
        self.smart = True
        self.catalog = load_catalog()
        if not self.catalog:
            raise RuntimeError("角色资料加载失败，请检查安装文件。")
        # 只接收调用方已核对归属和版本的快照。逐行保留真正复核时间，避免无限续期。
        for row in (previous or {}).get("characters", []):
            if not isinstance(row, dict) or row.get("warnings") != [] or not row.get("skills"):
                continue
            cone = row.get("light_cone")
            if (recent_time(row.get("checked_at")) and "eidolon" in row and isinstance(cone, dict)
                    and {"name", "path"} <= cone.keys() and valid_cone_details(cone)
                    and isinstance(row.get("name"), str) and isinstance(row.get("path"), str)):
                self.previous[_character_key(row)] = row

    def run(self):
        try:
            self.account = _account_metadata()
            complete = self.walk_complete = (self._candidate_walk() if self.candidate_request
                                             else self._walk_with_restarts())
            if not self.characters:
                if self.targets is not None:
                    raise RuntimeError("没有读到补扫目标，原数据已保留，请核对当前命途或重新扫描。")
                raise RuntimeError("没有读取到角色，当前仅支持简体中文客户端")
            complete = complete and not self.failed
            self._save(self.output, complete)
            if os.path.exists(self.partial):
                os.remove(self.partial)
            if self.smart:
                log.info(f"智能扫描：复用 {self.reused} 人，重新读取 {len(self.characters) - self.reused} 人")
            warnings = sum(bool(character["warnings"]) for character in self.characters)
            log.info(f"角色面板已导出到 {os.path.abspath(self.output)}，共 {len(self.characters)} 个角色，"
                     f"{warnings} 个有警告，{len(self.failed)} 个读取失败")
            screen.change_to("menu")
            return complete
        finally:
            self.reader.close()

    def run_scoped(self, store, cfg):
        """临时扫描中断后只留可核对的诊断快照，不覆盖已发布的角色库。"""
        from module.accounts import runtime
        from module.team_builder.rosters import record_scan, verified_login

        self.record_timing = True
        try:
            return self.run()
        finally:
            if not self.walk_complete and self.characters and store.target:
                try:
                    if verified_login(cfg) == store.uid and runtime.server_for_path(cfg.game_path) == store.server:
                        record_scan(dict(characters=self.characters, failed=self.failed, complete=False),
                                    "interrupted", self.candidate_request[0] if self.candidate_request else None)
                except Exception:
                    log.warning("未能核对中断扫描的账号，跳过诊断快照。")

    def _candidate_walk(self):
        from module.team_builder import DisjointTeamSolver, EncounterConfig
        from module.team_builder.adapter import parse_roster
        from module.team_builder.rosters import detail_targets, details_fresh

        mode, nodes, check = self.candidate_request
        self.collecting = True
        started = time.monotonic()
        walked = self._walk_with_restarts()
        self.collecting = False
        check()
        if not self.summaries:
            return walked
        if not walked:
            self.seen.clear()
            return self._walk_with_restarts()
        self.targets = detail_targets(list(self.summaries.values()), self.catalog, mode, nodes)
        self.detail_ids = {spec.id for k in self.targets if (spec := self._spec(self.summaries[k]))}
        log.info(f"候选精读：摘要 {len(self.summaries)} 人，耗时 {time.monotonic()-started:.1f} 秒，"
                 f"计划精读 {len(self.targets)} 人")
        # 长扫描期间可能刚好跨过有效期。过期复用行也要回到待精读列表。
        expired = {_character_key(r) for r in self.characters
                   if r.get("scan_status") == "reused" and not recent_time(r.get("checked_at"))}
        if expired:
            self.characters = [r for r in self.characters if _character_key(r) not in expired]
            self.succeeded.difference_update(expired)
            self.reused -= len(expired)
        details_walked = True
        if self.targets - self.succeeded - self.failed_keys:
            # 每遍单独建立翻页锚点，不能拿上一遍尚未走到的末页证明本遍没有拖过头。
            self.seen.clear()
            details_walked = self._walk_with_restarts()
        check()
        if not details_fresh(self.characters):
            raise RuntimeError("角色精读时间已失效，请重新扫描。")
        report = parse_roster(dict(schema_version=1, characters=self.characters), self.catalog)
        encounters = [EncounterConfig(mode) for _ in range(nodes)]
        if DisjointTeamSolver().solve_nodes(report.entries, encounters):
            for key in self.targets - self.succeeded - self.failed_keys:
                row = self.summaries[key]
                self.failed.append(dict(name=row["name"] or TRAILBLAZER_NAME, path=row["path"],
                                        is_trailblazer=row["is_trailblazer"], page=row["page"], slot=row["slot"],
                                        reason="detail_not_reached", scan_status="failed"))
            return details_walked and self.targets <= self.succeeded
        if self.summaries.keys() <= self.succeeded | self.failed_keys:
            return details_walked and self.targets <= self.succeeded
        log.warning("候选未凑齐互斥队伍，扩大至全员智能扫描一次")
        self.detail_ids = self.targets = None
        self.seen.clear()
        return self._walk_with_restarts()

    def _walk_with_restarts(self):
        attempt = 0
        restart = 0
        if self.smart and self.deadline is None:
            self.deadline = time.monotonic() + SMART_TIME_LIMIT
        self.furthest_page = 0
        while attempt <= MAX_RESTARTS and (not self.smart or restart <= MAX_PAGES * MAX_ATTEMPTS):
            if self.deadline is not None and time.monotonic() >= self.deadline:
                log.warning("智能扫描达到一小时时限，保留已读角色。")
                return False
            page_before = self.furthest_page
            progress = len(self.characters), len(self.seen)
            failed_before = len(self.failed_keys) + len(self.failed_slots)
            try:
                # 总是从手机重新进入：顶栏回到左端、页签回到详情，已读过的角色按身份跳过
                screen.change_to("menu")
                screen.change_to("character")
                self._walk()
                return True
            except (PageError, parser.ParseError) as e:
                # 重进时重复走到同一页不算进展。
                if ((len(self.characters), len(self.seen)) > progress
                        or len(self.failed_keys) + len(self.failed_slots) > failed_before
                        or self.furthest_page > page_before):
                    attempt = 0
                attempt += 1
                log.warning(f"读取中断 code=scan_restart restarts={restart} consecutive={attempt}：{e}")
                if self.smart and not self.targets and self.characters and attempt >= 3:
                    log.warning("连续重试仍无法完成扫描，保留已确认的角色尝试配队。")
                    return False
                restart += 1
        return False

    def _walk(self):
        self.reader.reset()
        slots = self.reader.avatar_slots()
        for page in range(1, MAX_PAGES + 1):
            if self.candidate_request:
                _, _, check_owner = self.candidate_request
                check_owner()
            self.page = page
            self.furthest_page = max(self.furthest_page, page)
            self._read_page(slots, page)
            if self.targets is not None and self.targets <= (self.succeeded | self.failed_keys):
                return
            if not self._next_page():
                return
            slots = self.reader.avatar_slots()[1:]
        raise PageError("顶栏翻页次数过多")

    def _read_page(self, slots, page=1):
        hints = self.reader.batch_avatars(slots) if self.smart else {}
        if self.smart:
            log.info(f"批量头像：{len(hints)}/{len(slots)}，核对待扫描角色摘要")
        for slot, x in enumerate(slots, 1 if page == 1 else 2):
            if self.targets is not None and self.targets <= (self.succeeded | self.failed_keys):
                return
            if self.deadline is not None and time.monotonic() >= self.deadline:
                raise PageError("智能扫描超时")
            started = time.monotonic()
            self.avatar_x = x
            self.reader.select_avatar(x, required=slot > 1)
            try:
                summary = self._local_summary(page, slot, hints.get(x), smart=self.smart)
            except parser.ParseError as exc:
                if not self.smart and (page, slot) not in self.summary_restarts:
                    self.summary_restarts.add((page, slot))
                    raise
                failure = dict(page=page, slot=slot, reason="identity", scan_status="failed",
                               seen_at=datetime.now().astimezone().isoformat(timespec="seconds"))
                if isinstance(exc, UnknownIdentity):
                    if exc.stable:
                        # 仅用于翻页重叠定位，不写入候选摘要。
                        self.seen.add(_character_key(exc.row))
                    failure.update(name=exc.row["name"], level=exc.row["level"], path=exc.row["path"],
                                   warnings=[str(exc)])
                if (page, slot) not in self.failed_slots:
                    self.failed_slots[page, slot] = failure
                    self.failed.append(failure)
                log.warning(f"角色身份复核失败，第{page}页第{slot}格 code=scan_identity_failed reason={exc}")
                continue
            if (page, slot) in self.failed_slots:
                self.failed.remove(self.failed_slots.pop((page, slot)))
            key = _character_key(summary)
            if key in self.seen or key in self.succeeded:
                self.seen.add(key)
                continue
            if self.smart:
                if self.detail_ids is not None and summary["level"] == 80:
                    self.targets.add(key)
                if ((self.collecting and summary["level"] != 80)
                        or (self.targets is not None and key not in self.targets)):
                    self._fill_missing_totals(summary)
                summary.update(page=page, slot=slot, seen_at=datetime.now().astimezone().isoformat(timespec="seconds"))
                self.summaries[key] = summary
            # 满级必选，趁当前头像仍选中直接精读。其他模式已核对的低等级缓存也随页保留。
            defer = self.collecting and summary["level"] != 80 and not self._reusable(summary)
            if defer or (self.targets is not None and key not in self.targets) or key in self.failed_keys:
                self.seen.add(key)
                continue
            try:
                if self.smart:
                    self._read_smart(summary, started)
                else:
                    self.read_character()
                    self.succeeded.add(key)
            except (PageError, parser.ParseError) as exc:
                self.attempts[key] += 1
                log.warning(f"code=scan_detail_failed page={page} slot={slot} attempt={self.attempts[key]} reason={exc}")
                if self.attempts[key] >= MAX_ATTEMPTS:
                    self.failed_keys.add(key)
                    failure = dict(name=summary["name"] or TRAILBLAZER_NAME, path=summary["path"],
                                   page=page, slot=slot, reason=type(exc).__name__, scan_status="failed",
                                   attempts=self.attempts[key])
                    if summary["is_trailblazer"]:
                        failure["is_trailblazer"] = True
                    self.failed.append(failure)
                raise

    def _local_summary(self, page, slot, hint=None, *, smart=False, anchor=False):
        for attempt in range(2):
            try:
                if anchor:
                    self.reader.select_avatar(self.reader.avatar_slots()[0])
                return self._smart_summary(hint) if smart else self._current_summary()
            except (parser.ParseError, PageError) as exc:
                log.warning(f"code=scan_summary_retry page={page} slot={slot} attempt={attempt + 1} reason={exc}")
                if attempt:
                    raise
                self.reader.grab()

    def _spec(self, row):
        return self.catalog.resolve(row["name"], path=row["path"], trailblazer=row["is_trailblazer"])

    def _smart_summary(self, hint):
        from module.team_builder.catalog import SKINS
        from module.team_builder.models import PATHS_ZH
        summary = self._current_summary()
        if summary["is_trailblazer"]:
            if hint and not hint.startswith(("Caelum", "Stelle")):
                raise parser.ParseError("开拓者身份冲突")
            return summary

        def identity(row):
            spec = self._spec(row)
            return spec.id if spec and spec.path == PATHS_ZH.get(row["path"]) else None

        first = identity(summary)
        if hint and first == SKINS.get(hint, hint):
            return summary
        self.reader.grab()
        if not first and self.avatar_x is not None:
            new_hint = self.reader.batch_avatars([self.avatar_x]).get(self.avatar_x)
            if hint and new_hint and hint != new_hint:
                raise parser.ParseError("多帧头像冲突")
            hint = new_hint or hint
        fresh = self._current_summary()
        second = identity(fresh)
        if not fresh["is_trailblazer"] and summary["level"] == fresh["level"]:
            if not second:
                stable = not hint and not first and bool(fresh["name"] and fresh["path"]) and (
                    _character_key(summary) == _character_key(fresh))
                raise UnknownIdentity(fresh, stable=stable)
            expected = SKINS.get(hint, hint) if hint else first
            if second == expected:
                return fresh
        raise parser.ParseError("头像与角色摘要冲突")

    def _next_page(self):
        """翻页，已经到头时返回 False。第一格必须是读过的角色，否则就是拖过头了，退回去才不会漏人。"""
        self.reader.open_tab("detail")
        if not self.reader.next_avatars() and not self.reader.next_avatars():
            return False
        for _ in range(MAX_BACK_DRAGS):
            summary = self._local_summary(self.page + 1, 1, anchor=True)
            if self._known(summary):
                return True
            log.warning("顶栏拖过头了，退回一段")
            self.reader.previous_avatars()
        raise PageError("顶栏无法定位到读过的角色")

    def _known(self, summary):
        return _character_key(summary) in self.seen

    def _current_summary(self):
        self.reader.open_tab("detail")
        return self._load_summary(self.reader.begin_summary())

    def _load_summary(self, pending):
        first = None
        try:
            first = self.reader.finish_summary(pending)
        except parser.ParseError as e:
            log.debug(f"重新读取：{e}")
        if first is not None:
            if first["name"]:
                return self._resolve_summary(first)
            log.debug("未能识别角色名，重新读取详情页")
        try:
            self.reader.open_tab("detail")
            self.reader.grab()
            fresh = self.reader.finish_summary(self.reader.begin_summary())
        except PageError as error:
            if first is None or first["is_trailblazer"] is not True:
                raise
            log.debug(f"已确认开拓者身份，昵称重读失败：{error}")
        except parser.ParseError:
            if first is None:
                raise
        else:
            if first is None:
                first = fresh
            elif first["path"] == fresh["path"] and (first["is_trailblazer"], fresh["is_trailblazer"]) != (True, False):
                if fresh["is_trailblazer"] is None:
                    fresh["is_trailblazer"] = first["is_trailblazer"]
                first = fresh
        return self._resolve_summary(first)

    def _resolve_summary(self, summary):
        if summary["is_trailblazer"] is None:
            name = summary["name"]
            try:
                identified = self.reader.read_trailblazer_intro()
            except PageError as error:
                if not name:
                    raise
                log.debug(f"已读到角色名，简介页读取失败：{error}")
                identified = None
            if identified is None and name:
                identified = parser.is_trailblazer(name, summary["switchable"])
            summary["is_trailblazer"] = identified is True
        if not summary["name"] and not summary["is_trailblazer"]:
            raise parser.ParseError("详情页读取失败：未能识别角色名或确认开拓者身份")
        return summary

    def _reusable(self, summary):
        previous = self.previous.get(_character_key(summary))
        if previous and not recent_time(previous.get("checked_at")):
            return False
        if previous and "light_cone" in previous and not previous["light_cone"]:
            return False  # 不让旧空值阻止下一轮扫描复核
        if previous and previous.get("skipped_traces"):
            if not (self.collecting or self.detail_ids):
                return False
            spec = self._spec(summary)
            if not spec or not spec.optional_basic or previous["skipped_traces"] != ["普攻"]:
                return False
        return (previous and not summary.get("switchable") and not summary["is_trailblazer"]
                and len(summary["totals"]) == len(parser.TOTAL_LABELS)
                and all(previous.get(k) == summary[k] for k in ("level", "max_level", "totals")))

    def _read_smart(self, summary, started=None):
        started = started if started is not None else time.monotonic()
        self._fill_missing_totals(summary)
        reused = self._reusable(summary)
        if reused:
            row = dict(self.previous[_character_key(summary)])
            self.reused += 1
        else:
            reader = self.reader
            warnings = []
            missing = [label for label in parser.TOTAL_LABELS if label not in summary["totals"]]
            if missing:
                warnings.append(f"详情页缺少核心属性：{'、'.join(missing)}")
            path = summary["path"]
            row = dict(name=summary["name"] or TRAILBLAZER_NAME, path=path, level=summary["level"],
                       max_level=summary["max_level"], totals=summary["totals"],
                       is_trailblazer=summary["is_trailblazer"], path_switchable=summary["switchable"],
                       checked_at=datetime.now().astimezone().isoformat(timespec="seconds"), warnings=warnings)
            try:
                row["light_cone"], cone_warnings = reader.read_smart_cone()
                warnings.extend(cone_warnings)
                if row["light_cone"] is None:
                    row["cone_empty"] = True
                    log.info(f"{row['name']}：两次确认未装备光锥")
            except parser.ParseError:
                row["light_cone"] = None
                warnings.append("光锥状态未确认，按缺失折算")
            # 仅挑战候选省略低优先级普攻。完整导出、手动智能扫描和重试仍读取全部。
            spec = self._spec(row) if self.collecting or self.detail_ids else None
            skip_basic = bool(spec and spec.optional_basic)
            pending = reader.begin_traces(path, reader.open_traces(), skip_basic=skip_basic)
            try:
                row["eidolon"] = self._read_eidolon()
            except parser.ParseError:
                warnings.append("星魂未确认，按零魂折算")
            skills, problems = _finish(pending, reader.finish_traces, lambda _: self._retry_traces(path))
            if summary["level"] == 80 and skills and parser.all_core_traces_one(skills):
                try:
                    fresh, errors = self._retry_traces(path)
                    if fresh and not errors:
                        skills, problems = fresh, []
                    else:
                        warnings.append("满级角色行迹全为 1，复核未完成")
                except parser.ParseError:
                    warnings.append("满级角色行迹全为 1，复核未完成")
            row["skills"] = skills or []
            if skip_basic and not any(s["type"] == "普攻" for s in row["skills"]):
                row["skipped_traces"] = ["普攻"]
            if problems or not skills:
                warnings.append("行迹读取不完整，按可用技能折算")
        row["scan_status"] = "reused" if reused else "detailed"
        self.succeeded.add(_character_key(summary))
        row["scan_ms"] = round((time.monotonic() - started) * 1000)
        self.seen.add(_character_key(summary))
        self.characters.append(row)
        self._save(self.partial, False)
        label = TRAILBLAZER_NAME if row["is_trailblazer"] else row["name"]
        log.info(f"[{len(self.characters)}] {label}（{row['path']}）{row['level']} 级")
        for warning in row["warnings"]:
            log.warning(f"{label}：{warning}")

    def read_character(self):
        """读取当前选中的角色。"""
        started = time.monotonic()
        reader = self.reader
        steps = {
            "detail": reader.begin_detail,
            "traces": reader.open_traces,
            "light_cone": reader.begin_light_cone,
            "relics": reader.begin_relics,
            "eidolon": self._read_eidolon,
        }
        # 上一个角色停在星魂页时，这个角色从星魂页读回详情页，每个角色少切一次页签
        order = reversed(steps) if reader.tab == "eidolons" else steps
        pending = {name: steps[name]() for name in order}

        detail = pending["detail"]
        element, stats = detail["element"], detail["stats"]
        summary = self._load_summary(detail["summary"])
        if self.targets is not None and _character_key(summary) not in self.targets:
            raise PageError("补扫时角色身份发生变化")
        if self._known(summary):
            return
        skills = reader.begin_traces(summary["path"], pending["traces"])
        light_cone, relics, eidolon = pending["light_cone"], pending["relics"], pending["eidolon"]
        totals = summary["totals"]
        if len(totals) < len(parser.TOTAL_LABELS):
            totals = self._reread_totals(totals)

        warnings = []
        name = summary["name"] or TRAILBLAZER_NAME
        if not summary["name"]:
            warnings.append("未能识别开拓者昵称，使用默认名称「开拓者」")
        if element is None:
            warnings.append("未能识别属性")
        missing = [label for label in parser.TOTAL_LABELS if label not in totals]
        if missing:
            warnings.append(f"详情页没有读到{'、'.join(missing)}，未能交叉校验")
        stats, problems = _finish(stats, lambda pending: reader.finish_stats(pending, totals),
                                  lambda _: self._reread_stats(totals))
        warnings += problems
        skills, problems = _finish(skills, reader.finish_traces, lambda _: self._retry_traces(summary["path"]))
        warnings += problems
        light_cone, problems = _finish(light_cone, reader.finish_light_cone,
                                       lambda _: reader.finish_light_cone(reader.begin_light_cone()))
        warnings += problems
        cone_empty = False
        if light_cone is None:
            try:
                light_cone = reader.read_cone_presence()
                cone_empty = light_cone is None
                if light_cone:
                    warnings.append("光锥详情读取失败，仅确认已装备")
            except (parser.ParseError, PageError):
                warnings.append("光锥状态未确认，按缺失折算")
        relics, problems = _finish(relics, reader.finish_relics,
                                   lambda first: reader.retry_relics(relics, first))
        warnings += problems

        character = {
            "name": name,
            "is_trailblazer": summary["is_trailblazer"],
            "path_switchable": summary["switchable"],
            "path": summary["path"],
            "element": element,
            "level": summary["level"],
            "max_level": summary["max_level"],
            "eidolon": eidolon,
            "stats": stats,
            "light_cone": light_cone,
            "skills": skills or [],
            "relics": {"sets": relics["sets"], "pieces": [_public_piece(piece) for piece in relics["pieces"]]},
            "warnings": warnings,
        }
        if cone_empty:
            character["cone_empty"] = True
        if self.record_timing:
            character["scan_ms"] = round((time.monotonic() - started) * 1000)
        self.seen.add(_character_key(summary))
        self.characters.append(character)
        self._save(self.partial, False)
        label = TRAILBLAZER_NAME if summary["is_trailblazer"] else name
        log.info(f"[{len(self.characters)}] {label}（{summary['path']}/{element}）"
                 f"{summary['level']} 级 {eidolon} 魂")
        for warning in warnings:
            log.warning(f"{label}：{warning}")

    def _retry_traces(self, path):
        # OCR 可能将 2/7 读成 277，不推测等级，换帧后再走技能面板兜底。
        reader = self.reader
        reader.open_traces()
        frame = reader.grab()
        try:
            skills, problems = reader.finish_traces(reader.begin_traces(path, frame))
            if skills and not problems:
                return skills, []
        except parser.ParseError as error:
            log.debug(f"行迹复读失败：{error}")
        return reader.read_skills_by_panel()

    def _fill_missing_totals(self, summary):
        if not set(parser.TOTAL_LABELS) <= summary["totals"].keys():
            summary["totals"] = self._reread_totals(summary["totals"], expected=summary)

    def _reread_totals(self, totals, *, expected=None):
        """重新识别详情页的总值。只需要一次 OCR，比重读属性详情快得多。"""
        self.reader.open_tab("detail")
        self.reader.grab()
        try:
            fresh = self.reader.finish_summary(self.reader.begin_summary())
            if expected and (_character_key(fresh) != _character_key(expected) or fresh["level"] != expected["level"]):
                return totals
            return {**fresh["totals"], **totals}
        except parser.ParseError:
            return totals

    def _reread_stats(self, totals):
        # 总值不符时可能是详情页读错了，弹窗的背景更干净，所以总值以这次重新识别的为准
        fresh = self._reread_totals({})
        return self.reader.finish_stats(self.reader.begin_stats(careful=True), {**totals, **fresh})

    def _read_eidolon(self):
        try:
            return self.reader.read_eidolon()
        except parser.ParseError as e:
            log.debug(f"重新读取：{e}")
            return self.reader.read_eidolon()

    def _save(self, path, complete):
        data = {
            "schema_version": SCHEMA_VERSION,
            **(self.account if self.account is not None else _account_metadata()),
            "exported_at": datetime.now().astimezone().isoformat(timespec="seconds"),
            "complete": complete,
            "walk_complete": self.walk_complete,
            "characters": self.characters,
            "failed": self.failed,
        }
        if self.smart:
            data["scan_mode"] = "smart"
            # 摘要独立保存，避免适配器把未精读角色按默认练度加入求解。
            details = {_character_key(row): row for row in self.characters}
            failures = {_character_key(row): row for row in self.failed if row.get("name")}
            index = []
            for key, summary in self.summaries.items():
                item = dict(summary, scan_status="summary_only")
                if key in details:
                    detail = details[key]
                    item.update(scan_status=detail["scan_status"], checked_at=detail["checked_at"])
                elif key in failures:
                    item.update(scan_status="failed", failure=failures[key])
                index.append(item)
            data["roster_index"] = index
            if self.detail_ids is not None:
                mode, nodes, _ = self.candidate_request
                data.update(complete=False, scan_mode="candidates", candidate_mode=mode, candidate_nodes=nodes)
        os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
        temporary = NamedTemporaryFile("w", encoding="utf-8", dir=os.path.dirname(os.path.abspath(path)), delete=False)
        try:
            with temporary as file:
                json.dump(data, file, ensure_ascii=False, indent=2)
            if path == self.output:
                from module.team_builder.rosters import RosterStore
                identity = _login_identity()
                claim = data.get("account_claim")
                if (identity and not RosterStore(*identity).matches(claim)) or (
                        not identity and sys.platform == "win32" and claim):
                    raise RuntimeError("扫描期间登录账号或区服发生变化，原角色库已保留，请重新扫描。")
            os.replace(temporary.name, path)
        finally:
            if os.path.exists(temporary.name):
                os.remove(temporary.name)


def run():
    job = CharacterExport()
    success = job.run()
    from utils import edition
    if edition.SMART_TEAM:
        from module.team_builder.rosters import record_scan
        record_scan(dict(characters=job.characters, failed=job.failed, complete=success), "export")
    if not success:
        raise RuntimeError("角色面板导出未完成，请检查 characters.json 中的 complete、failed 和运行日志")
    return True


def smart_scan(token):
    """独立版从 GUI 启动的扫描。用临时目录隔离中断、账号变化和补扫中间文件。"""
    from pathlib import Path
    from tempfile import TemporaryDirectory
    from module.accounts import runtime
    from module.config import cfg
    from module.team_builder import load_catalog
    from module.team_builder.catalog import read_json
    from module.team_builder.rosters import RosterStore, record_scan, scan_token, valid_time, verified_login

    store = RosterStore(verified_login(cfg), runtime.server_for_path(cfg.game_path))
    revision = store.revision()
    repair = token.startswith("repair-")
    full = token.startswith("full-")
    if token != scan_token(store, revision, repair, full=full):
        raise RuntimeError("账号、区服或角色文件已变化，请刷新后重新扫描。")
    targets = None
    if repair:
        old, report = store.select(load_catalog())
        if not old or report.error or report.invalid_count:
            raise RuntimeError("无法核对原角色数据，请重新扫描。")
        old = _repair_source(old)
        # 错名不能作为替换键。重新遍历头像，只增量复用可核对的健康行。
        if old.get("scan_mode") in ("smart", "candidates") and any(
                isinstance(row, dict) and row.get("reason") == "identity" for row in report.failed):
            log.warning("存在身份未确认的角色，重新核对全部头像并补读异常角色。")
        else:
            issues = [row for row in old["characters"] if row.get("warnings")] + report.failed
            if any(not isinstance(row, dict) or type(row.get("is_trailblazer", False)) is not bool
                   or not all(isinstance(row.get(k), str) and row[k].strip() for k in ("name", "path"))
                   for row in issues):
                raise RuntimeError("异常角色缺少身份信息，请重新扫描。")
            targets = {_character_key(row) for row in issues}
            if not targets:
                raise RuntimeError("没有需要补扫的角色。")

    store.target.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=store.target.parent) as directory:
        output = Path(directory) / paths.CHARACTERS_FILENAME
        job = CharacterExport(output=str(output), partial=str(output.with_name(paths.CHARACTERS_PARTIAL_FILENAME)))
        job.targets = targets
        if not full and (not repair or old.get("scan_mode") in ("smart", "candidates")):
            reuse = (repair and targets is None and old.get("walk_complete") is True and valid_time(report)
                     and not (report.error or report.invalid_count or report.has_newer_partial))
            job.configure_smart(old if reuse else None)
        success = job.run_scoped(store, cfg)
        if not job.walk_complete and (not job.smart or repair):
            raise RuntimeError("扫描中断，旧角色数据已保留。")
        data = read_json(output)
        if (not store.matches(data.get("account_claim")) or verified_login(cfg) != store.uid
                or runtime.server_for_path(cfg.game_path) != store.server):
            raise RuntimeError("扫描期间账号或区服变化，旧角色数据已保留。")
        if repair:
            record_scan(data, "repair")
            if targets is not None:
                data = _merge_repair(old, data, targets)
            elif not success:
                raise RuntimeError("仍有角色身份或详情未确认，原数据已保留，请重新扫描。")
            success = data["complete"]
        if not success and job.smart and not repair:
            from module.team_builder.adapter import parse_roster
            partial = parse_roster(data, load_catalog())
            if not partial.entries:
                raise RuntimeError("没有可确认的角色，原数据已保留。")
            log.warning(f"扫描部分可用，继续用已确认的 {len(partial.entries)} 人生成配队。")
            success = True
        store.publish(data, revision)
        if not repair:
            record_scan(data, "scan" if data.get("complete") else "incomplete")
    if not success:
        raise RuntimeError("仍有读取失败的角色，请刷新文件后补扫。")
    log.info(f"智能配队角色已更新，共 {len(data['characters'])} 人，"
             f"仍有 {sum(bool(row.get('warnings')) for row in data['characters'])} 人有警告。")
    return True


def _repair_source(old):
    failed = old.get("failed", [])
    index = old.get("roster_index", [])
    if (not isinstance(failed, list) or not isinstance(index, list) or len(index) > 512
            or old.get("scan_mode") not in (None, "smart", "candidates")):
        raise RuntimeError("原角色文件格式异常，请重新扫描。")
    seen = set()
    for row in index:
        if (not isinstance(row, dict) or type(row.get("is_trailblazer", False)) is not bool
                or not isinstance(row.get("path"), str) or not row["path"].strip()
                or not isinstance(row.get("name"), str) or not (row["name"].strip() or row.get("is_trailblazer"))
                or _character_key(row) in seen):
            raise RuntimeError("原角色索引无法核对身份，请重新扫描。")
        seen.add(_character_key(row))
    if "failed" not in old or "complete" not in old:
        return dict(old, failed=failed, complete=False, walk_complete=False)
    return old


def _merge_repair(old, fresh, targets):
    # 只用无警告的完整新行替代原行，避免不同时间的装备、属性混在一起。
    recovered = {_character_key(row): row for row in fresh["characters"]
                 if not row.get("warnings") and _character_key(row) in targets}
    if not recovered:
        raise RuntimeError("没有完整读回异常角色，原数据已保留。")
    rows = [recovered.get(_character_key(row), row) for row in old["characters"]]
    existing = {_character_key(row) for row in rows}
    failed = []
    for row in old.get("failed", []):
        key = _character_key(row)
        if key in recovered:
            if key not in existing:
                rows.append(recovered[key])
                existing.add(key)
        else:
            failed.append(row)
    complete = (old.get("scan_mode") != "candidates" and not failed
                and (old.get("complete") is True or old.get("walk_complete") is True))
    result = dict(old, characters=rows, failed=failed, complete=complete, repaired_at=fresh["exported_at"])
    if "roster_index" in old and "roster_index" in fresh:
        updated = {_character_key(r): r for r in fresh["roster_index"] if _character_key(r) in recovered}
        result["roster_index"] = [updated.get(_character_key(r), r) for r in old["roster_index"]]
    return result
