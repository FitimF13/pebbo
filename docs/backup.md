# Encrypted backups

`pebbo backup` writes one encrypted file that holds what an instance needs to exist again on this or another computer, and checks such a file. It contacts nothing and changes nothing in the instance.

**There is no command for restoring yet.** It follows in its own step, because a restored instance must not act before the owner has looked at its rules and pairings, see [what a restore has to do](#what-a-restore-has-to-do). Until then a backup keeps your data safe, and the [file format](#file-format) and the [interface for restoring](#interface-for-restoring) are documented and tested.

## Make and check a backup

In `core/`, with a drive or a folder outside the data directory:

```sh
uv run pebbo backup create /media/usb/pebbo-2026-12-24.backup --dry-run   # shows what would happen
uv run pebbo backup create /media/usb/pebbo-2026-12-24.backup
uv run pebbo backup verify /media/usb/pebbo-2026-12-24.backup
```

- **The password** is typed twice, without being shown, and needs at least 12 characters. Characters that are not visible, such as an arrow key or a non-breaking space, are refused, because they are hard to type again. Several random words are a good choice. Nobody can open the backup without it, including you, so keep it somewhere else than the file. For an agent or a scheduled job, `--password-file <file>` reads it from a file with the password as its only line. It is never accepted as an argument or a variable, because other programs can see those. Keep such a file readable for your user only, and never next to the backup.
- **Pebbo may keep running.** The command takes the database for a moment. A credential or a key change that is being stored at that time is in the backup completely or not at all. If something else holds the database for longer than ten seconds, the command stops without a backup.
- **A file is never replaced.** The command refuses a name that is taken, a directory that does not exist and a place inside the data directory, also when a link leads there. The finished file gets its name in one step that fails if another file took the name in the meantime. A file system that offers no such step is refused. Windows drives and the usual Linux file systems, also on USB drives, offer it.
- **Links in the data directory are refused.** If the database, the `keys` directory, the key file or `settings.json` is a symbolic link or a junction, there is no backup, because it only reads the instance's own files. The data directory as a whole may be reached through a link.
- **The preview checks the instance as `create` does:** the database, the key, the credentials and the size. It writes nothing, and it announces a backup only if the instance passes.
- **`create` checks its own work:** it writes the file under a name ending in `.unfinished`, reads it back from the disk, opens it with the password, gives it its name and has the disk confirm the name. From then on the backup counts, and only then does `create` remove the unfinished name if the file still has it. If the command is stopped or something fails after that, the file stays, and the report names it with a warning.
- **`verify` only reads the backup file.** It works on any computer with Pebbo and does not need the instance. It tells a damaged file from a wrong password, and warns if the settings in it would not work on this computer. Check a backup after you copied it.

Both accept `--json`. Exit codes are those of the [other commands](owner-agent.md#reading-the-results).

## What is in it

| In the backup | Where it comes from |
| --- | --- |
| People, voice fingerprints, memories, reminders, routines, calendars, integrations, pairings of phones, bodies and other instances, compute devices, approval rules and their log | The database `pebbo.sqlite3` |
| The keys for the stored credentials, also earlier ones | `keys/keyring.json` |
| Settings, also entries this version does not know | `settings.json`, exactly as it is |

**[Handoffs](office.md) after a restore.** Keep the earlier audit history and delivery identifiers. Count and close every pending handoff as unconfirmed, clearing the draft text and recipient. End all invitations, peer credentials and links to people. The owner must disconnect the earlier pairings on the other cores and pair afresh after checking people and destinations. Never resume a send or reuse an old decision. An archive can predate a receipt, rejection or revocation. An ordinary restart leaves current pending drafts open (decision 137).

| Not in the backup | What to do |
| --- | --- |
| Speech, voice and language models | Download them again with `pebbo setup --download-models` and `ollama pull`. A model you made yourself in Ollama needs its own backup. |
| Home Assistant, Music Assistant, Ollama and other services Pebbo talks to | They have their own backups. The backup holds only their address and the token Pebbo uses. |
| The managed [home stack](home-stack.md) in `home-stack/`, with its data, sign-ins and snapshots | Make a snapshot with `python -m pebbo.homestack snapshot`. A snapshot is not encrypted and leaves out `secrets/`, see [what its files hold](home-stack.md#files). |
| `PEBBO_*` environment variables | The command names the variables that are set and stand for a [setting](running.md#settings) `pebbo setup` can store, never their values. Store them with `pebbo setup --set` if they belong to the instance. It does not name `PEBBO_DATA_DIR`, `PEBBO_LOG_TRANSCRIPTS` and `PEBBO_PRESENCE_NEAR_MINUTES`, which exist only as variables, so note those yourself. |
| Copies in `backups/`, `settings.json.bak` and any other file in the data directory | Left out on purpose, see [the copies in `backups`](#not-the-same-as-the-copies-in-backups). |
| Pebbo itself and changes to its code | Comes from the repository. Note the version that `verify` shows. |
| Your own tools and personality files | They do not exist yet ([issue 50](https://github.com/FitimF13/pebbo/issues/50)). When they do, they become a part of their own. A Pebbo that does not know a part refuses the backup instead of leaving it out silently. |

An instance larger than 256 MiB is refused, because everything happens in memory. That is far more than text and voice fingerprints need.

## When a backup is refused, and when to make a new one

- **The key is missing, wrong or damaged:** the stored credentials could not be used after a restore, so there is no backup that looks complete. Follow the fix in the report. See [stored credentials](running.md#stored-credentials-and-their-key).
- **The database is damaged:** the report has a failed `database` entry and points to `pebbo doctor`, which says what to do. Earlier backups are not affected, check them with `verify`.
- **A database change was cut off,** for example by a power failure: `create` undoes the unfinished change first, as starting Pebbo does. A preview only reads and says so instead, and so does `create` if your user may not write to the database.
- **After `pebbo secrets rotate`:** an earlier backup can still be opened and is complete in itself, because it holds the key from its own time. Make a new one anyway, so the latest backup holds the new key. If you changed the key because someone may have seen it, earlier backups still contain the old key and the credentials of that time. Replace the credentials at their services.
- **After a key change that stopped halfway:** the new key is saved, the credentials still use the earlier one. A backup made now is complete, because it holds both, and the report says that the change is unfinished. Run `pebbo secrets rotate` again to finish it.
- **Credentials from before encryption** are backed up as they are, protected by the password alone. The report recommends `pebbo secrets migrate`.
- **If `create` was killed,** a file ending in `.unfinished` can remain next to the backup. It is encrypted, but do not count on it as a backup. When no `pebbo` command is running, check the backup itself with `verify`, or make a new one, and then delete the `.unfinished` file.
- **If the drive does not confirm the name of the backup,** for example because it was pulled out in that moment, or if you stop the command right then, `create` ends with exit code 1 even if the file can be seen. It names both possible paths and removes nothing. Keep what is there, connect the drive again and check both paths with `pebbo backup verify`: the one you asked for and the one ending in `.unfinished`. Whichever opens is a complete backup. A file system that cannot confirm names at all, as on some network drives, ends this way every time: make the backup in another place, copy it and check the copy with `verify`. Windows has no such confirmation for a new name, so there `create` relies on the file system, as `pebbo secrets` does.

## Not the same as the copies in `backups`

`pebbo secrets migrate` puts a copy of the database into `backups/` in the data directory, for going back if the encryption of the credentials goes wrong.

| | Copy in `backups/` | `pebbo backup create` |
| --- | --- | --- |
| Encrypted | **No.** It holds the credentials as they were entered, and all memories. | Yes, with your password |
| Holds the key and the settings | No | Yes |
| Protected by | The access rights of the directory, on this computer only | The password, wherever the file is |
| Meant for | Going back shortly after the migration, then [delete it](running.md#going-back) | Keeping, and moving to another drive or computer |

Never move a copy from `backups/` to a USB drive or a cloud folder. Copying the data directory by hand has the same weakness: whoever gets the copy has the database and its key.

## What protects the file

- Only the password. Whoever has the file can try passwords for as long as they like, and each try costs 256 MiB of memory and part of a second. A long password matters more than anything else here.
- On Linux the file is readable for your user only (mode 600). USB drives often know no access rights, and on Windows the file takes over those of its directory. The encryption does not depend on them.
- Without the password someone can see that it is a Pebbo backup, its size and when it was made.
- While the command works, the unencrypted data is only in the memory of its process. It writes no unencrypted file. The operating system can still move memory to its swap file, which Pebbo cannot prevent.
- A backup proves nothing about who made it, except that they knew the password.

## File format

Version 1 is a text file with four lines:

1. `pebbo-backup-1`
2. The salt: 16 random bytes in URL-safe Base64
3. The SHA-256 of line 2 directly followed by line 4, in hexadecimal. It only serves to tell damage from a wrong password.
4. A [Fernet token](https://github.com/fernet/spec/blob/master/Spec.md) (AES-128-CBC with HMAC-SHA256)

The Fernet key is the URL-safe Base64 of 32 bytes from Argon2id ([RFC 9106](https://www.rfc-editor.org/rfc/rfc9106)) with the password in UTF-8 and Unicode form NFC, the salt, 3 passes, 4 lanes and 262144 KiB of memory, without a secret or associated data. The parameters belong to the version and are not in the file, so a changed file cannot make the reader use more memory or a weaker setting. Both building blocks come from the [`cryptography`](third-party.md#software-for-integrations) library.

The token contains a ZIP archive with `manifest.json` (the Pebbo version and the time), `pebbo.sqlite3`, and if the instance had them `keyring.json` and `settings.json`. A reader accepts these names only. A test in `core/tests/test_backup.py` opens a backup with the `cryptography` library alone, following this section.

## Interface for restoring

`pebbo.archive.read(path, password)` opens a backup in memory and returns its `Contents`: `database`, `keyring` and `settings` as bytes, the Pebbo version and time, and how many credentials are stored encrypted and unencrypted. It returns them only if the file is genuine and complete, SQLite finds the database intact, and every stored credential opens with the keyring. Otherwise it raises `ArchiveError` (such as `Unsupported`, `Damaged` and `WrongPassword`) or `VaultError`, whose messages are safe to show. It never writes, takes no path from the file and starts nothing.

A new directory is filled in this order: create it for this user only, `vault.install_keyring()`, `settings.json`, the database with mode 600, then check it with `vault.inspect()`. The tests do exactly this and let the clients of the rebuilt instance connect to fakes on the same computer.

### What a restore has to do

A valid backup is not a reason to go live. These steps are not built yet and belong to the restore ([issue 48](https://github.com/FitimF13/pebbo/issues/48)):

- Write only into a new directory, and never over an instance.
- Refuse a backup from a newer Pebbo that this one cannot run. The version is in `Contents.pebbo`.
- Meet the conditions in [approvals](approvals.md#after-restoring-a-backup): delete the grants of routines, and let the owner check the rules, the server named as Home Assistant and the pairings before Pebbo starts.
- End codes for pairing that were open when the backup was made.
- Point out settings that belong to the old computer, such as `host`, `app_address`, `public_url`, `web_dist` and the address of the language model.
- Never let the original and the restored instance run at the same time: both hold the same tokens and reminders.

An update with one command, with a backup before it and a way back, builds on this and follows as well.
