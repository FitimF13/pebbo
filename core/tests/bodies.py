"""Paired bodies for tests, without their firmware."""

import sqlite3
from contextlib import closing
from pathlib import Path

from pebbo.devices import gateway
from pebbo.store import Device, Store, hash_of_token

# By the hash that the core keeps. The core itself cannot tell a token.
_tokens: dict[str, str] = {}


def pair_body(store: Store, number: int = 1, client: str = "") -> Device:
    """Body ``number`` shows a code, the owner enters it, and the body fetches its token.

    ``client`` is the name that the body made up for itself. With an erased flash it has another one.
    """
    code, secret = f"{number:06d}", hash_of_token(f"synthetic secret {number}")
    names = f"02:00:00:00:00:{number:02x}", client or f"client-{number}"
    store.request_pairing(*names, "box", code, 1e12, secret)
    assert gateway.pair(store, code) is not None
    handed = store.hand_over(*names, secret)
    assert handed is not None
    device, token = handed
    _tokens[device.token_hash or ""] = token
    return device


def token_of(device: Device) -> str:
    return _tokens[device.token_hash or ""]


def earlier_bodies(database: Path, tokens: list[str]) -> None:
    """Turn a database without bodies into one of a core that stored tokens as it issued them."""
    with closing(sqlite3.connect(database)) as db, db:
        db.execute("ALTER TABLE devices DROP COLUMN token_hash")
        db.execute("DROP TABLE body_pairings")
        db.executemany(
            "INSERT INTO devices (device_id, client_id, name, board, status, token, created_at) "
            "VALUES (?, ?, 'Küche', 'box', 'paired', ?, 1)",
            [(f"02:00:00:00:00:{n:02x}", f"client-{n}", token) for n, token in enumerate(tokens, 1)],
        )
    with closing(sqlite3.connect(database)) as db:
        # A token that ended before. The place that held it was released, not overwritten.
        db.execute("PRAGMA secure_delete = OFF")
        db.execute("UPDATE devices SET board = ?", (f"{ENDED}-" * 2000,))
        db.commit()
        db.execute("UPDATE devices SET board = 'box'")
        db.commit()


ENDED = "synthetic-ended-token"
