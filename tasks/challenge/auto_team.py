"""独立版的自动阵容仅用于当前任务，不改写账号的手动配置。"""
from dataclasses import replace
from time import time
from functools import partial
from pathlib import Path
from tempfile import TemporaryDirectory

from module.accounts import runtime
from module.accounts.layers import roster_scope_key
from module.team_builder import calibration, feedback
from module.accounts.errors import AccountError
from module.logger import log
from module.team_builder import (DisjointTeamSolver, EncounterConfig, Mode, challenge_config,
                                 load_catalog, roster_ownership)
from module.team_builder.calibration import encounter_key as _feedback_key
from module.team_builder.solver import prefer_ready, recall_lineup
from module.team_builder.adapter import PREFIX, parse_roster
from module.team_builder.rosters import (RosterStore, covers_candidates, details_fresh, recent_time,
                                         record_scan, valid_time, verified_login)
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
            if data.get("walk_complete") is True and not report.invalid_count and not report.error:
                previous = data
            recent = recent_time(report.exported_at) and len(report.entries) >= 4 * nodes
            usable = _usable(report)
            if recent and not report.error and _partial_snapshot(data):
                # 若上回中断时生存位不足，再扫一轮，不能被残缺缓存一直挡住。
                encounters = [EncounterConfig(kind, frozenset()) for _ in range(nodes)]
                usable = bool(DisjointTeamSolver().solve_nodes(report.entries, encounters))
            if data.get("scan_mode") == "candidates":
                usable = (recent and usable and not report.invalid_count
                          and covers_candidates(data, catalog, kind, nodes))
            if recent and usable:
                _check_owner(cfg, store, revision)
                record_scan(data, "cache", kind)
                log.info(f"智能配队：复用当前账号的角色扫描结果，导出时间 {report.exported_at}")
                return report, False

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
        if data.get("scan_mode") in ("smart", "candidates") and not details_fresh(data["characters"]):
            raise RuntimeError("角色精读时间已失效，请重新扫描。")
        if report.invalid_count and data.get("scan_mode") == "smart":
            # 例如某一行 OCR 读出无效等级，解析器已剔除该行，不能因此丢掉其他合法角色。
            data["complete"] = report.complete = False
        if (not complete or not _usable(report)) and not (store.target and _partial_snapshot(data)):
            raise RuntimeError("角色扫描未完成，无法确认部分卡池归属或状态。")
        if store.target:
            _check_owner(cfg, store, revision)
            store.publish(data, revision)
            source = "candidates" if data.get("scan_mode") == "candidates" else "scan" if report.complete else "incomplete"
            record_scan(data, source, kind)
        return report, True


def prepare(game, mode, cfg, *, practice_token=None, levels=None):
    kind = _MODES[mode]
    stellar = game.stellar
    third = stellar.enabled and (levels or game.level_range)[-1] == stellar.highest_level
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
    report, scanned = _roster(cfg, store, catalog, nodes, kind)
    if report.candidates:
        log.info(f"本次使用精读候选 {len(report.entries)} 人，未精读的角色不参与求解。")
    elif not report.complete:
        log.warning(f"角色扫描部分可用，跳过失败项，使用已确认的 {len(report.entries)} 人尝试挑战。")
    log.info(f"智能配队：{game.name}，可用 {len(report.entries)} 人，"
             f"有警告 {report.warning_count} 人，跳过 {report.skipped_count} 条记录。")
    game.check_team_owner = partial(_check_owner, cfg, store, store.revision())
    game.history_target = store.target
    game.account_fingerprint = roster_scope_key(uid, store.server)
    game.mode = kind
    refresh = partial(_assign, catalog, report, kind)
    refresh(game, None, nodes)
    game.refresh_teams = refresh
    return scanned


def _check_owner(cfg, store, revision):
    if store.target and store.revision() != revision:
        raise RuntimeError("角色库已变化，请重新运行挑战。")
    if verified_login(cfg) != store.uid or runtime.server_for_path(cfg.game_path) != store.server:
        raise AccountError("account_mismatch", "挑战前游戏账号或区服发生变化，已停止挑战。")


def _load_feedback(path, key):
    try:
        if not path or path.is_symlink() or not path.is_file():
            return {}, []
        row = read_json(path)
        if row.get("key") == key:
            history = row.get("history", [])
            failed = {int(i): (stamp, frozenset(ids)) for i, (stamp, ids) in row["failed"].items()
                      if i in ("0", "1", "2") and isinstance(ids, list) and len(ids) == (8 if i == "0" else 4)
                      and all(isinstance(x, str) for x in ids)
                      and 0 <= time() - stamp < feedback.NEGATIVE_FEEDBACK_TTL_SECONDS}
            return failed, history[-10:] if isinstance(history, list) else []
    except (OSError, ValueError, KeyError, TypeError, AttributeError, OverflowError, RecursionError):
        log.warning("上次挑战记录不可用，按当前角色重新选择")
    return {}, []


def _recent_failures(path, key):
    return _load_feedback(path, key)[0]


def _pair(groups):
    return frozenset(f"{i}:{key}" for i, team in enumerate(groups) for key in team)


def _remember(game, path, key, room, success):
    if game.outcome != ("confirmed_win" if success else "confirmed_loss"):
        return
    game.check_team_owner()
    try:
        with data_lock(path.parent, timeout=1, name=".challenge.lock"):
            if path.is_symlink():
                return
            previous, history = _load_feedback(path, key)
            groups = game.last_groups[room - 1] if room else _pair(game.last_groups)
            stamp = time()
            if success:
                if room in previous and previous[room][1] == groups:
                    del previous[room]
                elif room == 1:
                    return
            else:
                previous[room] = (stamp, groups)
            # 第一间通过只清除旧败队，整次挑战在失败或最终结算时记一条。
            if not success or room != 1:
                history.append(dict(timestamp=stamp, outcome=game.outcome,
                                    attempt=game.attempt, room=room, success=success,
                                    teams=[game.team1, game.team2], node_scores=game.node_scores or game.joint_retry,
                                    reason=game.failure_signal, settlement=game.settlement_reason,
                                    nodes=[dict(boss=n[1], basic_boost=n[2], waves=n[3], effects=n[4])
                                           if len(n) == 5 else {} for n in key[1:]]))
            game.check_team_owner()
            atomic_json(path, dict(key=key, history=history[-10:],
                                   failed={i: (ts, sorted(g)) for i, (ts, g) in previous.items()}))
    except OSError as exc:
        log.warning(f"未能保存分间反馈：{type(exc).__name__}")


def _weak_node(retry, mode=Mode.PF, target=None):
    if not isinstance(retry, tuple):
        return retry - 1 if retry else None
    if None in retry or retry[0] == retry[1]:
        return None
    high, low = max(retry), min(retry)
    if mode == Mode.AS:
        # 2000 为击败首领的基础分。双败时两间都可重排。
        lock = high >= 2000
    else:
        # 虚构至少承担一半目标且领先一倍才锁队。旧记录缺门槛时按 30000 估计。
        lock = high * 2 >= (target or 30000) and low * 2 <= high
    return retry.index(low) if lock else None


def _locked_retry(pool, encounters, solver, previous, weak, keep, *, prefer_new_core):
    other = 1 - weak
    if len(keep) != 4 or not keep.issubset(x.id for x in pool):
        return []
    locked = list(encounters)
    locked[other] = replace(locked[other], locked_ids=keep)
    fixed = solver.solve_nodes(pool, locked, top_k=60)
    fixed = [r for r in fixed if r.teams[other].groups == previous[other]
             and r.teams[weak].groups not in previous]
    if not prefer_new_core:
        return fixed
    # 加入新主输出才算换核，单换副输出、辅助或生存位不算。
    used = previous[0] | previous[1]
    fresh = {x.id for x in pool if Role.HYPERCARRY_DPS in x.spec.roles and x.spec.exclusivity_group not in used}
    changed = [r for r in fixed if any(x.id in fresh for x in r.teams[weak].members)]
    if changed:
        if encounters[weak].mode == Mode.AS:
            # 接近的换核方案中优先让新主输出能削韧。未知弱点时沿用综合评分。
            weaknesses = encounters[weak].weaknesses
            if weaknesses:
                floor = changed[0].rank_score - 2

                def can_break(result):
                    return result.rank_score >= floor and any(
                        x.id in fresh and (x.spec.element in weaknesses or "WEAKNESS_IMPLANT" in x.spec.tags
                                           or "COLORLESS_BREAK" in x.spec.tags)
                        for x in result.teams[weak].members)
                changed.sort(key=can_break, reverse=True)
        return changed
    # 同核队可能占满候选榜。逐个锁入剩余主输出再求解，仍遵守互斥与生存限制。
    node = encounters[weak]
    if len(node.locked_ids) < node.team_size:
        for candidate in sorted(fresh - node.excluded_ids):
            locked[weak] = replace(node, locked_ids=node.locked_ids | {candidate})
            changed.extend(solver.solve_nodes(pool, locked))
    return sorted(changed, key=lambda r: -r.rank_score) or fixed


def _choose(entries, encounters, solver, retry, previous, failures, *, keep=None, target=None, cause=None, deltas=None, ranks=None):
    weak_node = _weak_node(retry, encounters[0].mode, target)
    lock_other = weak_node is not None
    if cause is None and isinstance(retry, tuple):
        from .settlement import score_cause
        cause = score_cause(encounters[0].mode, retry)
    swap = isinstance(retry, tuple) and cause in ("cycle_timeout", "pf_wave1_stall", "as_boss_unbroken")
    survival = cause == "character_death"
    if retry and (swap or survival):
        if weak_node is None and isinstance(retry, tuple) and None not in retry:
            weak_node = retry.index(min(retry))
        if swap and weak_node is not None:
            # 在生成候选之前排除旧主输出及其互斥形态，防止双输出队保留失败核心。
            old = {x.spec.exclusivity_group for x in entries if Role.HYPERCARRY_DPS in x.spec.roles
                   and x.spec.exclusivity_group in previous[weak_node]}
            blocked = {x.id for x in entries if x.spec.exclusivity_group in old}
            encounters = list(encounters)
            node = encounters[weak_node]
            encounters[weak_node] = replace(node, excluded_ids=node.excluded_ids | blocked)
    if lock_other and keep is None:
        keep = frozenset(x.id for x in entries if x.spec.exclusivity_group in previous[1 - weak_node])

    def retry_priority(result):
        team = result.teams[weak_node]
        if survival:
            from module.team_builder.scoring import investment
            sustain = [x for x in team.members if Role.SUSTAIN in x.spec.roles]
            return (-sum(x.fragile or x.cone_empty for x in team.members),
                    max((investment(x) for x in sustain), default=0), result.rank_score)
        if not isinstance(retry, tuple):
            return (result.teams[1 - weak_node].groups == previous[1 - weak_node], result.rank_score)
        return (lock_other and result.teams[1 - weak_node].groups == previous[1 - weak_node],
                any(Role.HYPERCARRY_DPS in x.spec.roles and x.spec.exclusivity_group not in previous[weak_node]
                    for x in team.members))

    def search(pool):
        if weak_node is not None:
            if lock_other:
                fixed = _locked_retry(pool, encounters, solver, previous, weak_node, keep,
                                      prefer_new_core=isinstance(retry, tuple) and not survival)
                if fixed:
                    return fixed
            # 八人卡池等无法保留另一队时，仍排除原败队。
            options = solver.solve_nodes(pool, encounters, top_k=64)
            options = [r for r in options if r.teams[weak_node].groups not in previous]
            return sorted(options, key=retry_priority, reverse=True)
        if isinstance(retry, tuple):
            # 两间联合重排。优先换低分间输出，兼顾另一间，不把换位当作新队。
            weak = 1 if None not in retry and retry[1] < retry[0] else 0
            damage = {x.spec.exclusivity_group for x in pool
                      if Role.HYPERCARRY_DPS in x.spec.roles or Role.SUB_DPS in x.spec.roles}
            options = solver.solve_nodes(pool, encounters, top_k=64)
            options = [r for r in options if any(t.groups not in previous for t in r.teams)]
            if not options:
                return []
            floor = options[0].rank_score - 4

            def priority(result):
                changed = [t.groups not in previous for t in result.teams]
                core = [changed[i] and bool((t.groups ^ previous[i]) & damage) for i, t in enumerate(result.teams)]
                return (result.rank_score >= floor, core[weak] if retry[0] != retry[1] else any(core),
                        all(changed), sum(core), result.rank_score)
            return sorted(options, key=priority, reverse=True)
        options = solver.solve_nodes(pool, encounters, top_k=24 if failures or deltas else 1)
        if deltas:
            seen = {calibration.lineup(r) for r in options}
            for key, value in deltas.items():
                if isinstance(value, calibration.Win) and key not in seen:
                    recalled = recall_lineup(pool, encounters, key)
                    if recalled:
                        options.append(recalled)
            options = [calibration.calibrate(r, deltas) for r in options]
            options.sort(key=lambda r: calibration.ranking(r, deltas))
        return options

    options = prefer_ready(entries, encounters, search, keep=keep or (),
                           priority=retry_priority if weak_node is not None else None)
    if swap and weak_node is not None:
        options = [r for r in options if any(Role.HYPERCARRY_DPS in x.spec.roles
                                            and x.spec.exclusivity_group not in previous[weak_node]
                                            for x in r.teams[weak_node].members)]
    if not options:
        return None
    if deltas and retry:
        options = [calibration.calibrate(r, deltas) for r in options]
    if weak_node is not None and (survival or (deltas and not isinstance(retry, tuple))):
        options.sort(key=retry_priority, reverse=True)
    if ranks is not None:
        # 各节点在本次可行组合中按校准后分数独立排名。
        for n in range(len(encounters)):
            unique = {r.teams[n].groups: r.teams[n] for r in options}
            ordered = sorted(unique.values(), key=lambda t: -t.rank_score)
            ranks.append({t.groups: i for i, t in enumerate(ordered, 1)})
    risky = {x.id for x in entries if x.cone_unconfirmed or x.fragile}
    best = options[0]
    if not failures or survival or swap:
        return best
    alternative = None
    for result in options:
        if any(x.id in risky for team in result.teams for x in team.members) and not any(
                x.id in risky for team in best.teams for x in team.members):
            continue
        if result.rank_score < best.rank_score - 2:
            continue
        if 0 in failures and failures[0] == _pair([t.groups for t in result.teams]):
            continue
        if any(failures.get(i) == team.groups for i, team in enumerate(result.teams, 1)):
            continue
        if alternative is None:
            alternative = result
        # 近分方案优先更换曾失败的主输出，只有换辅助可行时仍保留该备选。
        if all(i not in failures or any(Role.HYPERCARRY_DPS in x.spec.roles
                                        and x.spec.exclusivity_group not in failures[i] for x in team.members)
               for i, team in enumerate(result.teams, 1)):
            alternative = result
            break
    if alternative is not None and alternative is not best:
        log.info("避开当前账号此层最近失败的阵容")
    return alternative or best


def _buff_menus(game, kind, floor, encounters):
    # 上游有可选项时按楼层及节点隔离。标题用于弹窗精确匹配，机制用于打分。
    titles = []
    if kind in (Mode.PF, Mode.AS):
        menus = getattr(game, "optional_buffs", {})
        updated = []
        for i, node in enumerate(encounters, 1):
            menu = menus.get((floor, i), {}) if isinstance(menus, dict) else {}
            choices = {}
            if isinstance(menu, dict) and len(menu) <= 8:
                for title, effect in menu.items():
                    if (isinstance(title, str) and title.strip() and len(title) <= 40
                            and isinstance(effect, str) and 0 < len(effect) <= 16):
                        choices.setdefault(effect, title.strip())
            titles.append(choices)
            updated.append(replace(node, optional_buffs=tuple(choices)) if choices else node)
        encounters = tuple(updated)
    return encounters, titles


def _waves_confirmed(encounter):
    intel = encounter.intel
    return bool(intel and len(intel.waves) == 2 and all(intel.waves))


class _FloorEncounters(tuple):
    """沿用节点序列接口。inspect_enemies 只写入连续两帧一致的两波数据。"""

    @property
    def waves_confirmed(self) -> bool:
        return len(self) == 2 and all(_waves_confirmed(e) for e in self)


def _assign(catalog, report, kind, game, auto, nodes):
    game.check_team_owner()
    floor = getattr(game, "floor", None)
    cached = getattr(game, "floor_encounters", None) if auto is not None and nodes == 2 else None
    refresh_waves = kind == Mode.MOC and getattr(cached, "waves_confirmed", None) is False
    if cached and not refresh_waves and all(e.weaknesses or (e.intel and e.intel.waves) for e in cached):
        encounters = cached
        log.info("同层重试，复用本层已核对的敌情")
    else:
        elements = weakness.read(auto, kind, nodes) if auto is not None else (frozenset(),) * nodes
        if refresh_waves:
            log.info("本层两波敌情未全部确认，重试时重新读取")
            elements = tuple(row or old.weaknesses for row, old in zip(elements, cached))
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
                if refresh_waves:
                    encounters = tuple(new if _waves_confirmed(new) else old
                                       for old, new in zip(cached, encounters))
            elif nodes == 2:
                game.check_team_owner()
                encounters = weakness.inspect_nodes(auto, encounters, getattr(game, "boss_hints", {}))
            if nodes == 2:
                game.floor_encounters = _FloorEncounters(encounters) if kind == Mode.MOC else encounters
    encounters, titles = _buff_menus(game, kind, floor, encounters)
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
    context = None
    deltas = {}
    ranks = []
    if auto is not None and floor and game.history_target and getattr(game, "account_fingerprint", None):
        replay_path = game.history_target.with_suffix(f".{kind.value}.battles.json")
        context = feedback.context(game.account_fingerprint, report.entries, encounters)
        deltas = calibration.adjustments(feedback.history(replay_path, game.account_fingerprint),
                                        dict(context, floor=floor), encounters)
    target = getattr(game, "settlement_target", None)
    weak_node = _weak_node(retry, kind, target)
    keep = None
    if weak_node is not None:
        # 同一互斥组可能有多个形态，按上次实际使用的头像锁定。
        avatars = {k for k, _ in (game.team1, game.team2)[1 - weak_node]}
        keep = frozenset(x.id for x in report.entries if (x.avatar_id or x.id) in avatars)
    result = _choose(report.entries, encounters, solver, retry, game.last_groups if retry else (), failures,
                     keep=keep, target=target, cause=getattr(game, "retry_cause", None) if retry else None,
                     deltas=deltas, ranks=ranks if context else None)
    if result is None:
        if retry:
            log.warning(f"code=retry_no_team mode={kind.value} floor={floor} retry={retry}")
            raise RuntimeError("失败分间没有合适的替代阵容，已停止重试。")
        raise RuntimeError(f"{game.name}需要 {nodes} 队共 {nodes * 4} 人。{solver.diagnostic}")
    if isinstance(retry, tuple):
        log.info(f"{game.name}按两间积分 {retry} 重试")
    elif retry:
        log.info(f"重新按弱点配队，替换第{retry}间阵容")
    config = challenge_config(result, kind, catalog)
    if not config or len(config) != nodes:
        raise RuntimeError("智能配队结果校验失败，已停止本次挑战。")
    teams = [config[f"{PREFIX[kind]}_team{i + 1}"] for i in range(nodes)]
    game.check_team_owner()
    if weak_node is not None:
        other = 1 - weak_node
        if result.teams[other].groups == game.last_groups[other]:
            teams[other] = (game.team1, game.team2)[other]  # 保留站位与秘技。
    game.character_list.auto_trailblazer = True
    game.team1, game.team2 = teams[:2]
    game.selected_buffs = tuple(menu.get(t.buff, t.buff) for menu, t in zip(titles, result.teams))
    if nodes == 3:
        game.stellar.team3 = teams[2]
    if auto is None:
        return
    game.last_groups = [team.groups for team in result.teams]
    if context:
        positions = [rank[t.groups] for rank, t in zip(ranks, result.teams)]
        record = feedback.decision(context, game, encounters, result, positions)
        record["intel_fingerprint"] = calibration.intel_fingerprint(encounters)
        game.save_battle = partial(feedback.save, replay_path, record, game)
    if retry:
        log.info(f"code=retry_assigned mode={kind.value} floor={floor} retry={retry}")
    for i, team in enumerate(result.teams, 1):
        log.info(f"第{i}队评分 {team.score:.2f}，" + "、".join(f"{k}={v:.1f}" for k, v in team.components.items()))
        log.info("配队依据：" + "、".join(team.reasons))
        names = [catalog.resolve(key).name_zh for key, _ in teams[i - 1]]
        log.info(f"{game.name}自动配队 {i}：{'、'.join(names)}")
