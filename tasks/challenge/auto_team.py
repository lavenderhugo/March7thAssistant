"""独立版的自动阵容仅用于当前任务，不改写账号的手动配置。"""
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
        output = Path(temp) / 'characters.json'
        job = CharacterExport(output=str(output), partial=str(output.with_suffix('.partial.json')))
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
    if third and stellar.team3 != [['DanHeng', -1]]:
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
    refresh = partial(_assign, catalog, report, kind)
    refresh(game, None, nodes)
    game.refresh_teams = refresh


def _check_owner(cfg, store, revision):
    if store.target and store.revision() != revision:
        raise RuntimeError("角色库已变化，请重新运行挑战。")
    if verified_login(cfg) != store.uid or runtime.server_for_path(cfg.game_path) != store.server:
        raise AccountError("account_mismatch", "挑战前游戏账号或区服发生变化，已停止挑战。")


def _assign(catalog, report, kind, game, auto, nodes):
    game.check_team_owner()
    elements = weakness.read(auto, kind, nodes) if auto is not None else (frozenset(),) * nodes
    if any(elements):
        log.info("关卡建议属性：" + " / ".join("、".join(weakness.LABELS[e] for e in sorted(row)) for row in elements))
    solver = DisjointTeamSolver()
    encounters = [EncounterConfig(kind, row) for row in elements]
    retry = getattr(game, "retry_room", None) if nodes == 2 and auto is not None else None
    results = solver.solve_nodes(report.entries, encounters, top_k=12 if retry else 1)
    if retry:
        previous = game.last_groups
        results = [r for r in results if r.teams[retry - 1].groups not in previous]
        if not results:
            raise RuntimeError("失败分间没有合适的替代阵容，已停止重试。")
        log.info(f"重新按弱点配队，替换第{retry}间阵容")
    if not results:
        raise RuntimeError(f"{game.name}需要 {nodes} 队共 {nodes * 4} 人。{solver.diagnostic}")
    config = challenge_config(results[0], kind, catalog)
    if not config or len(config) != nodes:
        raise RuntimeError("智能配队结果校验失败，已停止本次挑战。")
    teams = [config[f"{PREFIX[kind]}_team{i + 1}"] for i in range(nodes)]
    game.check_team_owner()
    game.character_list.auto_trailblazer = True
    game.team1, game.team2 = teams[:2]
    if nodes == 3:
        game.stellar.team3 = teams[2]
    if auto is None:
        return
    game.last_groups = [team.groups for team in results[0].teams]
    for i, team in enumerate(results[0].teams, 1):
        log.info(f"第{i}队评分 {team.score:.2f}，" + "、".join(f"{k}={v:.1f}" for k, v in team.components.items()))
        log.info("配队依据：" + "、".join(team.reasons))
        log.info(f"{game.name}自动配队 {i}：{'、'.join(entry.spec.name_zh for entry in team.members)}")
