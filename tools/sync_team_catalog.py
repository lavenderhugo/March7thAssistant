"""Rebuild facts from StarRailRes. --check compares in memory. --validate needs only tracked files."""
import argparse
import json
import sys
from pathlib import Path
from tempfile import NamedTemporaryFile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from module.team_builder.catalog import (
    CONFIG, DIRECTORY, GENERATED, MANUAL, digest, load_catalog, normalize, parse_catalog, read_json, require,
)

SOURCE = ROOT / ".local_data/StarRailRes"
PATHS = dict(zip("Warrior Rogue Mage Shaman Warlock Knight Priest Memory Elation".split(),
                 "Destruction Hunt Erudition Harmony Nihility Preservation Abundance Remembrance Elation".split(),
                 strict=True))
SKINS = {
    "YaoGuangFleetingGlow": "YaoGuang",
    "FireflySpringMissive": "Firefly",
    "RuanMeiPlumblossomLetter": "RuanMei",
    "March7thNascentSpring": "March7th",
    "CastoriceGossamerFlutter": "Castorice",
    "HyacineWarmCottonSkies": "Hyacine",
    "SparxieCandyCoatedWaves": "Sparxie",
    "EvanesciaLunarBlossoming": "Evanescia",
    "AeonAhaStarLotto": "AeonAha",
}
# 4.8 additions missing in 4.7.0: https://hsr.hoyoverse.com/zh-cn/news/168353
SUPPLEMENT = {"Ellen": ("Ice", "Destruction", 5), "AstraYao": ("Quantum", "Harmony", 5)}


def build(source=SOURCE):
    version = read_json(source / "info.json")["version"]
    names = read_json(CONFIG / "character_names.json")
    lookup = {normalize(name): key for key, name in names.items()}
    require(len(lookup) == len(names), "duplicate names")
    facts, cones, inputs = {}, {}, [names, SKINS, SUPPLEMENT]
    for kind, attributes in (("characters", ("path", "rarity", "element")), ("light_cones", ("path", "rarity"))):
        cn, en = (read_json(source / "index_min" / lang / f"{kind}.json") for lang in ("cn", "en"))
        require(cn.keys() == en.keys(), kind)
        inputs.extend((cn, en))
        for uid, row in cn.items():
            require(uid == row["id"] == en[uid]["id"] and all(row[k] == en[uid][k] for k in attributes), uid)
            path, name = PATHS[row["path"]], row["name"]
            if kind == "light_cones":
                cones[uid] = dict(name=name, path=path, rarity=row["rarity"], lookup_key=normalize(name))
                continue
            if name == "{NICKNAME}":
                key = ("Caelum" if int(uid) % 2 else "Stelle") + ("Imaginary" if path == "Harmony" else path)
            elif name == "三月七":
                key = {"Preservation": "March7th", "Hunt": "March7thImaginary"}[path]
            else:
                key = lookup.get(normalize(name))
            if key not in names:
                continue
            require(key not in facts and key not in SKINS, key)
            element = "Lightning" if row["element"] == "Thunder" else row["element"]
            facts[key] = (element, path, row["rarity"])
    if version == "4.7.0":
        for key, values in SUPPLEMENT.items():
            if key in names:
                require(key not in facts or facts[key] == values, key)
                facts[key] = values
    require(facts.keys() == names.keys() - SKINS.keys(), names.keys() - facts.keys() - SKINS.keys())
    characters = {}
    for key, (element, path, rarity) in facts.items():
        group = key
        if key.startswith(("Caelum", "Stelle")):
            group = "CaelumDestruction"
        elif key.startswith("March7th"):
            group = "March7th"
        characters[key] = dict(name=names[key], path=path, rarity=rarity, element=element, form_group=group,
                               skins=sorted(k for k, base in SKINS.items() if base == key))
    manifest = dict(schema_version=1, source_version=version, source_hash=digest(inputs),
                    facts_hash=digest([characters, cones, names]))
    return dict(characters=characters, light_cones=cones, source_manifest=manifest)


def revision(path):
    try:
        stat = path.stat()
        return stat.st_ino, stat.st_size, stat.st_mtime_ns
    except FileNotFoundError:
        return None


def sync(check):
    paths = {k: DIRECTORY / f"{k}.json" for k in GENERATED + MANUAL}
    watched = [*paths.values(), CONFIG / "character_names.json", SOURCE / "info.json"]
    watched.extend(SOURCE / "index_min" / lang / f"{kind}.json"
                   for lang in ("cn", "en") for kind in GENERATED[:2])
    before = {path: revision(path) for path in watched}
    generated = build()
    manual = {k: read_json(paths[k]) for k in MANUAL}
    catalog = parse_catalog(generated | manual, read_json(CONFIG / "character_names.json"))
    pending = {}
    try:
        for key, value in generated.items():
            path = paths[key]
            if check:
                require(digest(value) == digest(read_json(path)), path)
                continue
            with NamedTemporaryFile(dir=DIRECTORY, delete=False, mode="w", encoding="utf-8", newline="\n") as tmp:
                pending[path] = Path(tmp.name)
                json.dump(value, tmp, ensure_ascii=False, sort_keys=True, indent=2)
                tmp.write("\n")
        require(all(revision(p) == rev for p, rev in before.items()), "concurrent edit")
        for path, tmp in pending.items():
            require(revision(path) == before[path], path)
            tmp.replace(path)  # manifest last, so interrupted updates fail validation
    finally:
        for tmp in pending.values():
            tmp.unlink(missing_ok=True)
    return catalog


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--validate", action="store_true")
    group.add_argument("--check", action="store_true")
    args = parser.parse_args()
    try:
        result = load_catalog() if args.validate else sync(args.check)
        print(f"OK: {len(result.characters)} characters, {len(result.cones)} cones, {result.version}")
    except (ValueError, TypeError, KeyError, AttributeError, OSError) as exc:
        sys.exit(f"Catalog error: {exc}")
