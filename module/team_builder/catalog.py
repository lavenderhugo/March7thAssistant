"""离线角色表。配置键、展示名和皮肤名共用同一索引。"""
import json
import logging
import math
from pathlib import Path as FilePath

from utils.paths import resource_dir

from .models import PATHS_ZH, CharacterSpec, Element, Mode, Path, Role, Tag

ASSETS = resource_dir() / "assets"
CATALOG = ASSETS / "config/team_builder_catalog.json"
NAMES = ASSETS / "config/character_names.json"
PORTRAITS = ASSETS / "images/share/character"
SKINS = {
    "FireflySpringMissive": "Firefly",
    "RuanMeiPlumblossomLetter": "RuanMei",
    "March7thNascentSpring": "March7th",
    "CastoriceGossamerFlutter": "Castorice",
    "HyacineWarmCottonSkies": "Hyacine",
    "SparxieCandyCoatedWaves": "Sparxie",
    "EvanesciaLunarBlossoming": "Evanescia",
    "RobinSummeretto": "Robin",
    "AventurineWaveflair": "Aventurine",
    "AeonAhaStarLotto": "AeonAha",
}


def read_json(path):
    path = FilePath(path)
    if not path.is_file():
        raise ValueError(f"文件不存在或不是普通文件：{path}")
    with path.open("rb") as stream:
        raw = stream.read(8_388_609)
    if len(raw) > 8_388_608:
        raise ValueError("JSON 超过 8 MiB")
    return json.loads(raw)


def normalize(name):
    return name.strip().replace("•", "·").casefold()


def group(key):
    if key.startswith(("Caelum", "Stelle")):
        return "trailblazer"
    return "march7th" if key.startswith("March7th") else key


def number(value):
    return type(value) in (int, float) and math.isfinite(value)


def parse_spec(key, data, names):
    for field in ("roles", "tags", "aliases", "synergy_partners"):
        values = data[field]
        if (not isinstance(values, list) or not all(isinstance(v, str) for v in values)
                or len(set(values)) != len(values)):
            raise ValueError(f"{key} 的 {field} 格式错误")
    if "manual_facts" in data:
        if data["manual_facts"] is not True:
            raise ValueError(f"{key} 手工资料标记无效")
        data = {k: v for k, v in data.items() if k != "manual_facts"}
    scores = data["mode_scores"]
    technique = data["default_technique_count"]
    if (not data["roles"] or not number(data["sp_delta"])
            or type(technique) is not int or technique not in (-1, 0, 1, 2)
            or not isinstance(scores, dict) or not set(scores) <= set(Mode)
            or not all(number(v) and 0 <= v <= 100 for v in scores.values())
            or type(data["rarity"]) is not int or data["rarity"] not in (4, 5)
            or data["name_zh"] != names[key] or not isinstance(data["name_en"], str)
            or not data["name_en"].strip() or data["exclusivity_group"] != group(key)
            or set(data["aliases"]) != {k for k, base in SKINS.items() if base == key}
            or not set(data["synergy_partners"]) <= names.keys() - SKINS.keys() - {key}):
        raise ValueError(f"{key} 的角色资料或策略无效")
    return CharacterSpec(id=key, **{
        **data, "element": Element(data["element"]), "path": Path(data["path"]),
        "roles": tuple(map(Role, data["roles"])), "tags": tuple(map(Tag, data["tags"])),
        "aliases": tuple(data["aliases"]), "synergy_partners": tuple(data["synergy_partners"]),
    })


class Catalog:
    def __init__(self, records, names, *, require_portraits=True):
        expected = names.keys() - SKINS.keys()
        if records.keys() != expected or not SKINS.keys() <= names.keys():
            raise ValueError(f"角色 ID 不匹配：{expected ^ records.keys()}")
        portraits = {p.stem for p in PORTRAITS.glob("*.png") if p.is_file()}
        if require_portraits and names.keys() != portraits:
            raise ValueError(f"头像与角色表不匹配：{names.keys() ^ portraits}")
        self.specs = {k: parse_spec(k, v, names) for k, v in records.items()}
        self.index = {}
        for key, spec in self.specs.items():
            for avatar in (key, *spec.aliases):
                for name in (avatar, names[avatar]):
                    self._register(name, avatar)
            if group(key) == key:
                self._register(spec.name_en, key)

    def _register(self, name, avatar):
        token = normalize(name)
        if not token or self.index.setdefault(token, avatar) != avatar:
            raise ValueError(f"角色名为空或重名：{avatar}")

    def identify(self, name, path="", trailblazer=False, gender=None):
        if trailblazer:
            prefix = gender if gender is not None else ("Caelum" if name.strip() == "穹" else "Stelle")
            if prefix not in ("Caelum", "Stelle"):
                return None
            target = PATHS_ZH.get(path, path)
            return next((k for k, s in self.specs.items()
                         if k.startswith(prefix) and s.path == target), None)
        if normalize(name) in ("三月七", "march 7th"):
            return {"存护": "March7th", "巡猎": "March7thImaginary"}.get(path)
        return self.index.get(normalize(name))

    def resolve(self, name, **kwargs):
        key = self.identify(name, **kwargs)
        return self.specs.get(SKINS.get(key, key))


INPUT_ERRORS = (OSError, ValueError, TypeError, KeyError, AttributeError, RecursionError, OverflowError)


def load_catalog(*, require_portraits=True):
    try:
        return Catalog(read_json(CATALOG), read_json(NAMES), require_portraits=require_portraits)
    except INPUT_ERRORS as error:
        logging.warning("角色表加载失败，已跳过配队：%s", error)
        return None
