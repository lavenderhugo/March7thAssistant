"""Offline catalog. Only explicit loads perform I/O."""
import hashlib
import json
import math
import re
import unicodedata
from dataclasses import dataclass
from pathlib import Path as FilePath
from types import MappingProxyType as frozen
from typing import Mapping

from .models import CharacterSpec, Element, LightConeSpec, Mode, Path, Requirement, Role, StrategySpec, Tag

CONFIG = FilePath(__file__).resolve().parents[2] / "assets/config"
DIRECTORY = CONFIG / "team_builder"
GENERATED = ("characters", "light_cones", "source_manifest")
MANUAL = ("strategies", "effects")
PROFILES = {
    "crit_atk": ("atk", "crit_rate", "crit_dmg"),
    "crit_hp": ("hp", "crit_rate", "crit_dmg"),
    "break_atk": ("break_effect", "atk"),
    "break_spd": ("break_effect", "energy_regen"),
    "dot_atk_ehr": ("atk", "effect_hit_rate"),
    "debuff_ehr_spd": ("effect_hit_rate", "energy_regen"),
    "buff_spd": ("energy_regen",),
    "buff_atk": ("atk", "energy_regen"),
    "buff_cd_spd": ("crit_dmg", "energy_regen"),
    "sustain_hp": ("hp", "outgoing_healing", "energy_regen"),
    "sustain_def": ("def", "energy_regen"),
    "sustain_break": ("break_effect", "outgoing_healing", "energy_regen"),
}


def require(ok, context):
    if not ok:
        raise ValueError(f"Invalid catalog or input: {context}")


def unique_object(pairs):
    result = {}
    for key, value in pairs:
        require(key not in result, f"duplicate JSON key: {key}")
        result[key] = value
    return result


def read_json(path):
    path = FilePath(path)
    limit = 8 * 1024 * 1024
    require(path.is_file() and path.stat().st_size <= limit, path)
    with path.open("rb") as stream:
        data = stream.read(limit + 1)
    require(len(data) <= limit, path)
    return json.loads(data, object_pairs_hook=unique_object, parse_constant=reject_constant)


def reject_constant(value):
    raise ValueError(value)


def digest(value):
    raw = json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False)
    return hashlib.sha256(raw.encode()).hexdigest()


def normalize(name):
    return unicodedata.normalize("NFKC", name).strip().casefold().replace("•", "·").strip("「」")


def number(value, lo, hi):
    return type(value) in (float, int) and lo <= value <= hi and math.isfinite(value)


def choices(items, allowed, key):
    require(isinstance(items, list) and len(set(items)) == len(items) and set(items) <= set(allowed), key)
    return tuple(items)


def fields(row, names, key):
    require(isinstance(row, dict) and set(row) == set(names.split()), key)


def strategy(key, row, ids):
    fields(row, "roles tags stat_profile sp_delta mode_scores partners requirements eidolon_overrides", key)
    roles = choices(row["roles"], Role, key)
    tags = choices(row["tags"], Tag, key)
    profile = row["stat_profile"]
    scores = row["mode_scores"]
    require(roles and profile in PROFILES and number(row["sp_delta"], -5, 5), key)
    require(isinstance(scores, dict) and set(scores) == set(Mode)
            and all(number(v, 0, 100) for v in scores.values()), key)
    partners = choices(row["partners"], ids - {key}, key)
    requirements = []
    seen = set()
    require(isinstance(row["requirements"], list), key)
    for rule in row["requirements"]:
        fields(rule, "kind target count bonus penalty", key)
        kind, target, count = rule["kind"], rule["target"], rule["count"]
        require(kind in ("other_path_count", "tag_count") and (kind, target) not in seen, key)
        seen.add((kind, target))
        limit = 3 if kind == "other_path_count" else 4
        require(type(count) is int and 1 <= count <= limit and number(rule["bonus"], 0, 100)
                and number(rule["penalty"], -100, 0), key)
        trait = Path(target) if kind == "other_path_count" else Tag(target)
        requirements.append(Requirement(kind, trait, count, rule["bonus"], rule["penalty"]))
    overrides = {}
    require(isinstance(row["eidolon_overrides"], dict), key)
    for level, change in sorted(row["eidolon_overrides"].items()):
        require(len(level) == 1 and level in "123456" and isinstance(change, dict) and change
                and change.keys() <= {"count", "sp_delta"}, key)
        if "count" in change:
            require(len(requirements) == 1 and type(change["count"]) is int
                    and 1 <= change["count"] <= requirements[0].count, key)
        if "sp_delta" in change:
            require(number(change["sp_delta"], -5, 5), key)
        overrides[int(level)] = frozen(change)
    return StrategySpec(tuple(map(Role, roles)), tuple(map(Tag, tags)), profile, row["sp_delta"],
                        frozen(scores), partners, tuple(requirements), frozen(overrides))


@dataclass(frozen=True)
class Catalog:
    characters: Mapping[str, CharacterSpec]
    aliases: Mapping[str, CharacterSpec]
    cones: Mapping[str, LightConeSpec]
    synergies: tuple
    keywords: Mapping
    passives: Mapping
    version: str
    avatar_aliases: Mapping[str, str]

    def get_character_spec(self, name):
        return self.aliases.get(normalize(name))

    def get_avatar_id(self, name):
        return self.avatar_aliases.get(normalize(name))

    def get_light_cone_spec(self, name):
        if name.isdecimal():
            return next((item for item in self.cones.values() if item.id == name), None)
        return self.cones.get(normalize(name))


def parse_effects(data):
    fields(data, "synergies keywords passives cones", "effects")
    traits = set(Role) | set(Tag)
    rules = {}
    require(isinstance(data["synergies"], list) and data["synergies"], "synergies")
    for key in ("passives", "keywords", "cones"):
        require(isinstance(data[key], dict) and data[key], key)
    for rule in data["synergies"]:
        fields(rule, "left right bonus", "synergy")
        pair = frozenset((rule["left"], rule["right"]))
        require(len(pair) == 2 and pair <= traits and pair not in rules and number(rule["bonus"], 0, 100), rule)
        rules[pair] = (rule["left"], rule["right"], rule["bonus"])
    keywords = {}
    for word, targets in data["keywords"].items():
        require(word.strip() and targets, word)
        keywords[word] = choices(targets, traits | set(Element) | set(Path), word)
    passives = {}
    for name, effect in data["passives"].items():
        require(name.strip() and effect.keys() <= {"requires", "bonus"} and number(effect["bonus"], 0, 100)
                and ("requires" not in effect or effect["requires"] in traits), name)
        passives[name] = (effect.get("requires"), effect["bonus"])
    return tuple(rules.values()), frozen(keywords), frozen(passives)


def parse_catalog(data, names):
    facts, cones, manifest = (data[k] for k in GENERATED)
    fields(manifest, "schema_version source_version source_hash facts_hash", "manifest")
    require(type(manifest["schema_version"]) is int and manifest["schema_version"] == 1
            and re.fullmatch(r"\d+\.\d+\.\d+", manifest["source_version"])
            and re.fullmatch("[0-9a-f]{64}", manifest["source_hash"])
            and manifest["facts_hash"] == digest([facts, cones, names]), "manifest")
    require(facts and cones and facts.keys() == data["strategies"].keys(), "strategy coverage")
    characters, aliases, avatar_aliases = {}, {}, {}
    covered = set(facts)
    for key, row in facts.items():
        fields(row, "name element path rarity form_group skins", key)
        require(row["name"] == names[key] and type(row["rarity"]) is int and row["rarity"] in (4, 5)
                and row["form_group"] in facts, key)
        skins = choices(row["skins"], names.keys() - covered, key)
        covered.update(skins)
        spec = CharacterSpec(key, row["name"], Element(row["element"]), Path(row["path"]),
                             row["rarity"], row["form_group"], skins,
                             strategy(key, data["strategies"][key], facts.keys()))
        characters[key] = spec
        for alias in (key, *skins):
            for name in (alias, names[alias]):
                token = normalize(name)
                require(token and aliases.setdefault(token, spec) is spec, name)
                avatar_aliases[token] = alias
    require(covered == names.keys() and all(facts[s.form_group]["form_group"] == s.form_group
            for s in characters.values()), "form or skin coverage")
    rules, words, passives = parse_effects(data["effects"])
    mappings = data["effects"]["cones"]
    lookup = {}
    for uid, row in cones.items():
        fields(row, "name path rarity lookup_key", uid)
        name = row["name"]
        token = normalize(name)
        require(uid.isdecimal() and token and token == row["lookup_key"] and token not in lookup
                and type(row["rarity"]) is int and row["rarity"] in (3, 4, 5), uid)
        effects = ()
        if name in mappings:
            mapping = mappings[name]
            fields(mapping, "path passives", name)
            require(mapping["path"] == row["path"] and mapping["passives"], name)
            effects = choices(mapping["passives"], passives, name)
        lookup[token] = LightConeSpec(uid, name, Path(row["path"]), row["rarity"], token, effects)
    require(mappings.keys() <= {s.name for s in lookup.values()}, "unknown cone")
    require(set(passives) == {p for s in lookup.values() for p in s.passives}, "unused passive")
    return Catalog(frozen(characters), frozen(aliases), frozen(lookup), rules, words, passives,
                   digest(data), frozen(avatar_aliases))


def load_catalog(directory=None):
    if directory is None:
        try:
            from utils.paths import resource_dir
        except ImportError:
            directory = DIRECTORY
        else:
            directory = FilePath(resource_dir()) / "assets/config/team_builder"
    directory = FilePath(directory)
    data = {key: read_json(directory / f"{key}.json") for key in GENERATED + MANUAL}
    try:
        return parse_catalog(data, read_json(directory.parent / "character_names.json"))
    except (AttributeError, KeyError, TypeError) as exc:
        raise ValueError(f"Malformed catalog: {exc}") from exc


def catalog_version(catalog=None):
    return (catalog or load_catalog()).version


def get_character_spec(name, catalog=None):
    return (catalog or load_catalog()).get_character_spec(name)


def get_light_cone_spec(name, catalog=None):
    return (catalog or load_catalog()).get_light_cone_spec(name)
