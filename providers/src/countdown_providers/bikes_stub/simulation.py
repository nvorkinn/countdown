"""The stub's pure part: a position, Citi Bike's stations and the time in; the contract's StoredBikes out.

Nothing here is real but where the stations are. What each station has, and Lime's dockless e-bikes around the
position, are made up, and the same for everyone who asks at the same minute: every number comes from a SHA-256 of the
station's id (or the position) and what it's for, never from `random`, so two processes, or a test, agree. A count
drifts with the minute along a slow wave, by one bike at a time, so now and then a station's count changes and the
tablet's pins hop.

Each station sits in one of a few states, by its id: about 1 in 7 empty (no bikes, for good), about 1 in 5 low (1 to 3),
the rest with 4 or more, some of those full. About 1 in 25 is out of service, renting nothing and taking nothing back.
Its bikes are a mix of classic bikes and e-bikes.

A position more than SERVICE_RADIUS_M from every station is outside New York: it's written with no systems, stations or
vehicles, as the real provider would write it.
"""

import hashlib
import math
from dataclasses import dataclass
from datetime import datetime, timedelta

from countdown_shared.store.bikes import (
    BikePosition,
    BikeStation,
    BikeSystem,
    BikeVehicle,
    StoredBikes,
    VehicleCounts,
)

# The systems, by the ids the contract's example (bikes.json) gives them.
CITI_BIKE = "lyft_nyc"
LIME = "lime_new_york"
# Each system's credit, which the Bikes tab shows under the map: here, that its numbers are made up.
SYSTEMS = {
    CITI_BIKE: BikeSystem(id=CITI_BIKE, name="Citi Bike", operator="Lyft", attribution="Simulated counts (dev stub)"),
    LIME: BikeSystem(id=LIME, name="Lime", operator="Lime", attribution="Simulated vehicles (dev stub)"),
}

# The contract's limits: stations and vehicles within 1,000 metres, at most 30 and 50 of them.
STATION_RADIUS_M = 1000
MAX_STATIONS = 30
MAX_VEHICLES = 50
# Lime's made-up e-bikes are placed within VEHICLE_SPREAD_M of the position and nudged by up to VEHICLE_NUDGE_M each
# way, so none strays past VEHICLE_RADIUS_M.
VEHICLE_RADIUS_M = 800
VEHICLE_SPREAD_M = 700
VEHICLE_NUDGE_M = 30
# How many Lime vehicles a position gets: MIN_VEHICLES and up to VEHICLE_COUNT_SPREAD more.
MIN_VEHICLES = 3
VEHICLE_COUNT_SPREAD = 5
# A position this far from every station is outside New York, and gets nothing.
SERVICE_RADIUS_M = 3000

# One step of the simulation: the provider's cycle.
STEP_S = 60
# How many docks to simulate a station with when its feed doesn't say (and then report none).
DEFAULT_CAPACITY = 19

# A station's state, by its id: the share out of service, empty and low (the rest has plenty).
OUT_OF_SERVICE_SHARE = 1 / 25
EMPTY_SHARE = 0.14
LOW_SHARE = 0.18
LOW_MAX = 3
PLENTY_MIN = LOW_MAX + 1
# The waves the counts drift along: up to this many bikes either way, over a period of this many steps. The fastest
# wave moves a count by less than one bike a step, so a count only ever changes by one.
LOW_DRIFT = 1
PLENTY_DRIFT = 2
EBIKE_DRIFT = 1
MIN_PERIOD = 30
PERIOD_SPREAD = 60
# The share of a station's bikes that are e-bikes: from MIN_EBIKES and up to EBIKE_SPREAD more.
MIN_EBIKES = 0.1
EBIKE_SPREAD = 0.4
# How long before fetched_at a station last reported, at most.
REPORT_LAG_S = 55
# A Lime vehicle's range on its battery, in metres: from MIN_RANGE_M and up to RANGE_SPREAD_M more, drifting by up to
# RANGE_DRIFT_M, to the nearest RANGE_STEP_M.
MIN_RANGE_M = 5000
RANGE_SPREAD_M = 40000
RANGE_DRIFT_M = 3000
RANGE_STEP_M = 100
# The share of positions whose first Lime vehicle is a scooter.
SCOOTER_SHARE = 0.5

# For distances: the Earth's mean radius, and metres per degree of latitude.
EARTH_RADIUS_M = 6_371_008.8
METRES_PER_DEGREE = math.pi * EARTH_RADIUS_M / 180


@dataclass(frozen=True)
class Station:
    """A Citi Bike docking station, from GBFS's station_information: where it is, its name and its size."""

    id: str
    name: str
    latitude: float
    longitude: float
    # How many docks it has; None where its feed doesn't say.
    capacity: int | None


@dataclass(frozen=True)
class Stock:
    """What a station has now, made up."""

    bike: int
    ebike: int
    in_service: bool


def parse_position(member: str) -> tuple[float, float] | None:
    """Return the latitude and longitude of a `v1:sub:bikes` member ("40.7580,-73.9855"), or None if it isn't one."""
    parts = member.split(",")
    if len(parts) != 2:  # noqa: PLR2004 -- a latitude and a longitude
        return None
    try:
        latitude, longitude = float(parts[0]), float(parts[1])
    except ValueError:
        return None
    if not (math.isfinite(latitude) and math.isfinite(longitude)):
        return None
    if not (-90 <= latitude <= 90 and -180 <= longitude <= 180):  # noqa: PLR2004 -- a latitude's and a longitude's range
        return None
    return latitude, longitude


def distance_m(latitude: float, longitude: float, other_latitude: float, other_longitude: float) -> float:
    """Return the distance between two points as the crow flies, in metres (the haversine formula)."""
    phi1, phi2 = math.radians(latitude), math.radians(other_latitude)
    d_phi = phi2 - phi1
    d_lambda = math.radians(other_longitude - longitude)
    a = math.sin(d_phi / 2) ** 2 + math.cos(phi1) * math.cos(phi2) * math.sin(d_lambda / 2) ** 2
    return 2 * EARTH_RADIUS_M * math.asin(min(1.0, math.sqrt(a)))


def unit(*parts: object) -> float:
    """Return a number in [0, 1) that `parts` always give: the first 8 bytes of their SHA-256, as a fraction."""
    digest = hashlib.sha256(":".join(str(part) for part in parts).encode()).digest()
    return int.from_bytes(digest[:8], "big") / 2**64


def drift(seed: str, step: int) -> float:
    """Return where `seed`'s slow wave is at `step`, from -1 to 1.

    Its period, MIN_PERIOD to MIN_PERIOD + PERIOD_SPREAD steps, and its phase are the seed's.
    """
    period = MIN_PERIOD + PERIOD_SPREAD * unit(seed, "period")
    return math.sin(2 * math.pi * (step / period + unit(seed, "phase")))


def wave(seed: str, step: int, amplitude: int) -> int:
    """Return `seed`'s drift at `step` in whole bikes, from -amplitude to amplitude.

    Up to PLENTY_DRIFT it moves less than one a step, so a count it's added to changes by one at a time, now and then.
    """
    return round(amplitude * drift(seed, step))


def step_of(now: datetime) -> int:
    """Return the simulation's step at `now`: the minutes since the epoch."""
    return int(now.timestamp() // STEP_S)


def stock(station_id: str, capacity: int, step: int) -> Stock:
    """Return what the station `station_id`, with `capacity` docks, has at `step`: the same for the same arguments."""
    in_service = unit(station_id, "service") >= OUT_OF_SERVICE_SHARE
    state = unit(station_id, "state")
    base = unit(station_id, "base")
    if state < EMPTY_SHARE:
        total = 0
    elif state < EMPTY_SHARE + LOW_SHARE:
        total = min(capacity, clamp(1 + int(base * LOW_MAX) + wave(station_id, step, LOW_DRIFT), 1, LOW_MAX))
    else:
        low = min(PLENTY_MIN, capacity)
        total = clamp(low + int(base * (capacity - low + 1)) + wave(station_id, step, PLENTY_DRIFT), low, capacity)
    share = MIN_EBIKES + EBIKE_SPREAD * unit(station_id, "ebikes")
    ebike = clamp(round(total * share) + wave(f"{station_id}:ebike", step, EBIKE_DRIFT), 0, total)
    return Stock(bike=total - ebike, ebike=ebike, in_service=in_service)


def clamp(value: int, low: int, high: int) -> int:
    """Return `value`, kept from `low` to `high`."""
    return max(low, min(high, value))


def to_station(station: Station, distance: int, now: datetime) -> BikeStation:
    """Return `station`, `distance` metres from the position, with what it has at `now`, as the contract stores it."""
    capacity = station.capacity if station.capacity and station.capacity > 0 else None
    has = stock(station.id, capacity or DEFAULT_CAPACITY, step_of(now))
    lag = timedelta(seconds=int(REPORT_LAG_S * unit(station.id, step_of(now), "reported")))
    return BikeStation(
        system_id=CITI_BIKE,
        id=station.id,
        name=station.name,
        latitude=station.latitude,
        longitude=station.longitude,
        distance=distance,
        capacity=capacity,
        available=VehicleCounts(bike=has.bike, ebike=has.ebike, scooter=0, cargo_bike=0, moped=0, other=0),
        docks_available=None if capacity is None else capacity - has.bike - has.ebike,
        renting=has.in_service,
        returning=has.in_service,
        reported_at=now.replace(microsecond=0) - lag,
    )


def vehicles_near(latitude: float, longitude: float, now: datetime) -> list[BikeVehicle]:
    """Return Lime's made-up vehicles around a position at `now`, nearest first: a few e-bikes, perhaps a scooter.

    Each is somewhere of the position's own (by a hash of it), nudged a little each step.
    """
    seed = f"{latitude:.4f},{longitude:.4f}"
    step = step_of(now)
    vehicles = []
    for index in range(MIN_VEHICLES + int(VEHICLE_COUNT_SPREAD * unit(seed, "vehicles"))):
        vehicle = f"{seed}:{index}"
        bearing = 2 * math.pi * unit(vehicle, "bearing")
        # The square root spreads them evenly over the disc rather than bunching them at the middle.
        reach = VEHICLE_SPREAD_M * math.sqrt(unit(vehicle, "reach"))
        north = reach * math.cos(bearing) + VEHICLE_NUDGE_M * drift(f"{vehicle}:north", step)
        east = reach * math.sin(bearing) + VEHICLE_NUDGE_M * drift(f"{vehicle}:east", step)
        vehicle_latitude = round(latitude + north / METRES_PER_DEGREE, 5)
        vehicle_longitude = round(longitude + east / (METRES_PER_DEGREE * math.cos(math.radians(latitude))), 5)
        distance = round(distance_m(latitude, longitude, vehicle_latitude, vehicle_longitude))
        if distance > VEHICLE_RADIUS_M:
            continue
        range_m = MIN_RANGE_M + RANGE_SPREAD_M * unit(vehicle, "range") + RANGE_DRIFT_M * drift(vehicle, step)
        scooter = index == 0 and unit(seed, "scooter") < SCOOTER_SHARE
        vehicles.append(
            BikeVehicle(
                system_id=LIME,
                kind="scooter" if scooter else "ebike",
                latitude=vehicle_latitude,
                longitude=vehicle_longitude,
                distance=distance,
                range=round(range_m / RANGE_STEP_M) * RANGE_STEP_M,
            )
        )
    vehicles.sort(key=lambda vehicle: vehicle.distance)
    return vehicles[:MAX_VEHICLES]


def simulate(latitude: float, longitude: float, stations: list[Station], now: datetime) -> StoredBikes:
    """Return what the stub stores for a position at `now`, from Citi Bike's `stations` (where they are).

    The stations within STATION_RADIUS_M, nearest first, at most MAX_STATIONS, with made-up counts, and Lime's made-up
    vehicles. Outside New York (no station within SERVICE_RADIUS_M), nothing.
    """
    position = BikePosition(latitude=latitude, longitude=longitude)
    by_distance = sorted(
        ((distance_m(latitude, longitude, station.latitude, station.longitude), station) for station in stations),
        key=lambda pair: (pair[0], pair[1].id),
    )
    if not by_distance or by_distance[0][0] > SERVICE_RADIUS_M:
        return StoredBikes(fetched_at=now, position=position, systems=[], stations=[], vehicles=[])
    near = [
        to_station(station, round(distance), now)
        for distance, station in by_distance
        if round(distance) <= STATION_RADIUS_M
    ][:MAX_STATIONS]
    vehicles = vehicles_near(latitude, longitude, now)
    systems = [SYSTEMS[CITI_BIKE]] * bool(near) + [SYSTEMS[LIME]] * bool(vehicles)
    return StoredBikes(fetched_at=now, position=position, systems=systems, stations=near, vehicles=vehicles)
