"""The server settings against the http fixtures (CONTRACT.md §2.7, §7.8, §10)."""

import json
from pathlib import Path
from typing import Any

import pytest
from contract_schema import CONTRACT_DIR

from tack_kit.contract import Limits
from tack_kit.settings import Cors, Settings

HTTP_FILES = sorted((CONTRACT_DIR / "fixtures/http").glob("*.json"))


def _load(path: Path) -> dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8"))


def _settings(fixture: dict[str, Any]) -> Settings:
    # Fixtures use the wire names of /health.
    given: dict[str, Any] = fixture.get("settings") or {}
    limits: dict[str, int] = given.get("limits") or {}
    names = {field.alias: name for name, field in Limits.model_fields.items()}
    changes: dict[str, Any] = {names[key]: value for key, value in limits.items()}
    if "leaseTtlMs" in given:
        changes["lease_ttl_ms"] = given["leaseTtlMs"]
    if (cors := given.get("cors")) is not None:
        changes["cors"] = Cors(
            origins=frozenset(cors["origins"]), credentials=cors["credentials"]
        )
    return Settings(**changes)


def _health_bodies(fixture: dict[str, Any]) -> list[dict[str, Any]]:
    bodies: list[dict[str, Any]] = []
    for step in fixture["steps"]:
        exchange = step.get("exchange")
        if exchange is None or exchange["request"]["path"] != "/health":
            continue
        if exchange["response"]["status"] == 200:
            bodies.append(exchange["response"]["body"])
    return bodies


@pytest.mark.parametrize("path", HTTP_FILES, ids=lambda path: path.name)
def test_every_fixture_server_has_valid_settings(path: Path) -> None:
    _settings(_load(path))


def test_some_fixtures_publish_their_limits() -> None:
    published = [path.name for path in HTTP_FILES if _health_bodies(_load(path))]

    assert {"health.json", "limits.json"} <= set(published)


@pytest.mark.parametrize("path", HTTP_FILES, ids=lambda path: path.name)
def test_health_publishes_the_limits_the_settings_hold(path: Path) -> None:
    fixture = _load(path)
    limits = _settings(fixture).limits().model_dump(mode="json")

    for body in _health_bodies(fixture):
        assert limits == body["limits"]
