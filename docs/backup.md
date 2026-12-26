# Encrypted backups

`pebbo backup` writes one encrypted file that holds what an instance needs to exist again on this or another computer, checks such a file, and [restores](#restore-a-backup) it into a new directory. It contacts nothing. Making and checking a backup changes nothing in the instance, and restoring one never touches an instance that exists.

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
- **`verify` only reads the backup file.** It works on any computer with Pebbo and does not need the instance. It tells a damaged file from a wrong password, and warns if the settings in it would not work on this computer. Check a backup after you copied it. `restore --dry-run` also checks that this Pebbo can restore it.

All `backup` commands accept `--json`. Even with this option, `review` needs the owner's terminal for both input and output. Exit codes follow the [other commands](owner-agent.md#reading-the-results).

## Restore a backup

A restored instance must not act before its owner has looked at it. The backup knows nothing of what was forbidden, removed or changed since, and a new computer can have another program at an address the old one trusted. So restoring takes three steps, and Pebbo does not start before the last one:

```sh
uv run pebbo backup restore /media/usb/pebbo-2026-12-24.backup --into ~/pebbo-restored --dry-run   # shows what would happen
uv run pebbo backup restore /media/usb/pebbo-2026-12-24.backup --into ~/pebbo-restored
uv run pebbo backup review --data-dir ~/pebbo-restored                      # shows what to look at, and a code
uv run pebbo backup release --data-dir ~/pebbo-restored --reviewed <code>   # with --without <entry> for what should not come back
```

None of the steps contacts or starts anything. Stop the Pebbo the backup was made of before you start the restored one, and **never run both**: they hold the same reminders and the same access tokens.

### 1. Restore into a new directory

- **Only a new directory.** `--into` names a directory that does not exist yet, in one that does. Anything that has this name already is refused, also an empty directory and a link, and so is a place inside another instance. The backup, the instance it was made of and every other file stay as they are. There is no way to restore over an instance.
- **Checked before anything is written.** The whole backup is opened and checked in memory, and what must not come back is taken out there. A wrong password, a damaged file, a backup from a newer Pebbo and a database with parts this Pebbo does not know leave nothing behind. A backup from an earlier Pebbo is brought up to date.
- **For your user only.** The directory and the files in it are created with access for your user only, on Windows also for the system and administrators. A drive that keeps no access rights, as most USB drives, is refused. Nothing unencrypted is written anywhere else. As with `create`, the operating system can move memory to its swap file.
- **The new directory starts with a temporary name** like `.pebbo-<32 random hex digits>.unfinished` in the same parent directory. Pebbo reserves these names and blocks use even if the process stopped before writing the database. Only after checking the files does Pebbo rename the directory to the name you chose. If another program took that name, even for an empty directory, the restore fails and leaves it alone. Use a local drive that supports this operation.
- **Wait for the restore to finish before using the directory.** If `doctor` finds no directory, it reports that and stops. For a missing directory, `download-models` and `serve` use only defaults and the environment, then create the directory exclusively before doing any work. If the restore got the name first, the other command stops. If the other command got it first, restore into another new directory. This relies on Pebbo never replacing an existing directory. Do not move, remove or redirect the directory while a command uses it.
- **If it fails or you stop it,** Pebbo tries to remove its own files under the temporary name, starting with the key. If settings, keys or other entries remain, it keeps the database that blocks startup with them. A killed process can also leave a temporary directory. Keep it private, as it can contain credentials and memories. Restore again into a new directory. Once no restore is running, remove only the files you know belong to the failed restore.
- **If the disk cannot confirm directory changes,** choose another drive. A file system that never confirms them will fail every restore. If the last confirmation fails after the rename, Pebbo reports failure and leaves the held copy alone. After reconnecting the drive, check the requested directory with `review`. If it is missing or incomplete, restore again. Windows has no such confirmation for names. There Pebbo relies on the file system and does not fail for this reason. After a power failure, make the same check.

What does not come back:

| In the backup | After the restore |
| --- | --- |
| Paired phones and Pebbo bodies, the connection to another instance | Ended, and their tokens are not in the restored files. Pair them again. The other instance still lists the connection: disconnect it there. |
| Codes for pairing that were open | Gone |
| Waiting approvals, calls that were running | Closed and logged. Pebbo never retries an interrupted call. It may already have changed something. Check the device or service before asking again. |
| Handoffs that waited for a yes | Kept as failed, without the draft text and the recipient. The report of `restore` and of its `--dry-run` gives their number under `handoffs`. `review` does not repeat it. A handoff may have been delivered after the backup was made, so check the receiving end before preparing it again. See [handoffs after a restore](#what-is-in-it). |
| Voice fingerprints, the consents to voice recognition, open questions about an unknown voice | Removed, and recognition is off for everyone, see [voices need a new yes](#voices-need-a-new-yes) |
| The word that a server is the home's Home Assistant, if it was said for another address than the server has in the backup | Removed. Otherwise it would count again once the earlier address comes back. Name the server again in the control centre. |
| That such a word was taken back, or no longer counts, for a server at Home Assistant's address for every entity (`/api/mcp`) | Kept, also when the server has another address in the backup. It allows nothing. It only keeps Pebbo from connecting to that server at that address, after the release and every restart, see [the address of the home's Home Assistant](smart-home.md#the-address-of-the-homes-home-assistant). |
| Relay for phones away from home | Gone, with its key. Enter the address again and have the operator admit the new line, see [relay](relay.md#switching-it-on). |
| Outside providers | Kept, but every one is off. All consents and the keys that belong to them are gone, because someone may have withdrawn since. `review` lists the providers. Each person looks at the preview and consents again, see [outside providers](providers.md). |
| Routines | Kept, but every one is paused, and what the owner approved with it is gone. For older device steps the owner must [review the devices](approvals.md#reviewing-an-older-routine) again. Resuming another routine in the control centre decides about it as it is then, and starts it only at its next planned time. In the night the clocks go back, a routine resumed between the two equal times waits for the next day, unless the backup was made twenty minutes or more after the first of them and holds no start for it: then it starts at the second. The backup of a restored copy and a backup from a Pebbo that did not store starts yet cannot tell, so there the routine waits for the next day as well. See [after a restore](routines.md#when-a-routine-is-due). A draft without its person's yes is removed. |
| Reminders due by the release time | Not said aloud, because the earlier Pebbo has probably said them. They wait in the phone app of their person once a phone is paired. Pebbo records the release time after it has the database write lock and has checked the review, so this includes reminders that fell due while it waited. |

People with their roles, memories, lists, later reminders, calendars, integrations with their credentials, compute devices, approval rules with new numbers, the log and the settings come back as they were. The copy also keeps the [numbers already issued](approvals.md#what-an-approval-is-bound-to) for requests and rules, as far as the backup knows them.

#### Voices need a new yes

A backup does not know who has switched voice recognition off or had their voice deleted since it was made. And the owner's yes to a restore is not the yes of everyone in the household. So the restored copy holds no voice at all, and Pebbo treats everyone who speaks as a guest. The instance the backup was made of and the backup itself keep what they have.

Whoever wants to be recognised agrees again, and only for themselves: they say "Ich bin … und du darfst dir meine Stimme merken" to Pebbo, and you confirm the new voice in the control centre. They can also agree on their own phone once it is paired again. The owner can only turn on their own recognition. See [consent](voices.md#consent-to-voice-recognition). Agreeing alone brings no earlier voice back, neither does a page that was open before the restore. Memories and other data of a person stay and can be seen in the control centre meanwhile.

### 2. Review

**Run this step yourself in a private local terminal.** The review includes household data and the code for release. Never give either to an agent, a chat or a log. Pebbo refuses redirected input or output, including with `--json`. A terminal check cannot tell who is using or recording the terminal.

`review` changes nothing. It lists the people and their roles, says that nobody is recognised by voice until they agree again, and lists every rule of the owner, which server counts as the home's Home Assistant, every integration, calendar and compute device with its address, and the settings. A `warning` marks what makes Pebbo act without asking, reach outside the home network or send what people say to another computer, and settings that belong to the earlier computer: `host`, `app_address`, `public_url`, `web_dist` and `llm_base_url`. The same goes for `whisper_model` and `whisper_cpu_model` if the value is more than a plain name, because it can be a directory of the earlier computer and Pebbo never downloads it under such a name, for one written as `https://huggingface.co/<owner>/<name>`, because the download asks that server for it, and for a `tts_voice` that is not one of the voices Pocket TTS brings itself, because every other voice is a file. The review judges this by the text and by the list of voices in the installed Pocket TTS alone. It does not look for the file and downloads nothing. The [speech language](running.md#speech-language) and a voice that Pocket TTS brings come back as plain settings. Addresses are shown without parts that can be secret. A server that is or was named as the home's Home Assistant with the address for every entity is not listed as the home's Home Assistant. Its entry says that Pebbo does not connect to it. It can be left out as a whole, but not its word alone, because without the word it would be asked for every entity. The entry of a server whose address can be read as more than one server says the same: Pebbo does not connect to it until its address is corrected in the control centre, see [smart home](smart-home.md#addresses-have-to-be-clear).

For `llm_base_url`, `app_address` and `public_url`, the review shows the host and port and warns about hidden paths. If you are unsure what a path contains, reset the setting or replace it with a known address before release. Changing even a hidden path invalidates the previous code.

Look for what you would not set up like this today:

- a rule that is more generous than the one you have now,
- a person who no longer belongs to the household, or has another role,
- an address on this computer or in your network that belongs to something else now.

A backup can hold a setting or the address of a compute device that an earlier Pebbo accepted and this one does not, for example an address with a user name and password, or a network path for a speech model or a voice. `restore` warns that the settings do not work on this computer. `review` then names these settings without their values and shows nothing else, and the instance stays held back until each of them is replaced or removed with the command below. Setup changes only the settings a call names: one call for `llm_base_url` does not repair another setting, so the report names a call for all of them. `latitude` and `longitude` are only valid together, so it always names both. The refusal of a call that left something out names a complete call too, with what you asked for. A compute device with such an address is listed without the address. Pebbo does not use or contact it after the release either, until you [enter its address again](compute.md#after-an-update-an-address-pebbo-no-longer-accepts) in the control centre, or you leave it out. While the database cannot be read, setup changes no settings, except [after a change that was cut off](#if-the-review-cannot-read-the-instance).

Change settings with `pebbo setup --data-dir <directory> --set <name>=<value>` or `--unset <name>`, then review again. Rules, homes, integrations, calendars and compute devices can be left out in the next step. People are changed in the control centre afterwards.

The last line gives the release command with a **code** tied to this restore and everything the review covers. A changed entry or a code from another restore requires a new review. Read every entry before running the command yourself. The code checks what was reviewed. It cannot authenticate you.

#### If the review cannot read the instance

- **An earlier change was cut off,** for example because the process of a release or of `pebbo secrets rotate` was killed. The journal of that change, `pebbo.sqlite3-journal`, is then still next to the database. Reading alone cannot undo the change, so nobody can tell yet whether the instance is held back. Until that is clear Pebbo treats it like a held one: `doctor` contacts and probes nothing, and `download-models` and adding a service or models with `setup` are refused. Changing a setting with `setup` undoes the unfinished change first. If the instance turns out to be held back, the setting is saved and the instance stays held back. Otherwise this one call is refused, and the next one works.
  1. Keep `pebbo.sqlite3` and `pebbo.sqlite3-journal` together. Do not delete, move or copy only one of them.
  2. Run `pebbo serve --data-dir <directory>` once. SQLite undoes the unfinished database change before Pebbo checks any path from the settings, even a missing `web_dist`. If the instance is held back, Pebbo stops there with "not released yet". An ordinary or released instance continues its normal startup checks.
  3. If it was held back, run `review` again and go on from there. A write such as saving settings or repeating `release` with the code you have can also recover the journal.
- **The database cannot be read for another reason,** such as another program that uses it, missing access rights or damage: the same is refused, and `setup` changes no setting either. `pebbo doctor` says what to do. If a restored database is damaged, delete the directory and restore the backup again into a new one.
- **`settings.json` cannot be read or is not valid:** the report names it, and the instance stays held back. If a setting has a value Pebbo does not accept, replace or remove it with `pebbo setup --data-dir <directory> --set <name>=<value>` or `--unset <name>`, and name every such setting in the same call. If the file is not valid JSON or holds a list as a value, correct it by hand. If your user may not read it, correct its access rights only. If a newer Pebbo wrote it, do not change it: update Pebbo first. Then review again.

### 3. Release

`release --reviewed <code>` lets the instance be used. `--without <entry>` leaves out an entry of the review, such as `--without rule-1 --without integration-2`. Everything happens in one step or not at all.

While the copy is held, `setup` takes the same database write lock as `release` to save settings. If a change wins the lock first, review again. If release wins, a competing save fails without changing the file. Finish one command before starting another. Keep other editors closed until release finishes. Pebbo checks the file again just before committing, but other programs do not share this lock.

Until then the instance cannot be used: `serve`, `download-models` and adding a service or models with `setup` are refused, and `doctor` names the review first, contacts nothing and leaves out the checks of models, services and the web app. Of the configuration it names only the speech language, and only when the settings can be used. `setup` can still change settings, and `pebbo secrets` and `pebbo backup create` still work, because they contact nothing and release nothing. The mark is in the database, so a copy of the directory and a backup of it are held back as well.

Afterwards:

1. Start it with `--data-dir <directory>`, or move the directory to the [place of an ordinary instance](running.md#memory-and-reminders) while no Pebbo runs, if nothing is there. Moving on the same drive keeps the access rights. `pebbo doctor` warns if others can read the key.
2. Reload every page of the control centre that was open. Pebbo refuses changes from a page of before the restore, see below.
3. If the review named a missing model or voice file, reset the setting in the restored instance with `uv run pebbo setup --data-dir <directory> --unset <name>`. If you keep it and the file or folder is not on this computer, `doctor` and the download name the setting and download nothing, also for a model written as `owner/name`: only the full address `https://huggingface.co/<owner>/<name>` makes it a repository. A network path in a restored `settings.json` makes the settings invalid, so the review names the setting and the instance stays held back. Replace or remove it [as above](#2-review) with `setup --set <name>=<value>` or `--unset <name>`, which changes only the setting it names, then review again. Only a file that `setup` cannot read at all, such as one that is not valid JSON or holds a list as a value, is corrected by hand. Download the models, for the language of the restored settings, with `uv run pebbo setup --data-dir <directory> --download-models`, pair the phones, bodies and the other instance, and resume the routines you still want.
4. Let each person who wants to be recognised [agree again](#voices-need-a-new-yes) and introduce themselves.
5. Replace credentials at their services if someone may have had them since the backup. A restore brings back the key and the credentials of that time.
6. Keep the earlier data directory until the restored instance works, then delete it.

### Old answers at the same address

The restored Pebbo usually has the address of the earlier one, so answers from before can still arrive. Tokens of phones, bodies and the other instance are unknown to it. Numbers of requests and rules are random and new, and a routine has a new version.

The control centre has no sign-in and names people and other entries by their number, which can mean someone else in the restored database. So every restore draws a random mark. Every answer below `/api/control/` carries it in the header `X-Pebbo-Restored`, and a change needs it: a request other than `GET` with another mark or without one gets 409 and changes nothing. The control centre does this by itself and asks for a reload. A script of your own reads the header with a `GET` first and sends it back. An instance that was never restored has no mark, and nothing changes for it.

## What is in it

| In the backup | Where it comes from |
| --- | --- |
| People, voice fingerprints, memories, lists, reminders, routines, calendars, integrations, pairings of phones, bodies and other instances, compute devices, approval rules and their log | The database `pebbo.sqlite3` |
| The keys for the stored credentials, also earlier ones | `keys/keyring.json` |
| Settings, also entries this version does not know | `settings.json`, exactly as it is |

**[Handoffs](office.md) after a restore.** Keep the earlier audit history and delivery identifiers. Count and close every pending handoff as unconfirmed, clearing the draft text and recipient, whatever format the draft has and whether or not its pairing still exists. End all invitations, peer credentials and links to people. The restore states both itself, does not rely on rules of a running core, and refuses the backup if an open draft, its text or recipient, or a link would be left. A handoff closed before the backup is not changed, so a draft that an upgrade closed keeps its text. The owner must disconnect the earlier pairings on the other cores and pair afresh after checking people and destinations. Never resume a send or reuse an old decision. An archive can predate a receipt, rejection or revocation. An ordinary restart leaves current pending drafts open (decision 137).

| Not in the backup | What to do |
| --- | --- |
| Speech, voice and language models | Download them again with `pebbo setup --data-dir <directory> --download-models` and `ollama pull`. A model you made yourself in Ollama needs its own backup. |
| Home Assistant, Music Assistant, Ollama and other services Pebbo talks to | They have their own backups. The backup holds only their address and the token Pebbo uses. |
| The managed [home stack](home-stack.md) in `home-stack/`, with its data, sign-ins and snapshots | Stop it, then make a snapshot with `python -m pebbo.homestack snapshot`. This version cannot start it again. A snapshot is not encrypted and leaves out `secrets/`, see [what its files hold](home-stack.md#files). |
| `PEBBO_*` environment variables | The command names the variables that are set and stand for a [setting](running.md#settings) `pebbo setup` can store, never their values. Store them with `pebbo setup --set` if they belong to the instance. It does not name `PEBBO_DATA_DIR`, `PEBBO_LOG_TRANSCRIPTS` and `PEBBO_PRESENCE_NEAR_MINUTES`, which exist only as variables, so note those yourself. |
| The [identity for encrypted phone connections](phone.md#identity-for-encrypted-connections) in `identity/` | Left out on purpose. A restored instance has none and gets none while it waits for its release. Afterwards its owner gives it a new one. An identity file that someone copied into its directory by hand counts from the release on, like the rest of a copied data directory. Its phones are paired again anyway. |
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

`pebbo.setup.restore` prepares the database in memory, creates the private directory under a temporary name, writes the database with the state `unfinished`, installs the keyring with `vault.install_keyring()` and writes `settings.json`. It reads everything back and sets the state to `review` before giving the directory its final name in one step. Windows uses a rename that refuses existing names and Linux uses `renameat2` with `RENAME_NOREPLACE`. `pebbo.restored` holds the state and the mark, and `Store` refuses a database that is not released. A new table must be added to `_bring_up_to_date`, and a test asks what becomes of it after a restore.

`core/tests/test_restore.py` runs offline with made-up instances: the whole way with fakes on the same computer, backups from before and after a key change, old requests at the same address, taken places and links, damaged and foreign files, a failure at each step, killed processes and releases that must be refused. The access rights are checked on the system the tests run on. `core/tests/test_restore_handoffs.py` takes a database that never paired, one in the earlier handoff format and one after an upgrade and one with pending and completed handoffs through two rounds of backup, preview, restore, release and restart. A real move to another computer and a power failure were not tested.

## What is still open

- An update with one command, with a backup before it and a way back, builds on this and follows ([issue 48](https://github.com/FitimF13/pebbo/issues/48)).
- The review is on the command line only.
- The managed [home stack](home-stack.md#restart-update-and-recovery) has its own snapshots and is not restored with Pebbo.
