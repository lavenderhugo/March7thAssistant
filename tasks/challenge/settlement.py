"""结算页只信明确的胜负文字与可对账的积分，不把返回按钮当作胜利。"""
import re
import time

from PIL import Image

from module.logger import log
from tasks.base import task_steps
from .weakness import _ocr


def parse(lines):
    return _evaluate(lines)[:4]


def _evaluate(lines):
    rows = ["".join(line.split()).replace(",", "").replace("，", "") for line in lines]

    # 只配对紧邻节点标签的独立数字，避免把伤害明细重复计分。
    for i, label in enumerate(rows[:-1]):
        if re.fullmatch(r"节点[一—二-][:：]?", label) and re.fullmatch(r"\d{1,5}", rows[i+1]):
            rows[i] += rows[i+1]

    def number(pattern, limit):
        values = {int(m[1]) for row in rows if (m := re.fullmatch(pattern, row))}
        if len(values) == 1 and max(values) <= limit:
            return values.pop()

    total = number(r"(?:总?积分|得分)[:：]?(\d{1,5})", 80000)
    first = number(r"节点[一—-][:：]?(\d{1,5})", 40000)
    second = number(r"节点二[:：]?(\d{1,5})", 40000)
    scores = None
    if first is not None and second is not None and first + second == total:
        scores = (first, second)
    # 末日滚到底部时仅剩第二节点明细。若仍有节点标签，不能用推算覆盖冲突数字。
    if ("挑战结束" in rows and "击败2个首领" in rows and total is not None
            and not any(row.startswith("节点") for row in rows)
            and sum(row.startswith("对首领造成总伤害量") for row in rows) == 1
            and rows.count("剩余行动值") == 1):
        i = rows.index("剩余行动值")
        if (i >= 2 and i + 1 < len(rows) and re.fullmatch(r"对首领造成总伤害量[:：]100[%％]", rows[i-2])
                and rows[i-1] == "2000" and re.fullmatch(r"\d{1,4}", rows[i+1])):
            second = 2000 + int(rows[i+1])
            first = total - second
            if 2000 <= first <= 4000 and second <= 4000:
                scores = first, second
    targets = [int(m[1]) for row in rows if (m := re.fullmatch(r"获得(\d{4,5})分", row))]
    target = min(targets, default=None)
    success = any(row in ("挑战成功", "挑战胜利", "战斗胜利", "挑战达成") for row in rows)
    failure = any(row in ("挑战失败", "战斗失败") for row in rows)
    if "挑战结束" in rows and scores and "击败2个首领" in rows and not success and not failure:
        # 末日每个节点击败首领才有 2000 基础分，另一节点的行动分不能补足。
        if min(scores) < 2000:
            return False, total, scores, target, "as_boss_undefeated"
        # 可见分数是星级目标，不影响双首领通关。
        return True, total, scores, target, "as_cleared"
    low = scores and target and total < target and "通关目标" in rows
    if low:
        failure = True
    if success == failure:
        reason = "conflict" if success else "unconfirmed"
    elif failure:
        reason = "low_score" if low else "failure"
    else:
        reason = "success"
    return (success if success != failure else None), total, scores, target, reason


def _frame(camera):
    try:
        shot = camera.take_screenshot()
    except (OSError, RuntimeError) as exc:
        if isinstance(exc, RuntimeError) and type(exc) is not RuntimeError:
            raise
        shot = None
    return shot[0] if isinstance(shot, tuple) and shot else None


def defeat_diagnostics(game, camera):
    game.check_team_owner()
    frame = _frame(camera)
    if isinstance(frame, Image.Image):
        text, _ = _ocr(frame, (450, 140, 1470, 846), separator="\n")
        diagnostics(game, text.splitlines())


def resolve(game, camera, failed, failed_check=None):
    """独立失败标志不能覆盖冲突。重新取帧后仍缺乏一致证据就停止归因。"""
    for attempt in range(3):
        outcome, scores = capture(game, camera)
        if failed_check is not None:
            # capture 已更新相机缓存，禁止在同一轮判定中另取一帧。
            failed = game.settlement_reason != "no_frame" and failed_check()
        conflict = game.settlement_reason == "conflict" or (failed and outcome is True)
        if not conflict:
            if outcome is not None:
                return outcome, scores
            if not attempt:
                return (False if failed else None), scores
        if attempt < 2:
            time.sleep(.4)
    game.outcome = "settlement_unconfirmed"
    if conflict:
        game.settlement_reason = "conflict"
    game.node_scores = None
    return None, None


def capture(game, camera):
    game.outcome = "execution_error"
    game.check_team_owner()
    frame = _frame(camera)
    if not isinstance(frame, Image.Image):
        game.settlement_reason = "no_frame"
        log.warning("结算截图不可用 code=settlement_no_frame frame_available=False frame_saved=False ocr_min=na")
        return None, None
    game.check_team_owner()
    saved = task_steps.save_error_screenshot(log, error=game._room_summary() + "，结算画面",
                                             kind="challenge", frame=frame)
    text, summary = _ocr(frame, (450, 140, 1470, 846), separator="\n")
    diagnostics(game, text.splitlines())
    result, total, scores, target, reason = _evaluate(text.splitlines())
    if text or "reason=" not in summary:
        game.outcome = {True: "confirmed_win", False: "confirmed_loss", None: "settlement_unconfirmed"}[result]
    game.settlement_target = target
    game.node_scores = scores
    game.settlement_reason = reason
    report = log.info if result is True else log.warning
    report(f"code=settlement_{reason} frame_available=True frame_saved={bool(saved)} "
           f"outcome={game.outcome} {summary} total={total} scores={scores} target={target}")
    state = {True: "胜利", False: "失败", None: "未确认"}[result]
    log.info(f"{game.name}结算识别 {state}，积分 {total if total is not None else '未知'}，"
             f"分间 {scores or '未核对'}，可见最低目标 {target or '未知'}")
    return result, scores


def diagnostics(game, lines):
    """仅采信明确结算字段，排除‘没有角色无法战斗’等星级条件。"""
    rows = {"".join(line.split()) for line in lines}

    def metric(pattern, limit):
        values = {int(m[1]) for row in rows if (m := re.fullmatch(pattern, row))}
        if len(values) == 1 and max(values) <= limit:
            return values.pop()

    game.cycles = metric(r"(?:已用轮次|消耗轮次|使用轮次)[:：]?(\d{1,2})", 99)
    game.stars = metric(r"(?:获得星数|本次星数|星数)[:：]?([0-3])星?", 3)
    game.downed = bool(rows & {"角色阵亡", "队伍全灭", "全员无法战斗", "我方全员倒下"}
                       or any(re.fullmatch(r"(?:阵亡|无法战斗)角色数[:：]?[1-4]", r) for r in rows))
    game.exhausted = bool(rows & {"轮次耗尽", "行动值耗尽", "剩余轮:0", "剩余轮：0", "剩余行动值:0", "剩余行动值：0"})


def score_cause(mode, scores):
    if scores and None not in scores:
        if mode == "AS" and min(scores) < 2000:
            return "as_boss_unbroken"
        if mode == "PF" and min(scores) < 10000:
            return "pf_wave1_stall"
    return None


def classify(game):
    if game.outcome != "confirmed_loss":
        return None if game.outcome == "confirmed_win" else game.outcome
    if getattr(game, "downed", False):
        return "character_death"
    scores = getattr(game, "node_scores", None) or getattr(game, "joint_retry", None)
    mode = getattr(game, "mode", None)
    if reason := score_cause(mode, scores):
        return reason
    if getattr(game, "exhausted", False):
        return "cycle_timeout"
    return "unknown"
