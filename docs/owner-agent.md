# Guide for the owner's agent

You are a coding agent and an owner asked you to set up their own Pebbo. Follow this guide from top to bottom. It is separate from [AGENTS.md](../AGENTS.md), which holds the rules for changing Pebbo itself: setting up an instance needs no change to the code.

## Rules

- **Ask before you spend, download or expose anything.** Buying hardware, installing programs, downloading models, listening on the home network and changing a firewall are the owner's decisions. Name the size and the host of each download first.
- **Never see secrets.** Do not ask for access tokens in the chat, print them, or put them on a command line. The owner saves a token to a file and you pass the file's path.
- **Change settings through `pebbo setup`**, not by editing code or the database. Then updates stay simple (decision 88).
- **Delete nothing.** The data directory holds the household's memories and voices. If it seems damaged, stop and tell the owner.
- **Keep the data directory outside this repository**, and never copy its content into an issue or a chat.

## 1. Choose the hardware

Ask what the owner has before you recommend buying anything. On Windows and Linux, `nvidia-smi` shows the graphics card and its memory.

| The owner has | Recommendation |
| --- | --- |
| Windows or Linux PC (x86-64), NVIDIA card with 8 GB or more | Run everything on it. This is the tested setup. |
| The same with less than 8 GB | Use a smaller language model such as `ministral-3:3b`. Expect simpler answers. |
| A small PC without an NVIDIA card, and a PC with one | Core on the small PC, language model on the other, see [compute devices](compute.md). |
| Only a small PC without an NVIDIA card | Possible for trying it out, but slow. Speech recognition uses a small model on the CPU. |
| A Mac | Not supported yet. |

Allow about 20 GB of free disk space. The models take about 8 GB: Ministral 3 8B 6.0 GB, Whisper large-v3-turbo 1.6 GB and the German voice 0.3 GB. The English voice takes another 0.23 GB if the owner wants to prepare it. The computer must be on whenever Pebbo should listen. For the desk robot itself, see [hardware](../hardware/README.md). Do not suggest buying or printing anything for it yet: the wiring is not settled and the files of the case have errors.

## 2. Install the programs

The owner needs [uv](https://docs.astral.sh/uv/), Node.js 22.13 or newer and [Ollama](https://ollama.com). Git is needed to get Pebbo and its updates.

If you do not have the repository yet, get it into a folder the owner chose. This and the following commands need the internet. [While you install](running.md#while-you-install) names every host.

```sh
git clone https://github.com/FitimF13/pebbo.git
cd pebbo
```

Then, in this folder, the repository root:

```sh
corepack enable         # makes pnpm available
pnpm install
pnpm --filter @pebbo/web build
cd core
uv sync --extra gpu     # without an NVIDIA card: uv sync
```

`corepack enable` writes into the folder of Node.js, so on Windows it can need a terminal with administrator rights. If the command does not exist, because newer Node.js versions come without it, run `npm install -g corepack` first.

Run every following command in `core/`.

## 3. Preview and set up

```sh
uv run pebbo setup --dry-run
uv run pebbo setup
```

This creates the data directory, `settings.json` and an empty database. It contacts no host. Add settings with `--set`, for example:

```sh
uv run pebbo setup --set instance_name=Home --set timezone=Europe/Zurich
```

Every setting is listed in [running Pebbo](running.md#settings). Leave the rest at its default, so it can improve with updates. Repeating setup is safe: it changes only what you name and keeps everything else.

Pebbo listens and speaks in German. `--set language=en` switches it to English. That was not tested with real models yet, so tell the owner before you choose it for daily use. See [speech language](running.md#speech-language).

Only if phones, a Pebbo body or a second instance should connect, and after asking the owner: `--set host=0.0.0.0`. The operating system may ask whether to allow connections. Allow private networks only.

## 4. Download the models

Ask first. Two programs download:

- **Ollama** fetches the language model from its own registry. Ollama decides about these connections, Pebbo's network guard does not cover them.
- **Pebbo** fetches the speech and speaker models. Its network guard allows only `huggingface.co`, `*.huggingface.co`, `*.hf.co`, `github.com` and `*.githubusercontent.com` during this step.

The list [while you install](running.md#while-you-install) names the hosts of both.

```sh
ollama pull ministral-3:8b
uv run pebbo setup --download-models
```

The second command also creates Pebbo's own model from the pulled one. It keeps a model that exists. If Ollama is not running or the base model is missing, it ends with exit code 1 and says what to do; repeat it afterwards. If the language model runs on another computer (`llm_base_url`, or a compute device in the control centre while no Ollama answers here), nothing is created on this one.

For a different language model, pull it and set both names before downloading, for example `--set llm_base_model=ministral-3:3b --set llm_model=pebbo-small`.

With any model, set the user environment variable `OLLAMA_NUM_PARALLEL=2` and restart Ollama, so Pebbo can decide and answer at the same time.

## 5. Connect the smart home (optional)

An existing Home Assistant can be connected. Pebbo cannot install one: `--managed-home` is not available yet, and the [home stack](home-stack.md) is not meant for use. Without a Home Assistant, skip this step; everything else works.

1. Guide the owner through steps 1 to 3 of [smart home and music](smart-home.md): enable the MCP server, give Home Assistant [HTTPS](smart-home.md#use-https), choose the devices and create a token. Pebbo sends a token over HTTPS only, so setup refuses an `http://` address. Never work around that.
2. Ask the owner to save the token in a text file outside the repository, without showing it to you.
3. Connect it:

   ```sh
   uv run pebbo setup --home-assistant-url https://home.example.net:8123 --home-assistant-token-file <file>
   ```

4. Only when the report says that the token is in the local database, ask the owner to delete the file. After a preview or a failed step it is still needed.

Alternatively, the owner enters the address and token in the control centre.

If `pebbo doctor` says that an entry is blocked, it has an `http://` address and a token, or a user name, a password or a part after `?` or `#` in its address, from an earlier version. The owner moves it with a new token and deletes the old one, see [an entry with http://](smart-home.md#an-entry-with-http-from-an-earlier-version) or [a key in the address](smart-home.md#a-key-belongs-in-the-token-field-not-in-the-address). A key never goes into the address: Pebbo stores no address with a user name or password or with a part after `?` or `#`. It cannot recognise a key in the path, so do not enter one there either.

## 6. Check and start

```sh
uv run pebbo doctor
uv run pebbo serve
```

Repeat `doctor` and follow each **Fix** line until no error is left. Warnings do not stop Pebbo. Then ask the owner to open <http://127.0.0.1:8100>, enter their first name in the control centre and say "Hey Pebbo". Continue with [first use](running.md#first-use-people-and-voices).

Pebbo runs as long as the window with `pebbo serve` is open. Ctrl+C stops it, and the same command starts it again. It does not start with the computer by itself, and while it is stopped there are no reminders and routines.

## Reading the results

`setup`, `doctor`, `secrets` and `backup` accept `--json` and print one JSON object to standard output. Leave `backup review` and `backup release` to the owner.

| Exit code | Meaning |
| --- | --- |
| 0 | Everything worked. There may be warnings. |
| 1 | A check or step failed. The JSON has `"ok": false` and the failed entries in `items`, or `errors` after an unexpected problem. |
| 2 | The arguments or the settings are not usable, and nothing was changed. `doctor` reports unusable settings as a failed check with code 1 instead. The JSON has `errors`. A mistyped option prints a usage message to standard error instead. |

Each entry in `items` has an `id`, a `status`, a `message` and a `fix`. A check is `ok`, `warning`, `error` or `skipped`. A step is `planned`, `created`, `changed`, `unchanged`, `done`, `skipped` or `failed`. `done` is used for the model download, which fetches only what is missing and does not say whether anything was. `next` lists the commands to run next.

Options must be written in full, abbreviations are refused.

Reports hide tokens, credentials in addresses, the location and the home directory. They can still contain local addresses and the name of the graphics card, so ask the owner before you share one. The private backup review also lists people, roles, rules, devices and services and gives the release code. Never run it, read it or ask the owner to share any part of it.

## What the reports cannot tell

- `doctor` looks for model files and lists Ollama's models. It does not load a model, so a damaged file or too little free GPU memory only shows when Pebbo starts.
- It does not contact an MCP server with an allowed public address. It does not contact one the core refuses either, and reports that as an error with the correction: the home's Home Assistant with the address for every entity (`/api/mcp`), and an address that can be read as more than one server, see [smart home](smart-home.md#addresses-have-to-be-clear).
- The network guard covers Pebbo's own Python code. Other programs such as Ollama, and native code inside libraries, open their own connections. Pebbo switches off the known ones, including the native Xet downloader of Hugging Face. If the owner asks what can leave the home, show them [every outside connection](running.md#every-outside-connection).

## Several instances and updates

- `--data-dir <directory>` selects another instance for every command. Each instance has its own settings, see [two Pebbos](office.md).
- To update: stop Pebbo, let the owner make a backup, run `git pull`, repeat step 2, then run `pebbo setup` and `pebbo doctor`.
- For a backup, ask the owner for a place outside the data directory and let them run `uv run pebbo backup create <file>` in their own terminal, so the password is typed where you do not see it. If they prefer a password file, they create and delete it, and you pass its path with `--password-file`. Never ask for the password or open that file. `pebbo backup verify <file>` checks a backup. See [encrypted backups](backup.md).
- To restore, explain [the three steps](backup.md#restore-a-backup) and let the owner run all three in their own private local terminal. They read every entry of `pebbo backup review`, decide what to omit with `--without` and run `release` with the code themselves. Keep the report and code out of chats, logs and agent tools. Never edit the database to bypass the review. If a database change was cut off or the database cannot be read, point the owner to [these steps](backup.md#if-the-review-cannot-read-the-instance) and never delete the journal. Make sure the earlier instance is stopped and stays stopped. Turn voice recognition back on for a person only after they themselves agree.
- A copy of the data directory must include its `keys` directory. It holds the key for the stored access tokens, see [stored credentials](running.md#stored-credentials-and-their-key). Never open, print or copy `keys/keyring.json` into a chat or a report.
- If `doctor` reports credentials that are not encrypted yet, they come from an earlier version. Ask the owner, then run `uv run pebbo secrets migrate --dry-run` and `uv run pebbo secrets migrate`. The command makes a copy of the database in `backups` first. That copy still holds the credentials unencrypted, so ask the owner to delete it once Pebbo works. If the report contains a failed `cleanup` item, the credentials are encrypted but the database file was not rewritten yet: free disk space, stop Pebbo and run the command again. If `doctor` or a preview says that a change to the database was interrupted, run the interrupted command again or start Pebbo. Never delete, move or replace `pebbo.sqlite3-journal` or `pebbo.sqlite3` alone. To go back to the copy, follow [going back](running.md#going-back) exactly. If `doctor` names copies that hold credentials or an unfinished copy, tell the owner and delete them only when the owner agrees. Tell the owner what the command cannot clean up, see [after updating](running.md#after-updating-from-an-earlier-version).
- If `doctor` reports a `compute_device_<number>`, an earlier version stored an address for that computer that Pebbo no longer accepts. Pebbo does not use or contact it. Do not look for the address in the database: ask the owner to enter it again in the control centre under **Rechner**, or to remove the entry. See [compute devices](compute.md#after-an-update-an-address-pebbo-no-longer-accepts).
- If a command stops because a stored setting is no longer accepted, replace exactly that setting with `uv run pebbo setup --set <name>=<value>` or remove it with `--unset <name>`. If there are several, name all of them in one call. `latitude` and `longitude` are only valid together, so always set or remove both. The message names the whole call. Replace each `VALUE` in it: ask the owner for the value instead of reading it from `settings.json` or `settings.json.bak`. The copy still holds the earlier value afterwards and Pebbo does not delete it: tell the owner, and let them delete it if the value contained a password.
- If `doctor` reports `not_checked`, a setting or a `PEBBO_*` variable is not usable, and the doctor contacted nothing and checked no model, port or web app. Do not read that as "the rest is fine". Correct what the report names, then run `doctor` again.
- If `doctor` reports a failed `control_centre`, Pebbo may be running, but nobody can open the control centre or the PC app, because `host` is one address of the home network. Follow its **Fix** line: `host=127.0.0.1`, or `host=0.0.0.0` only if bodies, phones or another instance connect and the owner agreed, then restart Pebbo.
- If `doctor` reports credentials that cannot be read, do not delete or replace anything in `keys`. Let the owner restore that directory from their backup, or remove and add the affected entries in the control centre. In a restored instance that is still held back, the control centre does not start: let the owner restore the backup again into another new directory.
