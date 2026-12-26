"""Share the runtime guard between integrations, subscriptions and individual questions."""

import threading
from collections import Counter

from pebbo import netguard


class PublicHosts:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._users: dict[object, set[str]] = {}
        self._counts: Counter[str] = Counter()

    def update(self, user: object, hosts: set[str]) -> None:
        """Replace just this user's grants. Only the last release clears a host."""
        with self._lock:
            previous = self._users.pop(user, set())
            wanted = {host.lower() for host in hosts}
            if wanted:
                self._users[user] = wanted
            added, removed = wanted - previous, previous - wanted
            first = added - self._counts.keys()
            self._counts.update(added)
            self._counts.subtract(removed)
            last = {host for host in removed if not self._counts[host]}
            for host in last:
                del self._counts[host]
            if first:
                netguard.allow(first)
            if last:
                netguard.revoke(last)

    def close(self) -> None:
        with self._lock:
            if self._counts:
                netguard.revoke(self._counts)
            self._users.clear()
            self._counts.clear()
