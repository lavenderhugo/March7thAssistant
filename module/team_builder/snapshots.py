"""Read and validate the same bounded export once, including its ownership."""
from datetime import datetime, timedelta, timezone

from module.accounts.layers import claim_matches, current_owner, parse_shared_state_claim
from utils import paths
from .adapter import parse_roster
from .catalog import read_json


def verify_owner(claim):
    owner = current_owner()
    parsed = parse_shared_state_claim(claim)
    if not owner or not parsed or parsed[1] != owner[1] or not claim_matches(claim, owner[0]):
        raise ValueError("无法确认角色导出属于当前登录账号和区服")
    return owner


def load_snapshot(catalog, *, max_age=timedelta(hours=24)):
    try:
        data = read_json(paths.characters_path())
        if not isinstance(data, dict) or data.get("complete") is not True or data.get("failed"):
            raise ValueError("角色导出未完成")
        claim = data.get("owner")
        verify_owner(claim)
        age = datetime.now(timezone.utc) - datetime.fromisoformat(data["exported_at"])
        if not timedelta() <= age <= max_age:
            raise ValueError("角色导出已过期或时间异常")
        roster = tuple(parse_roster(data, catalog))
        if not roster:
            raise ValueError("没有可识别的角色")
        return claim, roster
    except (OSError, TypeError, KeyError, OverflowError, RecursionError, ValueError) as exc:
        raise ValueError("请在本地客户端核对账号和区服，并重新完整导出角色面板") from exc
