import logging

from .catalog import INPUT_ERRORS, SKINS, load_catalog, read_json
from .models import PATHS_ZH, RosterEntry

PREFIX = {"MOC": "forgottenhall", "PF": "purefiction", "AS": "apocalyptic"}


def _entry(row, catalog, gender):
    name = row.get("name", "")
    path = row.get("path", "")
    hero = row.get("is_trailblazer", False)
    if type(hero) is not bool or not isinstance(name, str) or not isinstance(path, str):
        raise ValueError("角色标识格式错误")
    avatar = catalog.identify(name, path, hero, gender)
    spec = catalog.specs.get(SKINS.get(avatar, avatar))
    if not spec or (path and PATHS_ZH.get(path) != spec.path):
        raise ValueError("未知角色或命途不匹配")
    level, eidolon = row["level"], row.get("eidolon", 0)
    if type(level) is not int or not 1 <= level <= 80 or type(eidolon) is not int or not 0 <= eidolon <= 6:
        raise ValueError("等级或星魂无效")
    maximum = row.get("max_level", 80)
    skills = row.get("skills", [])
    if type(maximum) is not int or not level <= maximum <= 80 or not isinstance(skills, list):
        raise ValueError("等级上限或行迹格式无效")
    ratios = []
    for skill in skills:
        cap = skill.get("max_level")
        if cap is None:
            cap = 6 if skill.get("type") == "普攻" else 10
        value = skill["level"]
        if type(cap) is not int or type(value) is not int or not 1 <= value <= 20 or not 1 <= cap <= 20:
            raise ValueError("行迹等级无效")
        ratios.append(min(1, value / cap))
    cone = row.get("light_cone")
    if cone is not None and not isinstance(cone, dict):
        raise ValueError("光锥格式错误")
    return RosterEntry(spec, level, sum(ratios) / len(ratios) if ratios else .8,
                       eidolon, 1 if cone else .8, avatar)


def load_roster(path, catalog=None, *, gender=None):
    catalog = catalog or load_catalog()
    if not catalog:
        return []
    try:
        data = read_json(path)
        if type(data["schema_version"]) is not int or data["schema_version"] != 1 or not isinstance(data["characters"], list):
            raise ValueError("不支持的角色导出格式")
        if data.get("complete") is False:
            logging.warning("导出未完成，仅使用已读取角色")
    except INPUT_ERRORS as error:
        logging.warning("无法读取角色导出：%s", error)
        return []
    entries = {}
    for index, row in enumerate(data["characters"], 1):
        try:
            entry = _entry(row, catalog, gender)
            entries.setdefault(entry.id, entry)
        except INPUT_ERRORS as error:
            logging.warning("跳过第 %d 条角色记录：%s", index, error)
    return list(entries.values())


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
