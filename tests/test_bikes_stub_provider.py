"""The dev-only bikes stub: its simulation (pure), and its provider against a mocked Citi Bike GBFS feed (responses)."""

import asyncio
import json
import logging
from datetime import UTC, datetime, timedelta
from itertools import pairwise

import fakeredis
import pytest
import responses

from countdown_api import fixtures, models
from countdown_providers.bikes_stub import simulation
from countdown_providers.bikes_stub.main import (
    GBFS_URL,
    HEADERS,
    BikesStubProvider,
    fallback_stations,
    station_information_url,
    to_stations,
)
from countdown_providers.bikes_stub.simulation import (
    CITI_BIKE,
    LIME,
    Station,
    parse_position,
    simulate,
    step_of,
    stock,
)
from countdown_providers.runner import ProviderRunner
from countdown_shared.core.http_session import retrying_session
from countdown_shared.store import keys

NOW = datetime(2026, 12, 11, 18, 0, tzinfo=UTC)
EXAMPLE = fixtures.load("bikes.json")
# Times Square, as the broker writes it (four decimals), and the same place as numbers.
MIDTOWN = "40.7580,-73.9855"
MIDTOWN_AT = (40.758, -73.9855)
GRUNERLOKKA = "59.9227,10.7586"
STATION_INFORMATION_URL = "https://gbfs.lyft.com/gbfs/2.3/bkn/en/station_information.json"
GBFS = {
    "data": {
        "en": {
            "feeds": [
                {"name": "station_status", "url": "https://example.invalid/status.json"},
                {"name": "station_information", "url": STATION_INFORMATION_URL},
            ],
        },
        "fr": {"feeds": [{"name": "station_information", "url": "https://example.invalid/fr.json"}]},
    },
}


def grid(count: int, latitude: float = 40.758, longitude: float = -73.9855) -> list[Station]:
    """Return `count` stations in a grid about 100 m apart around a point, each with 20 to 59 docks."""
    side = int(count**0.5) + 1
    return [
        Station(
            id=f"station-{index}",
            name=f"Station {index}",
            latitude=latitude + (index // side - side / 2) * 0.0009,
            longitude=longitude + (index % side - side / 2) * 0.0012,
            capacity=20 + index % 40,
        )
        for index in range(count)
    ]


def station_information(stations: list[Station]) -> dict:
    return {
        "data": {
            "stations": [
                {"station_id": s.id, "name": s.name, "lat": s.latitude, "lon": s.longitude, "capacity": s.capacity}
                for s in stations
            ],
        },
        "ttl": 60,
        "version": "2.3",
    }


def as_contract(stored) -> models.StoredBikes:
    """Read what the stub writes back as the contract's model, from its JSON, as the broker reads it from Redis."""
    return models.StoredBikes.model_validate_json(stored.model_dump_json())


@pytest.fixture
def gbfs():
    with responses.RequestsMock(assert_all_requests_are_fired=False) as rsps:
        yield rsps


def serve_stations(api, stations: list[Station]) -> None:
    api.add(responses.GET, GBFS_URL, json=GBFS)
    api.add(responses.GET, STATION_INFORMATION_URL, json=station_information(stations))


# --- the simulation --------------------------------------------------------------------------------------------


def test_a_position_in_new_york_gets_the_nearest_stations_and_limes_vehicles_as_the_contract_stores_them():
    stored = simulate(*MIDTOWN_AT, grid(400), NOW)

    read = as_contract(stored)
    assert json.loads(read.model_dump_json()) == json.loads(stored.model_dump_json())
    assert read.fetched_at == NOW
    assert (read.position.latitude, read.position.longitude) == MIDTOWN_AT
    assert len(read.stations) == simulation.MAX_STATIONS
    distances = [station.distance for station in read.stations]
    assert distances == sorted(distances)
    assert all(0 <= distance <= simulation.STATION_RADIUS_M for distance in distances)
    assert {station.system_id for station in read.stations} == {CITI_BIKE}
    assert 0 < len(read.vehicles) <= simulation.MAX_VEHICLES
    assert [v.distance for v in read.vehicles] == sorted(v.distance for v in read.vehicles)
    assert all(v.distance <= simulation.VEHICLE_RADIUS_M and v.system_id == LIME for v in read.vehicles)
    assert all(v.kind in {"ebike", "scooter"} and v.range for v in read.vehicles)


def test_the_systems_are_the_examples_and_say_their_numbers_are_made_up():
    stored = simulate(*MIDTOWN_AT, fallback_stations(), NOW)

    midtown = next(p["value"] for p in EXAMPLE["positions"] if p["key"] == keys.bikes(MIDTOWN))
    assert [system.id for system in stored.systems] == [system["id"] for system in midtown["systems"]]
    assert [system.name for system in stored.systems] == [system["name"] for system in midtown["systems"]]
    assert all("Simulated" in system.attribution and "dev stub" in system.attribution for system in stored.systems)


def test_each_station_is_where_its_feed_says_with_its_distance_and_docks_from_its_capacity():
    stations = fallback_stations()
    stored = simulate(*MIDTOWN_AT, stations, NOW)

    by_id = {station.id: station for station in stations}
    midtown = next(p["value"] for p in EXAMPLE["positions"] if p["key"] == keys.bikes(MIDTOWN))
    # The example's distances are from the same place.
    assert {s.id: s.distance for s in stored.stations} == pytest.approx(
        {s["id"]: s["distance"] for s in midtown["stations"]}, abs=2
    )
    for station in stored.stations:
        assert (station.name, station.latitude, station.longitude) == (
            by_id[station.id].name,
            by_id[station.id].latitude,
            by_id[station.id].longitude,
        )
        available = station.available
        assert (available.scooter, available.cargo_bike, available.moped, available.other) == (0, 0, 0, 0)
        assert station.capacity == by_id[station.id].capacity
        assert available.bike + available.ebike + station.docks_available == station.capacity
        assert NOW - timedelta(minutes=1) <= station.reported_at <= NOW


def test_a_station_whose_feed_doesnt_say_its_capacity_has_no_docks_count():
    station = Station(id="a", name="W 45 St & 8 Ave", latitude=40.75929, longitude=-73.9886, capacity=None)

    [stored] = simulate(*MIDTOWN_AT, [station], NOW).stations

    assert (stored.capacity, stored.docks_available) == (None, None)


def test_the_counts_are_the_same_for_the_same_station_and_minute():
    stations = grid(100)

    first = simulate(*MIDTOWN_AT, stations, NOW)
    again = simulate(*MIDTOWN_AT, list(reversed(stations)), NOW + timedelta(seconds=59))

    assert [s.available for s in first.stations] == [s.available for s in again.stations]
    assert first.vehicles == again.vehicles


def test_the_counts_drift_by_one_bike_at_a_time():
    stations = grid(300)
    step = step_of(NOW)
    changed = 0
    for station in stations:
        totals = []
        for minute in range(60):
            has = stock(station.id, station.capacity, step + minute)
            totals.append(has.bike + has.ebike)
            assert 0 <= has.bike + has.ebike <= station.capacity
        steps = [abs(after - before) for before, after in pairwise(totals)]
        assert max(steps) <= 1
        changed += any(steps)
    # Most stations change at least once an hour, so the pins hop; none jumps.
    assert changed > len(stations) / 2


def test_limes_vehicles_are_nudged_from_minute_to_minute_and_stay_near():
    before = simulate(*MIDTOWN_AT, grid(10), NOW).vehicles
    later = [simulate(*MIDTOWN_AT, grid(10), NOW + timedelta(minutes=minute)).vehicles for minute in range(1, 30)]

    assert any(
        {(v.latitude, v.longitude) for v in after} != {(v.latitude, v.longitude) for v in before} for after in later
    )
    for vehicles in later:
        assert len(vehicles) == len(before)
        assert all(v.distance <= simulation.VEHICLE_RADIUS_M for v in vehicles)


def test_the_stations_have_every_state():
    step = step_of(NOW)
    stocks = [stock(f"station-{index}", 40, step) for index in range(2000)]
    totals = [has.bike + has.ebike for has in stocks]

    def share(count: int) -> float:
        return count / len(stocks)

    assert 0.08 < share(sum(total == 0 for total in totals)) < 0.25
    assert 0.08 < share(sum(1 <= total <= 3 for total in totals)) < 0.3
    assert share(sum(total >= 4 for total in totals)) > 0.5
    # About 1 in 25 neither rents nor returns.
    assert 0.02 < share(sum(not has.in_service for has in stocks)) < 0.07
    # A mix of bikes and e-bikes: stations with both, and some with only e-bikes.
    assert any(has.bike and has.ebike for has in stocks)
    assert any(has.ebike and not has.bike for has in stocks)
    assert sum(has.ebike for has in stocks) < sum(has.bike for has in stocks)


def test_a_station_out_of_service_neither_rents_nor_returns():
    stations = [s for s in grid(200) if not stock(s.id, s.capacity, step_of(NOW)).in_service]
    assert stations

    stored = simulate(stations[0].latitude, stations[0].longitude, stations[:1], NOW)

    assert (stored.stations[0].renting, stored.stations[0].returning) == (False, False)


@pytest.mark.parametrize(
    "position",
    [(59.9227, 10.7586), (51.4893, -0.0997), (40.7128, -74.1500), (0.0, 0.0)],
    ids=["oslo", "london", "newark", "null-island"],
)
def test_a_position_outside_new_york_is_written_with_nothing(position):
    stored = simulate(*position, fallback_stations(), NOW)

    assert as_contract(stored).model_dump(exclude={"fetched_at", "position"}) == {
        "systems": [],
        "stations": [],
        "vehicles": [],
    }
    assert (stored.position.latitude, stored.position.longitude) == position


def test_in_new_york_but_with_no_station_within_a_kilometre_only_lime_is_there():
    # About 1.7 km north of Times Square.
    stored = simulate(40.7735, -73.9855, fallback_stations(), NOW)

    assert stored.stations == []
    assert stored.vehicles
    assert [system.id for system in stored.systems] == [LIME]


@pytest.mark.parametrize(
    ("member", "expected"),
    [
        ("40.7580,-73.9855", (40.758, -73.9855)),
        ("59.9227,10.7586", (59.9227, 10.7586)),
        ("40.758", None),
        ("40.7580,-73.9855,1", None),
        ("north,west", None),
        ("91.0,0.0", None),
        ("0.0,-181.0", None),
        ("nan,0.0", None),
    ],
)
def test_parse_position(member, expected):
    assert parse_position(member) == expected


# --- the GBFS feed ---------------------------------------------------------------------------------------------


def test_station_information_is_found_through_gbfs_json_in_english():
    assert station_information_url(GBFS) == STATION_INFORMATION_URL
    only_french = {"data": {"fr": GBFS["data"]["fr"]}}
    assert station_information_url(only_french) == "https://example.invalid/fr.json"


def test_a_station_without_an_id_a_name_or_a_place_is_left_out():
    payload = station_information(grid(2))
    payload["data"]["stations"] += [
        {"station_id": "x", "name": "", "lat": 40.7, "lon": -73.9},
        {"station_id": "y", "name": "No place"},
        {"name": "No id", "lat": 40.7, "lon": -73.9},
        {"station_id": "z", "name": "Bad lat", "lat": "north", "lon": -73.9},
    ]

    assert [station.id for station in to_stations(payload)] == ["station-0", "station-1"]


def test_the_fallback_is_citi_bikes_stations_in_the_contracts_example():
    stations = fallback_stations()

    assert len(stations) == 6
    assert stations[0] == Station(
        id="66db6387-0aca-11e7-82f6-3863bb44ef7c",
        name="W 45 St & 8 Ave",
        latitude=40.75929,
        longitude=-73.9886,
        capacity=39,
    )


# --- the provider ----------------------------------------------------------------------------------------------


class Clock:
    def __init__(self) -> None:
        self.now = NOW

    def __call__(self) -> datetime:
        return self.now


def test_the_stations_load_from_citi_bikes_feed_with_a_generic_user_agent(gbfs):
    serve_stations(gbfs, grid(50))
    provider = BikesStubProvider(retrying_session(), now=Clock())

    results = asyncio.run(provider.fetch([MIDTOWN]))

    assert len(provider.stations) == 50
    assert results[MIDTOWN].stations
    assert [call.request.url for call in gbfs.calls] == [GBFS_URL, STATION_INFORMATION_URL]
    for call in gbfs.calls:
        assert call.request.headers["User-Agent"] == HEADERS["User-Agent"]
    # A client's name, not a person's: no handle, no email, no site.
    assert "@" not in HEADERS["User-Agent"]
    assert "github" not in HEADERS["User-Agent"].lower()


def test_the_stations_are_loaded_once_a_day_not_every_cycle(gbfs):
    serve_stations(gbfs, grid(50))
    clock = Clock()
    provider = BikesStubProvider(retrying_session(), now=clock)

    asyncio.run(provider.fetch([MIDTOWN]))
    clock.now = NOW + timedelta(hours=23)
    asyncio.run(provider.fetch([MIDTOWN]))
    assert len(gbfs.calls) == 2

    clock.now = NOW + timedelta(days=1)
    asyncio.run(provider.fetch([MIDTOWN]))
    assert len(gbfs.calls) == 4


def test_without_the_feed_it_uses_the_examples_stations_and_tries_again_in_an_hour(gbfs, caplog):
    gbfs.add(responses.GET, GBFS_URL, status=404)
    clock = Clock()
    provider = BikesStubProvider(retrying_session(), now=clock)

    with caplog.at_level(logging.WARNING, logger="countdown_providers.bikes_stub.main"):
        results = asyncio.run(provider.fetch([MIDTOWN]))

    assert provider.stations == fallback_stations()
    assert len(results[MIDTOWN].stations) == 6
    assert caplog.messages == ["Couldn't load Citi Bike's stations (HTTPError 404); using 6 until a retry in an hour"]

    serve_stations(gbfs, grid(50))
    clock.now = NOW + timedelta(minutes=30)
    asyncio.run(provider.fetch([MIDTOWN]))
    assert len(provider.stations) == 6
    clock.now = NOW + timedelta(hours=1)
    asyncio.run(provider.fetch([MIDTOWN]))
    assert len(provider.stations) == 50


def test_a_failed_reload_keeps_the_stations_it_had(gbfs):
    serve_stations(gbfs, grid(50))
    clock = Clock()
    provider = BikesStubProvider(retrying_session(), now=clock)
    asyncio.run(provider.fetch([MIDTOWN]))

    gbfs.replace(responses.GET, STATION_INFORMATION_URL, json={"data": {"stations": []}})
    clock.now = NOW + timedelta(days=1)
    asyncio.run(provider.fetch([MIDTOWN]))

    assert len(provider.stations) == 50
    assert provider.load_at == clock.now + timedelta(hours=1)


def test_a_member_that_isnt_a_position_is_left_out_and_counted(gbfs, caplog):
    serve_stations(gbfs, grid(50))
    provider = BikesStubProvider(retrying_session(), now=Clock())

    with caplog.at_level(logging.WARNING, logger="countdown_providers.bikes_stub.main"):
        results = asyncio.run(provider.fetch([MIDTOWN, "somewhere"]))

    assert list(results) == [MIDTOWN]
    assert caplog.messages == ["Left out 1 of 2 subscribed positions that couldn't be read"]


def test_the_runner_writes_each_position_under_its_member_as_the_broker_wrote_it(gbfs):
    serve_stations(gbfs, grid(50))
    redis = fakeredis.FakeAsyncRedis(decode_responses=True)
    provider = BikesStubProvider(retrying_session(), now=Clock())

    async def cycle():
        await redis.sadd(keys.subscription(keys.BIKES), MIDTOWN, GRUNERLOKKA)
        return await ProviderRunner(provider, redis).run_cycle()

    assert asyncio.run(cycle()) == 2
    # "40.7580", as the broker wrote it, not "40.758".
    midtown = models.StoredBikes.model_validate_json(asyncio.run(redis.get("v1:bikes:40.7580,-73.9855")))
    assert midtown.stations
    oslo = models.StoredBikes.model_validate_json(asyncio.run(redis.get("v1:bikes:59.9227,10.7586")))
    assert (oslo.systems, oslo.stations, oslo.vehicles) == ([], [], [])
    assert 0 < asyncio.run(redis.ttl("v1:bikes:40.7580,-73.9855")) <= keys.BIKES_TTL_S == 180


def test_nothing_logged_says_where_a_position_is(gbfs, caplog):
    # A failed load, an unreadable member, and a cycle's summary, at DEBUG.
    gbfs.add(responses.GET, GBFS_URL, body=ConnectionError("https://gbfs.lyft.com/?near=40.7580,-73.9855"))
    redis = fakeredis.FakeAsyncRedis(decode_responses=True)
    provider = BikesStubProvider(retrying_session(retries=0), now=Clock())

    async def cycle():
        await redis.sadd(keys.subscription(keys.BIKES), MIDTOWN, GRUNERLOKKA, "40.7580,-73.9855,oops")
        return await ProviderRunner(provider, redis).run_cycle()

    with caplog.at_level(logging.DEBUG):
        assert asyncio.run(cycle()) == 2

    assert any("Simulated bikes at 2 positions (1 with nothing near)" in message for message in caplog.messages)
    text = caplog.text
    for trace in ("40.758", "40.7580", "-73.9855", "73.98", "59.9227", "10.7586", MIDTOWN, GRUNERLOKKA):
        assert trace not in text, f"the logs mention {trace!r}:\n{text}"
