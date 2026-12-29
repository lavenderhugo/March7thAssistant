"""结算页只信明确的胜负文字与可对账的积分，不把返回按钮当作胜利。"""
import re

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
    targets = [int(m[1]) for row in rows if (m := re.fullmatch(r"获得(\d{4,5})分", row))]
    target = min(targets, default=None)
    success = any(row in ("挑战成功", "挑战胜利", "战斗胜利", "挑战达成") for row in rows)
    failure = any(row in ("挑战失败", "战斗失败") for row in rows)
    low = scores and target and total < target and "通关目标" in rows
    ended = "挑战结束" in rows and ("通关目标" in rows or "星级目标" in rows)
    if ended and scores and "击败2个首领" in rows and not success and not failure:
        # 分数可达到星级门槛，但文字本身不能证明首领目标已勾选。
        return None, total, scores, target, "boss_unconfirmed"
    if low:
        failure = True
    if success == failure:
        reason = "conflict" if success else "unconfirmed"
    elif failure:
        reason = "low_score" if low else "failure"
    else:
        reason = "success"
    return (success if success != failure else None), total, scores, target, reason


def capture(game, camera):
    game.check_team_owner()
    try:
        shot = camera.take_screenshot()
    except (OSError, RuntimeError) as exc:
        if isinstance(exc, RuntimeError) and type(exc) is not RuntimeError:
            raise
        shot = None
    frame = shot[0] if isinstance(shot, tuple) and shot else None
    if not isinstance(frame, Image.Image):
        log.warning("结算截图不可用 code=settlement_no_frame frame_available=False frame_saved=False ocr_min=na")
        return None, None
    game.check_team_owner()
    saved = task_steps.save_error_screenshot(log, error=game._room_summary() + "，结算画面",
                                             kind="challenge", frame=frame)
    text, summary = _ocr(frame, (450, 200, 1470, 846), separator="\n")
    result, total, scores, target, reason = _evaluate(text.splitlines())
    game.node_scores = scores
    game.settlement_reason = reason
    if reason == "boss_unconfirmed":
        stars = re.findall(r"获得(\d{4,5})分", text)
        log.warning(f"挑战结束，击败2个首领未确认，星级分数门槛 {stars}，不记为通关")
    report = log.info if result is True else log.warning
    report(f"code=settlement_{reason} frame_available=True frame_saved={bool(saved)} "
           f"{summary} total={total} scores={scores} target={target}")
    state = {True: "胜利", False: "失败", None: "未确认"}[result]
    log.info(f"{game.name}结算识别 {state}，积分 {total if total is not None else '未知'}，"
             f"分间 {scores or '未核对'}，可见最低目标 {target or '未知'}")
    return result, scores
