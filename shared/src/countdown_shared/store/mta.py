"""What the MTA alerts provider stores for New York's notices: the subway's service alerts, for the whole subway at once.

The MTA's camsys/subway-alerts.json, a GTFS-realtime alerts feed as JSON, one MtaAlert per FeedEntity, kept to what a
notice board uses (its routes, its stops, its English texts and its active periods). Whoever shows them picks out
those about its own stations and their lines, and active now.

The value is the store contract's StoredMtaAlerts (countdown-api's store.yaml: `mta-alerts`), re-exported here; the
contract's mta_alerts.json (countdown_api.fixtures) is an example.
"""

from countdown_api.models import MtaActivePeriod, MtaAlert, StoredMtaAlerts

__all__ = ["MtaActivePeriod", "MtaAlert", "StoredMtaAlerts"]
