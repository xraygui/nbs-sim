"""
Read-only caproto channels, for PV databases built directly from channel
objects rather than from a PVGroup (the beam map IOC, the SIMCTL: effects).
"""

from caproto import (
    AccessRights,
    ChannelChar,
    ChannelDouble,
    ChannelEnum,
    ChannelInteger,
    ChannelString,
)


class _ReadOnly:
    def check_access(self, hostname, username):
        return AccessRights.READ


class ReadOnlyEnum(_ReadOnly, ChannelEnum):
    pass


class ReadOnlyChar(_ReadOnly, ChannelChar):
    pass


class ReadOnlyString(_ReadOnly, ChannelString):
    pass


class ReadOnlyDouble(_ReadOnly, ChannelDouble):
    pass


class ReadOnlyInteger(_ReadOnly, ChannelInteger):
    pass
