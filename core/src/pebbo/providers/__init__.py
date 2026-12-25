"""Asking a provider outside the home, only after a person agreed to it (decision 166).

Everything Pebbo thinks about stays at home unless someone turned this on. Then a single difficult
general question of that person may go to the one address the owner entered, with that person's own
key, and nothing else goes with it: no conversation, names, memories, devices or tools.

- ``pebbo.providers.privacy`` decides whether a question may leave at all. In doubt it stays.
- ``pebbo.providers.wire`` is the only code that connects to a provider.
- ``pebbo.providers.storage`` keeps providers, consents with their keys, and the log.
- ``pebbo.providers.service`` is the one switch in front of the language model. The chat calls it
  itself, a voice conversation through ``pebbo.providers.voice``.
- ``pebbo.providers.api`` serves the control centre.
"""
