"""角色面板导出：遍历角色详情页，把属性、光锥、星魂、技能和遗器写成 JSON。"""
import json
import os
import sys
import time
from collections import Counter
from datetime import datetime, timedelta

from utils import paths
from module.logger import log
from module.screen import screen

from . import parser
from .reader import CharacterReader, PageError

OUTPUT = paths.characters_path()
PARTIAL = paths.characters_path(partial=True)
SCHEMA_VERSION = 1

MAX_PAGES = 40
MAX_RESTARTS = 8
MAX_BACK_DRAGS = 3
TRAILBLAZER_NAME = "开拓者"
# 同一个角色读取失败这么多次就跳过，不影响后面的角色
MAX_ATTEMPTS = 2


def _account_metadata():
    """账号识别是可选信息，读取失败不影响已有导出流程。"""
    if sys.platform != "win32":
        return {}
    try:
        from module.config import cfg
        from module.config.platform import get_control_backend
        from module.accounts import runtime
        from module.accounts.layers import make_shared_state_claim
        from module.accounts.store import masked_uid

        if get_control_backend(cfg) != "local":
            return {}
        uid = cfg.bound_account or runtime.current_login(cfg.game_path, strict=False)
        server = runtime.server_for_path(cfg.game_path)
        claim = make_shared_state_claim(uid, server)
        if claim:
            return {"account_claim": claim, "account_uid_masked": masked_uid(uid)}
    except Exception:
        log.debug("无法核对导出账号，已省略归属信息")
    return {}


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


def _character_key(summary):
    # 开拓者的昵称可能时有时无，重试和翻页始终使用同一个身份。
    return (None if summary.get("is_trailblazer") else summary["name"], summary.get("path", ""))


class CharacterExport:
    def __init__(self, reader=None, output=OUTPUT, partial=PARTIAL):
        self.reader = reader or CharacterReader()
        self.output = output
        self.partial = partial
        self.walk_complete = False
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
        self.interrupted_character = False

    def configure_smart(self, previous=None):
        from module.team_builder import load_catalog
        self.smart = True
        self.catalog = load_catalog()
        if not self.catalog:
            raise RuntimeError("角色资料加载失败，请检查安装文件。")
        # 只接收调用方已核对归属和版本的快照。逐行保留真正复核时间，避免无限续期。
        for row in (previous or {}).get("characters", []):
            if not isinstance(row, dict) or row.get("warnings") != [] or not row.get("skills"):
                continue
            try:
                age = datetime.now().astimezone() - datetime.fromisoformat(row["checked_at"])
                if (timedelta() <= age < timedelta(days=1) and "eidolon" in row and "light_cone" in row
                        and isinstance(row.get("name"), str) and isinstance(row.get("path"), str)):
                    self.previous[_character_key(row)] = row
            except (KeyError, ValueError, TypeError, OverflowError):
                continue

    def run(self):
        try:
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
                        record_scan(dict(characters=self.characters, failed=self.failed, complete=False), "interrupted")
                except Exception:
                    log.warning("未能核对中断扫描的账号，跳过诊断快照。")

    def _candidate_walk(self):
        from module.team_builder import DisjointTeamSolver, EncounterConfig
        from module.team_builder.adapter import parse_roster
        from module.team_builder.candidates import detail_limit, shortlist

        mode, nodes, check = self.candidate_request
        self.collecting = True
        started = time.monotonic()
        walked = self._walk_with_restarts()
        self.collecting = False
        check()
        if not self.summaries:
            return walked
        pool = parse_roster(dict(schema_version=1, characters=list(self.summaries.values())), self.catalog)
        self.seen.clear()
        self.interrupted_character = False
        self.attempts.clear()
        if not walked or len(pool.entries) <= detail_limit(nodes):
            return self._walk_with_restarts()
        chosen = shortlist(pool.entries, mode, nodes)
        if len(chosen) == len(pool.entries):
            return self._walk_with_restarts()
        log.info(f"候选精读：摘要 {len(pool.entries)} 人，耗时 {time.monotonic()-started:.1f} 秒，"
                 f"计划精读 {len(chosen)} 人")
        # 摘要只用于挑选，不能进入最终阵容。重进角色页后重新确认身份及面板。
        self.detail_ids = chosen
        self.targets = {key for key, row in self.summaries.items()
                        if (spec := self.catalog.resolve(row["name"], path=row["path"],
                                                       trailblazer=row["is_trailblazer"])) and spec.id in chosen}
        # 全部候选都命中增量缓存时，摘要阶段已经逐一核对过，无需再翻一轮头像。
        if self.targets and all(self._reusable(self.summaries[k]) for k in self.targets):
            for key, row in self.summaries.items():
                if key in self.targets:
                    self._read_smart(row)
            details_walked = True
        else:
            details_walked = self._walk_with_restarts()
        check()
        report = parse_roster(dict(schema_version=1, characters=self.characters), self.catalog)
        encounters = [EncounterConfig(mode) for _ in range(nodes)]
        if DisjointTeamSolver().solve_nodes(report.entries, encounters):
            return details_walked and self.targets <= self.seen
        log.warning("候选未凑齐互斥队伍，扩大至全员智能扫描一次")
        self.detail_ids = self.targets = None
        self.seen = {_character_key(row) for row in self.characters}
        self.interrupted_character = False
        return self._walk_with_restarts()

    def _walk_with_restarts(self):
        attempt = 0
        while attempt < MAX_RESTARTS:
            progress = len(self.characters), len(self.seen)
            try:
                # 总是从手机重新进入：顶栏回到左端、页签回到详情，已读过的角色按身份跳过
                screen.change_to("menu")
                screen.change_to("character")
                self._walk()
                return True
            except (PageError, parser.ParseError) as e:
                # 有角色读完或按上限跳过就继续走；全程累计会让几个坏角色耗尽后续角色的机会。
                if (len(self.characters), len(self.seen)) > progress:
                    attempt = 0
                attempt += 1
                log.warning(f"读取中断（连续 {attempt}/{MAX_RESTARTS}）：{e}")
                if self.smart and not self.targets and self.characters and attempt >= 3:
                    log.warning("连续重试仍无法完成扫描，保留已确认的角色尝试配队。")
                    return False
        return False

    def _walk(self):
        self.reader.reset()
        slots = self.reader.avatar_slots()
        for page in range(1, MAX_PAGES + 1):
            if self.candidate_request:
                _, _, check_owner = self.candidate_request
                check_owner()
            self._read_page(slots, page)
            if self.targets is not None and self.targets <= self.seen:
                return
            if not self._next_page():
                return
            slots = self.reader.avatar_slots()[1:]
        raise PageError("顶栏翻页次数过多")

    def _read_page(self, slots, page=1):
        hints = self.reader.batch_avatars(slots) if self.smart else {}
        if self.smart:
            log.info(f"批量头像：{len(hints)}/{len(slots)}，核对待扫描角色摘要")
        self.page_keys = set()
        if self.detail_ids is not None:
            self.page_keys = {key for key, row in self.summaries.items()
                              if (spec := self.catalog.resolve(row["name"], path=row["path"],
                                                             trailblazer=row["is_trailblazer"]))
                              and spec.id in hints.values()}
        checking = True
        for slot, x in enumerate(slots, 1 if page == 1 else 2):
            if self.targets is not None and self.targets <= self.seen:
                return
            hint = hints.get(x)
            if (self.detail_ids is not None and hint and hint not in self.detail_ids
                    and not hint.startswith(("Stelle", "Caelum")) and x != slots[-1]):
                # 跳过有把握的非候选，保留末格用于翻页定位。
                continue
            started = time.monotonic()
            self.reader.select_avatar(x, required=not checking)
            if self.smart or checking or self.targets is not None:
                try:
                    summary = self._smart_summary(hints.get(x)) if self.smart else self._current_summary()
                except parser.ParseError:
                    if not self.smart:
                        raise
                    self.failed.append({"name": "", "path": ""})
                    log.warning(f"角色身份复核失败，第{page}页第{slot}格，跳过该位置，继续扫描")
                    continue
                if self.targets is not None and _character_key(summary) not in self.targets:
                    self.seen.add(_character_key(summary))
                    continue
                if self._known(summary) or self._give_up(summary):
                    continue
                checking = False
            try:
                if self.collecting:
                    key = _character_key(summary)
                    self.summaries[key] = summary
                    self.seen.add(key)
                elif self.smart:
                    self._read_smart(summary, started)
                else:
                    self.read_character()
            except (PageError, parser.ParseError):
                self.interrupted_character = True
                raise

    def _smart_summary(self, hint):
        from module.team_builder.catalog import SKINS
        summary = self._current_summary()
        if summary["is_trailblazer"]:
            if hint and not hint.startswith(("Caelum", "Stelle")):
                raise parser.ParseError("开拓者身份冲突")
            return summary

        def matches(row):
            avatar = self.catalog.identify(row["name"], row["path"])
            return avatar and SKINS.get(avatar, avatar) == hint

        if hint and matches(summary):
            return summary
        # 置信度低时用第二帧确认，不能仅凭头像猜测身份或等级。
        self.reader.grab()
        fresh = self._current_summary()
        if (not fresh["is_trailblazer"] and summary["level"] == fresh["level"]
                and (matches(fresh) if hint else _character_key(summary) == _character_key(fresh))):
            return fresh
        raise parser.ParseError("头像与角色摘要冲突")

    def _next_page(self):
        """翻页，已经到头时返回 False。第一格必须是读过的角色，否则就是拖过头了，退回去才不会漏人。"""
        self.reader.open_tab("detail")
        if not self.reader.next_avatars():
            return False
        for _ in range(MAX_BACK_DRAGS):
            self.reader.select_avatar(self.reader.avatar_slots()[0])
            summary = self._current_summary()
            if self._known(summary) or (self.detail_ids is not None and _character_key(summary) in self.page_keys):
                return True
            log.warning("顶栏拖过头了，退回一段")
            self.reader.previous_avatars()
        raise PageError("顶栏无法定位到读过的角色")

    def _known(self, summary):
        return _character_key(summary) in self.seen

    def _give_up(self, summary):
        """中断后重新走到的第一个新角色，就是上次读到一半的角色。"""
        key = _character_key(summary)
        if self.interrupted_character:
            self.attempts[key] += 1
            self.interrupted_character = False
        if self.attempts[key] < MAX_ATTEMPTS:
            return False
        name = summary["name"] or TRAILBLAZER_NAME
        label = TRAILBLAZER_NAME if summary["is_trailblazer"] else name
        log.error(f"{label}（{summary['path']}）读取失败，已跳过")
        self.seen.add(key)
        failed = {"name": name, "path": summary["path"]}
        if summary["is_trailblazer"]:
            failed["is_trailblazer"] = True
        self.failed.append(failed)
        return True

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
        if previous and "light_cone" in previous and not previous["light_cone"]:
            return False  # 不让旧空值阻止下一轮扫描复核
        if previous and previous.get("skipped_traces"):
            if not self.detail_ids:
                return False
            spec = self.catalog.resolve(summary["name"], path=summary["path"], trailblazer=summary["is_trailblazer"])
            if not spec or not spec.optional_basic or previous["skipped_traces"] != ["普攻"]:
                return False
        return (previous and not summary.get("switchable") and not summary["is_trailblazer"]
                and len(summary["totals"]) == len(parser.TOTAL_LABELS)
                and all(previous.get(k) == summary[k] for k in ("level", "max_level", "totals")))

    def _read_smart(self, summary, started=None):
        started = started if started is not None else time.monotonic()
        if self._reusable(summary):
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
                row["light_cone"] = reader.read_cone_presence()
                if row["light_cone"] is None:
                    row["cone_empty"] = True
                    log.info(f"{row['name']}：两次确认未装备光锥")
            except parser.ParseError:
                row["light_cone"] = None
                warnings.append("光锥状态未确认，按缺失折算")
            # 仅挑战候选省略低优先级普攻。完整导出、手动智能扫描和重试仍读取全部。
            spec = self.catalog.resolve(row["name"], path=path, trailblazer=row["is_trailblazer"]) if self.detail_ids else None
            skip_basic = bool(spec and spec.optional_basic)
            pending = reader.begin_traces(path, reader.open_traces(), skip_basic=skip_basic)
            try:
                row["eidolon"] = self._read_eidolon()
            except parser.ParseError:
                warnings.append("星魂未确认，按零魂折算")
            skills, problems = _finish(pending, reader.finish_traces, lambda _: self._retry_traces(path))
            row["skills"] = skills or []
            if skip_basic and not any(s["type"] == "普攻" for s in row["skills"]):
                row["skipped_traces"] = ["普攻"]
            if problems or not skills:
                warnings.append("行迹读取不完整，按可用技能折算")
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
        frame = reader.open_traces()
        try:
            skills, problems = reader.finish_traces(reader.begin_traces(path, frame))
            if skills and not problems:
                return skills, []
        except parser.ParseError as error:
            log.debug(f"行迹复读失败：{error}")
        return reader.read_skills_by_panel()

    def _reread_totals(self, totals):
        """重新识别详情页的总值。只需要一次 OCR，比重读属性详情快得多。"""
        self.reader.open_tab("detail")
        self.reader.grab()
        try:
            return {**self.reader.finish_summary(self.reader.begin_summary())["totals"], **totals}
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
            **_account_metadata(),
            "exported_at": datetime.now().astimezone().isoformat(timespec="seconds"),
            "complete": complete,
            "walk_complete": self.walk_complete,
            "characters": self.characters,
            "failed": self.failed,
        }
        if self.smart:
            data["scan_mode"] = "smart"
            if self.detail_ids is not None:
                mode, nodes, _ = self.candidate_request
                data.update(complete=False, scan_mode="candidates", candidate_mode=mode, candidate_nodes=nodes, multi_mode=True)
        os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
        temporary = f"{path}.tmp"
        with open(temporary, "w", encoding="utf-8") as file:
            json.dump(data, file, ensure_ascii=False, indent=2)
        os.replace(temporary, path)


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
    old, report = store.select(load_catalog()) if not full else (None, None)
    if repair:
        if not old or report.error or report.invalid_count:
            raise RuntimeError("无法核对原角色数据，请重新扫描。")
        issues = [row for row in old["characters"] if row.get("warnings")] + report.failed
        if any(not isinstance(row, dict) or not row.get("name") or not row.get("path") for row in issues):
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
            reuse = (old and not repair and valid_time(report)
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
            data = _merge_repair(old, data, targets)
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


def _merge_repair(old, fresh, targets):
    # 只用无警告的完整新行替代原行，避免不同时间的装备、属性混在一起。
    recovered = {_character_key(row): row for row in fresh["characters"]
                 if not row.get("warnings") and _character_key(row) in targets}
    if not recovered:
        raise RuntimeError("没有完整读回异常角色，原数据已保留。")
    rows = [recovered.get(_character_key(row), row) for row in old["characters"]]
    failed = []
    for row in old["failed"]:
        key = _character_key(row)
        if key in recovered:
            rows.append(recovered[key])
        else:
            failed.append(row)
    complete = (old.get("scan_mode") != "candidates" and not failed
                and (old["complete"] or old.get("walk_complete") is True))
    return dict(old, characters=rows, failed=failed, complete=complete, repaired_at=fresh["exported_at"])
