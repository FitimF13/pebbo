"""Pack Pebbo's faces and the font into the format of xiaozhi-esp32's assets partition.

The firmware reads a table of files, each with its size and position, and an ``index.json``
that names the font and the faces. xiaozhi-esp32's own packer needs numpy and Pillow for
image conversions that Pebbo does not use, so this is the plain part of it, without packages.
"""

from __future__ import annotations

import json
import struct
from pathlib import Path

SKIN = {"text_color": "#FFE9CC", "background_color": "#000000"}
NAME_LENGTH = 32
FILE_MARK = b"ZZ"
PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"


def _size(name: str, content: bytes) -> tuple[int, int]:
    """Width and height of a PNG; other files have none."""
    if not name.endswith(".png"):
        return 0, 0
    if not content.startswith(PNG_SIGNATURE) or content[12:16] != b"IHDR":
        raise ValueError(f"Not a PNG image: {name}")
    width, height = struct.unpack(">II", content[16:24])
    return width, height


def index(font: str, faces: list[str]) -> bytes:
    """The list of what is in the partition: black background, no subtitles."""
    content = {
        "version": 1,
        "text_font": font,
        "emoji_collection": [{"name": Path(face).stem, "file": face} for face in faces],
        "hide_subtitle": True,
        "skin": {"light": SKIN, "dark": SKIN},
    }
    return (json.dumps(content, indent=4) + "\n").encode()


def pack(files: dict[str, bytes]) -> bytes:
    """The partition's content: file count, checksum, length, table of files, files."""
    table, data = bytearray(), bytearray()
    for name in sorted(files, key=lambda name: (Path(name).suffix, Path(name).stem)):
        encoded = name.encode()
        if len(encoded) >= NAME_LENGTH:
            raise ValueError(f"File name too long for the firmware: {name}")
        content = files[name]
        width, height = _size(name, content)
        table += encoded.ljust(NAME_LENGTH, b"\0")
        table += struct.pack("<IIHH", len(content), len(data), width, height)
        data += FILE_MARK + content
    body = bytes(table + data)
    return struct.pack("<III", len(files), sum(body) & 0xFFFF, len(body)) + body


def build(faces: Path, font: Path) -> bytes:
    images = sorted(faces.glob("*.png"))
    if not images:
        raise ValueError(f"No faces in {faces}")
    files = {image.name: image.read_bytes() for image in images}
    files[font.name] = font.read_bytes()
    files["index.json"] = index(font.name, [image.name for image in images])
    return pack(files)
