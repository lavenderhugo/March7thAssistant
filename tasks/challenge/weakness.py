"""只读编队页的建议属性。复用角色面板七种属性图标，按纵向节点顺序返回。"""
from functools import lru_cache
import time

import cv2
import numpy as np
from PIL import Image

from module.logger import log
from module.team_builder import Element, Mode
from utils import paths

LABELS = dict(zip(Element, ("物理", "火", "冰", "雷", "风", "量子", "虚数"), strict=True))


@lru_cache(maxsize=1)
def templates():
    folder = paths.resource_dir() / "assets/images/share/character_panel"
    result = []
    for element in Element:
        raw = np.fromfile(folder / f"element_{element.lower()}.png", dtype=np.uint8)
        icon = cv2.imdecode(raw, cv2.IMREAD_COLOR)
        if icon is None:
            raise ValueError("属性图标损坏")
        for size in (15, 17):
            result.append((element, cv2.resize(icon, (size, size), interpolation=cv2.INTER_AREA)))
    return result


def detect(frame, mode, count):
    """忽略左侧头像、底栏和页眉。只接受同列、等距且节点数吻合的图标组。"""
    if not isinstance(frame, Image.Image) or not frame.height:
        return ()
    image = frame.convert("RGB")
    if abs(image.width / image.height - 16 / 9) > 0.025:
        return ()
    if image.size != (1920, 1080):
        image = image.resize((1920, 1080))
    area = (860, 550, 1490, 964) if count == 2 and mode != Mode.AS else (660, 170, 1810, 960)
    crop = cv2.cvtColor(np.asarray(image.crop(area)), cv2.COLOR_RGB2BGR)
    small = cv2.resize(crop, None, fx=.5, fy=.5, interpolation=cv2.INTER_AREA)
    hits = []
    for element, icon in templates():
        scores = cv2.matchTemplate(small, icon, cv2.TM_CCOEFF_NORMED)
        mask = (scores >= .64) & (scores == cv2.dilate(scores, np.ones((5, 5), np.uint8)))
        if mask.sum() > 32:
            return ()
        for y, x in zip(*np.nonzero(mask)):
            hits.append((float(scores[y, x]), int(x) + len(icon)//2, int(y) + len(icon)//2, element))
    peaks = []
    for score, x, y, element in sorted(hits, reverse=True):
        match = next((p for p in peaks if abs(x-p[1]) < 9 and abs(y-p[2]) < 9), None)
        if match:
            if element != match[3] and match[0] - score < .05:
                return ()
        elif score >= .69:
            peaks.append((score, x, y, element))
    rows = []
    for _, x, y, element in sorted(peaks, key=lambda p: (p[2], p[1])):
        if not rows or y - rows[-1][0] > 3:
            rows.append((y, []))
        rows[-1][1].append((x, element))
    if len(rows) != count:
        return ()
    left = []
    result = []
    for y, entries in rows:
        entries.sort()
        left.append(entries[0][0])
        group = frozenset(element for _, element in entries)
        if not 2 <= len(group) == len(entries) <= 3:
            return ()
        if any(not 12 <= b[0] - a[0] <= 22 for a, b in zip(entries, entries[1:])):
            return ()
        result.append(group)
    if max(left) - min(left) > 12 or any(b[0] - a[0] < 32 for a, b in zip(rows, rows[1:])):
        return ()
    return tuple(result)


def read(auto, mode, count):
    try:
        first = detect(auto.take_screenshot()[0], mode, count)
        if first:
            time.sleep(.12)
            if first == detect(auto.take_screenshot()[0], mode, count):
                return first
    except (OSError, ValueError, cv2.error) as exc:
        log.warning(f"读取建议属性失败：{exc}")
    log.warning("未能稳定确认各节点建议属性，本关按不限弱点配队。")
    return (frozenset(),) * count
