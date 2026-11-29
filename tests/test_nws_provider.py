"""The NWS provider against a mocked api.weather.gov (responses), its ZIP codes placed in the store (FakeLocations)."""

import asyncio
import json
from datetime import UTC, datetime
from urllib.parse import parse_qs, urlparse

import fakeredis
import pytest
import requests
import responses
from location_factory import FakeLocations

from countdown_providers.nws.main import NwsProvider, point
from countdown_providers.runner import ProviderRunner
from countdown_shared.notices.us_feed import NWS_ALERTS_URL, NWS_HEADERS, is_us_zip
from countdown_shared.store import keys
from countdown_shared.store.nws import StoredNwsAlerts
from countdown_shared.tfl.models import Postcode

NOW = datetime(2026, 12, 1, 17, 0, tzinfo=UTC)
MIDTOWN = Postcode(postcode="10036", latitude=40.76021, longitude=-73.99324, country="United States")
BROOKLYN = Postcode(postcode="11201", latitude=40.6937, longitude=-73.9898, country="United States")

WINTER_STORM = {
    "id": "https://api.weather.gov/alerts/urn:oid:2.49.0.1.840.0.5c2a.001.1",
    "type": "Feature",
    "geometry": None,
    "properties": {
        "@id": "https://api.weather.gov/alerts/urn:oid:2.49.0.1.840.0.5c2a.001.1",
        "id": "urn:oid:2.49.0.1.840.0.5c2a.001.1",
        "areaDesc": "New York (Manhattan); Bronx",
        "sent": "2026-12-01T11:52:00-05:00",
        "onset": "2026-12-01T23:00:00-05:00",
        "expires": "2026-12-02T04:00:00-05:00",
        "ends": "2026-12-02T19:00:00-05:00",
        "status": "Actual",
        "severity": "Moderate",
        "certainty": "Likely",
        "urgency": "Expected",
        "event": "Winter Storm Warning",
        "headline": "Winter Storm Warning issued December 1 at 11:52AM EST by NWS Upton NY",
        "description": "* WHAT...Heavy snow expected.",
        "instruction": None,
    },
}


def answer(api, body: dict, *, status: int = 200) -> None:
    api.add(responses.GET, NWS_ALERTS_URL, json=body, status=status)


def fetch(provider: NwsProvider, ids: list[str]) -> dict[str, StoredNwsAlerts]:
    return asyncio.run(provider.fetch(ids))


@pytest.fixture
def api():
    with responses.RequestsMock(assert_all_requests_are_fired=False) as rsps:
        yield rsps


def make_provider(*places: Postcode) -> NwsProvider:
    return NwsProvider(requests.Session(), FakeLocations(*places).reader, now=lambda: NOW)


@pytest.mark.parametrize(
    ("postcode", "american"),
    [("10036", True), ("00501", True), ("0150", False), ("SE17 3LL", False), ("100361", False)],
)
def test_a_us_zip_code_is_five_digits(postcode, american):
    assert is_us_zip(postcode) is american


def test_the_alerts_at_a_zip_codes_place_are_stored_under_the_nws_names(api):
    answer(api, {"type": "FeatureCollection", "features": [WINTER_STORM]})

    stored = fetch(make_provider(MIDTOWN), ["10036"])["10036"]

    assert json.loads(stored.model_dump_json()) == {
        "fetched_at": "2026-12-01T17:00:00Z",
        "postcode": "10036",
        "alerts": [
            {
                "id": "urn:oid:2.49.0.1.840.0.5c2a.001.1",
                "event": "Winter Storm Warning",
                "headline": "Winter Storm Warning issued December 1 at 11:52AM EST by NWS Upton NY",
                "severity": "Moderate",
                "urgency": "Expected",
                "onset": "2026-12-01T23:00:00-05:00",
                "ends": "2026-12-02T19:00:00-05:00",
                "expires": "2026-12-02T04:00:00-05:00",
                "areaDesc": "New York (Manhattan); Bronx",
                "description": "* WHAT...Heavy snow expected.",
                "instruction": None,
            }
        ],
    }


def test_the_nws_is_asked_at_the_point_to_four_decimals_saying_who_asks(api):
    answer(api, {"features": []})

    fetch(make_provider(MIDTOWN), ["10036"])

    [call] = api.calls
    assert parse_qs(urlparse(call.request.url).query) == {"point": ["40.7602,-73.9932"]}
    assert call.request.headers["User-Agent"] == NWS_HEADERS["User-Agent"]
    assert "@" not in NWS_HEADERS["User-Agent"]  # a client name, no one's email
    assert point(BROOKLYN) == "40.6937,-73.9898"


def test_a_zip_code_with_no_alerts_is_still_written_with_none(api):
    answer(api, {"type": "FeatureCollection", "features": []})

    assert fetch(make_provider(BROOKLYN), ["11201"])["11201"].alerts == []


def test_only_us_zip_codes_the_store_has_placed_are_asked_about(api):
    answer(api, {"features": []})

    results = fetch(make_provider(MIDTOWN), ["SE17 3LL", "0150", "10036", "11201"])

    assert list(results) == ["10036"]  # 11201 isn't placed yet; the others aren't American
    assert len(api.calls) == 1


def test_an_alert_that_cant_be_read_is_left_out_and_counted(api, caplog):
    odd = {"properties": {**WINTER_STORM["properties"], "severity": "Apocalyptic"}}
    answer(api, {"features": [WINTER_STORM, odd]})

    with caplog.at_level("WARNING", logger="countdown_providers.nws.main"):
        stored = fetch(make_provider(MIDTOWN), ["10036"])["10036"]

    assert [alert.event for alert in stored.alerts] == ["Winter Storm Warning"]
    assert caplog.messages == ["Left out 1 of the NWS's alerts for a subscribed ZIP code that couldn't be read"]


def test_a_failure_leaves_the_zip_code_out_and_logs_neither_it_nor_where(api, caplog):
    answer(api, {}, status=500)

    with caplog.at_level("DEBUG"):
        assert fetch(make_provider(MIDTOWN), ["10036"]) == {}

    assert "Couldn't fetch the NWS's alerts for a subscribed ZIP code: HTTPError 500" in caplog.messages
    for trace in ("10036", "40.76", "-73.99"):
        assert trace not in caplog.text


def test_the_runner_writes_each_zip_codes_alerts_under_its_place(api):
    answer(api, {"features": [WINTER_STORM]})
    redis = fakeredis.FakeAsyncRedis(decode_responses=True)

    async def cycle():
        await redis.sadd(keys.subscription(keys.POSTCODE), "10036", "SE17 3LL")
        return await ProviderRunner(make_provider(MIDTOWN), redis).run_cycle()

    assert asyncio.run(cycle()) == 1
    assert StoredNwsAlerts.model_validate_json(asyncio.run(redis.get("v1:notices:nws:10036"))).alerts
    assert 0 < asyncio.run(redis.ttl("v1:notices:nws:10036")) <= keys.NWS_TTL_S
