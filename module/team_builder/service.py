from .adapter import parse_roster
from .catalog import load_catalog, read_json
from .models import TeamPlan, TeamRequest
from .solver import solve


def load_roster_file(path, catalog, *, skipped=None):
    return parse_roster(read_json(path), catalog, skipped=skipped)


class TeamBuilderService:
    def __init__(self, catalog=None):
        self.catalog = catalog or load_catalog()

    def plan(self, request: TeamRequest) -> TeamPlan:
        teams = solve(request, self.catalog)
        return TeamPlan(teams) if teams else TeamPlan(error="no_feasible_team")
