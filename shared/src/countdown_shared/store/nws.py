"""What the NWS provider stores for a US notice board: the National Weather Service's alerts at its ZIP code's place.

api.weather.gov's /alerts/active?point=<latitude>,<longitude>, each Feature's properties kept to those a notice board
uses, under the NWS's own names (its CAP fields). A place with none in force is still written, with none.

The value is the store contract's StoredNwsAlerts (countdown-api's store.yaml: `nws`), re-exported here; the
contract's nws.json (countdown_api.fixtures) is an example.
"""

from countdown_api.models import NwsAlert, StoredNwsAlerts

__all__ = ["NwsAlert", "StoredNwsAlerts"]
