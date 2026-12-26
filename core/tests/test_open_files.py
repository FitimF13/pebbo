"""Windows refuses to replace or rename a file while another program has it open (decision 168).

Everything here is made up and in a fresh temporary directory. Except in the Windows tests at the
end, refusals are simulated the same way on every system and pass on a clock of the test's own.
"""

from __future__ import annotations

import contextlib
import errno
import io
import os
import sys
import time
import urllib.request
from collections.abc import Callable, Iterator, Mapping
from contextlib import closing
from dataclasses import dataclass, field
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from clients import local_client
from test_backup import PASSWORD, clean_process, data_dir, database, items, password_file, target, text
from test_credentials import legacy_instance, protected_instance
from test_homestack_files import _changed_stack, _stack
from test_identity import give_identity, new_instance
from test_restore import Cli, cli, home_network, inside, into

from pebbo import files, identity, runtime, settings, vault
from pebbo.app import create_app
from pebbo.homestack import helper, layout, stack
from pebbo.homestack.container import snapshot
from pebbo.homestack.layout import Settings
from pebbo.setup import backup, credentials, restore
from pebbo.setup.report import Report
from pebbo.store import Store

# The fixtures of the backup and restore tests.
__all__ = ["clean_process", "cli", "data_dir", "database", "home_network", "into"]
__all__ += ["password_file", "target"]

FOR_GOOD = float("inf")
STAMP = "20270101T000000Z"
windows = pytest.mark.skipif(sys.platform != "win32", reason="only Windows refuses for an open file")


@dataclass
class Clock:
    """Time that passes only while somebody waits."""

    waits: list[float] = field(default_factory=list)
    # What another program does during the wait.
    meanwhile: Callable[[], object] = lambda: None

    def monotonic(self) -> float:
        return sum(self.waits)

    def sleep(self, seconds: float) -> None:
        self.waits.append(seconds)
        self.meanwhile()


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> Clock:
    """The wait of Windows on every system."""
    own = Clock()
    monkeypatch.setattr(files, "WAITS", True)
    monkeypatch.setattr(files, "time", own)
    real = SimpleNamespace(strftime=time.strftime, gmtime=time.gmtime)
    monkeypatch.setattr(
        snapshot, "time", SimpleNamespace(monotonic=own.monotonic, sleep=own.sleep, **vars(real))
    )
    return own


@pytest.fixture
def refuse(monkeypatch: pytest.MonkeyPatch, clock: Clock) -> Callable[[str, float], list[str]]:
    """Refuse every file with this name to be moved, or to be moved there, for so many seconds."""

    def begin(name: str, seconds: float) -> list[str]:
        refused: list[str] = []
        since: list[float] = []
        for way in ("replace", "rename", "link"):
            real = getattr(os, way)

            def move(source: Any, goal: Any, *rest: Any, real: Any = real, **options: Any) -> None:
                if name in (Path(source).name, Path(goal).name):
                    since.append(clock.monotonic())
                    if clock.monotonic() - since[0] < seconds:
                        refused.append(name)
                        raise PermissionError(errno.EACCES, "synthetic")
                real(source, goal, *rest, **options)

            monkeypatch.setattr(os, way, move)
        return refused

    return begin


# Every place ------------------------------------------------------------------------


@dataclass(frozen=True)
class Place:
    """Something Pebbo puts in its place, and how that shows."""

    name: str
    work: Callable[[], object]
    done: Callable[[], bool]
    error: type[BaseException]
    message: str | None = None
    # What a failed attempt leaves on purpose, besides everything of before.
    leaves: tuple[str, ...] = ()
    # What a failed attempt uses up on purpose.
    uses: tuple[str, ...] = ()
    limit: float = files.FILE_WAIT_SECONDS


def save_settings(root: Path) -> Place:
    file = settings.load(root).changed({"port": "8300"})
    file.save()
    return Place(
        "settings.json",
        file.changed({"port": "8301"}).save,
        lambda: settings.load(root).values == {"port": "8301"},
        PermissionError,
        leaves=("settings.json.bak",),
    )


def rotate_key(root: Path) -> Place:
    keyring = vault.create_keyring(root / "keys")
    later = keyring.with_new_key()
    return Place(
        vault.KEY_FILE,
        lambda: vault.replace_keyring(root / "keys", later),
        lambda: vault.load_keyring(root / "keys") == later,
        vault.VaultError,
        "could not be saved",
    )


def install_key(root: Path) -> Place:
    keyring = vault.Keyring.generate()
    vault.private_directory(root / "keys")
    return Place(
        vault.KEY_FILE,
        lambda: vault.install_keyring(root / "keys", keyring.document()),
        lambda: vault.load_keyring(root / "keys") == keyring,
        vault.VaultError,
        "could not be saved",
    )


def request_identity(root: Path) -> Place:
    database = new_instance(root)
    give_identity(database)
    return Place(
        identity.CHANGE_FILE,
        lambda: identity.request_change(database),
        lambda: (identity.default_directory(root) / identity.CHANGE_FILE).exists(),
        identity.IdentityError,
        "No request is open",
    )


def claim_request(root: Path) -> Place:
    database = new_instance(root)
    before, change = give_identity(database), identity.request_change(database)
    return Place(
        identity.CHANGE_FILE,
        lambda: identity.confirm_change(database, change.code),
        lambda: identity.load(database).fingerprint != before.fingerprint,
        identity.IdentityError,
        "stays open",
    )


def replace_identity(root: Path) -> Place:
    database = new_instance(root)
    before, change = give_identity(database), identity.request_change(database)
    return Place(
        identity.IDENTITY_FILE,
        lambda: identity.confirm_change(database, change.code),
        lambda: identity.load(database).fingerprint != before.fingerprint,
        identity.IdentityError,
        "as it was",
        uses=(f"identity/{identity.CHANGE_FILE}",),
    )


def first_identity(root: Path) -> Place:
    database = new_instance(root)
    change = identity.request_change(database)
    return Place(
        identity.IDENTITY_FILE,
        lambda: identity.confirm_change(database, change.code),
        lambda: bool(identity.load(database).fingerprint),
        identity.IdentityError,
        "as it was",
        uses=(f"identity/{identity.CHANGE_FILE}",),
    )


def mark_stack(root: Path) -> Place:
    return Place(
        "marker",
        lambda: layout.publish(root / "marker", "synthetic\n"),
        lambda: (root / "marker").read_bytes() == b"synthetic\n",
        PermissionError,
    )


def update_stack(root: Path) -> Place:
    _changed_stack(root)
    # Whatever is replaced before the refused file is new by then, so take the first one.
    first = next(name for name in layout.managed_files(Settings()) if name != layout.COMPOSE_FILE)
    return Place(
        Path(first).name,
        lambda: layout.write(root, Settings(), STAMP),
        lambda: layout.pending(root, Settings()) == ([], []),
        PermissionError,
        # The folder of what a change replaces, with the copy made before the swap.
        leaves=(f"replaced/{STAMP}/",),
    )


def seed_stack(root: Path) -> Place:
    layout.write(root, Settings(), STAMP)
    name = f"{layout.HOME_ASSISTANT}/automations.yaml"
    (root / name).unlink()
    return Place(
        "automations.yaml",
        lambda: layout.write(root, Settings(), STAMP),
        lambda: (root / name).read_bytes() == b"[]\n",
        PermissionError,
    )


def store_token(root: Path) -> Place:
    stack._write_secret(root / "token", "earlier")
    return Place(
        "token",
        lambda: stack._write_secret(root / "token", "synthetic"),
        lambda: (root / "token").read_bytes() == b"synthetic",
        PermissionError,
    )


def copy_database(root: Path) -> Place:
    database = root / "pebbo.sqlite3"
    legacy_instance(database)
    vault.private_directory(root / "backups")
    name = f"pebbo-{STAMP}-synthetic.sqlite3"
    return Place(
        name,
        lambda: credentials.snapshot(database, "synthetic"),
        lambda: (root / "backups" / name).exists(),
        vault.VaultError,
        "Nothing was changed",
    )


def archive_home(root: Path) -> Place:
    _stack(root)
    (root / "backups").mkdir()
    return Place(
        "synthetic.tar.gz",
        lambda: snapshot.create(root, "synthetic"),
        lambda: snapshot.names(root) == ["synthetic"],
        PermissionError,
        limit=snapshot.MOVE_SECONDS,
    )


def finish_download(root: Path) -> Place:
    (root / "model").write_bytes(b"earlier")
    return Place(
        "model",
        lambda: runtime.download("https://synthetic.invalid/model", root / "model"),
        lambda: (root / "model").read_bytes() == b"synthetic",
        PermissionError,
        leaves=("model.part",),  # As after every download that fails. The next one starts it anew.
    )


class Failed(Exception):
    """A command that reports its failure instead of raising it."""


def succeeded(report: Report) -> None:
    if not report.ok:
        raise Failed(" ".join(item.message for item in report.items))


def as_on_windows(monkeypatch: pytest.MonkeyPatch) -> None:
    """Give a backup and a restored folder their names the way Windows needs it, on every system."""
    monkeypatch.setattr(backup, "sys", SimpleNamespace(platform="win32", stdin=sys.stdin))


def backed_up(root: Path) -> tuple[Path, Path]:
    """An instance, and the file with the password of its backups."""
    protected_instance(root / "instance" / "pebbo.sqlite3")
    secret = root / "password.txt"
    secret.write_text(PASSWORD, encoding="utf-8")
    return root / "instance", secret


def finish_backup(root: Path) -> Place:
    instance, secret = backed_up(root)
    file = root / "synthetic.backup"
    return Place(
        file.name,
        lambda: succeeded(backup.create(instance, file, {}, secret)),
        lambda: backup.verify(instance, file, secret).ok,
        Failed,
        r"could not be read or written \(PermissionError\)",
    )


def publish_restore(root: Path) -> Place:
    instance, secret = backed_up(root)
    file = root / "synthetic.backup"
    succeeded(backup.create(instance, file, {}, secret))
    return Place(
        "restored",
        lambda: succeeded(restore.restore(file, root / "restored", secret)),
        lambda: vault.load_keyring(root / "restored" / "keys") is not None,
        Failed,
        r"could not be read or written \(PermissionError\)",
    )


PLACES = [
    save_settings,
    rotate_key,
    install_key,
    request_identity,
    claim_request,
    replace_identity,
    first_identity,
    mark_stack,
    update_stack,
    seed_stack,
    store_token,
    copy_database,
    archive_home,
    finish_download,
    finish_backup,
    publish_restore,
]


@pytest.fixture
def place(request: pytest.FixtureRequest, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Place:
    monkeypatch.setattr(urllib.request, "urlopen", lambda *_, **__: io.BytesIO(b"synthetic"))
    fixed = SimpleNamespace(gmtime=time.gmtime, strftime=lambda *_: STAMP, time=time.time)
    monkeypatch.setattr(credentials, "time", fixed)
    as_on_windows(monkeypatch)
    build: Callable[[Path], Place] = request.param
    (tmp_path / "work").mkdir()
    return build(tmp_path / "work")


def tree(root: Path) -> dict[str, bytes]:
    return {
        path.relative_to(root).as_posix(): path.read_bytes() for path in root.rglob("*") if path.is_file()
    }


each_place = pytest.mark.parametrize("place", PLACES, indirect=True, ids=lambda build: build.__name__)


@each_place
def test_a_refusal_that_passes_is_waited_for(
    place: Place, clock: Clock, refuse: Callable[[str, float], list[str]], tmp_path: Path
) -> None:
    refused = refuse(place.name, 1.0)
    place.work()
    assert refused and place.done()
    assert 1.0 <= sum(clock.waits) < 1.3
    left = [name for name in tree(tmp_path / "work") if name.endswith((".partial", ".part", ".unfinished"))]
    assert not left


@each_place
def test_a_refusal_that_lasts_fails_as_before_and_changes_nothing(
    place: Place, clock: Clock, refuse: Callable[[str, float], list[str]], tmp_path: Path
) -> None:
    before = tree(tmp_path / "work")
    refuse(place.name, FOR_GOOD)
    with pytest.raises(place.error, match=place.message):
        place.work()
    after = tree(tmp_path / "work")
    assert place.limit <= sum(clock.waits) < place.limit + 0.3
    assert {name: data for name, data in before.items() if after.get(name) != data}.keys() == set(place.uses)
    assert [name for name in after if name not in before and not name.startswith(place.leaves or "?")] == []


# The helper ------------------------------------------------------------------------


@pytest.mark.parametrize("held", [True, False], ids=["and the file is in use", "only"])
@pytest.mark.parametrize("move", [files.rename, files.give_name])
def test_a_name_that_is_taken_is_refused_without_waiting(
    tmp_path: Path, clock: Clock, monkeypatch: pytest.MonkeyPatch, move: Callable[..., None], held: bool
) -> None:
    """Windows reports only the open source if both are true."""
    if move is files.rename and not held and sys.platform != "win32":
        pytest.skip("a plain rename replaces a file here")
    source, taken = tmp_path / "new", tmp_path / "taken"
    source.write_bytes(b"new")
    taken.write_bytes(b"of someone else")

    def in_use(*_: Any) -> None:
        raise PermissionError(errno.EACCES, "synthetic")

    if held:
        monkeypatch.setattr(os, "rename", in_use)
        monkeypatch.setattr(os, "link", in_use)
    with pytest.raises(FileExistsError):
        move(source, taken)
    assert not clock.waits
    assert (source.read_bytes(), taken.read_bytes()) == (b"new", b"of someone else")


def test_a_name_that_is_taken_during_the_wait_ends_it(
    tmp_path: Path, clock: Clock, refuse: Callable[[str, float], list[str]]
) -> None:
    source, goal = tmp_path / "new", tmp_path / "goal"
    source.write_bytes(b"new")
    refuse("new", FOR_GOOD)
    clock.meanwhile = lambda: goal.write_bytes(b"of someone else")
    with pytest.raises(FileExistsError):
        files.give_name(source, goal)
    assert len(clock.waits) == 1 and goal.read_bytes() == b"of someone else"


@pytest.mark.parametrize("existed", [True, False])
def test_what_another_program_writes_during_the_wait_is_not_overwritten(
    tmp_path: Path, clock: Clock, refuse: Callable[[str, float], list[str]], existed: bool
) -> None:
    source, goal = tmp_path / "new", tmp_path / "goal"
    source.write_bytes(b"new")
    if existed:
        goal.write_bytes(b"earlier")
    refuse("goal", 0.05)  # The next attempt would succeed.
    clock.meanwhile = lambda: goal.write_bytes(b"written meanwhile")
    with pytest.raises(PermissionError):
        files.replace(source, goal)
    assert goal.read_bytes() == b"written meanwhile" and source.exists()


def test_other_systems_try_once(
    tmp_path: Path, clock: Clock, refuse: Callable[[str, float], list[str]], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(files, "WAITS", False)
    refused = refuse("new", FOR_GOOD)
    for move in (files.replace, files.rename, files.give_name):
        with pytest.raises(PermissionError):
            move(tmp_path / "new", tmp_path / "goal")
    assert len(refused) == 3 and not clock.waits


def test_only_a_refused_access_is_waited_for(tmp_path: Path, clock: Clock) -> None:
    for move in (files.replace, files.rename, files.give_name):
        with pytest.raises(FileNotFoundError):
            move(tmp_path / "missing", tmp_path / "goal")
    assert not clock.waits


# Callers with a lock or an existing target ----------------------------------------------


def test_the_running_core_never_waits_for_its_key_file(
    tmp_path: Path, clock: Clock, refuse: Callable[[str, float], list[str]]
) -> None:
    """It writes its first key under the lock of its store, which the voice loop needs as well."""
    with closing(Store(tmp_path / "pebbo.sqlite3")) as store:
        refused = refuse(vault.KEY_FILE, FOR_GOOD)
        with pytest.raises(vault.VaultError, match="could not be saved"):
            store.add_mcp_server("Test", "https://127.0.0.1:9001/mcp", "synthetic-only")
        assert refused and not clock.waits and not store.mcp_servers()
    assert not list((tmp_path / "keys").iterdir())


def test_the_steps_of_one_identity_change_share_one_limit(
    tmp_path: Path, clock: Clock, refuse: Callable[[str, float], list[str]]
) -> None:
    """They hold the write lock of the database, for which a running core waits five seconds."""
    database = new_instance(tmp_path)
    before, change = give_identity(database), identity.request_change(database)
    refuse(identity.CHANGE_FILE, 3.0)
    refuse(identity.IDENTITY_FILE, FOR_GOOD)
    with pytest.raises(identity.IdentityError, match="as it was"):
        identity.confirm_change(database, change.code)
    assert files.FILE_WAIT_SECONDS <= sum(clock.waits) < files.FILE_WAIT_SECONDS + 0.3 < 5
    assert identity.load(database) == before


def test_the_steps_of_a_migration_share_one_limit(
    data_dir: Path,
    database: Path,
    clock: Clock,
    refuse: Callable[[str, float], list[str]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    legacy_instance(database)
    fixed = SimpleNamespace(gmtime=time.gmtime, strftime=lambda *_: STAMP, time=time.time)
    monkeypatch.setattr(credentials, "time", fixed)
    refuse(f"pebbo-{STAMP}-{credentials.BEFORE_ENCRYPTION}.sqlite3", 3.0)
    refuse(vault.KEY_FILE, FOR_GOOD)
    assert not credentials.run("migrate", data_dir).ok
    assert files.FILE_WAIT_SECONDS <= sum(clock.waits) < files.FILE_WAIT_SECONDS + 0.3
    assert vault.load_keyring(data_dir / "keys") is None


def test_the_files_of_the_home_stack_share_one_limit(
    tmp_path: Path, clock: Clock, refuse: Callable[[str, float], list[str]]
) -> None:
    """Another command waits half a minute for the lock of the installation."""
    _changed_stack(tmp_path / "home-stack")
    names = [Path(name).name for name in layout.managed_files(Settings())]
    for name in names:
        refuse(name, 1.0)
    with pytest.raises(PermissionError):
        layout.write(tmp_path / "home-stack", Settings(), STAMP)
    assert len(names) > files.FILE_WAIT_SECONDS
    assert files.FILE_WAIT_SECONDS <= sum(clock.waits) < files.FILE_WAIT_SECONDS + 0.3


def test_a_permit_is_taken_back_after_a_wait(
    tmp_path: Path, clock: Clock, monkeypatch: pytest.MonkeyPatch
) -> None:
    helper.issue(tmp_path, "create", "unix:///synthetic", "synthetic")
    mkdir, unlink = Path.mkdir, Path.unlink

    def busy_folder(self: Path, *arguments: Any, **options: Any) -> None:
        if clock.monotonic() < 1:
            raise PermissionError(errno.EACCES, "synthetic")
        mkdir(self, *arguments, **options)

    def busy_file(self: Path, missing_ok: bool = False) -> None:
        if clock.monotonic() < 2:
            raise PermissionError(errno.EACCES, "synthetic")
        unlink(self, missing_ok=missing_ok)

    monkeypatch.setattr(Path, "mkdir", busy_folder)
    monkeypatch.setattr(Path, "unlink", busy_file)
    assert helper.withdraw(tmp_path) == [] and not list(tmp_path.iterdir())
    assert 2 <= sum(clock.waits) < 2.3


def test_a_snapshot_never_replaces_one_that_appeared_during_the_wait(
    tmp_path: Path, clock: Clock, refuse: Callable[[str, float], list[str]]
) -> None:
    _stack(tmp_path)
    other = tmp_path / "backups" / "synthetic.tar.gz"
    refuse(other.name, 0.05)  # The next attempt would succeed.
    clock.meanwhile = lambda: other.write_bytes(b"of someone else")
    with pytest.raises(snapshot.SnapshotError, match="exists already"):
        snapshot.create(tmp_path, "synthetic")
    assert len(clock.waits) == 1
    assert tree(tmp_path / "backups") == {other.name: b"of someone else"}


def test_a_snapshot_never_replaces_one_that_appeared_while_it_was_written(
    tmp_path: Path, clock: Clock, monkeypatch: pytest.MonkeyPatch
) -> None:
    _stack(tmp_path)
    other = tmp_path / "backups" / "synthetic.tar.gz"
    require = snapshot._require_source

    def late(root: Path) -> None:
        require(root)
        if other.parent.exists():  # The second look, after the archive was written.
            other.write_bytes(b"of someone else")

    monkeypatch.setattr(snapshot, "_require_source", late)
    with pytest.raises(snapshot.SnapshotError, match="exists already"):
        snapshot.create(tmp_path, "synthetic")
    assert not clock.waits and tree(tmp_path / "backups") == {other.name: b"of someone else"}


def test_a_foreign_copy_with_the_same_name_is_not_deleted(
    tmp_path: Path, clock: Clock, refuse: Callable[[str, float], list[str]], monkeypatch: pytest.MonkeyPatch
) -> None:
    legacy_instance(tmp_path / "pebbo.sqlite3")
    fixed = SimpleNamespace(gmtime=time.gmtime, strftime=lambda *_: STAMP)
    monkeypatch.setattr(credentials, "time", fixed)
    name = f"pebbo-{STAMP}-synthetic.sqlite3"
    foreign = tmp_path / "backups" / name
    refuse(name, FOR_GOOD)
    clock.meanwhile = lambda: foreign.write_bytes(b"of someone else")
    with pytest.raises(vault.VaultError, match="Nothing was changed"):
        credentials.snapshot(tmp_path / "pebbo.sqlite3", "synthetic")
    assert len(clock.waits) == 1
    assert tree(tmp_path / "backups") == {name: b"of someone else"}


def as_elsewhere(monkeypatch: pytest.MonkeyPatch) -> None:
    """Names as on other systems: a file gets a second one, and a rename replaces what is there."""
    monkeypatch.setattr("pebbo.files.sys", SimpleNamespace(platform="linux"))
    monkeypatch.setattr(os, "rename", os.replace)


def undeletable(monkeypatch: pytest.MonkeyPatch, part: str) -> None:
    unlink = Path.unlink

    def refused(self: Path, missing_ok: bool = False) -> None:
        if part in self.name and self.exists():
            raise PermissionError(errno.EACCES, "synthetic")
        unlink(self, missing_ok=missing_ok)

    monkeypatch.setattr(Path, "unlink", refused)


def test_a_foreign_copy_that_appears_during_the_copying_is_not_replaced(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    legacy_instance(tmp_path / "pebbo.sqlite3")
    as_elsewhere(monkeypatch)
    reserve = credentials._reserve
    names: list[Path] = []

    def overtaken(*arguments: Any) -> tuple[Path, Path]:
        goal, unfinished = reserve(*arguments)
        goal.write_bytes(b"of someone else")
        names.append(goal)
        return goal, unfinished

    monkeypatch.setattr(credentials, "_reserve", overtaken)
    with pytest.raises(vault.VaultError, match="Nothing was changed"):
        credentials.snapshot(tmp_path / "pebbo.sqlite3", "synthetic")
    assert tree(tmp_path / "backups") == {names[0].name: b"of someone else"}


def test_a_copy_whose_first_name_stays_is_complete_and_the_name_is_reported(
    data_dir: Path, database: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    legacy_instance(database)
    as_elsewhere(monkeypatch)
    undeletable(monkeypatch, credentials.UNFINISHED)
    report = credentials.run("migrate", data_dir)
    assert report.ok
    [left] = (data_dir / "backups").glob(f"*{credentials.UNFINISHED}")
    assert left.with_name(left.name.removesuffix(credentials.UNFINISHED)).exists()
    [said] = [item for item in report.items if item.id == "unfinished"]
    assert said.status == "warning" and str(left) in said.message


@pytest.mark.parametrize("build", [rotate_key, install_key])
def test_a_key_file_that_can_neither_be_placed_nor_removed_is_named(
    tmp_path: Path,
    clock: Clock,
    refuse: Callable[[str, float], list[str]],
    monkeypatch: pytest.MonkeyPatch,
    build: Callable[[Path], Place],
) -> None:
    """Both fail together while another program has the new file open."""
    place = build(tmp_path)
    before = tree(tmp_path)
    refuse(vault.KEY_FILE, FOR_GOOD)
    undeletable(monkeypatch, ".keyring-")
    with pytest.raises(vault.VaultError, match="could not be saved") as failed:
        place.work()
    [left] = (tmp_path / "keys").glob(".keyring-*")
    assert f"keys/{left.name}" in str(failed.value) and str(tmp_path) not in str(failed.value)
    assert {name: data for name, data in tree(tmp_path).items() if name != f"keys/{left.name}"} == before


def test_a_key_in_place_whose_first_name_stays_is_reported_and_used_next_time(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    as_elsewhere(monkeypatch)
    with monkeypatch.context() as held_open:
        undeletable(held_open, ".keyring-")
        with pytest.raises(vault.VaultError, match="is in place") as failed:
            vault.create_keyring(tmp_path / "keys")
    [left] = (tmp_path / "keys").glob(".keyring-*")
    assert f"keys/{left.name}" in str(failed.value)
    assert vault.create_keyring(tmp_path / "keys") == vault.load_keyring(tmp_path / "keys")


def test_a_migration_without_its_key_still_names_the_copy_with_the_credentials(
    data_dir: Path,
    database: Path,
    clock: Clock,
    refuse: Callable[[str, float], list[str]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    legacy_instance(database)
    refuse(vault.KEY_FILE, FOR_GOOD)
    undeletable(monkeypatch, ".keyring-")
    report = credentials.run("migrate", data_dir)
    [copy] = (data_dir / "backups").iterdir()
    [left] = (data_dir / "keys").iterdir()
    assert not report.ok and any("unencrypted" in note and str(copy) in note for note in report.notes)
    assert [item.status for item in report.items if left.name in item.message] == ["failed"]


def test_the_control_centre_says_that_a_credential_was_not_stored(
    tmp_path: Path,
    clock: Clock,
    refuse: Callable[[str, float], list[str]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    with closing(Store(tmp_path / "pebbo.sqlite3")) as store:
        client = local_client(create_app(store=store))
        refuse(vault.KEY_FILE, FOR_GOOD)
        undeletable(monkeypatch, ".keyring-")
        body: Mapping[str, str] = {
            "name": "Test",
            "url": "https://127.0.0.1:9/mcp",
            "token": "synthetic-only",
        }
        answer = client.post("/api/control/integrations", json=body)
        assert (answer.status_code, answer.json()["detail"]) == (409, vault.NOT_STORED)
        assert not clock.waits and not store.mcp_servers()


@pytest.mark.parametrize("stopped", ["rotate_key", "replace_identity"])
def test_a_command_stopped_during_the_wait_leaves_no_second_key(
    tmp_path: Path, clock: Clock, refuse: Callable[[str, float], list[str]], stopped: str
) -> None:
    place = {"rotate_key": rotate_key, "replace_identity": replace_identity}[stopped](tmp_path)
    before = tree(tmp_path)

    def stop() -> None:
        raise KeyboardInterrupt

    clock.meanwhile = stop
    refuse(place.name, FOR_GOOD)
    with pytest.raises(KeyboardInterrupt):
        place.work()
    assert tree(tmp_path) == {name: data for name, data in before.items() if name not in place.uses}


# Windows itself --------------------------------------------------------------------


@contextlib.contextmanager
def held(path: Path) -> Iterator[None]:
    """Really keep a file open for reading, as a virus scanner does. Pebbo's first wait closes it."""
    with path.open("rb") as opened, pytest.MonkeyPatch.context() as patch:
        waits: list[float] = []

        def sleep(seconds: float) -> None:
            opened.close()
            waits.append(seconds)

        patch.setattr(files, "time", SimpleNamespace(monotonic=time.monotonic, sleep=sleep))
        yield
        assert opened.closed == bool(waits)


@windows
def test_a_file_that_is_really_open_is_replaced_once_it_is_closed(tmp_path: Path) -> None:
    source, goal = tmp_path / "new", tmp_path / "goal"
    source.write_bytes(b"new")
    goal.write_bytes(b"earlier")
    with held(goal):
        with pytest.raises(PermissionError):
            os.replace(source, goal)
        files.replace(source, goal)
    assert goal.read_bytes() == b"new" and not source.exists()


@windows
def test_a_really_open_source_does_not_hide_that_the_name_is_taken(tmp_path: Path) -> None:
    source, taken = tmp_path / "new", tmp_path / "taken"
    source.write_bytes(b"new")
    taken.write_bytes(b"of someone else")
    with held(source):
        with pytest.raises(PermissionError):
            os.rename(source, taken)
        for move in (files.rename, files.give_name):
            with pytest.raises(FileExistsError):
                move(source, taken)
    assert taken.read_bytes() == b"of someone else"


@windows
@pytest.mark.parametrize("name", ["pebbo.sqlite3", "settings.json", "keys/keyring.json"])
def test_a_restore_waits_for_a_program_that_reads_what_was_restored(
    data_dir: Path,
    database: Path,
    target: Path,
    into: Path,
    cli: Cli,
    monkeypatch: pytest.MonkeyPatch,
    name: str,
) -> None:
    """One open file is enough: Windows then moves no folder above it."""
    protected_instance(database)
    settings.load(data_dir).changed({"port": "8300"}).save()
    assert cli("create", target, "--data-dir", data_dir)[0] == 0
    publish = backup.rename_new

    def looked_at(work: Path, goal: Path) -> None:
        with held(work / name):
            publish(work, goal)

    monkeypatch.setattr(backup, "rename_new", looked_at)
    code, report = cli("restore", target, "--into", into)
    assert code == 0, text(report)
    assert items(report)["instance"] == "created" and name in inside(into)


@windows
def test_a_backup_waits_for_a_program_that_reads_the_unfinished_file(
    data_dir: Path, database: Path, target: Path, cli: Cli, monkeypatch: pytest.MonkeyPatch
) -> None:
    protected_instance(database)
    give_name = backup._give_name

    def looked_at(unfinished: Path, goal: Path) -> bool:
        with held(unfinished):
            return give_name(unfinished, goal)

    monkeypatch.setattr(backup, "_give_name", looked_at)
    code, report = cli("create", target, "--data-dir", data_dir)
    assert code == 0, text(report)
    assert list(target.parent.iterdir()) == [target]


@windows
def test_a_new_key_file_that_is_really_open_all_the_time_is_named(
    tmp_path: Path, clock: Clock, monkeypatch: pytest.MonkeyPatch
) -> None:
    place = rotate_key(tmp_path)
    before = tree(tmp_path)
    write = vault._temporary
    with contextlib.ExitStack() as scanner:

        def looked_at(key_dir: Path, keyring: vault.Keyring) -> Path:
            path = write(key_dir, keyring)
            scanner.enter_context(path.open("rb"))
            return path

        monkeypatch.setattr(vault, "_temporary", looked_at)
        with pytest.raises(vault.VaultError, match="could not be saved") as failed:
            place.work()
    [left] = (tmp_path / "keys").glob(".keyring-*")
    assert left.name in str(failed.value) and sum(clock.waits) >= files.FILE_WAIT_SECONDS
    left.unlink()
    assert tree(tmp_path) == before
