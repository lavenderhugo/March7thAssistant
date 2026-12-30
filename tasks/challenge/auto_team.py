"""Regular challenge state. Imported only on explicit opt-in."""
from dataclasses import dataclass, field, replace
from uuid import uuid4

import cv2

from module.config import cfg
from module.logger import log
from module.team_builder import (
    Catalog, EncounterConfig, Mode, TeamBuilderService, TeamPlan, TeamProvider, TeamRequest,
)
from module.team_builder.experience import BattleRecord, ExperienceStore
from module.team_builder.snapshots import load_snapshot, verify_owner
from tasks.base.task_steps import FATAL_GAME_ERRORS
from . import settlement, weakness

MODES = {"memoryofchaos": Mode.MOC, "purefiction": Mode.PF, "apocalyptic": Mode.AS}


@dataclass
class AutoTeam:
    mode: Mode
    provider: TeamProvider
    catalog: Catalog
    level: int = 0
    owner: str | None = None
    request: TeamRequest | None = None
    plan: TeamPlan | None = None
    node: int = 1
    outcome: settlement.Settlement = settlement.Settlement("execution_error")
    run_id: str = field(default_factory=lambda: uuid4().hex)
    attempt: int = 0
    season_id: str | None = None

    @classmethod
    def create(cls, mode, *, season_id: str | None = None):
        service = TeamBuilderService()
        return cls(MODES[mode], service, service.catalog, season_id=season_id)

    def prepare(self, camera, first):
        try:
            if first:
                prepare_auto_teams(self, camera)
            else:
                select_retry_teams(self)
            self.outcome = settlement.Settlement("execution_error")
            if self.plan.error or len(self.plan.teams) != 2:
                raise ValueError("无法组成两支可用队伍，请检查导出角色或改用手动配队")
            verify_owner(self.owner)
            self.attempt += 1
            return tuple([[m.avatar_id or m.id, -1 if i == 0 else 0] for i, m in enumerate(team.members)]
                         for team in self.plan.teams)
        except FATAL_GAME_ERRORS:
            raise
        except (ValueError, OSError, cv2.error) as exc:
            log.error(f"智能自动配队已停止：{exc}")
            return None

    def check_owner(self):
        try:
            verify_owner(self.owner)
            return True
        except ValueError as exc:
            log.error(f"智能自动配队已停止：{exc}")
            return False

    def settle(self, camera, failed=False):
        self.outcome = settlement.capture(camera, self.mode, self.node, bool(failed))
        log.info(f"智能自动配队结算：{self.outcome.state}")
        if self.request and self.request.experience_store:
            record = BattleRecord.from_result(self.run_id, self.attempt, self.catalog.version,
                                              self.request, self.plan.teams, self.outcome, self.node)
            if record and self.check_owner() and not self.request.experience_store.save(record):
                log.warning("本机战绩未写入，请检查是否重复或文件不可用")
        return self.node == 2 and self.outcome.state == "confirmed_win"


def prepare_auto_teams(state, camera):
    state.owner, roster = load_snapshot(state.catalog)
    shot = camera.take_screenshot()
    rows = weakness.detect(shot[0], state.mode) if shot else ()
    if len(rows) != 2 or not all(rows):
        raise ValueError("未识别到两个节点的推荐属性，请检查编队画面或改用手动配队")
    encounters = tuple(EncounterConfig(mode=state.mode, level=state.level, weaknesses=row,
                                       season_id=state.season_id or "") for row in rows)
    store = None
    if cfg.get_value("team_builder_learning_enable", False) is True:
        store = ExperienceStore(verify_owner(state.owner))
    state.request = TeamRequest(roster, encounters, experience_store=store)
    state.plan = state.provider.plan(state.request)


def select_retry_teams(state):
    failed_node = state.outcome.failed_node
    pf_unknown = state.mode == Mode.PF and failed_node is None
    if state.outcome.state != "confirmed_loss" or (failed_node not in (1, 2) and not pf_unknown):
        raise ValueError("未确认失败节点，已停止重试")
    if load_snapshot(state.catalog) != (state.owner, state.request.roster):
        raise ValueError("角色导出已变更，请重新启动挑战")

    previous = state.plan.teams
    retry_nodes = (1, 2) if pf_unknown else (failed_node,)
    for node in retry_nodes:
        index = node - 1
        encounters = list(state.request.encounters)
        if not pf_unknown:
            fixed = frozenset(m.id for m in previous[1 - index].members)
            encounters[1 - index] = replace(encounters[1 - index], locked_ids=fixed)
        # Excluding any one member rules out repeating the previous lineup.
        for member in previous[index].members:
            encounters[index] = replace(state.request.encounters[index], excluded_ids=frozenset({member.id}))
            plan = state.provider.plan(replace(state.request, encounters=tuple(encounters)))
            if plan.error or len(plan.teams) != 2 or any(m.id == member.id for m in plan.teams[index].members):
                continue
            if pf_unknown:
                state.plan = plan
            else:
                teams = list(previous)
                teams[index] = plan.teams[index]
                state.plan = TeamPlan(tuple(teams))
            return
    raise ValueError("没有可替换的队伍，已停止重试")
