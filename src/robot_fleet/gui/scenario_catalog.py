"""Names and locations of packaged scenarios, shared with the test-data generator."""

from functools import cache
from pathlib import Path

from robot_fleet.simulation.scenarios import Scenario, load_scenario

LIBRARY = Path(__file__).with_name("scenarios")
EXPECTATIONS = Path(__file__).with_name("scenario_expectations.json")
DEMONSTRATION_GROUPS = {
    "logistics": "Логістика",
    "routes": "Маршрути й перешкоди",
    "events": "Заряджання, відмови й нові завдання",
}
REGRESSION_GROUPS = {
    "aisles": "Складські проходи",
    "crossings": "Перехрестя",
    "loops": "Кільцевий об’їзд",
    "switchbacks": "Змійка",
    "charging": "Заряджання",
    "arrivals": "Нові завдання",
    "recovery": "Відмова й відновлення",
    "limits": "Граничні випадки",
}
SUITE_SELECTIONS = {
    "all": "Усі сценарії",
    "demonstrations": "Демонстраційні сценарії",
    "regression": "Усі тестові сценарії",
    **DEMONSTRATION_GROUPS,
    **REGRESSION_GROUPS,
}


@cache
def scenario_entries(folder: Path) -> tuple[tuple[Path, Scenario], ...]:
    return tuple((path, load_scenario(path)) for path in sorted(folder.glob("*.json")))
