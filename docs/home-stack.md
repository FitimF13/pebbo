# Home stack

**In preparation, not available yet.** `pebbo setup --managed-home` refuses to install it, and it was never started with the real images. This page is for people who work on it. As an owner, connect a Home Assistant you already run, see [smart home and music](smart-home.md).

The home stack is to be a Home Assistant with Music Assistant that Pebbo installs and runs itself (decisions 86 and 107), so that an owner needs no other guide to get a smart home hub. It runs in containers on the computer of the instance, answers only on that computer's loopback address, and its containers have no route to the internet.

An owner who already runs Home Assistant or Music Assistant keeps using it: connect it as described in [smart home and music](smart-home.md). Nothing here is needed for that.

**State (2026-12-24).** The module `pebbo.homestack` and its files are complete and tested against fixtures. Docker validated the compose file (`docker compose config`, Compose 2.39.1). The containers have **not been started yet**: the first start with the real images is described under [Trial run](#trial-run-with-the-real-images) and still has to be recorded. `pebbo setup` does not use the stack yet ([issue 49](https://github.com/FitimF13/pebbo/issues/49)). For development the steps are available as `python -m pebbo.homestack`. In a browser the two services are used through Pebbo's own [local page](#the-local-page-in-the-browser), which keeps their pages from loading anything from elsewhere. That was measured in one headless Chromium with the web pages of both versions, for Music Assistant without a complete control, and not yet with the real containers or another browser. Until the trial run is recorded, do the [first steps in a browser](#first-sign-in) without a network connection.

## What runs

| Container | Image | Task | Network |
| --- | --- | --- | --- |
| `sandbox` | Home Assistant image, Pebbo's `netcheck.py` | Owns the network the two services share. Checks on every start, and every few seconds while it runs, that this network has no route out, and ends when it has one | `sealed` |
| `homeassistant` | Home Assistant | Smart home hub with its MCP server | Shares `sandbox` |
| `music-assistant` | Music Assistant | Music server | Shares `sandbox` |
| `gateway` | Home Assistant image, Pebbo's `gateway.py` | Answers on `127.0.0.1:8123` and `127.0.0.1:8095` of the computer for the two services and limits what their pages may request. Serves the [local page](#the-local-page-in-the-browser) on `127.0.0.1:8124` | `edge` and `sealed` |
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

The table names **who asks**. The sealed network stops what a container asks. What the owner's browser asks is stopped by the [local page](#the-local-page-in-the-browser).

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
| Whatever else a page of Home Assistant or Music Assistant makes a browser load: pictures, links, embedded pages, cards an owner adds | **The owner's browser** | The hosts that page names, see [the audit of the web pages](#audit-of-the-two-web-pages) | The policy of the [local page](#the-local-page-in-the-browser) | **No**, but by that policy |

Music Assistant's dependencies contain no telemetry library. Home Assistant's error reporting to Sentry is an integration that only an owner can add. Neither service updates itself: an image changes only when Pebbo's pin changes.

Blocked calls show up as errors in the logs of both services. That is expected.

**Not covered.** Docker itself is the owner's program. Docker Desktop has its own usage statistics and update checks, which Pebbo neither reads nor changes. If the owner gave the Docker engine a proxy, the image downloads of `install` go through it. Pebbo never changes Docker's settings, the firewall, the router or the host.

## The local page in the browser

A browser is a program on the computer, not a container of the stack. The sealed network cannot stop what it requests, and the web pages of both services do request things from the internet. The home stack is therefore looked after on a page of Pebbo's own, **`http://127.0.0.1:8124`**. It shows Home Assistant and Music Assistant in frames, in German or English, with a button for each, and lists the hosts it stopped. No browser extension, no DNS setting and no change to a firewall or router is needed.

### How it works

The gateway is the only way to the two services, so everything a browser gets from them passes through it.

| Layer | What it does | What it covers |
| --- | --- | --- |
| Policy on every answer of the two services (`Content-Security-Policy`) | A page may load from and connect to its own address only, plus pictures, sound and frames of the other service | Scripts, styles, fonts, pictures, sound, video, `fetch`, WebSockets, server-sent events, beacons, pings, workers, embedded pages, forms, prefetching, and each step of a redirect |
| Policy of the local page | A frame may only ever show the two services | A page that leads its own frame elsewhere: links, scripts, forms, `refresh`, redirects |
| Sandbox of the frames | No new windows, no leading the whole window elsewhere | `window.open`, links for a new window |
| Only in the frame | A browser that opens `127.0.0.1:8123` or `:8095` by itself is sent to the local page, at the same place. A browser that does not say what a page is for (`Sec-Fetch-Dest`) is treated the same way and shows nothing | Bookmarks, typed addresses, links from elsewhere |
| Gateway | Stops redirects to other addresses, removes headers that make a browser contact a host (`Link`, `Report-To`, `NEL`, `Alt-Svc`) and the report addresses in a policy of the service, answers only as `127.0.0.1` (the local page leads `localhost` there), refuses service workers, denies position, camera and microphone | The same once more, before the browser sees it |
| Pebbo's script in front of each page (`guard.js`) | Takes WebRTC away, passes links to the other service on to the local page, names links that lead outside instead of following them, reports the host of each stopped request | WebRTC, which **no policy covers in Chromium**, and the explanations |

The policy limits **where** a page's requests go, not which code runs in it: both services need inline scripts and compile code. The first four layers do not depend on the script; the tests run without it as well.

Programs are not affected. Pebbo's own requests to Home Assistant's API pass through unchanged, except for the added headers. A program has to ask for `127.0.0.1` or `localhost`; the gateway refuses every other name. The gateway is no proxy: it accepts paths only, never an address, and connects to nothing but the two services. It writes no addresses to its log, because they can contain sign-in codes.

A Home Assistant or Music Assistant the owner runs outside the home stack has none of this. Nothing about it is changed.

### Audit of the two web pages

Read on 2026-12-24 in the sources and in the built files of the versions the two images install: `home-assistant-frontend` 20261125.5 (SHA-256 `a926b043...6d1b74`, Apache-2.0) and `music-assistant-frontend` 2.17.297.post4 (SHA-256 `45dba1eb...ea08c0e`, Apache-2.0), and in the web server of Music Assistant 2.10.16. Neither contains usage statistics that a page sends by itself. **Measured** means seen in a browser without the gateway or stopped with it, see [What was measured](#what-was-measured); **source** means read, not triggered.

| Part of the page | Would contact | Found by | Stopped by |
| --- | --- | --- | --- |
| Home Assistant: any script error. `stacktrace-js` in `resources/log-message.ts` fetches the source files named in the source maps | `raw.githubusercontent.com` | Measured | `connect-src` |
| Home Assistant: a Cast row on a dashboard loads Google's Cast script | `www.gstatic.com` | Measured | `script-src` |
| Home Assistant: covers of players that name a public address, picture cards, pictures in Markdown | The host in the address | Measured | `img-src` |
| Home Assistant: webpage card and panel | The embedded page | Measured | `frame-src` |
| Home Assistant: example pictures of new picture cards | `demo.home-assistant.io` | Source | `img-src` |
| Home Assistant: address search in a location field | `nominatim.openstreetmap.org`, with what was typed or the position | Source | `connect-src` |
| Home Assistant: "detect my location" in the first run | The location service of the browser's maker | Source. That step never runs | `Permissions-Policy`, frame |
| Home Assistant: live camera picture. Home Assistant hands the page its default STUN servers | `stun.home-assistant.io` | Source | `guard.js`. The camera falls back to its other ways |
| Home Assistant: icons of its component library, unless a page brings its own | `ka-f.fontawesome.com` | Source (built files) | `connect-src` |
| Home Assistant: maps and brand icons | Home Assistant itself, which the sealed network stops | Measured for the map, source for icons | Not needed. They stay empty |
| Music Assistant: placeholder for an item without a picture | `ui-avatars.com`, **with the name of the item** | Source | `img-src` |
| Music Assistant: covers that name a public address | The host in the address | Source | `img-src` |
| Music Assistant: `/api-docs/swagger` | `unpkg.com` | Measured | `script-src`, `style-src`. The page stays empty |
| Music Assistant: connecting by remote ID | `signaling.music-assistant.io`, STUN servers of Google and Cloudflare | Source | `connect-src`, `guard.js` |
| Music Assistant: QR scanner | `fastly.jsdelivr.net` | Source (built files) | `connect-src` |
| Both: links to manuals, forums, app stores and release notes; sign-in windows of cloud integrations | The linked host | Source | Sandbox, `frame-src`, `guard.js`. The local page names the host |
| Both: service workers and update notices | Only their own address. Home Assistant registers a worker only over HTTPS or on `localhost`, Music Assistant only for remote access | Source | The gateway refuses workers |

### What was measured

On 2026-12-24, on Windows with `chrome-headless-shell` 159.0.8154.6, an empty profile, no name resolution, and a stand-in as proxy that notes and refuses every request for another host. Nothing could leave the computer.

- **Stand-in pages** (`core/tests/test_homestack_browser.py`, repeatable): 35 ways to contact another host. All 35 reached the stand-in without the gateway. With it none did and no connection was opened, in frames of both services, with and without `guard.js`. Sign-in links between the two services, WebSockets, uploads, modules, workers, covers of the other service, sound and stored sign-ins worked.
- **The real web pages** of both versions behind the real gateway, with invented answers of the services: Home Assistant's sign-in, overview, a dashboard with map, player, picture, webpage, Cast and Markdown cards, settings, general settings, integrations and security page; Music Assistant's first account, sign-in, start page and library. All of them loaded and could be used as far as the invented answers went, both services signed in over their own API and WebSocket, and no connection to another host was opened. The local page listed exactly the hosts of the cards, `www.gstatic.com`, `unpkg.com` and, while the invented answers still made the page fail, `raw.githubusercontent.com`. Without the gateway the same dashboard asked for all of the cards' hosts and `www.gstatic.com`, and Music Assistant's `/api-docs/swagger` for `unpkg.com`. For the rest of Music Assistant, its first account, sign-in, start page and library, there was **no control**: that no request was seen there does not show that the gateway stopped one. The script for this run is not part of the repository. It ran before the gateway began to remove report addresses and to refuse other names; the stand-in pages were measured again afterwards.
- **Not measured:** the real services and containers, linking the two for real, playing music from Music Assistant in the browser, Firefox, Safari, Edge and other versions of Chromium. Nor what a browser's developer tools request by themselves: they can load the source maps that a script names, and whether the policies apply to that was not checked.

### What it does not cover

- **WebRTC through a detour.** `guard.js` takes WebRTC out of each page. A page that builds an empty frame and takes it from there gets it back; measured with a STUN server on loopback. Neither service does that. A card or integration from elsewhere could.
- **Hints to connect early.** `preconnect` and `dns-prefetch` in a page are not subject to a policy. Neither web page contains them. The test browser ignored them, so nothing is known about others.
- **Code of others.** The layers keep the two audited versions and ordinary cards local. They are not made to hold a card that wants to get out.
- **What the owner does with the browser itself,** such as copying a link to the address bar or opening it from the context menu.
- **The browser's own traffic:** updates, synchronisation, spelling and address suggestions, extensions.
- **Other programs of this computer.** They reach the two services without the local page, see [Limits](#limits).

### Verify it

1. `uv run python -m pebbo.homestack check` asks the three ports the way a browser would and compares the policies. `home_stack_browser` must be `ok`. This shows that the policies arrive, not that a browser follows them.
2. For a browser on this computer, open its developer tools on the network panel and use the local page. Requests to other hosts show up as blocked (`csp`) and in the list **Verhinderte Abrufe** ("Stopped requests"), once per host and page. Do it the first time with the computer offline, as in the [trial run](#trial-run-with-the-real-images). What you see holds for this browser in this version. The developer tools may fetch source maps by themselves, which was not checked, so stay offline while they are open.
3. The tests with a real browser run when `PEBBO_TEST_BROWSER` names a Chromium program, see [development](development.md#browser-tests-of-the-home-stack).

### When something fails

| What you see | What it means |
| --- | --- |
| `check` reports `home_stack_browser` | The gateway runs, but does not answer a browser as this version does or does not send its policies. Do not open the services in a browser. Run `install` again. If that does not help, the container still runs an earlier script, see [Limits](#limits) |
| `check` reports `home_stack_services` | A container is not running or not ready, which can be the gateway. The policies are not checked then |
| The local page does not load | The gateway is not running, and with it no other way to the services. `start` the stack |
| A frame is empty or says that a service does not answer | That service is not ready. Wait, then use **Zur Startseite des Dienstes** ("Back to its start page") |
| "Pebbo answers here only as" and an address | The browser or program used another name for this computer. Use the address that is shown |
| "This page came in a form Pebbo cannot check" | The service sent a page the gateway cannot read, so it is not shown |
| A picture or card stays empty and its host is in the list | It was to come from the internet. That is intended |
| A link does nothing and the page names its host | It leads to the internet. Open it yourself in another window if you want to |
| A cloud integration cannot be set up | Its sign-in is on the internet, which the sealed stack does not reach either |

## How the stack is sealed

1. **No route.** `homeassistant` and `music-assistant` have no network of their own. They join the network of `sandbox`, which is attached to a single Docker network marked `internal`: it has no gateway to the outside.
2. **No resolver.** `sandbox` runs with `dns: 127.0.0.1`. Docker's own resolver still answers the names of the stack's containers, but has nowhere to pass other names on to, so a name cannot leave through the computer's DNS either.
3. **Checked before anything starts.** `sandbox` runs `netcheck.py`, which asks the kernel for a route to four addresses reserved for documentation (RFC 5737 and RFC 3849) and reads Docker's resolver file. Asking for a route sends no packet. If a route or an outside resolver exists, `sandbox` exits, never becomes healthy, and Compose does not start the two services (`depends_on: service_healthy`).
4. **Checked again while it runs.** `sandbox` repeats the same check every 5 seconds and ends with an error at the first one that fails. See [When the seal is checked](#when-the-seal-is-checked) for what that does and does not achieve.
5. **Checked from outside, and stopped.** In `install`, `start`, `restart` and `restore`, and in every `check`, Pebbo asks Docker itself: the network must be `Internal`, `sandbox` must have passed its check and be attached to that network alone with the loopback resolver, both services must share exactly that container's network and have no proxy in their environment, no container may be privileged, only `gateway` may publish ports, and only on `127.0.0.1`. What Docker does not report counts as a fault. If any of this is not shown, both services are stopped, whether they were started a moment ago or ran before. That holds for every way these commands can fail once they work on the stack: a service that does not become ready, an image that is gone, a configuration with errors, a refused restart, a failed download or files that cannot be written.
6. **No proxy handed on.** Docker's client copies the proxy settings of its own configuration (`proxies` in `config.json`) into the environment of every container it creates, unless the service sets the variable itself (read in Compose 2.39.1, `pkg/compose/create.go`, and Docker CLI 28.3.2, `ParseProxyConfig`). Every service of the stack therefore sets `HTTP_PROXY`, `HTTPS_PROXY`, `NO_PROXY`, `FTP_PROXY` and `ALL_PROXY`, in both spellings, to nothing, and the two services' health checks ask their own port without any proxy.
7. **Local-only access.** `gateway` is the only container with published ports. It is the only one on a network with a way out, runs `gateway.py` as an unprivileged user on a read-only file system, and connects to nothing but the two services.
8. **Least privileges.** Every container drops all capabilities and forbids new privileges. Home Assistant gets back `CHOWN`, `DAC_OVERRIDE`, `FOWNER`, `SETGID` and `SETUID` for its init system, Music Assistant `CHOWN`, `DAC_OVERRIDE` and `FOWNER`, the snapshot tool `DAC_OVERRIDE`. Nothing is privileged, nothing uses the host's network, no device and no Docker socket is passed in.
9. **No silent download.** Every service has `pull_policy: never` and Pebbo starts with `--pull never`. Images are downloaded only by `install`, one explicit `docker pull` per pinned digest, from `ghcr.io` and `pkg-containers.githubusercontent.com`.

### When the seal is checked

A seal that held at the start can be lost later, for example when someone attaches `sandbox` to a second network by hand. This is what looks at it, when, and what follows. The last column says what stands behind each line today.

| When | Who checks | If the network is not shown to be sealed | Shown by |
| --- | --- | --- | --- |
| Every start of `sandbox` | `netcheck.py` inside | `sandbox` ends. Compose does not start the two services | Tests of the script with routes and resolver files the test supplies. On a real engine: trial run |
| Every 5 seconds while `sandbox` runs | `netcheck.py` inside | `sandbox` ends with an error. Docker starts it again, and it ends again as long as the fault remains | The same tests. **Not shown: what this does to the two services**, see below |
| Every 10 seconds | Docker's health check, the same script | After three failures Docker marks `sandbox` unhealthy. Docker stops nothing because of that | Read in the compose file |
| `install`, `start`, `restart`, `restore`, after the start and before every error they report about the stack | Pebbo, from outside | Both services are stopped with 30 seconds to end instead of their usual minutes, and the reason is reported. `restart` restarts nothing on such a network | Tests with a recorded Docker |
| Before and after `snapshot`, a failed update or a failed restore starts the services again | Pebbo, from outside | They are not started, or stopped again | Tests with a recorded Docker |
| `check`, which `pebbo doctor` will show | Pebbo, from outside | Changes nothing. Reports `home_stack_network` and `home_stack_access`, also while a service is not ready. If a service is not stopped, it says so and names `stop` as the next step | Tests with a recorded Docker |

What is and is not promised:

- **Between two of its own commands, nothing of Pebbo watches the stack.** Pebbo has no process that follows a running stack. Whether a fault is noticed in between rests on `sandbox` alone.
- **What the end of `sandbox` does to the two services is expected, not shown.** The shared network belongs to `sandbox`. When that container ends, Docker takes its network connections away, and containers that joined it keep running without any connection until they are restarted; `start` does that once the network is sealed again. This follows from how Docker shares a container's network, but no test here runs a real engine, so it is part of the [trial run](#trial-run-with-the-real-images). Until it is recorded, count on a seal lost while the stack runs being ended for certain only by Pebbo's next `install`, `start`, `restart` or `restore`.
- **Only the stack of this folder.** Containers that carry the same project name but belong to another folder are neither stopped nor changed: every command refuses and says so.
- **Up to the next check, a lost seal is open.** That is about 5 seconds plus the time the check takes inside the container, and until the next command when only Pebbo's outside check applies.
- **Only an ended container counts as stopped.** Docker's states `created`, `exited` and `dead` do. `running`, `restarting`, `paused`, `removing` and any state Pebbo does not know count as running. After a stop Pebbo asks Docker again, tries up to three times, and otherwise says that the services are not confirmed to be stopped and may still run with a way out. It says the same, without sending a stop, when it cannot confirm the engine any more, see [Only this computer's own Docker](#only-this-computers-own-docker).
- **No answer is not "nothing runs".** Pebbo finds the stack's containers by the marks Compose puts on them, not through `compose.yaml`, so a damaged or missing file hides nothing and `stop` still works. If Docker does not answer completely, Pebbo reports the state as unknown, and takes no snapshot and restores nothing. `check` then calls neither the network nor the access fine.
- **While a start is under way, only `sandbox` guards.** Pebbo's outside check comes when `docker compose up` has ended. That can take up to 15 minutes if a service does not become ready.
- **Who may use Docker on this computer can undo all of it.** The stack defends against services that call out, not against an account with access to Docker.

### Only this computer's own Docker

Pebbo uses Docker through the `docker` program, and an owner's settings can point that program at an engine on another computer. The home stack must never be planned, started or asked about there.

- **Decided before any command.** From the environment and the client's files alone, Pebbo works out which engine the settings select, in Docker's own order: `DOCKER_HOST`, then `DOCKER_CONTEXT`, then the current context in the client's `config.json` (in `DOCKER_CONFIG` or `~/.docker`), then the default.
- **Only a local socket or pipe.** Accepted are a Unix socket path (`unix:///...`) on Linux and macOS and a named pipe of this computer (`npipe:////./pipe/<name>`) on Windows. Everything else is refused with an explanation: TCP, also to `127.0.0.1`, which may be a tunnel; SSH; a pipe on another computer; a context or configuration that cannot be read. Nothing falls back to another engine.
- **Named on every command.** Each Docker command carries the accepted engine as `--host`, and `DOCKER_HOST`, `DOCKER_CONTEXT` and Docker's TLS variables are not passed on to it. A setting that changes in between cannot redirect a command.
- **A recent engine.** Before installing or starting services, Pebbo requires Docker Engine 28.3.3 or newer. Earlier engines could let other computers on the same network reach a port published on `127.0.0.1`: corrected in 28.0.0, and in 28.3.3 for hosts that reload firewalld. `stop` and `status` still work on the recorded engine even if its version is too old.
- **The same engine.** Pebbo records the project, local address and daemon ID on installation. A different local engine could report an empty project while the original services still write to the same folder. Pebbo refuses a different address before calling Docker. It checks the ID with `docker info --format '{{.ID}}'` before issuing a permit, before and after running Compose, pulling an image, stopping containers or executing a command in one, and after queries such as listing and inspecting containers. A different ID ends the operation at once: that engine gets no further command, not even a stop. An engine that gives no usable ID is asked for it up to three more times, two seconds apart. Asking changes nothing, and no other command is sent meanwhile or repeated. If the original ID comes back, the command goes on, including the check from outside and the stop of services that are not shown to be sealed. If it does not, the command ends, sends nothing more, and says that the services are not confirmed to be stopped and may still run with a way out. A first installation that could not read the ID has started nothing, and says only that.

**Keep the daemon behind the socket or pipe stable throughout the command and until any helper ends.** The ID check and the Docker or Compose command use separate connections. The latter receives an address, with no condition on the expected ID. A replacement daemon at that address could already have accepted a command before Pebbo detects the change. A switch back between checks can go undetected. After a suspected switch, keep the data, recovery folders and permits in place. Check both engines for running services and helpers before retrying on the original engine. Do not assume that the last command had no effect.

**What a command leaves behind when it cannot confirm the engine.** Pebbo stops, starts and checks nothing on an engine it cannot confirm, so the state is whatever the last accepted command made of it:

- **After `install`, `start`, `restart` or the start at the end of a `restore`:** the services may have been started and run without the check from outside. Only `sandbox` guards them until the next command. Stop them in Docker yourself, or run `stop` once Docker answers as the original engine.
- **After the snapshot or restore container:** Pebbo stopped the services before and starts nothing again, so they stay stopped until you run `start`. The message still calls that unconfirmed, because Pebbo cannot ask the engine. The container may still be writing: wait until Docker shows that it has ended, and leave the data, the recovery folders and the permits in place. The next command checks them under the lock.
- **After the restart that follows a snapshot:** the snapshot exists and the message names it. Whether the services run again is not confirmed.

In each case run `check` once Docker answers, and only then `start` or `stop`.

`plan` runs no Docker commands. It can compare the configured address with the recorded address, but only a live check can compare daemon IDs.

## Files

Everything lives in `<data directory>/home-stack/`, in plain folders:

| Path | Content | Owner |
| --- | --- | --- |
| `compose.yaml`, `tools/` | The compose project, Pebbo's three scripts and the files of the local page | Pebbo. Rewritten when they differ from this version |
| `homeassistant/` | Home Assistant's configuration and data | The owner, from the first start on |
| `music-assistant/` | Music Assistant's data | The owner |
| `backups/` | Snapshots | The owner |
| `replaced/<time>/` | Files and data that an update or a restore replaced | The owner. Delete what is no longer needed |
| `secrets/` | Pebbo's access token, the name of that token and the first sign-in | The owner. Never in a snapshot |
| `.pebbo-project` | The original Compose project name. A different project would hide containers already using this data | Pebbo. Leave it alone |
| `.pebbo-engine` | The original local address, project and engine ID. Pebbo compares these with the selected engine and never connects to an address from the file | Pebbo. Leave it alone |
| `.helper-<name>` | The permit of a snapshot or restore that is at work or was interrupted, see [One command at a time](#one-command-at-a-time). While its container works, there is a folder `.helper-<name>.taken` as well | Pebbo. Leave it alone |

Next to the folder lies `home-stack.lock`, the lock of this home stack. It stays there when nothing runs, and it does no harm. Do not delete it while a command works. Pebbo refuses a link, a file with several names or a file with unrelated contents. It recognises permits by their full name and contents. Other files such as `.helper-notes` stay untouched.

Pebbo writes and flushes each project record, engine record and helper permit in a private temporary file before renaming it into place. A killed writer can leave a `.pebbo-pending-*` file. Pebbo ignores that file and a retry writes its own. That also holds when a first installation stopped more than once: with such a file left and only one of the two service folders created, `install` goes on. Pebbo never removes the file. A folder of that name, or any other entry, is not ignored. An empty or damaged final record is different. Pebbo cannot establish who wrote it and leaves it in place.

The compose file is written from code with every value in place, so nothing is resolved from the environment when the stack starts. [deploy/home-stack](../deploy/home-stack/README.md) holds the rendering of the default settings for review.

Pebbo deletes nothing. It never runs `docker compose down`, removes no volume, image or container, and keeps the previous version of everything it replaces.

**Replacing Pebbo's files.** Each new file is first written completely next to the one in use. Only then is the earlier version copied to `replaced/<time>/` and the new one put in its place in one step, the compose file last. A file in use is never missing or half written, also when the disk fills up on the way.

**Access rights.** The stack's folder and `secrets/`, `backups/` and `replaced/` are created for the owner's account only (mode 0700), every file in `secrets/` and every snapshot with mode 0600. `install` closes these folders again if they were opened, and `check` reports `home_stack_privacy` when another account could enter one. The containers are not affected, because Docker mounts each folder and file by itself. For that, `tools/browser` and the files in it, which hold nothing private, are readable for every account (modes 0755 and 0644) whatever the umask is. The closed folder above keeps other accounts of the computer out.

- With Docker Engine on Linux, what a container writes belongs to root: Home Assistant's data, the snapshots and what a restore moved aside. Copying a snapshot elsewhere needs `sudo`.
- On Windows Pebbo changes no access rights and skips the check. The folder has the rights of the data directory, so keep the data directory inside your own user profile.

A snapshot contains Home Assistant's accounts with their password hashes and the keys behind its access tokens, and the sign-ins Music Assistant stores. Treat a snapshot like a password.

## Install and run

Requirements: Docker Engine 28.3.3 or newer with Docker Compose 2.20 or newer, on this computer and already running. Pebbo neither installs nor starts Docker.

**Not available (decision 202).** `install`, `start`, `restart` and `restore` do nothing: they say so in English and German and end with exit code 3, before Docker is asked or a file is touched. `plan` says the same. No option or variable changes that. For a stack somebody installed earlier, these work in `core/`:

```text
uv run python -m pebbo.homestack check      # findings, read-only; --json for a program
uv run python -m pebbo.homestack status
uv run python -m pebbo.homestack stop       # containers, data and images stay
uv run python -m pebbo.homestack snapshot   # only of a stopped stack
uv run python -m pebbo.homestack snapshots
```

A snapshot of a running stack is refused before anything changes, because Pebbo would have to stop the services for it and may not start them again. `stop` cannot be undone with this version of Pebbo either, so stop a stack only if you want it to stay off. `check` names only steps that are available. For a fault that only a start, a restore or a new setup could repair it says so and leaves the data alone.

The rest of this page describes what the home stack does once it is released (`pebbo.homestack.stack.ClosedStack`, where every command that changes a stack is refused). The tests open it and run it with stand-ins.

`--data-dir` chooses another data directory, `--port` another port for Home Assistant, `--page-port` another one for the local page, `--timezone` and `--language` the region of a new Home Assistant. No command prints a password or a token.

`plan` reads the stack's files and Docker's client settings, and asks the stack on this computer's loopback address whether it answers and still accepts Pebbo's token. It runs no Docker command. For a data directory inside an existing home stack it names that as the only step, as `install` refuses it. Like every request of Pebbo to the stack, these use no proxy and follow no redirect: a redirect counts as no answer, and the token is not sent anywhere else. Because it does not ask the engine which images it has, it names a download whenever one is possible, with the words "unless Docker has it already".

Everything that changes the stack waits for its turn, see [One command at a time](#one-command-at-a-time).

`install` is safe to repeat. It completes what is missing, keeps data and changes, and returns the same connection. If a first installation stopped between creating the two service folders, rerun `install`. Pebbo checks the project and engine records, requires the first service folder and all three private folders to be empty, and checks that there are no other entries or project containers. It never fills that gap during a restore.

Installation proceeds in this order and stops at the first step that fails.

1. Docker: an engine on this computer, running, with the versions above. Then that no snapshot or restore is at work on the data and none was left unfinished, see [Restart, update and recovery](#restart-update-and-recovery). Then each of the ports 8123, 8095 and 8124, or those chosen instead, that Docker does not hold open for the stack's own gateway at that moment. An update from a version without the local page therefore finds a port 8124 in use before it changes anything.
2. Download the pinned images Docker does not have. Up to here nothing but the lock file is written, and nothing is stopped or started, so a failed download leaves a running stack exactly as it is. Afterwards Pebbo looks once more for a snapshot or restore at work.
3. For an update only: a snapshot, see [Restart, update and recovery](#restart-update-and-recovery).
4. Write Pebbo's files and start the stack.
5. Ask Docker whether the stack is sealed, and stop the two services if that is not shown.
6. Prepare Home Assistant.

### What install does in Home Assistant

A new Home Assistant normally asks its first questions in the browser. Pebbo answers them through Home Assistant's own local API. Every request goes to `127.0.0.1` and the stack's port, uses no proxy, whatever the environment names, and follows no redirect: a password or token is sent to that address and to no other. Pebbo:

1. checks that the first run is the one its files prepare: exactly the steps `user`, `core_config`, `analytics` and `integration`, with `core_config` (location) and `analytics` already done. If Home Assistant reports anything else, Pebbo creates no account and says so, because going on would lead to the steps that call out,
2. creates the first account, `owner`, with a random password, written to `secrets/home-assistant-first-login.txt` before the account exists,
3. finishes the first run, makes sure Home Assistant reports it as finished, and sets the time zone and language,
4. creates a long-lived access token for itself, stored in `secrets/home-assistant-token`, and ends the short session it used,
5. adds the **Model Context Protocol Server** integration.

The location and analytics steps never run, so Home Assistant adds no weather service, radio directory or cloud voice and never asks to send statistics.

**Pebbo's token.** The token is named `Pebbo` followed by eight random characters, for example `Pebbo 3f9a1c07`. The name is made once per stack and kept in `secrets/home-assistant-token-name`. Home Assistant allows a token name only once per account. When Pebbo needs a new token, because the file is gone or the token was revoked, it signs in with the first password, removes the token with exactly its own name if Home Assistant still has it, and creates the new one under the same name. It never removes or changes a token with another name: not one called `Pebbo`, not the one of another instance, not one of the owner's. If the name file is lost as well, Pebbo chooses a new name and the earlier token stays in Home Assistant until the owner removes it.

### First sign-in

**Do these steps, and those for [Music Assistant](#music-assistant-and-media-players), without a network connection** until steps 16 to 18 of the [trial run](#trial-run-with-the-real-images) are recorded for the browser you use: cable unplugged and Wi-Fi off. `127.0.0.1` keeps working. The policies were measured in one headless Chromium only, not in Firefox, Safari or Edge, and not with the real containers or a real link between the two services. Do not sign in to a music service or another provider to try it out.

`install` says the same before it names the address, and so does the file with the first sign-in.

1. Make sure that `check` reports `home_stack_browser` as `ok`, then open [the local page](#the-local-page-in-the-browser) `http://127.0.0.1:8124` in a browser on the same computer.
2. Sign in with the name and password from `secrets/home-assistant-first-login.txt`.
3. Change the password under your profile > **Security**, then delete the file. Pebbo does not need it again.
4. Set the country under **Settings > System > General**. Pebbo leaves it open.
5. Choose which devices Pebbo may use, as in [smart home and music](smart-home.md#2-choose-which-devices-pebbo-may-use).

Pebbo's token belongs to this account and can be revoked on its own under profile > **Security**. If Pebbo loses its token and the first password no longer works, `install` leaves the account alone and asks for a token you create yourself.

## Connecting Pebbo

Pebbo cannot be connected to this Home Assistant yet: it answers over `http://127.0.0.1:8123` only, and Pebbo sends an access token over HTTPS only, also on the same computer (decision 198). `pebbo setup` refuses such a connection before it installs anything, and the control centre stores no token for it. Until the home stack offers HTTPS, connect a Home Assistant of your own, see [smart home and music](smart-home.md#use-https).

`/api/mcp/assist` offers only the devices exposed to Assist. Do not give Pebbo `/api/mcp`, which reaches every entity. For the entry named as the home's Home Assistant Pebbo refuses that address.

## Music Assistant and media players

These steps are done on [the local page](#the-local-page-in-the-browser) and are not automated. Until the trial run is recorded, do them without a network connection, as described under [First sign-in](#first-sign-in).

1. Choose **Music Assistant** on `http://127.0.0.1:8124` and create Music Assistant's own first account. Do this right after `install`: until that account exists, every program and account on this computer that opens the address can create it.
2. In Home Assistant open **Settings > Devices & services > Add integration**, choose **Music Assistant** and enter `http://127.0.0.1:8095`. Home Assistant sends the browser to Music Assistant to confirm: the local page switches there and back by itself. Home Assistant receives its own access token.
3. Every Music Assistant player becomes a media player in Home Assistant. Expose the ones Pebbo may use to Assist, then choose **Neu verbinden** for Home Assistant in Pebbo's control centre.

Both services share one network, so `http://127.0.0.1:8095` means the same Music Assistant in the browser and inside Home Assistant. That is why this port is fixed.

In the sealed stack Music Assistant finds no speakers and reaches no music service, see [Limits](#limits).

## One command at a time

`install`, `start`, `stop`, `restart`, `snapshot` and `restore` take a lock first, whether they come from the command line or from a program that uses `HomeStack`. A second one waits up to 30 seconds. Then it ends with an error that names the command at work and since when, and has done nothing. Another installation, with its own data directory and project name, has its own lock and is not affected.

`render` takes the same lock without waiting and refuses a managed directory, even in the middle of a restore. Neither `render` nor a lifecycle command may create a directory or a second lock inside another installation. This includes a `--data-dir` below a service folder that a restore has temporarily moved away. Use an empty directory or the review copy in `deploy/home-stack` for rendering.

**Across processes.** The operating system holds the lock, on Linux and macOS through `flock`, on Windows by letting only one program open the file for writing. It ends by itself with the last program that has it, so a command that was killed leaves nothing to clean up. The `docker` programs a command starts hold it too. If Pebbo is ended while `docker compose up` still works, the next command waits for that one as well.

**The container of a snapshot or restore** belongs to Docker's engine, not to the command. It can go on after the command gave up or was ended, and it can even begin afterwards. Therefore it does nothing without a permit, a file the command writes for it. Before Pebbo starts a service, it

1. takes back every permit that was not used. Either the container took its permit first, or it finds none and ends without touching the data. Both cannot happen,
2. asks Docker for the containers of the permits that were used, and refuses while one has not ended or while Docker does not answer. If the permit names another Docker engine or project than the one set now, Pebbo refuses too, because it would not see the container there.

An earlier version's `tools/snapshot.py` knows no permits. Pebbo replaces it before the next snapshot or restore and keeps the old one in `replaced/<time>-tool/`.

**Reading does not queue behind a writer.** `plan` stops at a busy command, an outstanding permit or an unfinished restore. `status` lists a running snapshot or restore container as `snapshot`, even if its client is gone. If a permit remains and the container is not visible, `status` reports uncertainty. If a restore left a `.restore-*` folder and no container works on the data, `status` says that instead of listing services that are merely stopped. In a data directory whose `home-stack/` folder holds nothing of a stack, `status` prints nothing, runs no Docker command and creates no file. Whatever is left of a stack is not that case: a folder of a service, `compose.yaml`, sign-ins, snapshots, a recovery folder or a permit. Then `status` asks Docker, or says why it cannot, such as a missing record of the project or of the engine.

**A folder that is gone looks like no stack.** If `home-stack/` was deleted or moved, or is on a disk that is not connected, `status` and `check` read the folder only and see no stack, even while its containers still run in Docker, and `start`, `stop`, `restart` and `snapshot` say that none is installed. `install` asks Docker first: while Docker still has containers that belong to this folder, it refuses and writes nothing, so a new, empty stack never takes the place of one whose data is elsewhere. Connect the disk or put the folder back. If it is gone for good, remove the containers in Docker. `check` reports current or interrupted work as `home_stack_work`. The file system and Docker can change between observations. Only a command holding the lock can reclaim an unused permit and check that the data is at rest. Never move a recovery folder on the strength of a read-only check.

**`stop` waits its turn as well.** To stop the services at once while another command works, end that command first (Ctrl+C), or stop the containers in Docker.

What this does not cover:

- Whoever uses Docker directly, or the buttons of Docker Desktop, goes past the lock.
- Programs in Windows and in WSL do not see each other's lock. Use one of the two for a data directory. The same goes for a data directory on a network drive that is used from two computers.
- On Windows only the `docker` program itself holds the lock, not the programs it starts. If somebody ends exactly that program, Compose can still finish a start that nobody waits for.
- Two data directories with the same project name have two locks. The second one refuses as soon as Docker lists containers of the first, but not if both are installed for the first time in the same moment.

## Restart, update and recovery

| Situation | What to do |
| --- | --- |
| The computer or Docker restarted | `start`. Docker brings containers back by itself where it can; `start` completes the rest and reconnects a service that still holds on to a network that is gone |
| Home Assistant does not come up after a change to `configuration.yaml` | `restart` checks the configuration first and names the problem. Correct the file, or `restore` a snapshot |
| `check` reports `home_stack_network` or `home_stack_access` | The stack is not shown to be sealed. If the message says that the services run, `stop` the stack first. Then remove the cause, for example a network that was attached to `sandbox` by hand, and run `install` again; it rewrites Pebbo's files and leaves the two services stopped while the fault remains |
| A command says that another one is at work | Wait for it. Its Docker client or helper can outlive it. Use `status` and `check` to see what Pebbo can confirm |
| `check` reports `home_stack_work` | A command is at work, or a snapshot or restore was interrupted. Follow what it says, and leave the folder alone until then |
| A message says that an earlier snapshot or restore ran in another Docker engine | Return to the original engine and project. Leave the permit in place and retry the interrupted command there |
| `check` reports `home_stack_data` | Wait for any helper to finish. Use `restore` with a known good snapshot. The command checks again while holding the lock |
| `start` says an image is not on this computer any more | Someone removed it in Docker. `start` never downloads; `install` downloads what is missing |
| `check` reports `home_stack_files` | A file of Pebbo's was changed. `install` writes it again and keeps the changed one in `replaced/` |
| `check` reports `home_stack_privacy` | Another account can enter a folder with sign-ins or snapshots. `install` closes it again |
| `check` reports `home_stack_docker` | Docker is not running, does not answer, does not let this account use it, is older than required, or is set to an engine on another computer. The message says which. Pebbo then does not know whether the stack runs. With an engine that is too old, `stop` the stack first, which still works for a stack with its engine record, then install a newer one. Without `.pebbo-engine`, `stop` refuses as every other command does, and `check` says so: stop the two services in Docker yourself |
| `check` says that Docker did not say which containers run | Nothing is known about the stack until Docker answers. Commands that would change something refuse |
| Docker has containers of another folder under the project name | A second data directory, or one that was moved. Use the other one, or remove the left-over containers in Docker; they hold no data |
| The project name differs or cannot be read | Use the original project. Older installations without `.pebbo-project` need the original `compose.yaml` to identify it. If both are missing or unreadable, keep the services stopped in Docker and recover the original files first |
| The selected engine differs or its ID cannot be confirmed | Return to the original local engine and context. Check access to Docker. Keep the installation records and any permit intact. If the message adds that the services are not confirmed to be stopped, see [Only this computer's own Docker](#only-this-computers-own-docker) for what the command left behind |
| Docker reports a new ID for good, for example after it was installed again or reset | No command works on this folder any more, and Pebbo takes nothing over by itself: it cannot tell a new Docker from a second one beside the original. If the original engine still exists, return to it. If it is gone, look in the new Docker for containers of the project and stop the two services there if they run. Keep the folder with its data, snapshots, records and permits as it is. Moving a stack to another engine is not part of this version |
| A message says that a snapshot or restore permit cannot be read | First check that this account may read the stack's folder. If the `.helper-<name>` file itself is damaged, Pebbo cannot tell whose it is and never removes it. Make sure that `status` names no command at work and that Docker on the original engine lists no `snapshot` container of the project, in any state. Only then move the file out of the stack's folder, together with a folder `.helper-<name>.taken` if there is one, without deleting them, and run `check`. A container that had not begun cannot begin without its permit, and one that still works is seen in Docker by the next command, which refuses |
| A stack from an earlier version of Pebbo has no `.pebbo-engine` | Only `install` records the engine, and only while both service containers run on it under the same project and folder, with no outstanding helper or permit. Stopped containers are not enough, because an engine the stack once ran on keeps them too. **The stack runs:** run `install`. **The earlier version stopped it:** this version starts nothing, takes nothing over and asks for no snapshot. Set Docker to the engine the stack always ran on, with the same context or `DOCKER_HOST` as before, and make sure that the stack runs nowhere else. Then, from a checkout of the earlier version and with the same data directory, run `uv run python -m pebbo.homestack start` and wait until its `status` shows both services running. Return to this version and run `install`: it records the engine and the project and keeps the data and the sign-in. If the pinned images changed, it takes its snapshot before the update as usual. Do not start the containers by hand in Docker and do not write `.pebbo-engine` yourself, because neither shows where the stack belongs. Best is to leave the stack running, or to start it, before Pebbo is updated. If the earlier version or the original engine is not at hand, keep the stack stopped. There is no automatic takeover |
| `compose.yaml` is damaged or gone | With both installation records intact on the original engine, `check` and `stop` still work even if a restore moved `homeassistant/` away. During an unfinished restore, `install` can repair the file only if each service's own image matches its pin. A helper's image cannot establish the Home Assistant version. If no image entries remain, Pebbo checks the two original service containers. If versions are unknown or differ, or the project name differs, recover the original compose file first. Finish the restore on those versions before running an update |
| Something went wrong after a change | `snapshots`, then `restore <name>`. The current data moves to `replaced/<time>/` first |
| Pebbo's token was revoked or its file is gone | `plan` names it and `install` signs in with the first password and replaces the token, or asks for a token of yours |
| A new version of Pebbo pins newer images | `install` downloads them first. Then it takes a snapshot named `<time>-before-update` while both services are stopped, and starts the new versions. Home Assistant upgrades its own data on start; to go back, install the earlier Pebbo and `restore` that snapshot |

What a failure leaves behind:

- **A download fails:** nothing was changed. A stack that ran keeps running with the versions it had.
- **A service does not end before a snapshot, an update or a restore,** or Docker does not confirm it: the data is not touched. What was stopped starts again only if the stack is sealed, the helper is known to have ended and both service folders are in place with no unfinished restore.
- **The snapshot before an update fails.** The services keep their previous versions. Pebbo tries to resume those it stopped once the helper is known to have ended and the network is sealed. A newer `tools/snapshot.py` installed before the attempt stays in place so the next attempt also requires a permit. The earlier script is in `replaced/<time>-tool/tools/`.
- **The services do not run again** after a snapshot, a failed update or a failed restore: Pebbo waits up to about five minutes and then says so as an error. If the snapshot itself was made, the message names it.
- **The command for a snapshot or restore ended, but its container still works:** the services stay stopped, and nothing starts until that container has ended. `start`, `restart` and `install` refuse and say so; `restart` looks once more right before it restarts anything. A container that had not begun by then finds no permit and does nothing. `install` refuses before it downloads or writes anything: a restore moves the two data folders away for a moment, and a folder created in their place would be in its way.
- **The new versions do not come up:** `install` names the service that is not ready and changes nothing further. The snapshot and the previous `compose.yaml` in `replaced/<time>/` are there; going back is the manual step named in the table.
- **A write fails after the snapshot.** Pebbo keeps the previous version of each file it replaces. Files already replaced can remain updated. Pebbo attempts to resume the stopped services and reports the failure.
- **The stack is not shown to be sealed after a start:** both services are stopped, see [When the seal is checked](#when-the-seal-is-checked).
- **A restore fails.** Pebbo checks the archive and the unpacked folders before moving any data. It refuses archives with only one service or with files or links in place of either folder. If putting the folders in place fails halfway, Pebbo tries to put back what it moved. An earlier unfinished restore still blocks a restart even when this attempt changed nothing. If the unpacked copy cannot be deleted, the message names it.
- **A file is in use during a restore:** on a disk of Windows a folder cannot be moved while another program, such as a virus scanner, has a file in it open. The restore waits up to ten seconds for all moves together, and up to ten more to put everything back if that was not enough. After that it fails as described here. Nothing is copied or forced. Finishing a snapshot waits up to ten seconds in the same way, and each step that writes files of the stack up to four seconds. Several such steps can follow each other. Another command waits up to thirty seconds for the first one to finish and then refuses.
- **A restore cannot put the data back or its outcome is uncertain.** Both services **stay stopped**. Keep the archives, `replaced/<time>/` and `.restore-<time>` in place. Wait for any helper to finish and use `restore` with a known good snapshot of both services on the original engine. Pebbo checks both folders on disk before moving earlier recovery folders into `replaced/<time>/`. It removes the new recovery marker last and checks the pair again before starting the services.
- **Either service folder is missing or a `.restore-<time>` folder remains.** Even two folders that look complete may come from different points in time. `check` reports `home_stack_data`. Pebbo refuses to start or restart services, create snapshots or update the stack. During an unfinished restore, `install` can repair Pebbo's own files at the same image versions and leaves the data folders alone.

A snapshot is a `tar.gz` of `homeassistant/` and `music-assistant/` without Music Assistant's cache, taken while both services are stopped, in a container without any network. Snapshots are never overwritten and never contain `secrets/`. A snapshot is named after the second in which its command began, so a second one with the same label in that second is refused, with the data and the first one as they were. See [Files](#files) for what they contain. `snapshots` lists archive names without opening the files. Complete snapshots from earlier versions still work. A listed archive that contains only one service cannot be restored.

`stop` keeps everything. To remove the stack for good, stop it and delete its folder and containers yourself; Pebbo has no command for that.

## How setup uses it

Setup does not use it yet: `managed_home_stack()` returns none. `pebbo.homestack.HomeStack` has the shape `pebbo setup` and `pebbo doctor` expect of a managed home stack. Until the release its `install`, `start`, `restart` and `restore` raise `NotReleased`, and the table says what they do afterwards:

| Member | Meaning |
| --- | --- |
| `url` | The MCP address, known before anything is installed |
| `plan(data_dir) -> list[str]` | A blocking condition, or one sentence per step, with every possible download, its size and its hosts. Changes nothing, runs no Docker command and contacts no other computer: it reads files and asks the stack on the loopback address. Empty when nothing is left to do |
| `install(data_dir) -> Connection` | Installs or completes, and returns `url` and `token`. Repeatable. Raises `HomeStackError` with a message that is safe to show |
| `check(data_dir) -> list[Check]` | Findings with `id`, `status` (`ok`, `warning`, `error`, `skipped`), `message` and `fix`. Read-only. Empty when no stack is installed |

`Connection`, `Check` and `HomeStackError` carry the same fields as setup's own types but are classes of their own. Connecting the two is a small adapter that comes with the wiring into `pebbo setup`: it maps the three types, passes the instance's time zone and language on, leaves naming the entry as the home's Home Assistant to setup's own `connect`, and takes care of starting the stack after the computer restarts. `start`, `stop`, `restart`, `status`, `snapshot`, `snapshots` and `restore` take the same `data_dir`. Those that change something block while they wait for their turn, `HomeStack(patience=...)` says for how long. `at_work(data_dir)` only reports the lock holder. `status(data_dir)` includes a running helper and raises `HomeStackError` if a permit is outstanding but no active helper is visible. A second instance on the same computer needs its own `Settings(port=..., project=...)`; Music Assistant's fixed port allows one home stack per computer for now.

Messages never contain a password or a token, and `Connection` hides the token in its text form. A refusal of a remote engine names the kind of setting, never the address or the name of the context.

## Tests

`core/tests/test_homestack_files.py` and `core/tests/test_homestack.py` run with the network guard and never start a container or a Docker command. They work with stand-ins: a recorded Docker that answers the command lines, a Home Assistant on `127.0.0.1` that speaks the HTTP and WebSocket paths setup uses, and temporary folders.

**What they show**

- the compose project: pinned digests, loopback-only ports, the internal network, capabilities, no download on start, and that the YAML Pebbo writes reads back as the same data,
- the container scripts on loopback and temporary folders: the isolation verdicts, a probe that ends when the network it holds gets a route or another resolver, snapshots and restores, including archives that reach outside or end early, a restore that fails halfway and one that cannot be undone, files that are in use for a moment or for good at every step of a restore and of undoing it,
- writing the stack's files: a write that fails for any file, and a swap that fails in the middle, leave every file present and complete,
- the choice of engine: every form of `DOCKER_HOST`, `DOCKER_CONTEXT` and client configuration that is accepted or refused, that every command line carries `--host`, that a command inherits no setting for another engine, and that with a remote engine set not a single Docker command runs,
- a second local engine, a changed ID at the same address during Compose or a failed query, an ID that is unreadable once, for good or until another daemon answers, after a start, a stop and the snapshot container, old containers left behind, `status` in a folder that never held a stack, with what is left of one, after a first installation that stopped early and with an interrupted restore that Docker does not answer for, a damaged permit, a stack that the previous version stopped and then started, an engine that is too old and not recorded, a stack folder that is gone while Docker has its containers, a restore that left no permit, a first installation that stopped twice, an interrupted write of each marker, an interrupted first installation, conflicting service and helper versions, an attempted nested installation during a restore, and `check` and `stop` with both `compose.yaml` and the Home Assistant folder missing,
- the lifecycle of `ClosedStack`, opened by a class of the tests (`opened_stack.py`): plan without any Docker command, install, repeat, an engine that is too old, a first run that is not the prepared one, an interrupted install, a lost or revoked token next to tokens with similar names, an unsealed network, a seal that is lost while the stack runs (stopped by `start`, `install` and `restart`, reported by `check`), the same faults together with a service that is not ready, an image that is gone, a configuration with errors, a refused restart, a failed download and files that cannot be written, services that are restarting, paused or in an unknown state, services that cannot be stopped, a Docker that does not answer at the start, after a stop or after a start, a damaged or missing `compose.yaml`, containers of another folder, a snapshot tool that is still at work before `install`, `start`, `restart`, `snapshot` and `restore`, alone and on an open stack, `install` after every single step of a restore that swaps the folders and of one that puts them back, `install` with an unfinished restore, with a damaged `compose.yaml` and before an update, services that do not run again after a snapshot, an image that is gone, a proxy setting handed on by Docker, an update with a failing download, a failing snapshot or files that cannot be written, a restore that may have left half the data, stop, start, restart, snapshot, restore and the command line,
- Home Assistant's local API: against a listener on loopback that answers every request with a redirect to a second one, no request arrives at the second, for every call Pebbo makes and for `plan` with a stored token; and proxy variables in the environment are ignored,
- the gateway (`test_homestack_gateway.py`): the exact policies on every kind of answer, the way to the local page, WebSockets and uploads, and that it refuses redirects to other addresses, service workers, pages it cannot read, addresses instead of paths and requests with an unclear length,
- what a browser does with that (`test_homestack_browser.py`), only where one is named, see [What was measured](#what-was-measured),
- access rights of folders, sign-ins and snapshots, on systems with POSIX rights. These tests are skipped on Windows,
- commands that overlap (`test_homestack_lock.py`), each in a process of its own through the same opened class, with programs of their own in place of `docker` and of the snapshot container (`home_engine.py`): that they take turns, that an unrelated installation goes on, that a command which waited too long does nothing, that a killed command's Docker command keeps the others out, that nothing starts while the container of a killed command or of one that gave up still works, also in the middle of swapping the folders, that a container which begins too late changes nothing, that a snapshot which is refused because its name is taken leaves nothing behind that keeps the next command out, also when its command was killed, and that a change of project, a concurrent `render` or a stale diagnosis cannot bypass recovery. The time in names comes from a clock of the stand-in that is a second later for each command, because the stand-ins finish several snapshots within one second of a fast computer's clock. A wait that runs out shows the end of the stand-in's log, the answers of the snapshot containers, the containers, the permits and the folder. Link tests require permission to create the respective kind of link.

**What they cannot show**

- that the real containers start with the reduced capabilities, and that Music Assistant's health check finds `python` and `/info` in its image,
- that the network is sealed on a real engine. The route probe is tested with routes that the test supplies and against the loopback address; only the trial run proves it inside the sealed network,
- that Docker reports a shared network in the form Pebbo compares (`container:<id>`),
- that the two services lose their network when `sandbox` ends, and how fast Docker stops them when Pebbo asks,
- that `docker stop` ends a restarting or paused container, and that Compose notes the project's folder on each container in the form Pebbo compares. Both were read in the sources (Docker Engine 28.3.3, Compose 2.39.1), not run,
- that a real container takes a permit the way the stand-in does. The tests create and remove the files on one computer's own file system, not through a folder that Docker Desktop shares into its virtual machine,
- that Compose leaves the empty proxy variables in place. That was read in its source, not run,
- that Home Assistant accepts the prepared first run and adds its MCP server with the empty form Pebbo sends. The stand-in follows the audited source of Home Assistant 2026.12.2, including its refusal of a second token with the same name, but it is not Home Assistant,
- that a pin is old enough at any later time. That test compares the dates recorded at the audit,
- that a browser other than the measured one follows the policies, and how the two real services behave behind the gateway, see [What was measured](#what-was-measured).

## Trial run with the real images

Not done yet, and not possible with the commands as they are: `install` and `restart` are refused until a change that replaces decision 202 releases them. It needs Docker Engine 28.3.3 or newer, already running, about 1.5 GB of downloads and nothing else on the ports 8123, 8095 and 8124. Use an empty data directory and synthetic names only. No real devices, accounts or music services.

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
8. from another computer on the same network, that none of the three ports answers,
9. from inside `sandbox`, whether a test listener of the computer on every address answers on the address of the stack's own network,
10. with a Docker client configuration in a temporary `DOCKER_CONFIG` folder that names a proxy at a documentation address: that `docker inspect` shows the proxy variables of all four containers empty and that every check is still `ok`,
11. that `check` finds the containers as its own, in particular on Windows and with a data directory behind a link; and that `stop` ends a service that was paused (`docker pause`) and one that keeps restarting,
12. that a `snapshot` whose command and `docker` program are ended while the container works keeps `start` from starting anything until the container has ended, and that `start` works afterwards. On Docker Desktop too, where the folder is shared.

Then, **with the computer offline** (cable unplugged, Wi-Fi off), the loss of the seal while the stack runs. Attach `sandbox` to Docker's default network by hand (`docker network connect bridge <container of sandbox>`) and record:

13. how long it takes until `sandbox` ends, and whether the two services then have no network connection left: neither port answers on `127.0.0.1`,
14. what `check` reports, and that `start` stops both services and names the route,
15. after `docker network disconnect bridge <container of sandbox>`, that `start` brings the stack back and every check is `ok`.

Then the browser steps, also **with the computer offline**, on [the local page](#the-local-page-in-the-browser):

16. that signing in works with the first password, and that linking Music Assistant in Home Assistant works with `http://127.0.0.1:8095` and the local page switches there and back,
17. the requests to other hosts that the network panel shows, for each page that was opened: each one has to be blocked by a policy, not failed for want of a network, and has to be in the local page's list,
18. that music plays in the browser with Music Assistant's own web player.

Record the name and the exact version of the browser with these steps. The result holds for that browser in that version only. Whoever uses another one repeats them.

## Limits

Not started and not measured yet:

- **The real start.** See the trial run and "What they cannot show" above. If Docker behaved differently from its documentation at a start, the stack would refuse to start; it would not start unsealed.
- **A seal lost while the stack runs.** What is checked when, and what is only expected of Docker, is under [When the seal is checked](#when-the-seal-is-checked).

By design, for now:

- **The local page has limits of its own,** see [What it does not cover](#what-it-does-not-cover). Voice input through the browser does not work on it, because the frames get no microphone.
- **A changed script needs new containers.** `compose.yaml` mounts Pebbo's scripts as single files. On Linux a container that runs keeps the earlier version when `install` replaces one, and Compose does not create the container anew while `compose.yaml` stays the same. The files of the local page are mounted as a folder, but the gateway reads them only when it starts. This must be solved before Pebbo first changes a script of a stack in use.
- **Nothing of Pebbo watches a running stack.** Pebbo checks the seal when one of its commands runs, not in between.
- **Everything on this computer reaches the three ports.** Loopback keeps other computers out, not other accounts or programs on the same one. Home Assistant asks for a sign-in; Music Assistant is open until its first account exists.
- **Pebbo cannot tell who answers on the port.** A program on this computer that took Home Assistant's port while the stack was stopped would receive what Pebbo sends there, its token included. It goes to that loopback port and no further.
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
3. Read the steps of the first run (`homeassistant/components/onboarding`), the rule for token names (`homeassistant/auth`) and, in the frontend version the release names, which hosts the built pages of both web frontends name and which part asks for them. Look for WebRTC, `preconnect` and `dns-prefetch`. Adjust `FIRST_RUN_STEPS` in `stack.py` and [the audit of the web pages](#audit-of-the-two-web-pages) if they changed, and run the browser tests.
4. Fetch the digest of the image index from the registry and compare it with the registry's own header. Only the descriptions are needed for that, not the image.
5. Change `images.py`, including the audit day, run `uv run python -m pebbo.homestack render ../deploy/home-stack` and the checks, then repeat the trial run.
