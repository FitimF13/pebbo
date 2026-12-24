# Home stack

The home stack is a Home Assistant with Music Assistant that Pebbo installs and runs itself (decisions 86 and 107), so an owner needs no other guide to get a smart home hub. It runs in containers on the computer of the instance, answers only on that computer's loopback address, and its containers have no route to the internet.

An owner who already runs Home Assistant or Music Assistant keeps using it: connect it as described in [smart home and music](smart-home.md). Nothing here is needed for that.

**State (2026-12-24).** The module `pebbo.homestack` and its files are complete and tested against fixtures. Docker validated the compose file (`docker compose config`, Compose 2.39.1). The containers have **not been started yet**: the first start with the real images is described under [Trial run](#trial-run-with-the-real-images) and still has to be recorded. `pebbo setup` does not use the stack yet; until it does, the same steps are available as `python -m pebbo.homestack`. The owner's browser is not protected yet, see [The browser is outside the sealed stack](#the-browser-is-outside-the-sealed-stack).

## What runs

| Container | Image | Task | Network |
| --- | --- | --- | --- |
| `sandbox` | Home Assistant image, Pebbo's `netcheck.py` | Owns the network the two services share. Proves on every start, and every 10 seconds after, that this network has no route out | `sealed` |
| `homeassistant` | Home Assistant | Smart home hub with its MCP server | Shares `sandbox` |
| `music-assistant` | Music Assistant | Music server | Shares `sandbox` |
| `gateway` | Home Assistant image, Pebbo's `forward.py` | Passes `127.0.0.1:8123` and `127.0.0.1:8095` of the computer on to the two services, byte for byte | `edge` and `sealed` |
| `snapshot` | Home Assistant image, Pebbo's `snapshot.py` | Runs only for a snapshot or a restore | none |

Only two images are used. Pebbo's three scripts use nothing but Python's standard library and run with the Python of the audited Home Assistant image, so no third image needs an audit.

- Home Assistant: `http://127.0.0.1:8123` (the port can be changed)
- Home Assistant's MCP server for Pebbo: `http://127.0.0.1:8123/api/mcp/assist`
- Music Assistant: `http://127.0.0.1:8095` (fixed, see [Music Assistant](#music-assistant-and-media-players))

## Audit of 2026-12-23

Both projects were read at the pinned versions, in their own repositories and in the registry's image descriptions. A version is pinned only when it has been public for at least seven days; the newest releases on the audit day (Home Assistant 2026.12.3, Music Assistant 2.11.0 and 2.11.1) were too new or had a correction right after them. On 2026-12-24 the steps of the first run, the rule for token names and the places where the web page asks for maps and brand icons were read again in the same versions.

| | Home Assistant | Music Assistant |
| --- | --- | --- |
| Version, published | 2026.12.2, 2026-12-10 | 2.10.16, 2026-12-10 |
| Image | `ghcr.io/home-assistant/home-assistant` | `ghcr.io/music-assistant/server` |
| Digest of the image index | `sha256:03c0f60f78b6957be16883a996aca11ba3b8bb9cdde4110e6f926a85cdcb2c6d` | `sha256:438e425a7490754c6319e7fbacbbd409680922e22a10a991c6b4425101f9c3f6` |
| Platforms | linux/amd64, linux/arm64 | linux/amd64, linux/arm64 |
| Download (amd64, compressed) | about 692 MB | about 758 MB |
| Source | [home-assistant/core](https://github.com/home-assistant/core) | [music-assistant/server](https://github.com/music-assistant/server) |
| Licence of the project | Apache-2.0 | Apache-2.0 |

The pins live in `core/src/pebbo/homestack/images.py`. A test fails when a pin is younger than seven days on its audit day or when the compose file names any other image.

**Licence note.** The Music Assistant image contains an FFmpeg that its project builds with `--enable-gpl --enable-nonfree --enable-version3`. Pebbo does not contain, change or redistribute either image: Docker downloads them from the projects' own registry onto the owner's computer, and Pebbo only starts them. The rule "do not bundle GPL code" is kept; who redistributes that image would have to check its FFmpeg build.

### What the two would contact, and what stops it

Home Assistant loads a fixed set of integrations on every start (`DEFAULT_INTEGRATIONS` in `homeassistant/bootstrap.py`), whatever the configuration says. Several of them call out, and **no setting switches them off**. That is why the home stack relies on a network without a way out and treats configuration only as the second line.

The table names **who asks**. The sealed network stops what a container asks. It does not stop what the owner's browser asks.

| Part | Who asks | Would contact | Switched off by | Stopped by the sealed network |
| --- | --- | --- | --- | --- |
| Home Assistant analytics (always loaded) | Home Assistant's container | `analytics-api.home-assistant.io`, only after the owner opts in | The analytics step of the first run is marked done, so Home Assistant never asks. Stays off unless the owner turns it on in the settings | Yes |
| Home Assistant Marketplace (always loaded, `cloud_polling`, sets itself up) | Home Assistant's container | `api.github.com`, `github.com`, `raw.githubusercontent.com`, `data-v2.hacs.xyz` and its mirrors | Cannot be switched off | Yes |
| Brand icons (always loaded) | Home Assistant's container. The web page asks Home Assistant (`/api/brands/...`), which fetches the icon | `brands.home-assistant.io`, when a page shows an icon | Cannot be switched off | Yes. Icons stay empty |
| Map tiles (always loaded) | Home Assistant's container. The web page asks Home Assistant (`map_tiles`), which fetches the tile | `tile.openstreetmap.org`, `vector.openstreetmap.org`, `tiles.versatiles.org`, when a map is shown | Cannot be switched off | Yes. Maps stay empty |
| Location guess in the first run | Home Assistant's container | `services.home-assistant.io/whoami/v1` (geo-IP) | The location step of the first run is marked done and never shown | Yes |
| Weather, internet radio, cloud voice | Home Assistant's container | The services behind the integrations `met`, `radio_browser` and `google_translate`, which the location step adds | Same: that step never runs | Yes |
| `default_config`: cloud link, alerts, redirects, discovery | Home Assistant's container | Home Assistant Cloud's servers, `alerts.home-assistant.io`, `my.home-assistant.io`; SSDP, mDNS, DHCP, Bluetooth and USB scans | Left out of the seeded `configuration.yaml`, which lists only what Pebbo needs | Yes |
| Python packages installed at run time | Home Assistant's container | `wheels.home-assistant.io` and the Python package index, when an integration needs a package the image lacks | Not changed. The image is built with the packages of its own integrations | Yes |
| Music Assistant metadata | Music Assistant's container | Online lookups for covers and artist data, on by default | Not changed in its settings | Yes |
| Music Assistant remote access | Music Assistant's container | `signaling.music-assistant.io` | Off by default | Yes |
| Music Assistant player providers (AirPlay, Chromecast, DLNA, Sonos and others, set up by default) | Music Assistant's container | Scans of the home network | Not changed in its settings | Yes |
| Whatever else a page of Home Assistant or Music Assistant makes a browser load: pictures, links, embedded pages, cards an owner adds | **The owner's browser** | The hosts that page names | Not by the home stack | **No** |

Music Assistant's dependencies contain no telemetry library. Home Assistant's error reporting to Sentry is an integration that only an owner can add. Neither service updates itself: an image changes only when Pebbo's pin changes.

Blocked calls show up as errors in the logs of both services. That is expected.

**Not covered.** Docker itself is the owner's program. Docker Desktop has its own usage statistics and update checks, which Pebbo neither reads nor changes. Pebbo never changes Docker's settings, the firewall, the router or the host.

### The browser is outside the sealed stack

The two web pages are opened in the owner's browser. A browser is a program on the computer, not a container of the stack: the gateway passes its requests in, but nothing of the stack stands between the browser and the internet. The home stack therefore gives **no guarantee for what a browser requests**.

- **Read in the sources:** in the web page that Home Assistant 2026.12.2 ships (frontend 20261125.5), map tiles and brand icons are asked from Home Assistant itself, which fetches them and is stopped by the sealed network. Only the project's public demo build asks those hosts from the browser.
- **Not read:** the rest of Home Assistant's web page, the web page of Music Assistant, and whatever dashboards, cards or media an owner adds later.

Protecting the browser side is a task of its own and comes before `pebbo setup` offers the home stack. Until then:

1. `install` and every other command of Pebbo talk to Home Assistant's local API and never open a browser. Setting the stack up causes no request of a browser.
2. Do the browser steps of this page, [first sign-in](#first-sign-in) and [Music Assistant](#music-assistant-and-media-players), only while the computer has no connection to the home network and the internet: cable unplugged and Wi-Fi off. `127.0.0.1` keeps working without a network.
3. Do not open the two pages with a connection to see what happens, and do not sign in to a music service or any other provider for a test.

To learn what a page would ask, keep the computer offline, open the browser's developer tools on the network panel and do the steps. Every request to a host other than `127.0.0.1` shows up there as failed. That list belongs in the record of the [trial run](#trial-run-with-the-real-images).

## How the stack is sealed

1. **No route.** `homeassistant` and `music-assistant` have no network of their own. They join the network of `sandbox`, which is attached to a single Docker network marked `internal`: it has no gateway to the outside.
2. **No resolver.** `sandbox` runs with `dns: 127.0.0.1`. Docker's own resolver still answers the names of the stack's containers, but has nowhere to pass other names on to, so a name cannot leave through the computer's DNS either.
3. **Proven before anything starts.** `sandbox` runs `netcheck.py`, which asks the kernel for a route to four addresses reserved for documentation (RFC 5737 and RFC 3849) and reads Docker's resolver file. Asking for a route sends no packet. If a route or an outside resolver exists, `sandbox` exits, never becomes healthy, and Compose does not start the two services (`depends_on: service_healthy`).
4. **Checked again from outside.** After every start, and in every `check`, Pebbo asks Docker itself: the network must be `Internal`, `sandbox` must be attached to it alone with the loopback resolver, both services must share exactly that container's network, run unprivileged and publish no port, and `gateway` must publish on `127.0.0.1` only. If anything differs after a start, Pebbo stops both services again and reports what it found.
5. **Local-only access.** `gateway` is the only container with published ports. It is the only one on a network with a way out, runs Pebbo's forwarder as an unprivileged user on a read-only file system, and connects to nothing but the two services.
6. **Least privileges.** Every container drops all capabilities and forbids new privileges. Home Assistant gets back `CHOWN`, `DAC_OVERRIDE`, `FOWNER`, `SETGID` and `SETUID` for its init system, Music Assistant `CHOWN`, `DAC_OVERRIDE` and `FOWNER`, the snapshot tool `DAC_OVERRIDE`. Nothing is privileged, nothing uses the host's network, no device and no Docker socket is passed in.
7. **No silent download.** Every service has `pull_policy: never` and Pebbo starts with `--pull never`. Images are downloaded only by `install`, one explicit `docker pull` per pinned digest, from `ghcr.io` and `pkg-containers.githubusercontent.com`.

### Only this computer's own Docker

Pebbo uses Docker through the `docker` program, and an owner's settings can point that program at an engine on another computer. The home stack must never be planned, started or asked about there.

- **Decided before any command.** From the environment and the client's files alone, Pebbo works out which engine the settings select, in Docker's own order: `DOCKER_HOST`, then `DOCKER_CONTEXT`, then the current context in the client's `config.json` (in `DOCKER_CONFIG` or `~/.docker`), then the default.
- **Only a local socket or pipe.** Accepted are a Unix socket path (`unix:///...`) on Linux and macOS and a named pipe of this computer (`npipe:////./pipe/<name>`) on Windows. Everything else is refused with an explanation: TCP, also to `127.0.0.1`, which may be a tunnel; SSH; a pipe on another computer; a context or configuration that cannot be read. Nothing falls back to another engine.
- **Named on every command.** Each Docker command carries the accepted engine as `--host`, and `DOCKER_HOST`, `DOCKER_CONTEXT` and Docker's TLS variables are not passed on to it. A setting that changes in between cannot redirect a command.
- **A recent engine.** Before anything is written or started, Pebbo requires Docker Engine 28.3.3 or newer. Earlier engines could let other computers on the same network reach a port published on `127.0.0.1`: corrected in 28.0.0, and in 28.3.3 for hosts that reload firewalld. `stop` and `status` still work on an older engine.

`plan` goes further and runs no Docker command at all.

## Files

Everything lives in `<data directory>/home-stack/`, in plain folders:

| Path | Content | Owner |
| --- | --- | --- |
| `compose.yaml`, `tools/` | The compose project and Pebbo's three scripts | Pebbo. Rewritten when they differ from this version |
| `homeassistant/` | Home Assistant's configuration and data | The owner, from the first start on |
| `music-assistant/` | Music Assistant's data | The owner |
| `backups/` | Snapshots | The owner |
| `replaced/<time>/` | Files and data that an update or a restore replaced | The owner. Delete what is no longer needed |
| `secrets/` | Pebbo's access token, the name of that token and the first sign-in | The owner. Never in a snapshot |

The compose file is written from code with every value in place, so nothing is resolved from the environment when the stack starts. [deploy/home-stack](../deploy/home-stack/README.md) holds the rendering of the default settings for review.

Pebbo deletes nothing. It never runs `docker compose down`, removes no volume, image or container, and keeps the previous version of everything it replaces.

**Access rights.** The stack's folder and `secrets/`, `backups/` and `replaced/` are created for the owner's account only (mode 0700), every file in `secrets/` and every snapshot with mode 0600. `install` closes these folders again if they were opened, and `check` reports `home_stack_privacy` when another account could enter one. The containers are not affected, because Docker mounts each folder and file by itself.

- With Docker Engine on Linux, what a container writes belongs to root: Home Assistant's data, the snapshots and what a restore moved aside. Copying a snapshot elsewhere needs `sudo`.
- On Windows Pebbo changes no access rights and skips the check. The folder has the rights of the data directory, so keep the data directory inside your own user profile.

A snapshot contains Home Assistant's accounts with their password hashes and the keys behind its access tokens, and the sign-ins Music Assistant stores. Treat a snapshot like a password.

## Install and run

Requirements: Docker Engine 28.3.3 or newer with Docker Compose 2.20 or newer, on this computer and already running. Pebbo neither installs nor starts Docker.

Until `pebbo setup` offers the home stack, run these in `core/`:

```text
uv run python -m pebbo.homestack plan       # what install would do and download; changes nothing
uv run python -m pebbo.homestack install    # download missing images, write the files, start, prepare Home Assistant
uv run python -m pebbo.homestack check      # the findings pebbo doctor will show; --json for a program
uv run python -m pebbo.homestack status
uv run python -m pebbo.homestack stop       # containers, data and images stay
uv run python -m pebbo.homestack start
uv run python -m pebbo.homestack restart    # refuses when Home Assistant's configuration has errors
uv run python -m pebbo.homestack snapshot
uv run python -m pebbo.homestack snapshots
uv run python -m pebbo.homestack restore <name>
```

`--data-dir` chooses another data directory, `--port` another port for Home Assistant, `--timezone` and `--language` the region of a new Home Assistant. No command prints a password or a token.

`plan` reads the stack's files and Docker's client settings, and asks the stack on this computer's loopback address whether it answers and still accepts Pebbo's token. It runs no Docker command. Because it does not ask the engine which images it has, it names a download whenever one is possible, with the words "unless Docker has it already".

`install` is safe to repeat: it completes what is missing, keeps data and changes, and returns the same connection. It works in this order and stops at the first step that fails:

1. Docker: an engine on this computer, running, with the versions above. Then the ports 8123 and 8095, unless the stack itself holds them.
2. Download the pinned images Docker does not have. Up to here nothing is written, stopped or started, so a failed download leaves a running stack exactly as it is.
3. For an update only: a snapshot, see [Restart, update and recovery](#restart-update-and-recovery).
4. Write Pebbo's files and start the stack.
5. Ask Docker whether the stack is sealed, and stop the two services again if it is not.
6. Prepare Home Assistant.

### What install does in Home Assistant

A new Home Assistant normally asks its first questions in the browser. Pebbo answers them through Home Assistant's own local API, on the loopback address only:

1. checks that the first run is the one its files prepare: exactly the steps `user`, `core_config`, `analytics` and `integration`, with `core_config` (location) and `analytics` already done. If Home Assistant reports anything else, Pebbo creates no account and says so, because going on would lead to the steps that call out,
2. creates the first account, `owner`, with a random password, written to `secrets/home-assistant-first-login.txt` before the account exists,
3. finishes the first run, makes sure Home Assistant reports it as finished, and sets the time zone and language,
4. creates a long-lived access token for itself, stored in `secrets/home-assistant-token`, and ends the short session it used,
5. adds the **Model Context Protocol Server** integration.

The location and analytics steps never run, so Home Assistant adds no weather service, radio directory or cloud voice and never asks to send statistics.

**Pebbo's token.** The token is named `Pebbo` followed by eight random characters, for example `Pebbo 3f9a1c07`. The name is made once per stack and kept in `secrets/home-assistant-token-name`. Home Assistant allows a token name only once per account. When Pebbo needs a new token, because the file is gone or the token was revoked, it signs in with the first password, removes the token with exactly its own name if Home Assistant still has it, and creates the new one under the same name. It never removes or changes a token with another name: not one called `Pebbo`, not the one of another instance, not one of the owner's. If the name file is lost as well, Pebbo chooses a new name and the earlier token stays in Home Assistant until the owner removes it.

### First sign-in

These are browser steps. Read [The browser is outside the sealed stack](#the-browser-is-outside-the-sealed-stack) first.

1. Open `http://127.0.0.1:8123` in a browser on the same computer.
2. Sign in with the name and password from `secrets/home-assistant-first-login.txt`.
3. Change the password under your profile > **Security**, then delete the file. Pebbo does not need it again.
4. Set the country under **Settings > System > General**. Pebbo leaves it open.
5. Choose which devices Pebbo may use, as in [smart home and music](smart-home.md#2-choose-which-devices-pebbo-may-use).

Pebbo's token belongs to this account and can be revoked on its own under profile > **Security**. If Pebbo loses its token and the first password no longer works, `install` leaves the account alone and asks for a token you create yourself.

## Connecting Pebbo

`pebbo setup` will store the connection that `install` returns. Until then, add it by hand in the control centre, tab **Integrationen**: name "Home Assistant", address `http://127.0.0.1:8123/api/mcp/assist`, and the token from `secrets/home-assistant-token`. The other steps and what Pebbo does with the tools are in [smart home and music](smart-home.md#4-add-it-in-pebbo).

`/api/mcp/assist` offers only the devices exposed to Assist. Do not give Pebbo `/api/mcp`, which reaches every entity.

## Music Assistant and media players

These steps need a browser on the same computer and are not automated. Read [The browser is outside the sealed stack](#the-browser-is-outside-the-sealed-stack) first.

1. Open `http://127.0.0.1:8095` and create Music Assistant's own first account. Do this right after `install`: until that account exists, every program and account on this computer that opens the address can create it.
2. In Home Assistant open **Settings > Devices & services > Add integration**, choose **Music Assistant** and enter `http://127.0.0.1:8095`. Home Assistant sends the browser to Music Assistant to confirm and receives its own access token.
3. Every Music Assistant player becomes a media player in Home Assistant. Expose the ones Pebbo may use to Assist, then choose **Neu verbinden** for Home Assistant in Pebbo's control centre.

Both services share one network, so `http://127.0.0.1:8095` means the same Music Assistant in the browser and inside Home Assistant. That is why this port is fixed.

In the sealed stack Music Assistant finds no speakers and reaches no music service, see [Limits](#limits).

## Restart, update and recovery

| Situation | What to do |
| --- | --- |
| The computer or Docker restarted | `start`. Docker brings containers back by itself where it can; `start` completes the rest and reconnects a service that still holds on to a network that is gone |
| Home Assistant does not come up after a change to `configuration.yaml` | `restart` checks the configuration first and names the problem. Correct the file, or `restore` a snapshot |
| `check` reports `home_stack_network` or `home_stack_access` | The stack is not sealed. Run `install` again; it rewrites Pebbo's files and stops the services if the fault remains |
| `check` reports `home_stack_files` | A file of Pebbo's was changed. `install` writes it again and keeps the changed one in `replaced/` |
| `check` reports `home_stack_privacy` | Another account can enter a folder with sign-ins or snapshots. `install` closes it again |
| `check` reports `home_stack_docker` | Docker is not running, is older than required, or is set to an engine on another computer. The message says which |
| Something went wrong after a change | `snapshots`, then `restore <name>`. The current data moves to `replaced/<time>/` first |
| Pebbo's token was revoked or its file is gone | `plan` names it and `install` signs in with the first password and replaces the token, or asks for a token of yours |
| A new version of Pebbo pins newer images | `install` downloads them first. Then it takes a snapshot named `<time>-before-update` while both services are stopped, and starts the new versions. Home Assistant upgrades its own data on start; to go back, install the earlier Pebbo and `restore` that snapshot |

What a failure leaves behind:

- **A download fails:** nothing was changed. A stack that ran keeps running with the versions it had.
- **The snapshot before an update fails:** the two services start again, the files stay as they were, and nothing is updated.
- **The new versions do not come up:** `install` names the service that is not ready and changes nothing further. The snapshot and the previous `compose.yaml` in `replaced/<time>/` are there; going back is the manual step named in the table.
- **A restore fails:** an archive that cannot be read or holds anything but the two data folders is refused before the data is touched. If putting the folders in place fails halfway, the restore puts back what it moved, and the services that ran before start again.

A snapshot is a `tar.gz` of `homeassistant/` and `music-assistant/` without Music Assistant's cache, taken while both services are stopped, in a container without any network. Snapshots are never overwritten and never contain `secrets/`; what they do contain is described under [Files](#files). A restore unpacks next to the data first and only then swaps the folders.

`stop` keeps everything. To remove the stack for good, stop it and delete its folder and containers yourself; Pebbo has no command for that.

## How setup uses it

`pebbo.homestack.HomeStack` has the shape `pebbo setup` and `pebbo doctor` expect of a managed home stack:

| Member | Meaning |
| --- | --- |
| `url` | The MCP address, known before anything is installed |
| `plan(data_dir) -> list[str]` | One sentence per step, with every possible download, its size and its hosts. Changes nothing, runs no Docker command and contacts no other computer: it reads files and asks the stack on the loopback address. Empty when nothing is left to do |
| `install(data_dir) -> Connection` | Installs or completes, and returns `url` and `token`. Repeatable. Raises `HomeStackError` with a message that is safe to show |
| `check(data_dir) -> list[Check]` | Findings with `id`, `status` (`ok`, `warning`, `error`, `skipped`), `message` and `fix`. Read-only. Empty when no stack is installed |

`Connection`, `Check` and `HomeStackError` carry the same fields as setup's own types but are classes of their own. Connecting the two is a small adapter that comes with the wiring into `pebbo setup`: it maps the three types, passes the instance's time zone and language on, and takes care of starting the stack after the computer restarts. `start`, `stop`, `restart`, `status`, `snapshot`, `snapshots` and `restore` take the same `data_dir`. A second instance on the same computer needs its own `Settings(port=..., project=...)`; Music Assistant's fixed port allows one home stack per computer for now.

Messages never contain a password or a token, and `Connection` hides the token in its text form. A refusal of a remote engine names the kind of setting, never the address or the name of the context.

## Tests

`core/tests/test_homestack_files.py` and `core/tests/test_homestack.py` run with the network guard and never start a container or a Docker command. They work with stand-ins: a recorded Docker that answers the command lines, a Home Assistant on `127.0.0.1` that speaks the HTTP and WebSocket paths setup uses, and temporary folders.

**What they show**

- the compose project: pinned digests, loopback-only ports, the internal network, capabilities, no download on start, and that the YAML Pebbo writes reads back as the same data,
- the three container scripts on loopback and temporary folders: relaying, the isolation verdicts, snapshots and restores, including archives that reach outside or end early and a restore that fails halfway,
- the choice of engine: every form of `DOCKER_HOST`, `DOCKER_CONTEXT` and client configuration that is accepted or refused, that every command line carries `--host`, that a command inherits no setting for another engine, and that with a remote engine set not a single Docker command runs,
- the lifecycle of `HomeStack`: plan without any Docker command, install, repeat, an engine that is too old, a first run that is not the prepared one, an interrupted install, a lost or revoked token next to tokens with similar names, an unsealed network, an update with a failing download or a failing snapshot, stop, start, restart, snapshot, restore and the command line,
- access rights of folders, sign-ins and snapshots, on systems with POSIX rights.

**What they cannot show**

- that the real containers start with the reduced capabilities, and that Music Assistant's health check finds `python` and `/info` in its image,
- that the network is sealed on a real engine. The route probe is tested with routes that the test supplies and against the loopback address; only the trial run proves it inside the sealed network,
- that Docker reports a shared network in the form Pebbo compares (`container:<id>`),
- that Home Assistant accepts the prepared first run and adds its MCP server with the empty form Pebbo sends. The stand-in follows the audited source of Home Assistant 2026.12.2, including its refusal of a second token with the same name, but it is not Home Assistant,
- that a pin is old enough at any later time. That test compares the dates recorded at the audit,
- anything about a browser.

## Trial run with the real images

Not done yet. It needs Docker Engine 28.3.3 or newer, already running, about 1.5 GB of downloads and no other Home Assistant on ports 8123 and 8095. Use an empty data directory and synthetic names only. No real devices, accounts or music services.

```text
cd core
uv run python -m pebbo.homestack --data-dir <empty folder> plan
uv run python -m pebbo.homestack --data-dir <empty folder> install
uv run python -m pebbo.homestack --data-dir <empty folder> check
docker compose --project-name pebbo-home --file <empty folder>/home-stack/compose.yaml exec sandbox python3 -P /opt/pebbo/netcheck.py
docker compose --project-name pebbo-home --file <empty folder>/home-stack/compose.yaml logs --no-color homeassistant music-assistant
uv run python -m pebbo.homestack --data-dir <empty folder> snapshot
uv run python -m pebbo.homestack --data-dir <empty folder> restart
uv run python -m pebbo.homestack --data-dir <empty folder> stop
```

Record, with the Docker and Compose versions and the platform:

1. that every check is `ok` and the isolation report says `"sealed": true` with no route and no forwarder other than loopback,
2. that both services start with the reduced capabilities. If one does not, the log names the missing capability; add exactly that one in `layout.py`,
3. that Music Assistant becomes healthy, and that `sandbox` stays healthy while the computer is busy,
4. that the logs show the blocked calls listed above as errors and nothing else unexpected,
5. that Home Assistant reports the prepared first run, that Pebbo lists Home Assistant's tools, and that a second `install` after deleting `secrets/home-assistant-token` replaces only Pebbo's own token,
6. that the stack comes back after Docker restarts, with `start` at the latest,
7. on a Linux host with SELinux, whether the folders mount without a label option,
8. from another computer on the same network, that neither port answers,
9. from inside `sandbox`, whether a test listener of the computer on every address answers on the address of the stack's own network.

Then the browser steps, **with the computer offline** as described under [The browser is outside the sealed stack](#the-browser-is-outside-the-sealed-stack):

10. that signing in works with the first password, and that linking Music Assistant in Home Assistant works with `http://127.0.0.1:8095`,
11. the list of requests to other hosts that the network panel shows as failed, for each page that was opened.

## Limits

Not started and not measured yet:

- **The real start.** See the trial run and "What they cannot show" above. If Docker behaved differently from its documentation, the stack would refuse to start; it would not start unsealed.

By design, for now:

- **No protection of the browser.** The stack seals containers. What a browser requests while it shows the two pages is outside it, see [The browser is outside the sealed stack](#the-browser-is-outside-the-sealed-stack).
- **Everything on this computer reaches the two ports.** Loopback keeps other computers out, not other accounts or programs on the same one. Home Assistant asks for a sign-in; Music Assistant is open until its first account exists.
- **The computer itself may be reachable from the containers.** An internal Docker network has no route out, but its containers can still address the computer on that network's own bridge. A service of the computer that listens on every address may answer there. Pebbo does not change the firewall to prevent it.
- **A local socket that leads elsewhere.** Pebbo accepts a local socket or pipe as this computer's Docker. It cannot see whether another program passes that socket on to another computer.
- **No devices and speakers on the home network yet.** A sealed Home Assistant reaches no lamp, bridge or speaker, and Music Assistant no streaming service. Letting the stack reach chosen addresses of the home network, and USB radios for Zigbee or Z-Wave, is a separate decision with its own audit.
- **No automatic way back from a failed update,** see [Restart, update and recovery](#restart-update-and-recovery).
- **Start after a restart of the computer** depends on Docker starting by itself. Where it does not, `start` is a manual step until setup takes it over.
- **Docker Desktop is for trying out.** On Windows and macOS the data folders are shared into Docker's virtual machine, which is slow for Home Assistant's database, and on Windows Pebbo sets no access rights. The always-on box with Docker Engine on Linux is the intended home.
- **One home stack per computer**, because Music Assistant's port is fixed.
- **The first password** stays in `secrets/` until the owner deletes it.
- **Music Assistant's own sign-in and its link in Home Assistant** are browser steps.
- **Podman, rootless Docker and Docker with remapped user ids** are untested. An engine that does not report itself as Docker Engine 28.3.3 or newer is refused.

## Updating a pin

1. Choose a version that has been public for at least seven days and has no correction right after it.
2. Read what changed since the pinned version in `homeassistant/bootstrap.py` (`DEFAULT_INTEGRATIONS`), the manifests of `default_config`, `frontend`, `onboarding`, `analytics`, `mcp_server` and `music_assistant`, the image's Dockerfile, and Music Assistant's default providers, metadata and remote access settings. Add new outbound parts to the table above, each with who asks.
3. Read the steps of the first run (`homeassistant/components/onboarding`), the rule for token names (`homeassistant/auth`) and, in the frontend version the release names, where the page asks for map tiles and brand icons. Adjust `FIRST_RUN_STEPS` in `stack.py` and the section on the browser if they changed.
4. Fetch the digest of the image index from the registry and compare it with the registry's own header. Only the descriptions are needed for that, not the image.
5. Change `images.py`, including the audit day, run `uv run python -m pebbo.homestack render ../deploy/home-stack` and the checks, then repeat the trial run.
