"""根据本地导出推荐挑战队伍，只打印配置，不改写用户文件。"""
import argparse
import json
import sys

from utils.paths import characters_path
from .solver import prefer_ready
from . import (DisjointTeamSolver, Element, EncounterConfig, Mode, RosterEntry,
               challenge_config, load_catalog, load_roster)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    source = parser.add_mutually_exclusive_group()
    source.add_argument("--demo", action="store_true")
    source.add_argument("--roster", help="默认使用本地 characters.json")
    parser.add_argument("--mode", type=str.upper, choices=list(Mode), default="MOC")
    parser.add_argument("--nodes", type=int, choices=(2, 3), default=2)
    parser.add_argument("--gender", choices=("Stelle", "Caelum"),
                        help="指定开拓者头像，优先于昵称推断，默认按昵称穹或星识别，其他昵称选星")
    parser.add_argument("--weaknesses", nargs="+", help="每节点一组，如 Fire,Ice Wind Lightning；一组可共用")
    args = parser.parse_args(argv)
    if args.roster is not None and not args.roster.strip():
        parser.error("--roster 需要有效的文件路径")
    try:
        weaknesses = [frozenset(Element(s.strip().title()) for s in part.split(","))
                      for part in args.weaknesses or []]
    except ValueError:
        parser.error("弱点需使用 " + ", ".join(Element))
    if not weaknesses:
        weaknesses = [frozenset([e]) for e in list(Element)[1:4]] if args.demo else [frozenset()]
        weaknesses = weaknesses[:args.nodes]
    if len(weaknesses) == 1:
        weaknesses *= args.nodes
    if len(weaknesses) != args.nodes:
        parser.error("弱点组数应为 1 或与节点数相同")
    catalog = load_catalog()
    if not catalog:
        return 1
    if args.demo:
        roster = [RosterEntry(s) for s in catalog.specs.values()]
    else:
        roster = load_roster(args.roster or characters_path(), catalog, gender=args.gender)
    solver = DisjointTeamSolver()
    encounters = [EncounterConfig(Mode(args.mode), w) for w in weaknesses]
    results = prefer_ready(roster, encounters, lambda pool: solver.solve_nodes(pool, encounters))
    if not results:
        print(solver.diagnostic, file=sys.stderr)
        return 1
    config = challenge_config(results[0], args.mode, catalog)
    if not config:
        return 1
    for i, team in enumerate(results[0].teams, 1):
        print(f"# 第{i}队 {team.score:.2f} 分 {team.sp_rating}", "、".join(c.spec.name_zh for c in team.members))
        print("#", "，".join(team.reasons) or "无额外协同")
    for key, members in config.items():
        print(f"{key}: {json.dumps(members)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
