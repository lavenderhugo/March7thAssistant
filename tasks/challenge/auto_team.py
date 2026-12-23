"""独立版的自动阵容仅用于当前任务，不改写账号的手动配置。"""
from functools import partial
from pathlib import Path
from tempfile import TemporaryDirectory

from module.accounts import runtime
from module.accounts.errors import AccountError
from module.logger import log
from module.team_builder import (DisjointTeamSolver, EncounterConfig, Mode, challenge_config,
                                 load_catalog, load_roster_report, roster_ownership)
from module.team_builder.adapter import PREFIX
from module.team_builder.rosters import RosterStore, valid_time, verified_login
from module.team_builder.catalog import read_json
from tasks.character_export import CharacterExport
from . import weakness

_MODES = {"memoryofchaos": Mode.MOC, "purefiction": Mode.PF, "apocalyptic": Mode.AS}


def _usable(report):
    return (not report.error and report.complete and not report.failed
            and not report.invalid_count and not report.has_newer_partial and bool(report.entries))


def _roster(cfg, store, catalog):
    uid = store.uid
    revision = store.revision()
    if store.target:
        data, report = store.select(catalog)
        if data and _usable(report) and valid_time(report) and store.revision() == revision:
            log.info(f"智能配队：复用当前账号的角色扫描结果，导出时间 {report.exported_at}")
            return report

    cache = store.manual
    log.info("智能配队：正在自动扫描当前游戏角色，请保持游戏窗口可见，期间请勿操作。")
    cache.parent.mkdir(parents=True, exist_ok=True)
    # 中断或切号不发布；遍历结束但个别角色失败的快照只供补扫。
    with TemporaryDirectory(dir=cache.parent) as temp:
        output = Path(temp) / 'characters.json'
        job = CharacterExport(output=str(output), partial=str(output.with_suffix('.partial.json')))
        job.record_timing = True
        if not job.run():
            if (store.target and job.walk_complete and job.failed and verified_login(cfg) == uid
                    and runtime.server_for_path(cfg.game_path) == store.server):
                store.publish(read_json(output), revision)
            raise RuntimeError("角色扫描未完成，请检查游戏语言、分辨率及窗口遮挡后重试。")
        report = load_roster_report(output, catalog)
        if not _usable(report):
            raise RuntimeError(report.error or "角色扫描结果不完整，已停止本次挑战。")
        owner = roster_ownership(report, uid, game_path=cfg.game_path)
        if verified_login(cfg) != uid or runtime.server_for_path(cfg.game_path) != store.server or owner == 'mismatch':
            raise AccountError("account_mismatch", "扫描期间游戏账号发生变化或角色归属不符，已停止挑战。")
        if owner == 'matched' and store.target:
            store.publish(read_json(output), revision)
        return report


def prepare(game, mode, cfg):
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
    report = _roster(cfg, store, catalog)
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
    elements = weakness.read(auto, kind, nodes) if auto is not None else (frozenset(),) * nodes
    if any(elements):
        log.info("关卡建议属性：" + " / ".join("、".join(weakness.LABELS[e] for e in sorted(row)) for row in elements))
    solver = DisjointTeamSolver()
    results = solver.solve_nodes(report.entries, [EncounterConfig(kind, row) for row in elements])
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
    for i, team in enumerate(results[0].teams, 1):
        log.info(f"{game.name}自动配队 {i}：{'、'.join(entry.spec.name_zh for entry in team.members)}")
