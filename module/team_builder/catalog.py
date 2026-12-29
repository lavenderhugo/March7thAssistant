"""离线角色表。配置键、展示名和皮肤名共用同一索引。"""
import json
from functools import lru_cache
import logging
import math
from pathlib import Path as FilePath
from types import MappingProxyType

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
    "AventurineWaveflair": "Aventurine",
    "AeonAhaStarLotto": "AeonAha",
}


# 仅保存已核对的光锥名。机制用于配队启发式评分，不将触发条件视为常驻效果。
CONE_PASSIVES = {
    "宇宙市场趋势": (Path.Preservation, "受击灼烧"),
    "制胜的瞬间": (Path.Preservation, "防御与受击概率"),
    "舞！舞！舞！": (Path.Harmony, "全队行动提前"),
    "记忆中的模样": (Path.Harmony, "击破与回能"),
    "为了明日的旅途": (Path.Harmony, "终结技后增伤"),
    "过往未来": (Path.Harmony, "战技后增伤"),
    "镂月裁云之意": (Path.Harmony, "全队随机增益"),
    "与行星相会": (Path.Harmony, "同属性增伤"),
    "等价交换": (Path.Abundance, "队友回能"),
    "一场术后对话": (Path.Abundance, "回能与治疗"),
    "此时恰好": (Path.Abundance, "抵抗与治疗"),
    "嘿，我在这儿": (Path.Abundance, "生命与治疗"),
    "猎物的视线": (Path.Nihility, "命中与持续伤害"),
    "以世界之名": (Path.Nihility, "战技效果命中"),
    "决心如汗珠般闪耀": (Path.Nihility, "攻击减防"),
    "孤独的疗愈": (Path.Nihility, "击破与持续伤害"),
    "晚安与睡颜": (Path.Nihility, "负面增伤"),
    "梦应归于何处": (Path.Destruction, "击破特攻"),
    "没有回报的加冕": (Path.Destruction, "高能量上限回能"),
    "无可取代的东西": (Path.Destruction, "受击回复"),
    "记一位星神的陨落": (Path.Destruction, "攻击叠层"),
    "秘密誓心": (Path.Destruction, "低生命增伤"),
    "天才们的休憩": (Path.Erudition, "消灭后暴伤"),
    "谐乐静默之后": (Path.Erudition, "击破与加速"),
    "不息的演算": (Path.Erudition, "群攻叠层"),
    "「我」的诞生": (Path.Erudition, "追加攻击"),
    "论剑": (Path.Hunt, "单体叠层"),
    "理想燃烧的地狱": (Path.Hunt, "战技点上限增益"),
    "记忆永不落幕": (Path.Remembrance, "战技全队增伤"),
    "胜利只在朝夕间": (Path.Remembrance, "忆灵全队增伤"),
    "菇菇嘎嘎历险记": (Path.Elation, "欢愉易伤"),
    "欢愉满溢祝福": (Path.Elation, "单体欢愉度"),
    "未来，有我们一起": (Path.Elation, "全队欢愉度"),
}
CONE_PASSIVES["我」的诞生"] = CONE_PASSIVES["「我」的诞生"]  # 精读可能漏掉左引号


def read_json(path):
    path = FilePath(path)
    if not path.is_file():
        raise ValueError(f"文件不存在或不是普通文件：{path}")
    size = path.stat().st_size
    if size > 8_388_608:
        raise ValueError("JSON 超过 8 MiB")
    with path.open("rb") as stream:
        raw = stream.read(size + 1)
    if len(raw) != size:
        raise ValueError("读取期间文件大小发生变化")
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
    if (type(data.get("optional_basic", False)) is not bool
            or not data["roles"] or not number(data["sp_delta"])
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
        if require_portraits:
            portraits = {p.stem for p in PORTRAITS.glob("*.png") if p.is_file()}
            if names.keys() != portraits:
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


@lru_cache(maxsize=1)
def _preview_catalog(revision):
    # 只共享随包发布的静态资料，异常不缓存，账号、卡池与推荐不进入缓存。
    from dataclasses import replace

    catalog = Catalog(read_json(CATALOG), read_json(NAMES), require_portraits=False)
    catalog.specs = MappingProxyType({
        key: replace(spec, mode_scores=MappingProxyType(spec.mode_scores))
        for key, spec in catalog.specs.items()
    })
    catalog.index = MappingProxyType(catalog.index)
    return catalog


def load_catalog(*, require_portraits=True):
    try:
        if require_portraits:
            return Catalog(read_json(CATALOG), read_json(NAMES))
        revision = []
        for path in (CATALOG, NAMES):
            stat = path.stat()
            revision.append((path, stat.st_ino, stat.st_size, stat.st_mtime_ns))
        return _preview_catalog(tuple(revision))
    except INPUT_ERRORS as error:
        logging.warning("角色表加载失败，已跳过配队：%s", error)
        return None
