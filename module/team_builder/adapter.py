from dataclasses import dataclass, field
import logging
from pathlib import Path
import re

from .catalog import CONE_PASSIVES, INPUT_ERRORS, SKINS, load_catalog, read_json
from .models import PATHS_ZH, Path as GamePath, Role, RosterEntry, Tag

PREFIX = {"MOC": "forgottenhall", "PF": "purefiction", "AS": "apocalyptic"}


class UnsupportedCharacter(ValueError):
    """结构有效但本版没有资料，不参与推荐。"""


def _durability(row):
    """同级承伤余量的弱信号。缺值或异常值不计，避免把防御当治疗量。"""
    totals = row.get("totals")
    stats = row.get("stats")
    base = stats.get("base") if isinstance(stats, dict) else None
    values = []
    for key, label in (("hp", "生命值"), ("def", "防御力")):
        item = base.get(key) if isinstance(base, dict) else None
        value = item.get("total") if isinstance(item, dict) else None
        if isinstance(totals, dict):
            value = totals.get(label, value)
        if type(value) not in (int, float) or not 100 <= value <= 20000:
            return None
        values.append(value)
    hp, defense = values
    return max(-5., min(5., (hp * (1 + defense / 1200) - 8000) / 1000))


_ELEMENT_LABELS = {
    "physical": "物理", "fire": "火", "ice": "冰", "lightning": "雷",
    "wind": "风", "quantum": "量子", "imaginary": "虚数",
}


def _panel(row, spec):
    """百分点制。只记当前定位需要补读的字段，缺测不参与加减分。"""
    totals, stats = row.get("totals"), row.get("stats")
    missing = []

    def read(label, key, upper, group="base"):
        section = stats.get(group) if isinstance(stats, dict) else None
        value = section.get(key) if isinstance(section, dict) else None
        if isinstance(value, dict):
            value = value.get("total")
        if isinstance(totals, dict):
            value = totals.get(label, value)
        if type(value) in (int, float) and 0 <= value <= upper and (value or group != "base"):
            return value
        if group != "base" and key not in ("crit_rate", "crit_dmg"):
            missing.append(key)
        return None

    def adjust(label, key, center, span, weight, upper, group="base"):
        value = read(label, key, upper, group)
        return 0. if value is None else weight * max(-1., min(1., (value - center) / span))

    speed = read("速度", "spd", 300)
    score = max(-3., min(3., (speed - 125) / 10)) if speed else 0.
    dot = Tag.DOT_DPS in spec.tags or Tag.DOT_DETONATOR in spec.tags
    output = Role.HYPERCARRY_DPS in spec.roles or Role.SUB_DPS in spec.roles
    sustain = Role.SUSTAIN in spec.roles
    if Role.DEBUFFER in spec.roles or dot:
        score += adjust("效果命中", "effect_hit_rate", 100 if spec.id in ("Jiaoqiu", "BlackSwan") else 60,
                        75, 9, 300, "advanced")
    if spec.primary_break or Tag.BREAK_SUPPORT in spec.tags or Tag.SUPER_BREAK_ENABLER in spec.tags:
        score += adjust("击破特攻", "break_effect", 170 if spec.primary_break else 120, 100, 10, 600, "advanced")
    if spec.id in ("Blade", "Mydei", "Castorice", "Evernight"):
        score += adjust("生命值", "hp", 5500, 3000, 10, 20000)
    elif dot or (output and (not spec.primary_break or spec.id in ("Firefly", "Rappa"))):
        score += adjust("攻击力", "atk", 2600, 1000, 6 if dot else 3, 10000)
    if output and not dot and not spec.primary_break:
        score += adjust("暴击率", "crit_rate", 60, 35, 8, 150, "advanced")
        score += adjust("暴击伤害", "crit_dmg", 120, 70, 8, 500, "advanced")
    if (output or dot) and not spec.primary_break:
        element = spec.element.lower()
        score += adjust(_ELEMENT_LABELS[element] + "属性伤害提高", element + "_dmg", 0, 50, 3, 400, "damage")
    if not output:
        score += adjust("能量恢复效率", "energy_regen", 110, 15, 3, 200, "advanced")
        if spec.id in ("Robin", "Tingyun", "Luocha", "Lingsha", "Cerydra", "DanHengPermansorTerrae"):
            score += adjust("攻击力", "atk", 2600, 1000, 4, 10000)
        elif spec.id in ("Bronya", "Sparkle", "Sunday"):
            score += adjust("暴击伤害", "crit_dmg", 150, 70, 4, 500, "advanced")
        elif (sustain and spec.path == GamePath.Preservation and spec.id != "FuXuan") or spec.id == "Pearl":
            score += adjust("防御力", "def", 2600, 1400, 4, 8000)
        elif sustain or Role.BUFFER in spec.roles:
            score += adjust("生命值", "hp", 4000, 2500, 3, 20000)
        if spec.path == GamePath.Abundance or spec.id == "Hyacine":
            score += adjust("治疗量加成", "outgoing_healing", 20, 25, 4, 200, "advanced")
    return score, speed or 0., tuple(missing)


def valid_cone_details(cone):
    level, rank = cone.get("level"), cone.get("superimposition")
    return (type(level) is int and 1 <= level <= 80
            and type(rank) is int and 1 <= rank <= 5)


def _cone_quality(cone, spec):
    if not cone:
        return .8
    if not valid_cone_details(cone):
        return .9
    path = cone.get("path")
    quality = .3 + .7 * cone["level"] / 80
    if isinstance(path, str):
        actual = PATHS_ZH.get(path, path)
        if actual in GamePath and actual != spec.path:
            return quality * .55
    return quality * (1 + .02 * (cone["superimposition"] - 1))


def _entry(row, catalog, gender):
    name = row.get("name", "")
    path = row.get("path", "")
    hero = row.get("is_trailblazer", False)
    if type(hero) is not bool or not isinstance(name, str) or not isinstance(path, str):
        raise ValueError("角色标识格式错误")
    avatar = catalog.identify(name, path, hero, gender)
    spec = catalog.specs.get(SKINS.get(avatar, avatar))
    level, eidolon = row["level"], row.get("eidolon", 0)
    if type(level) is not int or not 1 <= level <= 80 or type(eidolon) is not int or not 0 <= eidolon <= 6:
        raise ValueError("等级或星魂无效")
    maximum = row.get("max_level", 80)
    skills = row.get("skills", [])
    if type(maximum) is not int or not level <= maximum <= 80 or not isinstance(skills, list):
        raise ValueError("等级上限或行迹格式无效")
    # 旧导入可能只有未命名技能，不能据此丢弃唯一可确认的普攻。
    skip_basic = spec and spec.optional_basic and any(
        skill.get("type") in ("战技", "终结技", "天赋", "忆灵技", "忆灵天赋", "欢愉技") for skill in skills
    )
    ratios = []
    for skill in skills:
        cap = skill.get("max_level")
        if cap is None:
            cap = 6 if skill.get("type") == "普攻" else 10
        value = skill["level"]
        if type(cap) is not int or type(value) is not int or not 1 <= value <= 20 or not 1 <= cap <= 20:
            raise ValueError("行迹等级无效")
        # 完整导入和候选精读共用分母，仍校验被省略的普攻字段。
        if not (skip_basic and skill.get("type") == "普攻"):
            ratios.append(min(1, value / cap))
    cone = row.get("light_cone")
    if cone is not None and not isinstance(cone, dict):
        raise ValueError("光锥格式错误")
    if cone and cone.get("equipped") is False:
        cone = None
    if not avatar and not hero and name.strip() and path in PATHS_ZH and name.strip() != "三月七":
        raise UnsupportedCharacter
    if not spec or (path and PATHS_ZH.get(path) != spec.path):
        raise ValueError("未知角色或命途不匹配")
    passive = ""
    unknown_details = bool(cone) and not valid_cone_details(cone)
    if cone and not unknown_details:
        name, cone_path = cone.get("name"), cone.get("path")
        known = CONE_PASSIVES.get(name) if isinstance(name, str) else None
        if (known and known[0] == spec.path and (cone_path is None or
                isinstance(cone_path, str) and PATHS_ZH.get(cone_path, cone_path) == spec.path)):
            passive = known[1]
    durability = _durability(row)
    panel, speed, missing = _panel(row, spec)
    return RosterEntry(spec, level, sum(ratios) / len(ratios) if ratios else .8,
                       eidolon, _cone_quality(cone, spec), avatar, durability or 0.,
                       "light_cone" in row and not cone,
                       "light_cone" in row and not cone and row.get("cone_empty") is True, panel,
                       passive, durability is not None, speed, missing, unknown_details)


@dataclass
class RosterReport:
    entries: list[RosterEntry] = field(default_factory=list)
    exported_at: str = ""
    complete: bool = False
    failed: list = field(default_factory=list)
    warning_count: int = 0
    skipped_count: int = 0
    account_claim: str = ""
    account_uid_masked: str = ""
    has_newer_partial: bool = False
    error: str = ""
    unsupported_count: int = 0
    candidates: bool = False

    @property
    def invalid_count(self):
        return self.skipped_count - self.unsupported_count


def roster_ownership(report, uid, *, game_path=""):
    from module.accounts.layers import claim_matches, parse_shared_state_claim

    if not uid or not parse_shared_state_claim(report.account_claim):
        return "unknown"
    try:
        return "matched" if claim_matches(report.account_claim, uid, game_path=game_path) else "mismatch"
    except Exception:
        return "unknown"


def load_roster_report(path, catalog=None, *, gender=None, partial_path=None):
    report = RosterReport()
    catalog = catalog or load_catalog()
    if not catalog:
        report.error = "角色资料加载失败，请检查安装文件。"
        return report
    try:
        path = Path(path)
        if not path.is_file():
            report.error = "未找到角色导出，请先导出角色。"
            return report
        if path.stat().st_size > 8_388_608:
            report.error = "角色文件超过 8 MiB，请重新导出。"
            return report
        data = read_json(path)
        partial = Path(partial_path) if partial_path is not None else path.with_suffix(".partial.json")
        report.has_newer_partial = partial.is_file() and partial.stat().st_mtime_ns > path.stat().st_mtime_ns
    except INPUT_ERRORS:
        report.error = "角色文件已损坏或无法读取，请重新导出。"
        return report
    return parse_roster(data, catalog, gender=gender, newer_partial=report.has_newer_partial)


def parse_roster(data, catalog, *, gender=None, newer_partial=False):
    report = RosterReport(has_newer_partial=newer_partial)
    if (not isinstance(data, dict) or type(data.get("schema_version")) is not int
            or data["schema_version"] != 1 or not isinstance(data.get("characters"), list)):
        report.error = "不支持的角色导出格式，请重新导出。"
        return report
    stamp = data.get("exported_at")
    if isinstance(stamp, str):
        report.exported_at = stamp[:40]
    report.candidates = data.get("scan_mode") == "candidates"
    report.complete = data.get("complete") is True and not report.candidates
    failed = data.get("failed", [])
    if isinstance(failed, list):
        report.failed = list(failed)
    else:
        report.complete = False
    claim, masked = data.get("account_claim"), data.get("account_uid_masked")
    if isinstance(claim, str) and re.fullmatch(r"[0-9a-f]{16}:(cn|global):[0-9a-f]{32}", claim):
        report.account_claim = claim
    if isinstance(masked, str) and re.fullmatch(r"[0-9]•••(?:[0-9]{3})?", masked):
        report.account_uid_masked = masked
    if data.get("complete") is False and not report.candidates:
        logging.warning("导出未完成，仅使用已读取角色")
    entries = {}
    unsupported = set()
    for index, row in enumerate(data["characters"], 1):
        if isinstance(row, dict) and row.get("warnings"):
            report.warning_count += 1
        try:
            entry = _entry(row, catalog, gender)
            if entry.id in entries:
                report.skipped_count += 1
            if entry.cone_details_unknown and not row.get("warnings"):
                report.warning_count += 1
            entries.setdefault(entry.id, entry)
        except UnsupportedCharacter:
            if data.get("scan_mode") in ("smart", "candidates") and row["level"] == 80:
                report.complete = False
                if not row.get("warnings"):
                    report.warning_count += 1
                report.failed.append(dict(name=row["name"], path=row["path"], level=80, reason="identity",
                                          warnings=["满级角色身份未确认，请补扫核对姓名和命途。"]))
            unsupported.add((row["name"].strip().casefold(), row["path"]))
            report.unsupported_count = len(unsupported)
            report.skipped_count += 1
        except INPUT_ERRORS as error:
            report.skipped_count += 1
            logging.warning("跳过第 %d 条角色记录：%s", index, error)
    report.entries = list(entries.values())
    return report


def load_roster(path, catalog=None, *, gender=None):
    report = load_roster_report(path, catalog, gender=gender)
    if report.error:
        logging.warning("无法读取角色导出：%s", report.error)
    return report.entries


def challenge_config(result, mode, catalog=None):
    catalog = catalog or load_catalog()
    if not catalog:
        return {}
    try:
        if len(result.teams) not in (2, 3):
            raise ValueError("需要两队或三队")
        config, used = {}, set()
        for index, team in enumerate(result.teams, 1):
            if not 1 <= len(team.members) <= 4:
                raise ValueError("队伍人数无效")
            members = []
            starter = False
            for entry in team.members:
                key = entry.avatar_id or entry.id
                spec = catalog.specs[entry.id]
                if SKINS.get(key, key) != spec.id or spec.exclusivity_group in used:
                    raise ValueError("角色重复、形态冲突或头像错误")
                used.add(spec.exclusivity_group)
                count = spec.default_technique_count
                if count == -1:
                    count = 0 if starter else -1
                    starter = True
                members.append([key, count])
            config[f"{PREFIX[mode]}_team{index}"] = members
        return config
    except INPUT_ERRORS as error:
        logging.warning("无法生成挑战队伍：%s", error)
        return {}
