"""Read two aligned rows of suggested elements on the regular team screen."""
from functools import lru_cache

import cv2
import numpy as np

from module.team_builder import Element, Mode
from utils import paths


@lru_cache(maxsize=1)
def _templates():
    folder = paths.resource_dir() / "assets/images/share/character_panel"
    templates = []
    for element in Element:
        raw = np.fromfile(folder / f"element_{element.lower()}.png", dtype=np.uint8)
        icon = cv2.imdecode(raw, cv2.IMREAD_COLOR)
        for size in range(14, 19):
            templates.append((element, cv2.resize(icon, (size, size), interpolation=cv2.INTER_AREA)))
    return templates


def _row(strip):
    hits = []
    for element, icon in _templates():
        scores = cv2.matchTemplate(strip, icon, cv2.TM_CCOEFF_NORMED)
        mask = (scores >= .64) & (scores == cv2.dilate(scores, None))
        if mask.sum() > 32:
            return frozenset()
        for y, x in zip(*np.nonzero(mask)):
            hits.append((float(scores[y, x]), int(x) + len(icon)//2, int(y) + len(icon)//2, element))
    peaks = []
    for score, x, y, element in sorted(hits, reverse=True):
        match = next((p for p in peaks if abs(x - p[1]) < 9 and abs(y - p[2]) < 9), None)
        if match:
            if match[3] != element and match[0] - score < .05:
                return frozenset()
        elif score >= .69:
            peaks.append((score, x, y, element))
    peaks.sort(key=lambda p: p[1])
    group = frozenset(p[3] for p in peaks)
    if (2 <= len(group) == len(peaks) <= 4
            and all(12 <= b[1] - a[1] <= 23 and abs(a[2] - b[2]) <= 4 for a, b in zip(peaks, peaks[1:]))):
        return group
    return frozenset()


def detect(frame, mode):
    if not frame or abs(frame.width / frame.height - 16 / 9) > .025:
        return ()
    image = cv2.cvtColor(np.asarray(frame.convert("RGB").resize((1920, 1080))), cv2.COLOR_RGB2BGR)
    if mode == Mode.AS:
        return tuple(_row(image[y-20:y+20, 852:963]) for y in (418, 701))
    area = cv2.resize(image[510:964, 860:1490], None, fx=.5, fy=.5, interpolation=cv2.INTER_AREA)
    return tuple(_row(strip) for strip in np.array_split(area, 2))
