# Home stack

The home stack is a Home Assistant with Music Assistant that Pebbo installs and runs itself (decisions 86 and 107), so an owner needs no other guide to get a smart home hub. It runs in containers on the computer of the instance, is reachable only from that computer and has no route to the internet.

An owner who already runs Home Assistant or Music Assistant keeps using it: connect it as described in [smart home and music](smart-home.md). Nothing here is needed for that.

**State (2026-12-23).** The module `pebbo.homestack` and its files are complete and tested against fixtures. Docker validated the compose file (`docker compose config`, Compose 2.39.1). The containers have **not been started yet**: the first start with the real images is described under [Trial run](#trial-run-with-the-real-images) and still has to be recorded. `pebbo setup` does not use the stack yet; until it does, the same steps are available as `python -m pebbo.homestack`.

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

Both projects were read at the pinned versions, in their own repositories and in the registry's image descriptions. A version is pinned only when it has been public for at least seven days; the newest releases on the audit day (Home Assistant 2026.12.3, Music Assistant 2.11.0 and 2.11.1) were too new or had a correction right after them.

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

| Part | Would contact | Switched off by | Blocked by the network |
| --- | --- | --- | --- |
| Home Assistant analytics (always loaded) | `analytics-api.home-assistant.io`, only after the owner opts in | The analytics step of the first run is marked done, so Home Assistant never asks. Stays off unless the owner turns it on in the settings | Yes |
| Home Assistant Marketplace (always loaded, `cloud_polling`, sets itself up) | `api.github.com`, `github.com`, `raw.githubusercontent.com`, `data-v2.hacs.xyz` and its mirrors | Cannot be switched off | Yes |
| Brand icons (always loaded) | `brands.home-assistant.io`, when a page shows an icon | Cannot be switched off | Yes |
| Map tiles (loaded with the web page) | `tile.openstreetmap.org`, `vector.openstreetmap.org`, when a map is shown | Cannot be switched off | Yes |
| Location guess in the first run | `services.home-assistant.io/whoami/v1` (geo-IP) | The location step of the first run is marked done and never shown | Yes |
| Weather, internet radio, cloud voice | The services behind the integrations `met`, `radio_browser` and `google_translate`, which the location step adds | Same: that step never runs | Yes |
| `default_config`: cloud link, alerts, redirects, discovery | Home Assistant Cloud's servers, `alerts.home-assistant.io`, `my.home-assistant.io`; SSDP, mDNS, DHCP, Bluetooth and USB scans | Left out of the seeded `configuration.yaml`, which lists only what Pebbo needs | Yes |
| Python packages installed at run time | `wheels.home-assistant.io` and the Python package index, when an integration needs a package the image lacks | Not changed. The image is built with the packages of its own integrations | Yes |
| Music Assistant metadata | Online lookups for covers and artist data, on by default | Not changed in its settings | Yes |
| Music Assistant remote access | `signaling.music-assistant.io` | Off by default | Yes |
| Music Assistant player providers (AirPlay, Chromecast, DLNA, Sonos and others, set up by default) | Scans of the home network | Not changed in its settings | Yes |

Music Assistant's dependencies contain no telemetry library. Home Assistant's error reporting to Sentry is an integration that only an owner can add. Neither service updates itself: an image changes only when Pebbo's pin changes.

Blocked calls show up as errors in the logs of both services. That is expected.

**Not covered.** Docker itself is the owner's program. Docker Desktop has its own usage statistics and update checks, which Pebbo neither reads nor changes. Pebbo never changes Docker's settings, the firewall, the router or the host.

## How the stack is sealed

1. **No route.** `homeassistant` and `music-assistant` have no network of their own. They join the network of `sandbox`, which is attached to a single Docker network marked `internal`: it has no gateway to the outside.
2. **No resolver.** `sandbox` runs with `dns: 127.0.0.1`. Docker's own resolver still answers the names of the stack's containers, but has nowhere to pass other names on to, so a name cannot leave through the computer's DNS either.
3. **Proven before anything starts.** `sandbox` runs `netcheck.py`, which asks the kernel for a route to four addresses reserved for documentation (RFC 5737 and RFC 3849) and reads Docker's resolver file. Asking for a route sends no packet. If a route or an outside resolver exists, `sandbox` exits, never becomes healthy, and Compose does not start the two services (`depends_on: service_healthy`).
4. **Checked again from outside.** After every start, and in every `check`, Pebbo asks Docker itself: the network must be `Internal`, `sandbox` must be attached to it alone with the loopback resolver, both services must share exactly that container's network, run unprivileged and publish no port, and `gateway` must publish on `127.0.0.1` only. If anything differs after a start, Pebbo stops both services again and reports what it found.
5. **Local-only access.** `gateway` is the only container with published ports. It is the only one on a network with a way out, runs Pebbo's forwarder as an unprivileged user on a read-only file system, and connects to nothing but the two services.
6. **Least privileges.** Every container drops all capabilities and forbids new privileges. Home Assistant gets back `CHOWN`, `DAC_OVERRIDE`, `FOWNER`, `SETGID` and `SETUID` for its init system, Music Assistant `CHOWN`, `DAC_OVERRIDE` and `FOWNER`, the snapshot tool `DAC_OVERRIDE`. Nothing is privileged, nothing uses the host's network, no device and no Docker socket is passed in.
7. **No silent download.** Every service has `pull_policy: never` and Pebbo starts with `--pull never`. Images are downloaded only by `install`, one explicit `docker pull` per pinned digest, from `ghcr.io` and `pkg-containers.githubusercontent.com`.

## Files

Everything lives in `<data directory>/home-stack/`, in plain folders:

| Path | Content | Owner |
| --- | --- | --- |
| `compose.yaml`, `tools/` | The compose project and Pebbo's three scripts | Pebbo. Rewritten when they differ from this version |
| `homeassistant/` | Home Assistant's configuration and data | The owner, from the first start on |
| `music-assistant/` | Music Assistant's data | The owner |
| `backups/` | Snapshots | The owner |
| `replaced/<time>/` | Files and data that an update or a restore replaced | The owner. Delete what is no longer needed |
| `secrets/` | Pebbo's access token and the first sign-in | The owner. Never in a snapshot |

The compose file is written from code with every value in place, so nothing is resolved from the environment when the stack starts. [deploy/home-stack](../deploy/home-stack/README.md) holds the rendering of the default settings for review.

Pebbo deletes nothing. It never runs `docker compose down`, removes no volume, image or container, and keeps the previous version of everything it replaces.

## Install and run

Requirements: Docker Engine with Docker Compose 2.20 or newer, already running. Pebbo neither installs nor starts Docker.

Until `pebbo setup` offers the home stack, run these in `core/`:

```text
uv run python -m pebbo.homestack plan       # what install would do and download; changes nothing
uv run python -m pebbo.homestack install    # write the files, download missing images, start, prepare Home Assistant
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

`install` is safe to repeat: it completes what is missing, keeps data and changes, and returns the same connection. It stops with an explanation, and without writing anything, when Docker is missing or not running or when port 8123 or 8095 is taken by something else.

### What install does in Home Assistant

A new Home Assistant normally asks its first questions in the browser. Pebbo answers them through Home Assistant's own local API, on the loopback address only:

1. creates the first account, `owner`, with a random password, written to `secrets/home-assistant-first-login.txt` before the account exists,
2. finishes the first run, and sets the time zone and language,
3. creates a long-lived access token named "Pebbo" for itself, stored in `secrets/home-assistant-token`, and ends the short session it used,
4. adds the **Model Context Protocol Server** integration.

The location and analytics steps never run, so Home Assistant adds no weather service, radio directory or cloud voice and never asks to send statistics.

### First sign-in

1. Open `http://127.0.0.1:8123` in a browser on the same computer.
2. Sign in with the name and password from `secrets/home-assistant-first-login.txt`.
3. Change the password under your profile > **Security**, then delete the file. Pebbo does not need it again.
4. Set the country under **Settings > System > General**. Pebbo leaves it open.
5. Choose which devices Pebbo may use, as in [smart home and music](smart-home.md#2-choose-which-devices-pebbo-may-use).

The token named "Pebbo" belongs to this account and can be revoked on its own under profile > **Security**. If Pebbo loses its token and the first password no longer works, `install` leaves the account alone and asks for a token you create yourself.

## Connecting Pebbo

`pebbo setup` will store the connection that `install` returns. Until then, add it by hand in the control centre, tab **Integrationen**: name "Home Assistant", address `http://127.0.0.1:8123/api/mcp/assist`, and the token from `secrets/home-assistant-token`. The other steps and what Pebbo does with the tools are in [smart home and music](smart-home.md#4-add-it-in-pebbo).

`/api/mcp/assist` offers only the devices exposed to Assist. Do not give Pebbo `/api/mcp`, which reaches every entity.

## Music Assistant and media players

These steps need a browser on the same computer and are not automated:

1. Open `http://127.0.0.1:8095` and create Music Assistant's own first account.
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
| Something went wrong after a change | `snapshots`, then `restore <name>`. The current data moves to `replaced/<time>/` first |
| Pebbo's token was revoked | `install` signs in with the first password and creates a new one, or asks for a token of yours |
| A new version of Pebbo pins newer images | `install` takes a snapshot named `<time>-before-update` while both services are stopped, then starts the new versions. Home Assistant upgrades its own data on start; to go back, install the earlier Pebbo and `restore` that snapshot |

A snapshot is a `tar.gz` of `homeassistant/` and `music-assistant/` without Music Assistant's cache, taken while both services are stopped, in a container without any network. Snapshots are never overwritten and never contain `secrets/`. A restore unpacks next to the data first, refuses an archive that contains anything but those two folders, and only then swaps the folders.

`stop` keeps everything. To remove the stack for good, stop it and delete its folder and containers yourself; Pebbo has no command for that.

## How setup uses it

`pebbo.homestack.HomeStack` has the shape `pebbo setup` and `pebbo doctor` expect of a managed home stack:

| Member | Meaning |
| --- | --- |
| `url` | The MCP address, known before anything is installed |
| `plan(data_dir) -> list[str]` | One sentence per step, with every download, its size and its hosts. Changes nothing and contacts no host. Empty when nothing is left to do |
| `install(data_dir) -> Connection` | Installs or completes, and returns `url` and `token`. Repeatable. Raises `HomeStackError` with a message that is safe to show |
| `check(data_dir) -> list[Check]` | Findings with `id`, `status` (`ok`, `warning`, `error`), `message` and `fix`. Read-only. Empty when no stack is installed |

`Connection`, `Check` and `HomeStackError` carry the same fields as setup's own types, so connecting the two is a thin adapter. `start`, `stop`, `restart`, `status`, `snapshot`, `snapshots` and `restore` take the same `data_dir`. A second instance on the same computer needs its own `Settings(port=..., project=...)`; Music Assistant's fixed port allows one home stack per computer for now.

Messages never contain a password or a token, and `Connection` hides the token in its text form.

## Tests

`core/tests/test_homestack_files.py` and `core/tests/test_homestack.py` run with the network guard and never start a container:

- the compose project: pinned digests, loopback-only ports, the internal network, capabilities, no download on start, and that the YAML Pebbo writes reads back as the same data,
- the three container scripts on loopback and temporary folders: relaying, the isolation verdicts, snapshots and restores including archives that try to reach outside,
- the whole lifecycle of `HomeStack` against a recorded Docker and a Home Assistant fixture on `127.0.0.1` that speaks the HTTP and WebSocket paths setup uses: plan, install, repeat, interrupted install, lost token, unsealed network, update, stop, start, restart, snapshot, restore and the command line.

The fixture is written from the audited source of Home Assistant 2026.12.2. It cannot show that the real containers start, which is what the trial run is for.

## Trial run with the real images

Not done yet. It needs a running Docker, about 1.5 GB of downloads and no other Home Assistant on ports 8123 and 8095. Use an empty data directory and synthetic names only.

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
3. that the logs show the blocked calls listed above as errors and nothing else unexpected,
4. that signing in works with the first password and that Pebbo lists Home Assistant's tools,
5. that the stack comes back after Docker restarts, with `start` at the latest,
6. that linking Music Assistant in Home Assistant works with `http://127.0.0.1:8095`.

## Limits

- **Not started yet.** See the trial run. Until it is recorded, the capability sets, the behaviour of `dns: 127.0.0.1` and the absence of a default route on an internal network rest on Docker's documentation and on the projects' sources. If Docker behaved differently, the stack would refuse to start; it would not start unsealed.
- **No devices and speakers on the home network yet.** A sealed Home Assistant reaches no lamp, bridge or speaker, and Music Assistant no streaming service. Letting the stack reach chosen addresses of the home network, and USB radios for Zigbee or Z-Wave, is a separate decision with its own audit.
- **Docker Desktop is for trying out.** On Windows and macOS the data folders are shared into Docker's virtual machine, which is slow for Home Assistant's database. The always-on box with Docker Engine on Linux is the intended home.
- **One home stack per computer**, because Music Assistant's port is fixed.
- **The first password** stays in `secrets/` until the owner deletes it. The folder is readable by the owner's account only where the file system supports it.
- **Music Assistant's own sign-in and its link in Home Assistant** are browser steps.
- **Podman and rootless Docker** are untested.

## Updating a pin

1. Choose a version that has been public for at least seven days and has no correction right after it.
2. Read what changed since the pinned version in `homeassistant/bootstrap.py` (`DEFAULT_INTEGRATIONS`), the manifests of `default_config`, `frontend`, `onboarding`, `analytics`, `mcp_server` and `music_assistant`, the image's Dockerfile, and Music Assistant's default providers, metadata and remote access settings. Add new outbound parts to the table above.
3. Fetch the digest of the image index from the registry and compare it with the registry's own header. Only the descriptions are needed for that, not the image.
4. Change `images.py`, including the audit day, run `uv run python -m pebbo.homestack render ../deploy/home-stack` and the checks, then repeat the trial run.
