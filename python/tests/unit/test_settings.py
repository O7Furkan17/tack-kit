import dataclasses
from typing import Any

import pytest
from pydantic import ValidationError

from tack_kit.contract.wire import MAX_SAFE_INTEGER
from tack_kit.settings import Cors, Settings

# CONTRACT.md §2.7, copied by hand: every limit that has a default.
DEFAULTS = {
    "body_max_bytes": 65_536,
    "text_max_chars": 4_000,
    "json_max_bytes": 16_384,
    "json_max_depth": 32,
    "queued_turns_max": 5,
    "events_page_max": 500,
    "conversations_page_max": 100,
    "stream_max_seconds": 300,
}
# §2.7: the run durations may also be raised, up to 86 400 seconds.
DURATIONS = {"turn_max_seconds": 7_200, "turn_default_seconds": 600}
PER_CALLER = [
    "active_turns_max_per_caller",
    "conversations_create_per_minute",
    "streams_max_per_caller",
]


def _settings(**changes: Any) -> Settings:
    return Settings(**changes)


def test_defaults_are_the_contract_defaults() -> None:
    settings = Settings()

    assert {name: getattr(settings, name) for name in DEFAULTS} == DEFAULTS
    limits = settings.limits()
    published = {name: getattr(limits, name) for name in DURATIONS}
    assert published == DURATIONS
    assert [getattr(settings, name) for name in PER_CALLER] == [None, None, None]
    # §2.7: requests may not name a duration until the deployer allows it.
    assert settings.turn_request_max_seconds is None
    # §5.3 rule 11: the lease lasts 30 s by default.
    assert settings.lease_ttl_ms == 30_000
    assert settings.cors is None


@pytest.mark.parametrize(
    "name", [*DEFAULTS, *DURATIONS, "turn_request_max_seconds", *PER_CALLER]
)
@pytest.mark.parametrize("value", [0, -1, True, 5.0, "5"])
def test_a_limit_must_be_a_positive_integer(name: str, value: object) -> None:
    with pytest.raises(ValidationError, match=name):
        _settings(**{name: value})


@pytest.mark.parametrize("name", DEFAULTS)
def test_a_limit_may_be_lowered_to_one_but_not_raised(name: str) -> None:
    assert getattr(_settings(**{name: 1}), name) == 1
    assert getattr(_settings(**{name: DEFAULTS[name]}), name) == DEFAULTS[name]
    with pytest.raises(ValidationError, match=name):
        _settings(**{name: DEFAULTS[name] + 1})


@pytest.mark.parametrize("name", PER_CALLER)
def test_a_per_caller_limit_is_any_safe_positive_integer(name: str) -> None:
    assert getattr(_settings(**{name: MAX_SAFE_INTEGER}), name) == MAX_SAFE_INTEGER
    with pytest.raises(ValidationError, match=name):
        _settings(**{name: MAX_SAFE_INTEGER + 1})


def test_a_run_duration_may_be_set_from_one_second_to_a_day() -> None:
    longest = _settings(
        turn_max_seconds=86_400,
        turn_default_seconds=86_400,
        turn_request_max_seconds=86_400,
    )
    assert longest.turn_default_seconds == 86_400
    assert longest.turn_request_max_seconds == 86_400
    shortest = _settings(
        turn_max_seconds=1, turn_default_seconds=1, turn_request_max_seconds=1
    )
    assert (shortest.turn_max_seconds, shortest.turn_request_max_seconds) == (1, 1)
    with pytest.raises(ValidationError, match="turn_max_seconds"):
        _settings(turn_max_seconds=86_401)
    for name in ("turn_default_seconds", "turn_request_max_seconds"):
        with pytest.raises(ValidationError, match=name):
            _settings(turn_max_seconds=86_400, **{name: 86_401})


def test_no_run_duration_goes_past_the_longest_one() -> None:
    with pytest.raises(ValidationError, match="turn_default_seconds"):
        _settings(turn_max_seconds=300, turn_default_seconds=600)
    with pytest.raises(ValidationError, match="turn_default_seconds"):
        _settings(turn_default_seconds=7_201)
    assert _settings(turn_request_max_seconds=7_200).turn_request_max_seconds == 7_200
    with pytest.raises(ValidationError, match="turn_request_max_seconds"):
        _settings(turn_request_max_seconds=7_201)


@pytest.mark.parametrize(("longest", "default"), [(599, 599), (600, 600), (601, 600)])
def test_the_default_duration_follows_a_lowered_longest_one(
    longest: int, default: int
) -> None:
    # §2.7: lowering only turnMaxSeconds lowers turnDefaultSeconds with it.
    made = _settings(turn_max_seconds=longest)
    copied = dataclasses.replace(Settings(), turn_max_seconds=longest)
    # A copy of lowered settings follows its own ceiling, down or back up.
    lowered = Settings(turn_max_seconds=300)
    recopied = dataclasses.replace(lowered, turn_max_seconds=longest)

    for settings in (made, copied, recopied):
        assert settings.turn_seconds_default == default
        assert settings.limits().turn_default_seconds == default
    lower = dataclasses.replace(lowered, turn_max_seconds=200)
    assert lower.turn_seconds_default == 200
    assert lower.limits().turn_default_seconds == 200


def test_a_default_duration_that_is_set_is_the_one_in_force() -> None:
    settings = _settings(turn_max_seconds=300, turn_default_seconds=120)

    assert settings.turn_seconds_default == 120
    assert settings.limits().turn_default_seconds == 120


def test_a_run_may_be_shorter_than_its_lease() -> None:
    # §5.3 rule 11: the TTL is the same for every run, whatever its duration.
    settings = _settings(turn_max_seconds=1, turn_default_seconds=1)
    assert settings.lease_ttl_ms == 30_000


@pytest.mark.parametrize("value", [0, -1, True, 1.5])
def test_the_lease_ttl_is_a_positive_integer(value: object) -> None:
    with pytest.raises(ValidationError, match="lease_ttl_ms"):
        _settings(lease_ttl_ms=value)


@pytest.mark.parametrize(
    "origin",
    [
        "https://app.example",
        "http://localhost:5173",
        "https://a-b.example.co",
        "http://127.0.0.1:8080",
        "http://[::1]:3000",
        "https://app.example:8443",
        "http://[1::2:0:0:3:4]",
        "http://[::ffff:102:304]",
        "https://a_b.example",
        "https://app.example.",
        "https://xn--mnchen-3ya.example",
        "capacitor://localhost",
    ],
)
def test_cors_allows_an_origin_as_a_browser_sends_it(origin: str) -> None:
    assert Cors(origins=frozenset({origin})).origins == {origin}


@pytest.mark.parametrize(
    "origin",
    [
        "*",
        "null",
        "https://*.example",
        "https://app.example/",
        "https://app.example/path",
        "https://app.example?x=1",
        "https://user@app.example",
        "https://App.example",
        "HTTPS://app.example",
        "https://app.example:",
        "https://app.example:443",
        "http://app.example:80",
        "https://app.example:99999",
        "https://app.example:0443",
        "https://app.example:08443",
        "http://[:]",
        "http://[0:0::1]",
        "http://[::ffff:1.2.3.4]",
        "http://[1:0:0:2:0:0:3:4]",
        "http://127.1",
        "http://0x7f.0.0.1",
        "http://2130706433",
        "http://256.0.0.1",
        "http://a.123",
        "https://xn--a.example",
        "capacitor://LocalHost",
        "https://app.example\n",
        "app.example",
        "",
    ],
)
def test_cors_refuses_an_origin_a_browser_never_sends(origin: str) -> None:
    with pytest.raises(ValidationError, match="origin"):
        Cors(origins=frozenset({"https://ok.example", origin}))


@pytest.mark.parametrize(
    ("events_max", "events_default"), [(500, 100), (100, 100), (99, 99), (1, 1)]
)
def test_the_events_route_default_follows_a_lowered_maximum(
    events_max: int, events_default: int
) -> None:
    assert _settings(events_page_max=events_max).events_page_default == events_default


@pytest.mark.parametrize(
    ("list_max", "list_default"), [(100, 20), (20, 20), (19, 19), (1, 1)]
)
def test_the_list_route_default_follows_a_lowered_maximum(
    list_max: int, list_default: int
) -> None:
    settings = _settings(conversations_page_max=list_max)

    assert settings.conversations_page_default == list_default


def test_limits_publish_what_the_settings_enforce() -> None:
    settings = _settings(text_max_chars=10, streams_max_per_caller=3)

    assert settings.limits().model_dump(mode="json") == {
        "bodyMaxBytes": 65_536,
        "textMaxChars": 10,
        "jsonMaxBytes": 16_384,
        "jsonMaxDepth": 32,
        "queuedTurnsMax": 5,
        "streamsMaxPerCaller": 3,
        "eventsPageMax": 500,
        "conversationsPageMax": 100,
        "turnMaxSeconds": 7_200,
        "turnDefaultSeconds": 600,
        "streamMaxSeconds": 300,
    }
    allowing = _settings(turn_max_seconds=3_600, turn_request_max_seconds=900)
    assert allowing.limits().model_dump(
        mode="json",
        include={
            "turn_max_seconds",
            "turn_default_seconds",
            "turn_request_max_seconds",
        },
    ) == {
        "turnMaxSeconds": 3_600,
        "turnDefaultSeconds": 600,
        "turnRequestMaxSeconds": 900,
    }


def test_cookies_are_not_allowed_unless_asked_for() -> None:
    assert Cors(origins=frozenset({"https://app.example"})).credentials is False


def test_a_misspelt_setting_is_refused_and_not_ignored() -> None:
    with pytest.raises(ValidationError, match="text_max_char"):
        _settings(text_max_char=10)


def test_every_setting_out_of_range_is_named_at_once() -> None:
    with pytest.raises(ValidationError) as refused:
        _settings(body_max_bytes=0, queued_turns_max=6)

    assert {error["loc"] for error in refused.value.errors()} == {
        ("body_max_bytes",),
        ("queued_turns_max",),
    }


def test_settings_cannot_change_after_they_are_checked() -> None:
    settings = Settings()

    with pytest.raises(dataclasses.FrozenInstanceError):
        settings.body_max_bytes = 0  # type: ignore[misc]
    with pytest.raises(dataclasses.FrozenInstanceError):
        Cors(origins=frozenset()).credentials = True  # type: ignore[misc]


def test_a_changed_copy_is_checked_like_a_new_object() -> None:
    settings = Settings()
    cors = Cors(origins=frozenset({"https://app.example"}))

    assert dataclasses.replace(settings, text_max_chars=10).text_max_chars == 10
    with pytest.raises(ValidationError, match="body_max_bytes"):
        dataclasses.replace(settings, body_max_bytes=65_537)
    with pytest.raises(ValidationError, match="turn_default_seconds"):
        dataclasses.replace(Settings(turn_default_seconds=600), turn_max_seconds=30)
    with pytest.raises(ValidationError, match="origin"):
        dataclasses.replace(cors, origins=frozenset({"null"}))


def test_a_setting_is_given_by_name() -> None:
    # A value without a name would land on whichever setting comes first.
    with pytest.raises(ValidationError, match="positional"):
        Settings(1)  # type: ignore[misc]
    with pytest.raises(ValidationError, match="positional"):
        Cors(frozenset({"https://app.example"}))  # type: ignore[misc]


def test_the_bound_on_waiting_server_runs_is_a_positive_integer() -> None:
    assert Settings().server_runs_max == 20
    assert _settings(server_runs_max=1).server_runs_max == 1
    for value in (0, True, 1.5):
        with pytest.raises(ValidationError, match="server_runs_max"):
            _settings(server_runs_max=value)


@pytest.mark.parametrize(
    ("name", "lowest"), [("delta_merge_ms", 0), ("history_max_messages", 1)]
)
def test_a_handler_setting_takes_its_lowest_value_and_refuses_one_below(
    name: str, lowest: int
) -> None:
    assert getattr(_settings(**{name: lowest}), name) == lowest
    assert getattr(_settings(**{name: MAX_SAFE_INTEGER}), name) == MAX_SAFE_INTEGER
    for bad in (lowest - 1, MAX_SAFE_INTEGER + 1):
        with pytest.raises(ValidationError, match=name):
            _settings(**{name: bad})
