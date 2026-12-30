"""采集编队建议属性与常规混沌回忆两波敌方弱点。复用角色面板七种属性图标，按纵向节点顺序返回。"""
from dataclasses import replace
from functools import lru_cache
import re
import time

import cv2
import numpy as np
from PIL import Image

from module.logger import log
from module.team_builder import Element, Mode
from module.team_builder.models import EnemyIntel
from utils import paths
from utils.pause import pause_ctl
from .basechallenge import BaseChallenge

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
        for size in (14, 15, 16, 17, 18):
            result.append((element, cv2.resize(icon, (size, size), interpolation=cv2.INTER_AREA)))
    return tuple(result)


def _boss_card(image, y):
    """常规末日首领头像底栏的图标仅约 16px，在原分辨率上逐卡匹配。"""
    strip = cv2.cvtColor(np.asarray(image.crop((852, y-20, 963, y+20))), cv2.COLOR_RGB2BGR)
    hits = []
    for element, icon in templates():
        scores = cv2.matchTemplate(strip, icon, cv2.TM_CCOEFF_NORMED)
        for row, col in zip(*np.nonzero((scores >= .64) & (scores == cv2.dilate(scores, None)))):
            hits.append((float(scores[row, col]), int(col)+len(icon)//2, int(row)+len(icon)//2, element))
    peaks = []
    for hit in sorted(hits, reverse=True):
        score, x, _, element = hit
        match = next((p for p in peaks if abs(p[1]-x) < 10), None)
        if match:
            if element != match[3] and match[0]-score < .05:
                return frozenset()
        elif score >= .69:
            peaks.append(hit)
    peaks.sort(key=lambda p: p[1])
    group = frozenset(p[3] for p in peaks)
    if (2 <= len(group) == len(peaks) <= 4
            and all(17 <= b[1]-a[1] <= 23 and abs(a[2]-b[2]) <= 3 for a, b in zip(peaks, peaks[1:]))):
        return group
    return frozenset()


def detect(frame, mode, count):
    """忽略左侧头像、底栏和页眉。只接受同列、等距且节点数吻合的图标组。"""
    if not isinstance(frame, Image.Image) or not frame.height:
        return ()
    image = frame.convert("RGB")
    if abs(image.width / image.height - 16 / 9) > 0.025:
        return ()
    if image.size != (1920, 1080):
        image = image.resize((1920, 1080))
    if mode == Mode.AS and count == 2:
        cards = tuple(_boss_card(image, y) for y in (418, 701))
        if any(cards):
            return cards
    area = (860, 510, 1490, 964) if count == 2 and mode != Mode.AS else (660, 170, 1810, 960)
    crop = cv2.cvtColor(np.asarray(image.crop(area)), cv2.COLOR_RGB2BGR)
    small = cv2.resize(crop, None, fx=.5, fy=.5, interpolation=cv2.INTER_AREA)
    hits = []
    icons = templates()
    if mode == Mode.AS:
        icons += tuple((key, cv2.resize(icon, (n, n), interpolation=cv2.INTER_AREA))
                       for key, icon in templates() if len(icon) == 18 for n in (11, 12, 13, 19, 20))
    for element, icon in icons:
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
        if not rows or y - rows[-1][0] > 4:
            rows.append((y, []))
        rows[-1][1].append((x, element))
    if mode == Mode.AS and count == 2:
        # 末日节点卡可能夹杂孤立图标。不能把两个节点间距很远的图标拼成一组。
        clusters = []
        for y, group in rows:
            group.sort()
            start = 0
            for end in range(1, len(group) + 1):
                if end == len(group) or group[end][0] - group[end-1][0] > 26:
                    if end - start >= 2:
                        clusters.append((y, group[start:end]))
                    start = end
        rows = clusters
    if len(rows) != count:
        return ()
    spacing = (10, 26) if mode == Mode.AS else (12, 22)
    left = []
    result = []
    for y, entries in rows:
        entries.sort()
        left.append(entries[0][0])
        group = frozenset(element for _, element in entries)
        if not 2 <= len(group) == len(entries) <= (4 if mode == Mode.AS and count == 2 else 3):
            return ()
        if any(not spacing[0] <= b[0] - a[0] <= spacing[1] for a, b in zip(entries, entries[1:])):
            return ()
        result.append(group)
    if mode == Mode.AS and count == 2 and rows[0][0] < 150 <= rows[1][0]:
        # 两张卡内的弱点组可能未左对齐，要求每卡唯一且均在节点面板内。
        if all(755 <= area[0] + x*2 <= 1769 and 203 <= area[1] + y*2 <= 747
               for y, entries in rows for x, _ in entries) and rows[1][0] - rows[0][0] >= 80:
            return tuple(result)
    if max(left) - min(left) > 12 or any(b[0] - a[0] < 32 for a, b in zip(rows, rows[1:])):
        return ()
    return tuple(result)


def read(auto, mode, count):
    try:
        previous = ()
        confirmed = [frozenset()] * count
        # 常规末日两张卡独立确认，其他布局仍要求连续两帧完整一致。
        for attempt in range(5):
            pause_ctl.checkpoint()
            if attempt:
                for _ in range(4):
                    time.sleep(.06)
                    pause_ctl.checkpoint()
            shot = auto.take_screenshot()
            current = detect(shot[0], mode, count) if shot else ()
            pause_ctl.checkpoint()
            if mode == Mode.AS and count == 2:
                for i, group in enumerate(current):
                    if group and previous and group == previous[i]:
                        confirmed[i] = group
                    elif group and group != confirmed[i]:
                        confirmed[i] = frozenset()
                if all(confirmed):
                    return tuple(confirmed)
            elif current and current == previous:
                log.info(f"{mode.value}建议属性来自连续两帧一致的节点图标")
                return current
            previous = current
    except (OSError, ValueError, cv2.error) as exc:
        log.warning(f"读取建议属性失败 code=weakness_read_error reason={type(exc).__name__} ocr_min=na frame_saved=False")
    log.warning("编队页建议属性未确认，缺失节点无法补齐时按不限弱点配队。")
    return tuple(confirmed)


def enemy_waves(frame):
    """敌方信息左栏。以重复的卡片间距与元素颜色排除等级文字、头像和右侧故事栏。"""
    if not isinstance(frame, Image.Image) or abs(frame.width / frame.height - 16/9) > .025:
        return ()
    image = frame.convert("RGB").resize((1920, 1080)).crop((48, 180, 875, 880))
    crop = cv2.cvtColor(np.asarray(image), cv2.COLOR_RGB2BGR)
    hsv = cv2.cvtColor(crop, cv2.COLOR_BGR2HSV)
    hits = []
    for element, icon in templates():
        if len(icon) not in (15, 17):
            continue
        size = 18 if len(icon) == 15 else 21
        icon = cv2.resize(icon, (size, size))
        colors = cv2.cvtColor(icon, cv2.COLOR_BGR2HSV)
        hue = np.median(colors[colors[:, :, 2] > 150, 0])
        scores = cv2.matchTemplate(crop, icon, cv2.TM_CCOEFF_NORMED)
        mask = (scores >= .42) & (scores == cv2.dilate(scores, np.ones((13, 13), np.uint8)))
        if mask.sum() > 500:
            return ()
        for y, x in zip(*np.nonzero(mask)):
            cx, cy = int(x) + size//2, int(y) + size//2
            block = hsv[cy-7:cy+7, cx-7:cx+7]
            pixels = block[block[:, :, 2] > 130]
            if len(pixels) < 35:
                continue
            h, s, _ = np.median(pixels, axis=0)
            if element == Element.Physical:
                if s > 50 or scores[y, x] < .59:
                    continue
            elif s < 85 or min(abs(h-hue), 180-abs(h-hue)) > 11:
                continue
            hits.append((float(scores[y, x]), cx, cy, element))
    peaks = []
    for entry in sorted(hits, reverse=True):
        _, x, y, _ = entry
        if not any(abs(x-a) < 12 and abs(y-b) < 12 for _, a, b, _ in peaks):
            peaks.append(entry)
    waves = []
    for _, left, y, element in sorted(peaks, key=lambda h: h[2]):
        if not 23 <= left <= 62 or any(abs(y-row) < 12 for row, _ in waves):
            continue
        cards = []
        for col in range(5):
            x = left + col * 162
            card = sorted((a, e) for _, a, b, e in peaks if abs(b-y) <= 7 and x-9 <= a <= x+58)
            if not card:
                # 已有后续卡片但中间缺失时，拒绝用前半行推断整波覆盖率。
                if any(abs(b-y) <= 7 and a >= x+153 for _, a, b, _ in peaks):
                    return ()
                break
            group = frozenset(e for a, e in card)
            if (abs(card[0][0]-x) > 9 or not 2 <= len(group) == len(card) <= 3
                    or any(not 18 <= b-a <= 29 for (a, _), (b, _) in zip(card, card[1:]))):
                return ()
            cards.append(group)
        if cards:
            waves.append((y, tuple(cards)))
    if len(waves) != 2 or not 105 <= waves[1][0] - waves[0][0] <= 145:
        return ()
    return tuple(cards for _, cards in waves)


def _coverage(waves):
    # 两波均出现且覆盖至少半数卡片，避免将小怪独有弱点推广到整间。
    common = set.intersection(*(set().union(*wave) for wave in waves))
    cards = [card for wave in waves for card in wave]
    return frozenset(e for e in common if sum(e in card for card in cards) * 2 >= len(cards))


def _ocr(frame, box, *, separator=""):
    """仅传递本次观测的数值摘要，不把识别原文写入日志。"""
    from module.ocr import ocr
    if not isinstance(frame, Image.Image) or not frame.height or abs(frame.width / frame.height - 16/9) > .025:
        return "", "ocr_min=na accepted=0 reason=invalid_frame"
    image = frame.resize((1920, 1080)).crop(box).convert("RGB")
    try:
        lines = ocr.recognize_multi_lines(np.asarray(image)) or []
        accepted = ["".join(t.split()) if confidence >= .88 else "" for _, (t, confidence) in lines]
        minimum = min((float(c) for _, (_, c) in lines), default=None)
        score = f"{minimum:.4f}" if minimum is not None else "na"
        return separator.join(accepted), f"ocr_min={score} accepted={sum(map(bool, accepted))} lines={len(lines)}"
    except (OSError, ValueError, cv2.error, RuntimeError) as exc:
        if isinstance(exc, RuntimeError) and type(exc) is not RuntimeError:
            raise
        return "", f"ocr_min=na accepted=0 reason={type(exc).__name__}"


def _text(frame, box, *, separator=""):
    text, summary = _ocr(frame, box, separator=separator)
    if text:
        log.info(f"code=enemy_ocr {summary}")
    else:
        log.warning(f"敌情文字未确认，保留可用的弱点信息 code=enemy_ocr_unconfirmed {summary} frame_saved=False")
    return text


def boss_name(title, waves):
    # 实拍中 OCR 会把魇读成魔。仅容许此别名，且必须由末波卡片的完整弱点交叉确认。
    if not waves:
        return ""
    name = title.replace("：", ":")
    if name in ("示死祸源:深魇蝗灾", "示死祸源:深魔蝗灾") and {"Physical", "Fire", "Wind"} in waves[-1]:
        return "深魇蝗灾"
    if name == "史瓦罗" and {"Fire", "Lightning", "Wind"} in waves[-1]:
        return name
    return ""


_BOOST = re.compile(
    r"(?:我方(?:全体目标|目标|角色)?(?:造成的)?|敌方(?:全体目标|目标|全体)?受到的?)"
    r"((?:(?:普攻|追加攻击|持续伤害|击破|终结技|欢愉)(?:伤害量?|特攻|效率)?提高(?:[0-9.]+[%％])?[，,、]?)+)"
)


def basic_boost(text):
    return any("普攻伤害" in match[1] for match in _BOOST.finditer(text))


def effects(text):
    """只接受我方造成或敌方承受的增益，包括同一句并列的第二项。"""
    boosts = "".join(match[1] for match in _BOOST.finditer(text))
    return tuple(key for key in ("追加攻击", "持续伤害", "击破", "终结技", "欢愉") if key in boosts)


def boss_brief(frame):
    text = _text(frame, (80, 84, 1840, 965))
    nodes = [i for i, keys in enumerate((("节点一", "节点—"), ("节点二",))) if any(k in text for k in keys)]
    if len(nodes) != 1:
        return None
    return nodes[0], text


def inspect_nodes(auto, encounters, hints):
    """共享全局增益，末日首领说明只在同节点使用。"""
    try:
        shot = auto.take_screenshot()
    except OSError:
        log.warning("无法补读编队页，沿用已确认的节点信息")
        shot = None
    frame = shot[0] if isinstance(shot, tuple) and shot else None
    pf = encounters[0].mode == Mode.PF
    shared = _text(frame, (612, 130, 1890, 434) if pf else (30, 140, 700, 940))
    result = []
    for i, e in enumerate(encounters):
        text = shared
        if not pf:
            card = _text(frame, (755, 203 + i*272, 1770, 475 + i*272))
            label = ("节点一", "节点—") if not i else ("节点二",)
            other = ("节点二",) if not i else ("节点一", "节点—")
            same = any(k in card for k in label) and not any(k in card for k in other)
            text = hints.get(i, "") + "。" + (card if same else "")
        buffs = text if pf else shared + "。" + text
        boosts = effects(buffs)
        if not pf and ("弱点击破后受到的伤害提高" in text or "弱点击破后受到伤害提高" in text):
            boosts += ("破韧易伤",)
        if not pf and "击败召唤物" in text and "削减" in text:
            boosts += ("清召唤物",)
        basic = basic_boost(buffs)
        log.info(f"{e.mode.value}第{i+1}间增益与机制：" + ("、".join(boosts + (("普攻",) if basic else ())) or "未确认，仅按玩法与可用弱点"))
        result.append(replace(e, intel=EnemyIntel(basic_boost=basic, effects=boosts)))
    return tuple(result)


def inspect_enemies(auto, check_owner, encounters):
    """只从常规混沌回忆编队页进入。识别不到入口不点击，返回失败禁止继续选人。"""
    title = (0, 0, .23, .15)
    team = (592/1920, 556/1080, 256/1920, 424/1080)
    marker = "./assets/images/forgottenhall/team1.png"
    check_owner()
    panel = auto.take_screenshot()
    text = _text(panel[0], (612, 170, 1890, 274)) if panel else ""
    boost = basic_boost(text)
    extra = effects(text)
    if extra:
        log.info("本层增益：" + "、".join(extra))
    if boost:
        log.info("本层增益：我方全体普攻伤害提高")
    result = [replace(e, intel=EnemyIntel(basic_boost=boost, effects=extra)) if boost or extra else e for e in encounters]
    for i, y in enumerate((722, 833)):
        check_owner()
        if not auto.find_element(marker, "image", .8, crop=team):
            raise RuntimeError("未确认混沌回忆编队页，停止读取敌方信息")
        crop = (.485, y/1080, .08, .079)
        paused = pause_ctl.paused_seconds
        button = auto.find_element("详情", "text", crop=crop, include=True)
        if not button:
            log.info(f"第{i+1}间未找到敌方详情入口，沿用编队页识别结果")
            continue
        check_owner()
        if not BaseChallenge.fresh_position(auto, button, crop, paused):
            continue
        auto.click_element_with_pos(button)
        if not auto.find_element("敌方信息", "text", crop=title, max_retries=4, retry_delay=.35, include=True):
            if auto.find_element(marker, "image", .8, crop=team):
                continue
            raise RuntimeError("无法确认敌方信息页，请返回编队页后重试")
        waves = ()
        boss = ""
        try:
            for _ in range(3):
                time.sleep(.18)
                shot = auto.take_screenshot()
                current = enemy_waves(shot[0]) if shot else ()
                if current and current == waves:
                    boss = boss_name(_text(shot[0], (80, 176, 750, 245)), waves)
                    break
                waves = current
            else:
                waves = ()
        except (ValueError, cv2.error, OSError):
            waves = ()
            log.warning("敌方卡片图标识别失败，保留原建议属性")
        check_owner()
        if auto.find_element("敌方信息", "text", crop=title, include=True):
            auto.press_key("esc")
        if (not auto.find_element(marker, "image", .8, crop=team, max_retries=5, retry_delay=.35)
                or auto.find_element("敌方信息", "text", crop=title, include=True)):
            raise RuntimeError("未能从敌方详情返回编队页，已停止选人")
        if not waves:
            log.info(f"第{i+1}间两波敌人未能稳定识别，保留原建议属性")
            continue
        for j, wave in enumerate(waves, 1):
            groups = ["、".join(LABELS[e] for e in sorted(card)) for card in wave]
            log.info(f"第{i+1}间第{j}波敌方弱点：" + " / ".join(groups))
        coverage = _coverage(waves)
        if boss:
            log.info(f"第{i+1}间首领已交叉确认：{boss}")
        else:
            log.info(f"第{i+1}间首领未确认，仅按逐波弱点计算敌情")
        elements = result[i].weaknesses
        if not elements and 2 <= len(coverage) <= 3:
            elements = coverage
            log.info(f"第{i+1}间使用两波共同弱点补足编队信息")
        result[i] = replace(result[i], weaknesses=elements, intel=EnemyIntel(waves, boss, boost, extra))
    return tuple(result)
