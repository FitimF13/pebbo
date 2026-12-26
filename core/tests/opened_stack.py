"""The home stack as it will be once it is released (decision 202). Not a test.

Only this class opens the commands that Pebbo refuses. Give it a stand-in for Docker.
"""

from pebbo.homestack.stack import ClosedStack


class OpenedStack(ClosedStack):
    def _require_released(self, command: str) -> None:
        pass
