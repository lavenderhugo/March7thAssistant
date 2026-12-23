"""独立版的自动阵容仅用于当前任务，不改写账号的手动配置。"""
from datetime import datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory

from module.accounts import runtime
from module.accounts.errors import AccountError
from module.config import platform
from module.logger import log
from module.team_builder import (DisjointTeamSolver, EncounterConfig, Mode, challenge_config,
                                 load_catalog, load_roster_report, roster_ownership)
from module.team_builder.adapter import PREFIX
from tasks.character_export import CharacterExport
from utils import paths

_MODES = {"memoryofchaos": Mode.MOC, "purefiction": Mode.PF, "apocalyptic": Mode.AS}


def _login(cfg):
    if platform.get_control_backend(cfg) != 'local':
        return None
    runtime.check_client(cfg.game_path, require_running=True)
    uid = runtime.current_login(cfg.game_path, strict=True)
    if cfg.bound_account and str(uid) != str(cfg.bound_account):
        raise AccountError("account_mismatch", "游戏登录账号与助手绑定账号不一致，请确认账号后重试。")
    return uid


def _usable(report):
    return (not report.error and report.complete and not report.failed
            and not report.has_newer_partial and bool(report.entries))


def _recent(report):
    try:
        age = datetime.now(timezone.utc) - datetime.fromisoformat(report.exported_at)
    except (ValueError, TypeError):
        return False
    return timedelta() <= age < timedelta(days=1)


def _roster(cfg, uid, catalog):
    manual = Path(paths.characters_path())
    cache = manual.with_name("characters.auto.json")
    # 只复用已确认同账号、同服的完整结果。手动重新扫描可刷新自动推荐。
    if uid and runtime.server_for_path(cfg.game_path):
        available = [p for p in (manual, cache) if p.is_file()]
        if available:
            path = max(available, key=lambda p: p.stat().st_mtime_ns)
            report = load_roster_report(path, catalog, partial_path=paths.characters_path(partial=True))
            if (_usable(report) and _recent(report)
                    and roster_ownership(report, uid, game_path=cfg.game_path) == 'matched'):
                log.info(f"智能配队：复用当前账号的角色扫描结果，导出时间 {report.exported_at}")
                return report

    log.info("智能配队：正在自动扫描当前游戏角色，请保持游戏窗口可见，期间请勿操作。")
    cache.parent.mkdir(parents=True, exist_ok=True)
    # 扫描异常或切号时不发布半成品，也不会读回上一次的文件。
    with TemporaryDirectory(dir=cache.parent) as temp:
        output = Path(temp) / 'characters.json'
        if not CharacterExport(output=str(output), partial=str(output.with_suffix('.partial.json'))).run():
            raise RuntimeError("角色扫描未完成，请检查游戏语言、分辨率及窗口遮挡后重试。")
        report = load_roster_report(output, catalog)
        if not _usable(report):
            raise RuntimeError(report.error or "角色扫描结果不完整，已停止本次挑战。")
        owner = roster_ownership(report, uid, game_path=cfg.game_path)
        if _login(cfg) != uid or owner == 'mismatch':
            raise AccountError("account_mismatch", "扫描期间游戏账号发生变化或角色归属不符，已停止挑战。")
        if owner == 'matched' and runtime.server_for_path(cfg.game_path):
            output.replace(cache)
        return report


def prepare(game, mode, cfg):
    kind = _MODES[mode]
    stellar = game.stellar
    third = stellar.enabled and game.level_range[-1] == stellar.highest_level
    if third and stellar.team3 != [['DanHeng', -1]]:
        raise RuntimeError("前两队仍为示例，第三队已有手动设置。为避免覆盖，请核对星启队伍。")
    nodes = 3 if third else 2
    uid = _login(cfg)
    catalog = load_catalog()
    if not catalog:
        raise RuntimeError("智能配队角色资料或头像不完整，请检查安装目录。")
    report = _roster(cfg, uid, catalog)
    log.info(f"智能配队：{game.name}，可用 {len(report.entries)} 人，"
             f"有警告 {report.warning_count} 人，跳过 {report.skipped_count} 条记录。")
    solver = DisjointTeamSolver()
    results = solver.solve_nodes(report.entries, [EncounterConfig(kind) for _ in range(nodes)])
    if not results:
        raise RuntimeError(f"{game.name}需要 {nodes} 队共 {nodes * 4} 人。{solver.diagnostic}")
    config = challenge_config(results[0], kind, catalog)
    if not config or len(config) != nodes:
        raise RuntimeError("智能配队结果校验失败，已停止本次挑战。")
    teams = [config[f"{PREFIX[kind]}_team{i + 1}"] for i in range(nodes)]
    if _login(cfg) != uid:
        raise AccountError("account_mismatch", "挑战前游戏账号发生变化，已停止挑战。")
    game.character_list.auto_trailblazer = True
    game.team1, game.team2 = teams[:2]
    if third:
        stellar.team3 = teams[2]
    for i, team in enumerate(results[0].teams, 1):
        log.info(f"{game.name}自动配队 {i}：{'、'.join(entry.spec.name_zh for entry in team.members)}")
