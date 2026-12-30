"""Adjudicate regular challenges before leaving the settlement screen."""
import re
from dataclasses import dataclass, field
from typing import Literal

import cv2
import numpy as np

from module.logger import log
from tasks.base.task_steps import FATAL_GAME_ERRORS


@dataclass(frozen=True)
class Settlement:
    state: Literal["confirmed_win", "confirmed_loss", "settlement_unconfirmed", "execution_error"]
    failed_node: int | None = None
    scores: tuple[int, ...] = field(default=(), compare=False)
    conflict: bool = field(default=False, compare=False)


def parse(lines, *, mode, node=2, failed=False):
    if lines is None:
        return Settlement("execution_error")
    final = node == 2
    rows = ["".join(line.split()).replace(",", "").replace("，", "") for line in lines]
    win = any(row in ("挑战成功", "挑战胜利", "战斗胜利", "挑战达成") for row in rows)
    loss = failed or any(row in ("挑战失败", "战斗失败") for row in rows)
    for i, row in enumerate(rows[:-1]):
        if re.fullmatch(r"节点[一二][:：]?", row) and rows[i+1].isdigit():
            rows[i] += rows[i+1]

    conflict = False

    def number(label, limit):
        nonlocal conflict
        values = {int(m[1]) for row in rows if (m := re.fullmatch(label + r"[:：]?(\d{1,5})", row))}
        if len(values) == 1 and max(values) <= limit:
            return values.pop()
        if values:
            conflict = True

    total = number(r"(?:总?积分|得分)", 80000)
    first, second = number("节点一", 40000), number("节点二", 40000)
    scores_match = first is not None and second is not None and first + second == total
    failed_node = node
    if mode == "PF":
        targets = [int(m[1]) for row in rows if (m := re.fullmatch(r"获得(\d{4,5})分", row))]
        if total is not None and targets:
            reached_target = total >= min(targets)
            if (win and not reached_target) or (loss and reached_target):
                return Settlement("settlement_unconfirmed")
            if scores_match and "通关目标" in rows and not reached_target:
                loss = True
        if scores_match:
            failed_node = 1 if first < second else 2
        elif final:
            failed_node = None
    elif mode == "AS" and scores_match and "挑战结束" in rows and "击败2个首领" in rows:
        win |= min(first, second) >= 2000
        loss |= min(first, second) < 2000
        failed_node = 1 if first < 2000 else 2
    if win == loss or (win and not final):
        return Settlement("settlement_unconfirmed")
    scores = ()
    if mode in ("PF", "AS"):
        if final and scores_match:
            scores = (first, second)
        elif not final and first is not None and second is None and total in (None, first):
            scores = (first,)
        elif first is not None or second is not None:
            # A partial split cannot establish which boss fell or validate the total.
            conflict = True
        if mode == "AS" and scores and (max(scores) > 4000 or (min(scores) >= 2000) != win):
            conflict = True
    return Settlement("confirmed_win" if win else "confirmed_loss", None if win else failed_node,
                      scores, conflict)


def capture(camera, mode, node, failed):
    from module.ocr import ocr

    try:
        frame = camera.take_screenshot()[0]
        region = frame.resize((1920, 1080)).crop((450, 140, 1470, 846)).convert("RGB")
        result = ocr.recognize_multi_lines(np.asarray(region))
        lines = [text for _, (text, confidence) in result if confidence >= .88]
    except FATAL_GAME_ERRORS:
        raise
    except (OSError, RuntimeError, ValueError, TypeError, AttributeError, IndexError, cv2.error) as exc:
        log.warning(f"无法读取挑战结算：{type(exc).__name__}")
        return Settlement("execution_error")
    return parse(lines, mode=mode, node=node, failed=failed)
