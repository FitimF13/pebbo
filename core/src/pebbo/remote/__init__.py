"""The way to this instance from outside the home network, over a relay (docs/relay.md).

Off until the owner enters the address of a relay and switches it on. Then the core connects to that
one host and to no other, and listens nowhere.

- :mod:`pebbo.remote.storage`: the relay's address and this instance's place there.
- :mod:`pebbo.remote.link`: the connection to the relay.
- :mod:`pebbo.remote.channel`: one phone's connection, until its session or its pairing ends.
- :mod:`pebbo.remote.gate`: which requests may come this way, and carrying them out.
- :mod:`pebbo.remote.session`: the protection between a phone and this core.
- :mod:`pebbo.remote.api`: the switch in the control centre.
"""
