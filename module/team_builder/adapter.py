"""Read both compact candidate totals and full character_export panels."""
import re

from .catalog import normalize, number, read_json, require
from .models import PATHS_ZH, RosterEntry, RosterExport

LABELS = {
    "hp": "生命值", "atk": "攻击力", "def": "防御力", "spd": "速度",
    "crit_rate": "暴击率", "crit_dmg": "暴击伤害", "break_effect": "击破特攻",
    "effect_hit_rate": "效果命中", "energy_regen": "能量恢复效率", "outgoing_healing": "治疗量加成",
}
CONE_WARNING = re.compile(r"光[锥錐]|\b(?:light[_ -])?cone\b", re.IGNORECASE)
TRAILBLAZER_GENDERS = {"male": "Caelum", "caelum": "Caelum", "穹": "Caelum",
                       "female": "Stelle", "stelle": "Stelle", "星": "Stelle"}


class _UnresolvedTrailblazer(ValueError):
    pass


def panel(row):
    totals = row.get("totals") or {}
    stats = row.get("stats") or {}
    for key, label in LABELS.items():
        section = "base" if key in ("hp", "atk", "def", "spd") else "advanced"
        value = stats.get(section, {}).get(key)
        if isinstance(value, dict):
            value = value.get("total")
        value = totals.get(label, value)
        if number(value, 0, 50000):
            yield key, value


def integer(value, low, high):
    require(type(value) is int and low <= value <= high, "roster number")
    return value


def _trailblazer_form(row, catalog, name, path, existing_avatar_ids):
    forms = {spec.id: (gender, spec) for gender in ("Caelum", "Stelle")
             for spec in catalog.characters.values() if spec.id.startswith(gender)}
    matching_forms = {gender: spec for gender, spec in forms.values() if spec.path == path}
    if not matching_forms:
        return None
    explicit_form = forms.get(catalog.get_avatar_id(name))
    hint = row.get("trailblazer_gender")
    require(hint is None or isinstance(hint, str), "trailblazer_gender")
    gender = TRAILBLAZER_GENDERS.get(normalize(name)) or TRAILBLAZER_GENDERS.get(normalize(hint or ""))
    if explicit_form:
        gender = explicit_form[0]
    if gender is None:
        existing = [forms[key] for key in existing_avatar_ids if key in forms]
        genders = {gender for gender, spec in existing if spec.path == path} or {
            gender for gender, _ in existing}
        if len(genders) != 1:
            raise _UnresolvedTrailblazer
        gender, = genders
    return matching_forms.get(gender)


def parse_entry(row, catalog, existing_avatar_ids=()):
    name = row.get("name", "").strip()
    require(type(row.get("is_trailblazer", False)) is bool, "is_trailblazer")
    path = PATHS_ZH.get(row.get("path"), row.get("path"))
    spec = catalog.get_character_spec(name)
    hero = row.get("is_trailblazer") is True or name == "开拓者"
    if hero:
        spec = _trailblazer_form(row, catalog, name, path, existing_avatar_ids)
    elif path and not spec:
        spec = next((s for s in catalog.characters.values()
                     if s.path == path and s.name.startswith(name + "（")), None)
    if not spec or (path and spec.path != path):
        return None
    avatar_id = catalog.get_avatar_id(name)
    if avatar_id not in spec.skins:
        existing_skins = set(spec.skins).intersection(existing_avatar_ids)
        avatar_id = next(iter(existing_skins)) if len(existing_skins) == 1 else spec.id

    level = integer(row["level"], 1, 80)
    integer(row.get("max_level", 80), level, 80)
    ratios = []
    for skill in row.get("skills", []):
        cap = skill.get("max_level")
        if cap is None:
            cap = 6 if skill.get("type") == "普攻" else 10
        ratios.append(min(1, integer(skill["level"], 1, 20) / integer(cap, 1, 20)))
    cone = row.get("light_cone")
    require(cone is None or isinstance(cone, dict), "light_cone")
    # A full export records None on the verified unequipped screen. Candidate
    # scans may also have None after a skipped read and carry a separate flag.
    full_empty = "relics" in row and "light_cone" in row and cone is None and not any(
        isinstance(warning, str) and CONE_WARNING.search(warning) for warning in row.get("warnings") or ()
    )
    cone = cone or {}
    empty = full_empty or row.get("cone_empty") is True or cone.get("equipped") is False
    title = cone.get("name", "").strip()
    require(not (empty and title), "conflicting cone")
    item = catalog.get_light_cone_spec(title)
    reported = PATHS_ZH.get(cone.get("path"), cone.get("path"))
    if item and reported and item.path != reported:
        item = None
    cone_level = cone.get("level")
    return RosterEntry(
        spec, level, sum(ratios) / len(ratios) if ratios else .8,
        integer(row.get("eidolon", 0), 0, 6), tuple(panel(row)), item, empty,
        None if cone_level is None else integer(cone_level, 1, 80),
        integer(cone.get("superimposition", 1), 1, 5), title, avatar_id=avatar_id,
    )


def _parse_roster_export(data, catalog, existing_avatar_ids=()) -> RosterExport:
    require(isinstance(data, dict) and type(data.get("schema_version")) is int
            and data["schema_version"] == 1 and isinstance(data.get("characters"), list), "snapshot")
    complete = data.get("complete", True)
    failed = data.get("failed", [])
    require(type(complete) is bool and isinstance(failed, list), "export status")
    entries = {}
    skipped = []
    unresolved_trailblazer = False
    for row in data["characters"]:
        try:
            entry = parse_entry(row, catalog, existing_avatar_ids)
        except _UnresolvedTrailblazer:
            unresolved_trailblazer = True
            entry = None
        except (KeyError, TypeError, AttributeError, ValueError):
            entry = None
        if entry is None or entry.id in entries:
            skipped.append(row.get("name") if isinstance(row, dict) else None)
            continue
        entries[entry.id] = entry
    return RosterExport(tuple(entries.values()), tuple(skipped), complete, len(failed), unresolved_trailblazer)


def parse_roster(data, catalog, *, skipped=None) -> list[RosterEntry]:
    export = _parse_roster_export(data, catalog)
    if skipped is not None:
        skipped.extend(export.skipped)
    return list(export.entries)


def load_roster_export(path, catalog, *, existing_avatar_ids=()) -> RosterExport:
    return _parse_roster_export(read_json(path), catalog, existing_avatar_ids)
