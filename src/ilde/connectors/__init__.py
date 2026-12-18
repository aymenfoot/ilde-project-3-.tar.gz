"""Built-in connector families. Importing this package registers all of them."""

from .base import Connector, FetchResult, FetchedItem, get_connector, register_connector, registered_connectors
from .bsky_jetstream import BlueskyJetstreamConnector
from .http import HttpFetcher
from .rest_json import RestJsonConnector
from .rss_atom import RSSAtomConnector
from .rsshub import RSSHubConnector
from .websub import WebSubConnector, discover_hub, verify_signature

__all__ = [
    "Connector",
    "FetchedItem",
    "FetchResult",
    "HttpFetcher",
    "RSSAtomConnector",
    "RestJsonConnector",
    "RSSHubConnector",
    "BlueskyJetstreamConnector",
    "WebSubConnector",
    "discover_hub",
    "verify_signature",
    "get_connector",
    "register_connector",
    "registered_connectors",
]
