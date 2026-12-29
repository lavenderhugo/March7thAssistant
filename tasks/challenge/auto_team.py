"""独立版的自动阵容仅用于当前任务，不改写账号的手动配置。"""
from dataclasses import replace
from time import time
from datetime import datetime, timedelta, timezone
from functools import partial
from pathlib import Path
from tempfile import TemporaryDirectory

from module.accounts import runtime
from module.accounts.errors import AccountError
from module.logger import log
from module.team_builder import (DisjointTeamSolver, EncounterConfig, Mode, challenge_config,
                                 load_catalog, roster_ownership)
from module.team_builder.adapter import PREFIX, parse_roster
from module.team_builder.rosters import RosterStore, record_scan, valid_time, verified_login
from module.team_builder.catalog import read_json
from module.team_builder.models import Role
from utils import paths
from utils.data_files import atomic_json, data_lock
from tasks.character_export import CharacterExport
from . import weakness

_MODES = {"memoryofchaos": Mode.MOC, "purefiction": Mode.PF, "apocalyptic": Mode.AS}


def _usable(report):
    return (not report.error and report.complete and not report.failed
            and not report.invalid_count and not report.has_newer_partial and bool(report.entries))


def _partial_snapshot(data):
    return (data.get("complete") is False and type(data.get("walk_complete")) is bool
            and isinstance(data.get("failed"), list))


def _roster(cfg, store, catalog, nodes, kind):
    uid = store.uid
    revision = store.revision()
    previous = None
    if store.target:
        data, report = store.select(catalog, for_challenge=True)
        if data and valid_time(report) and not report.has_newer_partial and store.revision() == revision:
            age = datetime.now(timezone.utc) - datetime.fromisoformat(report.exported_at)
            if not report.invalid_count and not report.error:
                previous = data
            recent = age < timedelta(minutes=30) and len(report.entries) >= 4 * nodes
            usable = _usable(report)
            if recent and not report.error and _partial_snapshot(data):
                # 若上回中断时生存位不足，再扫一轮，不能被残缺缓存一直挡住。
                encounters = [EncounterConfig(kind, frozenset()) for _ in range(nodes)]
                usable = bool(DisjointTeamSolver().solve_nodes(report.entries, encounters))
            if data.get("scan_mode") == "candidates":
                usable = (usable and type(data.get("candidate_nodes")) is int and data["candidate_nodes"] in (2, 3)
                          and data["candidate_nodes"] >= nodes and data.get("multi_mode") is True)
            if recent and usable:
                _check_owner(cfg, store, revision)
                record_scan(data, "cache")
                log.info(f"智能配队：复用当前账号的角色扫描结果，导出时间 {report.exported_at}")
                return report

    cache = store.manual
    log.info("智能配队：正在自动扫描当前游戏角色，请保持游戏窗口可见，期间请勿操作。")
    cache.parent.mkdir(parents=True, exist_ok=True)
    # 只有核对账号后的部分结果才能单独保存，不覆盖完整库。
    with TemporaryDirectory(dir=cache.parent) as temp:
        output = Path(temp) / paths.CHARACTERS_FILENAME
        job = CharacterExport(output=str(output), partial=str(output.with_name(paths.CHARACTERS_PARTIAL_FILENAME)))
        job.configure_smart(previous)
        if store.target:
            job.candidate_request = kind, nodes, partial(_check_owner, cfg, store, revision)
        complete = job.run_scoped(store, cfg)
        if not output.is_file():
            raise RuntimeError("角色扫描未完成，未取得可用数据。")
        data = read_json(output)
        report = parse_roster(data, catalog)
        if report.error or not report.entries or report.has_newer_partial:
            raise RuntimeError(report.error or "角色扫描结果不完整，已停止本次挑战。")
        owner = roster_ownership(report, uid, game_path=cfg.game_path)
        if verified_login(cfg) != uid or runtime.server_for_path(cfg.game_path) != store.server or owner == 'mismatch':
            raise AccountError("account_mismatch", "扫描期间游戏账号发生变化或角色归属不符，已停止挑战。")
        if store.target and (owner != "matched" or not store.matches(report.account_claim)):
            raise AccountError("account_mismatch", "无法确认扫描结果的账号或区服归属。")
        if report.invalid_count and data.get("scan_mode") == "smart":
            # 例如某一行 OCR 读出无效等级，解析器已剔除该行，不能因此丢掉其他合法角色。
            data["complete"] = report.complete = False
        if (not complete or not _usable(report)) and not (store.target and _partial_snapshot(data)):
            raise RuntimeError("角色扫描未完成，无法确认部分卡池归属或状态。")
        if store.target:
            _check_owner(cfg, store, revision)
            store.publish(data, revision)
            source = "candidates" if data.get("scan_mode") == "candidates" else "scan" if report.complete else "incomplete"
            record_scan(data, source)
        return report


def prepare(game, mode, cfg, *, practice_token=None):
    kind = _MODES[mode]
    stellar = game.stellar
    third = stellar.enabled and game.level_range[-1] == stellar.highest_level
    if third and not getattr(game, "force_auto", False) and stellar.team3 != [['DanHeng', -1]]:
        raise RuntimeError("前两队仍为示例，第三队已有手动设置。为避免覆盖，请核对星启队伍。")
    nodes = 3 if third else 2
    uid = verified_login(cfg)
    catalog = load_catalog()
    if not catalog:
        raise RuntimeError("智能配队角色资料或头像不完整，请检查安装目录。")
    store = RosterStore(uid, runtime.server_for_path(cfg.game_path))
    if practice_token is not None:
        from module.team_builder.rosters import scan_token
        if not store.target or scan_token(store, store.revision(), False) != practice_token:
            raise RuntimeError("账号、区服或角色库已变化，取消实战验证。")
        log.info(f"单层实战验证：第{game.level_range[0]}层，满星仍挑战一次，不领奖、不写挑战时间")
    report = _roster(cfg, store, catalog, nodes, kind)
    if report.candidates:
        log.info(f"本次使用精读候选 {len(report.entries)} 人，未精读的角色不参与求解。")
    elif not report.complete:
        log.warning(f"角色扫描部分可用，跳过失败项，使用已确认的 {len(report.entries)} 人尝试挑战。")
    log.info(f"智能配队：{game.name}，可用 {len(report.entries)} 人，"
             f"有警告 {report.warning_count} 人，跳过 {report.skipped_count} 条记录。")
    game.check_team_owner = partial(_check_owner, cfg, store, store.revision())
    game.history_target = store.target
    refresh = partial(_assign, catalog, report, kind)
    refresh(game, None, nodes)
    game.refresh_teams = refresh


def _check_owner(cfg, store, revision):
    if store.target and store.revision() != revision:
        raise RuntimeError("角色库已变化，请重新运行挑战。")
    if verified_login(cfg) != store.uid or runtime.server_for_path(cfg.game_path) != store.server:
        raise AccountError("account_mismatch", "挑战前游戏账号或区服发生变化，已停止挑战。")


def _feedback_key(encounters):
    key = ["waves-v1"]
    for node in encounters:
        details = [sorted(node.weaknesses)]
        if node.intel:
            waves = [[sorted(card) for card in wave] for wave in node.intel.waves]
            details.extend((node.intel.boss, node.intel.basic_boost, waves, list(node.intel.effects)))
        key.append(details)
    return key


def _recent_failures(path, key):
    try:
        if not path or path.is_symlink() or not path.is_file():
            return {}
        row = read_json(path)
        if row.get("key") == key:
            return {int(i): (stamp, frozenset(ids)) for i, (stamp, ids) in row["failed"].items()
                    if i in ("0", "1", "2") and isinstance(ids, list) and len(ids) == (8 if i == "0" else 4)
                    and all(isinstance(x, str) for x in ids) and 0 <= time() - stamp < 86400}
    except (OSError, ValueError, KeyError, TypeError, AttributeError, OverflowError, RecursionError):
        log.warning("上次挑战记录不可用，按当前角色重新选择")
    return {}


def _pair(groups):
    return frozenset(f"{i}:{key}" for i, team in enumerate(groups) for key in team)


def _remember(game, path, key, room, success):
    game.check_team_owner()
    try:
        with data_lock(path.parent, timeout=1, name=".challenge.lock"):
            if path.is_symlink():
                return
            previous = _recent_failures(path, key)
            groups = game.last_groups[room - 1] if room else _pair(game.last_groups)
            if success:
                if room not in previous or previous[room][1] != groups:
                    return
                del previous[room]
            else:
                previous[room] = (time(), groups)
            game.check_team_owner()
            atomic_json(path, dict(key=key, failed={i: (stamp, sorted(g))
                                                    for i, (stamp, g) in previous.items()}))
    except OSError as exc:
        log.warning(f"未能保存分间反馈：{type(exc).__name__}")


def _choose(entries, encounters, solver, retry, previous, failures):
    # 第二间失败时锁住已通过的第一队。无可行替换再放开，仍不得重复失败队。
    def search(pool):
        if isinstance(retry, tuple):
            # 虚构两间合计结算。优先换低分间输出，兼顾另一间，不把换位当作新队。
            weak = 1 if None not in retry and retry[1] < retry[0] else 0
            damage = {x.spec.exclusivity_group for x in pool
                      if Role.HYPERCARRY_DPS in x.spec.roles or Role.SUB_DPS in x.spec.roles}
            options = solver.solve_nodes(pool, encounters, top_k=64)
            options = [r for r in options if any(t.groups not in previous for t in r.teams)]
            if not options:
                return []
            floor = options[0].total_score - 4

            def priority(result):
                changed = [t.groups not in previous for t in result.teams]
                core = [changed[i] and bool((t.groups ^ previous[i]) & damage) for i, t in enumerate(result.teams)]
                return (result.total_score >= floor, core[weak] if retry[0] != retry[1] else any(core),
                        all(changed), sum(core), result.total_score)
            return sorted(options, key=priority, reverse=True)
        if retry == 2:
            locked = [replace(encounters[0], locked_ids=frozenset(x.id for x in pool
                      if x.spec.exclusivity_group in previous[0])), encounters[1]]
            if len(locked[0].locked_ids) == 4:
                fixed = solver.solve_nodes(pool, locked, top_k=12)
                fixed = [r for r in fixed if r.teams[0].groups == previous[0] and r.teams[1].groups not in previous]
                if fixed:
                    return fixed
        options = solver.solve_nodes(pool, encounters, top_k=24 if retry or failures else 1)
        if retry:
            options = [r for r in options if r.teams[retry - 1].groups not in previous]
        return options

    # 明确空锥优先换下。未知装备仅在有接近的可靠替代方案时让位。
    risky = {x.id for x in entries if Role.HYPERCARRY_DPS in x.spec.roles and x.cone_unconfirmed}
    empty = {x.id for x in entries if x.id in risky and x.cone_empty}
    options = search([x for x in entries if x.id not in empty]) if empty else []
    if options:
        log.info("已有合法替代，跳过确认未装备光锥的主输出")
    else:
        options = search(entries)
    if not options:
        return None
    if any(x.id in risky for team in options[0].teams for x in team.members):
        alt = search([x for x in entries if x.id not in risky])
        if alt and alt[0].total_score >= options[0].total_score - 2:
            log.info("优先使用光锥可靠的主输出，替换未确认角色")
            options = alt
    best = options[0]
    if not failures or isinstance(retry, tuple):
        return best
    for result in options:
        if any(x.id in risky for team in result.teams for x in team.members) and not any(
                x.id in risky for team in best.teams for x in team.members):
            continue
        if result.total_score < best.total_score - 2:
            break
        if 0 in failures and failures[0] == _pair([t.groups for t in result.teams]):
            continue
        if all(failures.get(i) != team.groups for i, team in enumerate(result.teams, 1)):
            if result is not best:
                log.info("避开当前账号此层最近失败的阵容")
            return result
    return best


def _assign(catalog, report, kind, game, auto, nodes):
    game.check_team_owner()
    floor = getattr(game, "floor", None)
    cached = getattr(game, "floor_encounters", None) if auto is not None and nodes == 2 else None
    if cached and all(e.weaknesses or (e.intel and e.intel.waves) for e in cached):
        encounters = cached
        log.info("同层重试，复用本层已核对的敌情")
    else:
        elements = weakness.read(auto, kind, nodes) if auto is not None else (frozenset(),) * nodes
        encounters = tuple(EncounterConfig(kind, row) for row in elements)
        if auto is not None and floor:
            if not all(elements):
                from tasks.base.task_steps import save_error_screenshot
                game.check_team_owner()
                saved = save_error_screenshot(log, error=f"{game.name}第{floor}层建议属性未确认", kind="challenge")
                # 建议属性来自图标匹配，此时尚未读取敌情文字。
                log.warning(f"code=weakness_unconfirmed mode={kind.value} floor={floor} "
                            f"ocr_min=na frame_saved={bool(saved)}")
            if nodes == 2 and kind == Mode.MOC:
                encounters = weakness.inspect_enemies(auto, game.check_team_owner, encounters)
            elif nodes == 2:
                game.check_team_owner()
                encounters = weakness.inspect_nodes(auto, encounters, getattr(game, "boss_hints", {}))
            if nodes == 2:
                game.floor_encounters = encounters
    elements = [e.weaknesses for e in encounters]
    if any(elements):
        log.info("关卡建议属性：" + " / ".join("、".join(weakness.LABELS[e] for e in sorted(row))
                                             or "不限" for row in elements))
    solver = DisjointTeamSolver()
    retry = getattr(game, "retry_room", None) if nodes == 2 and auto is not None else None
    game.remember_result = None
    failures = {}
    if auto is not None and nodes == 2 and floor and game.history_target:
        path = game.history_target.with_suffix(f".{kind.value}.{floor}.feedback.json")
        key = _feedback_key(encounters)
        failures = {i: g for i, (_, g) in _recent_failures(path, key).items()}
        game.remember_result = partial(_remember, game, path, key)
    result = _choose(report.entries, encounters, solver, retry, game.last_groups if retry else (), failures)
    if result is None:
        if retry:
            log.warning(f"code=retry_no_team mode={kind.value} floor={floor} retry={retry}")
            raise RuntimeError("失败分间没有合适的替代阵容，已停止重试。")
        raise RuntimeError(f"{game.name}需要 {nodes} 队共 {nodes * 4} 人。{solver.diagnostic}")
    if isinstance(retry, tuple):
        log.info(f"虚构叙事按两间积分 {retry} 联合重排，不锁定第一间")
    elif retry:
        log.info(f"重新按弱点配队，替换第{retry}间阵容")
    config = challenge_config(result, kind, catalog)
    if not config or len(config) != nodes:
        raise RuntimeError("智能配队结果校验失败，已停止本次挑战。")
    teams = [config[f"{PREFIX[kind]}_team{i + 1}"] for i in range(nodes)]
    game.check_team_owner()
    if retry == 2 and result.teams[0].groups == game.last_groups[0]:
        teams[0] = game.team1  # 锁定成员还可能重排序，保留已通过的站位与秘技。
    game.character_list.auto_trailblazer = True
    game.team1, game.team2 = teams[:2]
    if nodes == 3:
        game.stellar.team3 = teams[2]
    if auto is None:
        return
    game.last_groups = [team.groups for team in result.teams]
    if retry:
        log.info(f"code=retry_assigned mode={kind.value} floor={floor} retry={retry}")
    for i, team in enumerate(result.teams, 1):
        log.info(f"第{i}队评分 {team.score:.2f}，" + "、".join(f"{k}={v:.1f}" for k, v in team.components.items()))
        log.info("配队依据：" + "、".join(team.reasons))
        names = [catalog.resolve(key).name_zh for key, _ in teams[i - 1]]
        log.info(f"{game.name}自动配队 {i}：{'、'.join(names)}")
