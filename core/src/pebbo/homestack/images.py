"""The container images of the home stack, pinned by digest.

A version is only pinned after the audit described in ``docs/home-stack.md`` and once it has
been public for at least seven days. Changing a pin means repeating that audit.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date

MINIMUM_AGE_DAYS = 7
# The day the pins below were audited against the projects' sources.
AUDITED = date(2026, 12, 23)
# Hosts Docker contacts to download the images, and nothing else does.
REGISTRY_HOSTS = ("ghcr.io", "pkg-containers.githubusercontent.com")


@dataclass(frozen=True)
class PinnedImage:
    """One audited image version."""

    name: str
    repository: str
    version: str
    # Digest of the image index, valid for every platform the project publishes.
    digest: str
    published: date
    source: str
    licence: str
    # Compressed size for linux/amd64, for the preview.
    download_mb: int

    @property
    def reference(self) -> str:
        """The image as the compose file names it. Docker resolves the digest, the tag is for people."""
        return f"{self.repository}:{self.version}@{self.digest}"

    @property
    def age_days(self) -> int:
        """How long the version had been public when it was audited."""
        return (AUDITED - self.published).days


HOME_ASSISTANT = PinnedImage(
    name="Home Assistant",
    repository="ghcr.io/home-assistant/home-assistant",
    version="2026.12.2",
    digest="sha256:03c0f60f78b6957be16883a996aca11ba3b8bb9cdde4110e6f926a85cdcb2c6d",
    published=date(2026, 12, 10),
    source="https://github.com/home-assistant/core",
    licence="Apache-2.0",
    download_mb=692,
)

MUSIC_ASSISTANT = PinnedImage(
    name="Music Assistant",
    repository="ghcr.io/music-assistant/server",
    version="2.10.16",
    digest="sha256:438e425a7490754c6319e7fbacbbd409680922e22a10a991c6b4425101f9c3f6",
    published=date(2026, 12, 10),
    source="https://github.com/music-assistant/server",
    licence="Apache-2.0",
    download_mb=758,
)

IMAGES = (HOME_ASSISTANT, MUSIC_ASSISTANT)


def too_new() -> list[PinnedImage]:
    """Pins that were not public for long enough when they were audited."""
    return [image for image in IMAGES if image.age_days < MINIMUM_AGE_DAYS]
