"""What a bike-share provider stores for a touchscreen's bikes card and Bikes tab: the shared bikes near a position.

The docking stations within 1,000 metres of the position, nearest first, with what each has to rent and room to
return, and the vehicles parked away from any station, nearest first, from every GBFS system with any there. A
position with nothing near is still written, with no systems, stations or vehicles.

The value is the store contract's StoredBikes (countdown-api's store.yaml: `bikes`), re-exported here; the contract's
bikes.json (countdown_api.fixtures) is an example.
"""

from countdown_api.models import BikePosition, BikeStation, BikeSystem, BikeVehicle, StoredBikes, VehicleCounts

__all__ = ["BikePosition", "BikeStation", "BikeSystem", "BikeVehicle", "StoredBikes", "VehicleCounts"]
