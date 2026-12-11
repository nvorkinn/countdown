"""The bikes stub, a dev-only stand-in for the bike-share provider: made-up New York bikes at `v1:bikes:<position>`.

DEV ONLY. It writes fake counts under the real keys, so it runs on the dev host alone (the compose profile `dev`, which
only dev's deploy turns on), and it goes as soon as the real bike-share provider (`bikes`, in Go) ships: two writers
on the same keys would fight.

For each position in `v1:sub:bikes` (the broker's: each touchscreen's bikes.position, "40.7580,-73.9855") it writes,
every minute, the Citi Bike stations within 1,000 metres with made-up counts, and a few made-up Lime e-bikes
(simulation.py). Where the stations are is real: Citi Bike's GBFS station_information (Lyft's GBFS 2.3 feed, found
through its gbfs.json), loaded when first needed and then daily. It never asks for station_status: the counts are made
up, which is what makes it a stub. If the stations can't be loaded, it uses the Midtown ones in the contract's example
(bikes.json) until they can, and tries again hourly. Each system's credit says the numbers are simulated, so the
tablet shows it.

A position says where a screen is, so nothing logged names one or its coordinates: only counts.

The HTTP calls are synchronous (requests), so the stations load in a worker thread (asyncio.to_thread).
"""

import asyncio
import logging
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any

from pydantic import ValidationError

from countdown_api import fixtures
from countdown_providers.bikes_stub.simulation import CITI_BIKE, Station, parse_position, simulate
from countdown_providers.config import Settings
from countdown_providers.runner import serve
from countdown_shared.core.http_session import DEFAULT_TIMEOUT, retrying_session
from countdown_shared.core.log_format import configure_logging, error_reason
from countdown_shared.store import keys

if TYPE_CHECKING:
    from collections.abc import Callable

    import requests

    from countdown_shared.store.bikes import StoredBikes

logger = logging.getLogger(__name__)

# Citi Bike's GBFS 2.3 discovery file (Lyft's feed for New York, "bkn"), which lists its station_information.
GBFS_URL = "https://gbfs.lyft.com/gbfs/2.3/bkn/gbfs.json"
# A generic client name: no person, no email.
HEADERS = {"User-Agent": "countdown-providers bikes-stub"}
# The feed's language to take station_information from, and the one to fall back on.
LANGUAGE = "en"
# How long a list of stations is kept before it's loaded again, and how soon to try again after a failed load.
STATIONS_MAX_AGE = timedelta(days=1)
RETRY_AFTER = timedelta(hours=1)


def station_information_url(gbfs: dict[str, Any]) -> str:
    """Return the station_information feed's URL from a GBFS 2.x gbfs.json, in LANGUAGE if it has it."""
    languages = gbfs["data"]
    feeds = (languages.get(LANGUAGE) or next(iter(languages.values())))["feeds"]
    return next(feed["url"] for feed in feeds if feed["name"] == "station_information")


def to_stations(station_information: dict[str, Any]) -> list[Station]:
    """Return the stations in a GBFS 2.x station_information, leaving out any without an id, a name or a place."""
    stations = []
    for item in station_information["data"]["stations"]:
        try:
            capacity = item.get("capacity")
            station = Station(
                id=str(item["station_id"]),
                name=str(item["name"]),
                latitude=float(item["lat"]),
                longitude=float(item["lon"]),
                capacity=int(capacity) if capacity is not None else None,
            )
        except KeyError, TypeError, ValueError:
            continue
        if station.id and station.name:
            stations.append(station)
    return stations


def fallback_stations() -> list[Station]:
    """Return Citi Bike's stations in the contract's example (bikes.json): six in Midtown Manhattan."""
    example = fixtures.load("bikes.json")
    return [
        Station(
            id=station["id"],
            name=station["name"],
            latitude=station["latitude"],
            longitude=station["longitude"],
            capacity=station["capacity"],
        )
        for position in example["positions"]
        for station in position["value"]["stations"]
        if station["system_id"] == CITI_BIKE
    ]


class BikesStubProvider:
    """Made-up bikes at each subscribed position, around Citi Bike's real stations.

    Its `name` is the source it reads, `bikes` (`v1:sub:bikes`), not the stub's own name (bikes-stub), as the runner
    reads the set by it.
    """

    name = keys.BIKES
    ttl_s = keys.BIKES_TTL_S
    # Most GBFS feeds' own ttl, and how often the real provider writes.
    interval_s = 60

    def __init__(self, session: requests.Session, now: Callable[[], datetime] = lambda: datetime.now(UTC)) -> None:
        """Load the stations through `session`; `now` stamps fetched_at and moves the simulation (for the tests)."""
        self.session = session
        self.now = now
        self.stations: list[Station] = []
        # When to load the stations next: at once, then daily (hourly after a failure).
        self.load_at: datetime | None = None

    def output_key(self, item_id: str) -> str:
        """Write to `v1:bikes:<position>`, the member exactly as the broker wrote it."""
        return keys.bikes(item_id)

    async def fetch(self, ids: list[str]) -> dict[str, StoredBikes]:
        """Make up the bikes at each position, leaving out (and counting) any member that isn't a position."""
        now = self.now()
        if self.load_at is None or now >= self.load_at:
            await asyncio.to_thread(self.load_stations, now)
        results: dict[str, StoredBikes] = {}
        unreadable = 0
        for member in ids:
            position = parse_position(member)
            if position is None:
                unreadable += 1
                continue
            try:
                results[member] = simulate(*position, self.stations, now)
            except ValidationError:  # not logged: its text quotes the input, coordinates and all
                unreadable += 1
        if unreadable:
            logger.warning("Left out %d of %d subscribed positions that couldn't be read", unreadable, len(ids))
        logger.debug(
            "Simulated bikes at %d positions (%d with nothing near): %d stations, %d vehicles",
            len(results),
            sum(1 for stored in results.values() if not stored.systems),
            sum(len(stored.stations) for stored in results.values()),
            sum(len(stored.vehicles) for stored in results.values()),
        )
        return results

    def load_stations(self, now: datetime) -> None:
        """Load Citi Bike's stations, keeping the last good list, or the example's if there is none, if that fails."""
        try:
            gbfs = self._get(GBFS_URL)
            stations = to_stations(self._get(station_information_url(gbfs)))
            if not stations:
                msg = "station_information has no stations"
                raise ValueError(msg)  # noqa: TRY301 -- handled with the request's own failures, just below
        except Exception as e:  # noqa: BLE001 -- the stub carries on with the stations it has
            if not self.stations:
                self.stations = fallback_stations()
            logger.warning(
                "Couldn't load Citi Bike's stations (%s); using %d until a retry in an hour",
                error_reason(e),
                len(self.stations),
            )
            self.load_at = now + RETRY_AFTER
            return
        self.stations = stations
        self.load_at = now + STATIONS_MAX_AGE
        logger.info("Loaded %d Citi Bike stations", len(stations))

    def _get(self, url: str) -> dict[str, Any]:
        response = self.session.get(url, headers=HEADERS, timeout=DEFAULT_TIMEOUT)
        response.raise_for_status()
        return response.json()


def main() -> None:
    """Run the `countdown-provider-bikes-stub` console script (dev only). Citi Bike's GBFS feed is keyless."""
    configure_logging()
    # countdown_shared's retrying session: retries connection errors and 502/503/504 with backoff.
    asyncio.run(serve(BikesStubProvider(retrying_session()), Settings.from_env()))


if __name__ == "__main__":
    main()
