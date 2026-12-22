"""在仓库根目录运行。无参数同步事实字段，--validate 只读校验。"""
import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from module.team_builder.catalog import (
    CATALOG, INPUT_ERRORS, NAMES, SKINS, Catalog, group, normalize, read_json,
)

SOURCE = ROOT / ".local_data/StarRailRes/index_min"
PATHS = {
    "Warrior": ("Destruction", "HYPERCARRY_DPS"),
    "Rogue": ("Hunt", "HYPERCARRY_DPS"),
    "Mage": ("Erudition", "HYPERCARRY_DPS"),
    "Shaman": ("Harmony", "BUFFER"),
    "Warlock": ("Nihility", "DEBUFFER"),
    "Knight": ("Preservation", "SUSTAIN"),
    "Priest": ("Abundance", "SUSTAIN"),
    "Memory": ("Remembrance", "SUB_DPS"),
    "Elation": ("Elation", "SUB_DPS"),
}


def merge(names, previous, cn, en):
    if cn.keys() != en.keys():
        raise ValueError("中英文数据版本不一致")
    lookup = {normalize(v): k for k, v in names.items()}
    result = {}
    for uid, row in cn.items():
        if any(row[k] != en[uid][k] for k in ("path", "rarity", "element")):
            raise ValueError(f"{uid} 中英文资料冲突")
        path, role = PATHS[row["path"]]
        name = row["name"]
        if name == "{NICKNAME}":
            key = ("Caelum" if int(uid) % 2 else "Stelle") + ("Imaginary" if path == "Harmony" else path)
        elif name == "三月七":
            key = {"Preservation": "March7th", "Hunt": "March7thImaginary"}[path]
        else:
            key = lookup.get(normalize(name))
        if not key or key in SKINS:
            continue
        if key in result:
            raise ValueError(f"{key} 重复映射")
        result[key] = {
            "roles": [role], "tags": [], "sp_delta": -1 if role == "HYPERCARRY_DPS" else 0.3,
            "mode_scores": {"MOC": 70, "PF": 85 if path == "Erudition" else 70,
                            "AS": 80 if path == "Hunt" else 70},
            "synergy_partners": [], "default_technique_count": 0,
            **previous.get(key, {}),
            "name_zh": names[key], "name_en": en[uid]["name"],
            "path": path, "element": "Lightning" if row["element"] == "Thunder" else row["element"],
            "rarity": row["rarity"], "exclusivity_group": group(key),
            "aliases": [k for k, base in SKINS.items() if base == key],
        }
        result[key].pop("manual_facts", None)
    # 只有显式标记的版本差角色才能脱离源数据，避免把损坏的源误判成版本差。
    for key in previous.keys() - result.keys():
        if key not in names or key in SKINS or previous[key].get("manual_facts") is not True:
            raise ValueError(f"源数据缺少既有角色 {key}，已取消同步")
        result[key] = previous[key]
    return {k: result[k] for k in names if k not in SKINS}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--validate", action="store_true")
    args = parser.parse_args()
    names = read_json(NAMES)
    before = CATALOG.stat() if CATALOG.exists() else None
    records = read_json(CATALOG) if args.validate or CATALOG.exists() else {}
    if not args.validate or SOURCE.exists():
        merged = merge(names, records, read_json(SOURCE / "cn/characters.json"),
                       read_json(SOURCE / "en/characters.json"))
        if args.validate and merged != records:
            raise ValueError("角色表与本地离线源不一致，请核对后重新同步")
        records = merged
    catalog = Catalog(records, names)
    if not args.validate:
        temp = CATALOG.with_suffix(".json.tmp")
        with temp.open("x", encoding="utf-8") as stream:
            json.dump(records, stream, ensure_ascii=False, indent=2)
            stream.write("\n")
        if before != (CATALOG.stat() if CATALOG.exists() else None):
            temp.unlink()
            raise ValueError("角色表已被修改，取消覆盖")
        temp.replace(CATALOG)
    print(f"校验通过：{len(catalog.specs)} 个基础角色，{len(SKINS)} 个皮肤别名，"
          f"{len(names)} 个头像，{sum(bool(s.synergy_partners) for s in catalog.specs.values())} 个角色配置显式搭档")


if __name__ == "__main__":
    try:
        main()
    except INPUT_ERRORS as error:
        sys.exit(f"角色表校验失败：{error}")
