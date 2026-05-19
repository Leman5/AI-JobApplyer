from workflowai.discovery.boards.arbeitnow import ArbeitnowSource
from workflowai.discovery.boards.remoteok import RemoteOKSource
from workflowai.discovery.boards.remotive import RemotiveSource
from workflowai.discovery.boards.weworkremotely import WeWorkRemotelySource

BOARD_REGISTRY = {
    "remoteok": RemoteOKSource,
    "remotive": RemotiveSource,
    "arbeitnow": ArbeitnowSource,
    "wwr": WeWorkRemotelySource,
}

__all__ = [
    "ArbeitnowSource",
    "BOARD_REGISTRY",
    "RemoteOKSource",
    "RemotiveSource",
    "WeWorkRemotelySource",
]
