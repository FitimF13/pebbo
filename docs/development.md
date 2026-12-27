# Development

## Repository layout

| Path | Content |
| --- | --- |
| `core/` | Core service in Python: FastAPI, the Pipecat voice pipeline, the network guard, and in `tools/` the [end-to-end voice script, the latency measurement and the model probes](running.md#testing-without-a-microphone) |
| `apps/web/` | PC app with face and voice client, and web settings (React, Vite) |
| `apps/mobile/` | Native iOS and Android app (Expo, React Native), see [phone app](phone.md) |
| `packages/contracts/` | TypeScript types for the core's API, shared by the apps |
| `hardware/` | Bill of materials, CAD sources, print files with their [print list](../hardware/print-list.md), and firmware, from phase 7 |
| `deploy/home-stack/` | The container setup of the [home stack](home-stack.md) as `pebbo.homestack` writes it, kept for review |
| `docs/` | Project documentation |

## Requirements

- [uv](https://docs.astral.sh/uv/) for Python. It installs the right Python version (3.12 or 3.13) itself.
- Node.js 22.13 or newer with Corepack, which provides the pinned pnpm version.

## Setup

```sh
corepack enable        # once, provides pnpm from package.json
pnpm install
cd core && uv sync
```

## Checks

Run all checks before every commit with `pnpm check` at the repository root. Continuous integration runs the same commands, with the Python tests in [three processes](#python-tests-in-several-processes).

It runs for every pull request and for `main`. `pnpm check` must still pass locally before every push.

```sh
# Core
cd core
uv run ruff check .
uv run ruff format --check .
uv run mypy
uv run pytest

# Apps and packages (repository root)
pnpm typecheck
pnpm test
pnpm build
```

### Python tests in several processes

The Python tests run one after another by default. Continuous integration shares them among three processes (decision 180). On a computer with enough free memory, two or three processes can do the same with [pytest-xdist](https://github.com/pytest-dev/pytest-xdist) (decision 132). Ask for it in the shell that runs the check:

```sh
PYTEST_ADDOPTS="-n 2" pnpm check                 # sh
$env:PYTEST_ADDOPTS = "-n 2"; pnpm check         # PowerShell, until Remove-Item Env:PYTEST_ADDOPTS
```

It is the same complete check, with the same tests and the same limits, and nothing is repeated:

- The controller and each worker load `core/tests/conftest.py`. The [network guard](#network-guard) keeps the host and model port restrictions in force from that point through shutdown, including when pytest-socket restores the saved connection function at teardown. Keep imports and shutdown code offline. Each worker has its own pytest temporary folders. Workers communicate with pytest through pipes.
- Run pytest from `core/` with its project configuration. Omit paths for the full suite or select paths under `tests/`. The configuration loads `core/tests/parallel.py` before worker startup, even when the selected path would miss the guard. Parallel runs require the guarded test directory, local workers and load scheduling. Selecting a parent directory is refused. Keep the project plugins and options enabled.
- Before assigning tests, the controller rejects duplicate IDs in a worker's collection. It checks both the pytest result each worker reports and the exit code of the process, since either can fail after the last test. Once pytest in it has ended, a worker has a minute to exit, because freeing the memory of many tests can take longer than the ten seconds xdist gives it. Each collected ID must have one setup, one result and one teardown. A skip or error during setup counts as the result. Errors still fail the check.
- The tests of the runner itself start small groups of two or three workers, even in a serial check. They run one at a time in the controller after all ordinary workers have exited. The controller checks their IDs against the original collection. Include both worker and controller results when comparing verbose logs and JUnit reports.
- Each synthetic pytest has a 60-second timeout. A timeout stops the whole test group and checks that it has exited before the next case. On POSIX the test starts a separate session. On Windows it uses a job object through pywin32, already installed with the MCP SDK.
- Stand-ins ask the operating system for a port by binding to port 0 and keep the socket. The test gateway hands those sockets to its event loop. Doctor checks the health of a synthetic core on a port the test owns. For an unreachable service, `silent_port()` in `core/tests/ports.py` holds a port without listening until the test ends. The latency tool itself (`own_core.start`) names a port that is free again until the new process binds it. Its tests therefore start the real child process, but the stand-in in it binds a port of its own first and then writes the number into its data directory. The test turns the tool to that port before the first request, and checks the reason of each refusal and that the stand-in received every expected request. So an answer from another server cannot pass.

If a test fails only this way, do not repeat the run until it passes. Look for something the tests share, such as a fixed port or folder, or for a time limit that a busy computer misses. Do not start two checks at once.

Compare times and results only on the same revision with the same `core/uv.lock`. A revision with another lock file has other dependencies and is judged on its own.

The body firmware is not part of `pnpm check`, because it needs ESP-IDF and fetched sources. The tests cover the rules of its build script, and the network check of the board code, with fakes below it, if a C++23 compiler is found (`c++`, `g++` or the command in `PEBBO_CXX`). After a change in `hardware/firmware/`, build it with a core on 127.0.0.1, see [building the firmware](devices.md#building-the-firmware):

```sh
python hardware/firmware/build_firmware.py --core http://127.0.0.1:8100
python hardware/firmware/notices.py --build hardware/firmware/build/xiaozhi
python hardware/firmware/read_build.py --build hardware/firmware/build/xiaozhi --check
```

The build needs checked sources and is set up to use no network. `python hardware/firmware/fetch_firmware.py` fetches them once, and `--from <work folder of an earlier build>` uses those of an earlier build. Every build needs a new or empty folder: name it with `--work`, or delete `hardware/firmware/build` first, see [building the firmware](devices.md#building-the-firmware).

The second command compares the build offline with the image for which the [licence notices](../hardware/firmware/notices/README.md) were checked. It stops at every new object file. The third reads the build's own records again and stops if the headers read, those with code in the image, or the wording of a licence text differ, or if the notice of a source file is not in the entry of its object. Before an image is passed on, both `read_build.py --build ... --check` and `notices.py --build ... --release` must succeed for its build. Neither runs the other. The latter fails while a point is open or a licence is only recorded as a finding. Accepting a finding or choosing between offered licences needs a decision and a change of the check.

To update a component, change its version in `hardware/firmware/xiaozhi/idf_component.yml`, and its version, dependencies and `component_hash` in `dependencies.lock`. The registry names them in `https://components-file.espressif.com/components/<name>.json`. Do not let the component manager load it: it would run while CMake already uses the new scripts. Then fetch into a new folder and read what changed before building. If the build stops because the component manager wrote another lock, compare the two files. This way has not been used for an update yet. If the new version contains files that its checksum does not cover, fetching stops. Find out why before naming them in `not_in_lock.json`. Take only versions that have been public for at least 7 days, and check licence and network code again. The tests fail until the [notices](../hardware/firmware/notices/README.md) name the new version.

The printed case has an offline check of its STL files, `hardware/case/check_print.py`. The tests cover the check itself, on synthetic solids and changed copies of the parts, so they pass although the supplied parts are defective. For the state of the parts, run the check: it ends with 0 only if nothing failed and nothing stayed open. The [print list](../hardware/print-list.md) names both, and a test fails if the names differ from the check. So after a change to `pebbo_case.py`, export the parts again, run the check and update the list, which also says [what a source has to offer](../hardware/print-list.md#for-a-new-export). `check_fit.py` and the export need build123d, which is not a dependency of the core.

### Body simulator

The body's firmware also runs on this computer, against the real core and without a device, see [the simulator](devices.md#the-simulator). It needs the prepared sources from a firmware build and a C++23 compiler. It was built with `zig c++` on Windows so far; other compilers and Linux are untested:

```sh
python hardware/firmware/simulator/build_simulator.py --cxx "g++"
cd core
PEBBO_BODY_SIMULATOR=../hardware/firmware/simulator/build/simulator uv run pytest tests/test_firmware_simulator.py
```

On Windows the program is called `simulator.exe`. Add `--source` if the firmware was built with `--work`: the sources are in its folder `xiaozhi`. After a change of `pebbo.patch`, run the firmware build again first; the simulator's build refuses sources that do not match. It writes into `hardware/firmware/simulator/build` or the folder named with `--out`, which must not be inside the sources, and stops if there is anything in it that the last build there did not write. It compiles only what changed, and everything after a change of the compiler, its options or the source folder, or when a header was added, removed or renamed. The checks of the build script itself (`test_simulator_build.py`) need no compiler and run in CI. Without `PEBBO_BODY_SIMULATOR` the tests of the body are skipped, also in CI, so run them after every change in `hardware/firmware/` or in the core's gateway for bodies.

Each test starts bodies and a core of its own, with files in its own temporary folder. The core keeps its port while a test has switched it off, so the tests can also share [several processes](#python-tests-in-several-processes).

## Run locally

See [running Pebbo](running.md) for the voice setup. Without the voice pipeline:

```sh
cd core && uv run uvicorn pebbo.app:create_app --factory --host 127.0.0.1 --port 8100   # health endpoint only
pnpm --filter @pebbo/web dev     # PC app on http://localhost:5173, proxies /api and /health to the core
```

The proxy of the development server passes on the Host of its page (`changeOrigin: false` in `apps/web/vite.config.ts`). The core accepts a request to the control centre only when its Origin is that Host, so a proxy that replaces the Host gets 403 for everything a page sends with an Origin, such as saving a setting or starting a voice connection.

The core deliberately does not use `fastapi[standard]`, because that extra pulls in a cloud deployment CLI.

Keep the development server on this computer and do not start it with `--host`. Its proxy passes requests on to the core from this computer without forwarding headers, so a client on the home network could then reach the control centre through it.

The direct uvicorn start above is for the health endpoint only. It skips the server options and the log setup of `pebbo serve` (`SERVER_OPTIONS` in `core/src/pebbo/access.py` and `core/src/pebbo/logs.py`), so it writes an access log and full tracebacks. The access rules still apply, including the refusal of forwarding headers.

## Texts, styles and states of the PC app

- **Texts** live in `apps/web/src/i18n/de.ts` and `en.ts`. `de.ts` defines the shape, so a text missing in English does not compile. Never write visible text or accessible names into a component. Swiss spelling, without ß.
- **Texts that are read out by themselves** (notices, questions, errors and `face.announce`) and whatever the page puts the focus on, such as section titles, must not contain Pebbo's name or words that sound like it ("People" does), because the microphone hears a screen reader. Put a name from the data after the first four words or at the end ("Entfernt: X.", not "X ist entfernt."). Bodies and instances are called "Pebbo" until someone names them, so there it must come after the first four words, also in the names of buttons (`devices.named`, `instances.named`): the core joins a short transcript with the next one, and a name at the end then has words after it. `i18n.test.ts` checks each text on its own, and those about bodies and instances also in pairs, with `test/wake.ts`, which follows the wake rule of the core and reads its word lists from `wake.py`. Add new texts to `readOut` or `aboutNew` there. `control/announcements.test.tsx` goes through the usual ways of removing, renaming and disconnecting with a rough model of a screen reader. None of this covers other names or longer sequences, a text that is heard from the middle on, the content of entries or what a screen reader adds.
- **What Pebbo says or gives to a model** is a `Phrase(german, english)` from `pebbo.languages`, both wordings side by side. Put phrases together with `fill`, `+`, `joined` or `listed`; an f-string keeps only the German one. `core/tests/test_both_languages.py` finds a sentence without its counterpart.
- **Error messages of the core's web interfaces** are German. Add the English version of a new one to `apps/web/src/i18n/core.ts`; until then the interface quotes it, marked as German. Show status messages of the core with `CoreMessage` and wrap other texts it wrote itself in `CoreText`. Both take the language the text was `written` in: German for error messages, the language from `SpokenLanguage` for what Pebbo says, and `undefined` where nobody knows it.
- **Dates and times** go through `format` from `useI18n()`. It uses the browser's time zone. Give it the household's, `useI18n(timeZone)`, for what belongs to the household's day, as the calendar does.
- **States** come from `modeOf` and `faceOf` in `apps/web/src/face/expressions.ts`. A new state needs a face, a light and a posture in `styles/robot.css` and a text, and a sign in `face/Face.tsx` if its face could be mistaken for another one.
- **Data in the control centre** goes through `useResource` and `Panel`, which handle loading, errors and outdated data. Use `RemoveButton` for everything that cannot be undone, or `confirm` from `useShell()` if it is not a button. `run` puts the keyboard focus close by when the control that had it is gone, and closing its error returns to the control that failed. `confirm` does the same when the entry behind the question disappeared meanwhile. `Panel` needs the name of its `area`, which its errors and their buttons carry, because several areas can fail together. An error lives in its `useResource`, so it goes when the section is left; the one of `ControlCenter` (people and new voices) stays in every section. A refresh does the same, but only if the focused control really left the page. Errors of actions and notices share the `.tray` of `Shell`; give nothing else there a position of its own. Lists of requests that move up need `useDecisions`, so a double click cannot decide about the next one. Approvals use only its `useSettling`, because a slow call must not block another decision. Their state lives in `useApprovals` above the sections, with one problem per request instead of the single error of `useResource`; show people, devices and arguments of a request only in its details.
- **Colours** are tokens in `apps/web/src/styles/tokens.css`. `styles.test.ts` checks their contrast in both schemes. Style sheets load nothing from elsewhere.
- **Motion:** `data-motion="reduced"` on the page stops all CSS animations. Timers and values that follow the sound must check `useMotion()` themselves.
- **Tests** use the synthetic core in `apps/web/src/test/core.tsx` and the synthetic microphone and connection in `test/voice.ts`. jsdom has no layout, so run the [layout check](#layout-check-in-a-browser) after a change to styles, texts or screens, and look at new screens yourself, narrow and wide, light and dark, in both languages.

## Layout check in a browser

`apps/web/tools/layout-check.mjs` opens the built web app in a headless Chromium that is already on the computer. It is not part of `pnpm check`, because that needs no browser:

```sh
pnpm --filter @pebbo/web build
node apps/web/tools/layout-check.mjs --browser <path to a Chromium> --screenshots <folder>
```

It fills every section of the control centre with synthetic names of 60 characters without a space, long addresses and long errors, and reports everything that leaves the page sideways, scrolls sideways or does not fit into its own box. It then goes through the controls with the Tab key and back again, and reports each one that is covered or outside the window when it gets the focus. The states are: loaded, a question, an error, two errors with a notice, nothing loaded, empty, a pairing code, an open list to choose from, the form to edit a routine and its history, the open menu, the bar with the mute button, and the face view asleep and with long captions. For approvals: one that can only be turned down, two with an unclear answer, deciding anew, and both warnings in another section. At the end it removes an entry behind an open question and checks where the focus goes.

Two more runs, 700 and 840 pixels wide, press the first button below the open menu with a real mouse and touch sequence and check that this button gets the click. Then the Tab key must close the menu exactly when it leaves it. If the menu closed as soon as the focus moved, the button would jump up by more than 400 pixels between pressing and letting go, and something else would get the click.

Measured on 2026-12-24, again with the approvals on 2026-12-25 and with the face view on 2026-12-26, with Chromium 159 on Windows, in German and English, without a finding:

| Window in CSS pixels | Text | Colours |
| --- | --- | --- |
| 320 × 640 (305 wide beside the scroll bar) | 200 % (32 px), set in the browser | Light |
| 320 × 480 | 200 % (32 px), set in the browser | Dark |
| 320 × 640 | 200 %, set by a style on the page, which media queries do not notice | Light |
| 320 × 640 | 100 % (16 px) | Light |
| 1280 × 900 | 100 % (16 px) | Light, and dark without the Tab key |
| 700 × 1000 in German, 840 × 1000 in English, only mouse and touch next to the open menu | 100 % (16 px) | Light |

Before, the page was up to 1105 pixels wide at the first setting. What this does not show:

- Other browsers and a real screen reader were not tried.
- At 200 % long words break where the line ends, without a hyphen.
- Text fields scroll their own text sideways, as everywhere. The closed list to choose from wraps a long name only in browsers that know `appearance: base-select`. Others cut it off there and show it in the open list.
- Errors take up to 45 % of the height and scroll up and down in their place. A notice covers what is behind it for five seconds.

The page and the synthetic core come from the script itself, on a random port of 127.0.0.1. The browser gets an empty profile that is deleted afterwards, and its background services are switched off. The same port is its proxy, also for addresses on this computer: it answers only for itself, passes nothing on, and makes the check fail if anything else was asked for, such as another service on this computer. The script first proves that with a second port of its own. If the browser does not start, stops or gives no answer in time, the check fails with the reason and still removes the browser and its profile. The microphone and the connection are stand-ins inside the page. Never point it at a running core or at your own browser profile.

## Network guard

Tests may only reach loopback addresses. Use a test-owned listener on an ephemeral port. Other services on the same computer may hold real data.

- **Python:** `core/pyproject.toml` sets `--allow-hosts=127.0.0.1,::1` for pytest-socket. The plugin wraps `socket.socket.connect` during individual tests and restores its saved function at teardown. `core/tests/conftest.py` guards that saved function as well as `connect_ex`. In serial pytest, and in the controller and every worker of a [parallel run](#python-tests-in-several-processes), both methods accept only those two literal addresses from the time the guard loads through collection, setup, test bodies, fixture teardown, gaps between tests, session finish and `atexit`. Any other network host raises `SocketConnectBlockedError`, even on the home network. On Windows, asyncio can bypass the socket methods through IOCP. The test guard also checks the proactor's `connect` and `sendto`.
- **TypeScript:** `apps/web/src/test/network-guard.ts` wraps `fetch`, `WebSocket` and Node sockets. The phone app's tests use the same guard. It leaves no WebSocket at all. Where a test needs a real one to its own listener, `apps/mobile/src/test/socket.ts` makes it from `node:http`, so the guard still checks every address.
- **The app against real cores:** `core/tests/test_relay_app.py` starts two made-up cores and a relay and then the app's test `App.stage.test.tsx` as a program of its own, with its own guard. It needs Node and the installed app, and is skipped without them. So CI skips it, because its job for the core installs no app. It runs with the local [checks](#checks).

The Python test guard refuses connections to Ollama's default port (11434) on either allowed address with `ConnectionRefusedError`, as if nothing listened there. This includes `connect_ex` and Windows proactor connections. Request the `only_stand_in_models` fixture to fail a test even if the code handles that refusal.

The guard checks connections in the Python process. Names of other hosts are not looked up either, because the query alone would already leave the computer: from the time the guard loads, `socket.getaddrinfo` (which asyncio and HTTP clients use), `gethostbyname`, `gethostbyname_ex`, `gethostbyaddr` and `getnameinfo` fail with `socket.gaierror` for every name except `localhost`. It does not cover code that runs before it loads, arbitrary UDP traffic, native code that opens its own sockets or separate programs. Use numeric loopback addresses, or replace `socket.getaddrinfo` in the test for a name that must lead somewhere. The guard cannot tell who owns another loopback port. Even with the guard active, never point clients at real services to test a refusal.

`core/tests/test_network_guard.py` starts a fresh serial pytest with the project configuration. `guard_phases.py` installs socket and resolver stand-ins before pytest loads either guard. In each phase it tries another host, another loopback address and the model port, each through `create_connection`, `connect`, `connect_ex` and asyncio, and records every refusal. The two-item test module `guard_items.py` probes connections at import time, before the separate check at the end of collection. The parent requires all twelve refusals from every phase, including shutdown. In the main test process, negative tests verify that the wrappers are installed before relying on stand-ins beneath them. Separate tests connect to their own IPv4 and, where available, IPv6 listeners. `core/tests/test_parallel.py` repeats the same probe in a synthetic run with two and with three workers. It requires the twelve refusals from each worker when the guard has loaded, at session start, module import and the end of collection, in fixture setup, test body and fixture teardown, after each test, at session finish, `unconfigure` and `atexit`. The controller neither imports nor runs these tests, so its report covers the other phases. A control loses one record in one worker and must be noticed. These checks cover the Python process from the time the guard loads, not the start of a worker before that.

The access rules (`core/src/pebbo/access.py`) have no exception for clients inside the process. Tests of the control centre therefore use `local_client` from `core/tests/clients.py`, which connects from `127.0.0.1` under the host name `127.0.0.1:8100`, and tests of bodies and phones pass the address they come from to `TestClient`. The address is only a label on the in-process request; no socket is opened.

The running core has its own guard as well (`core/src/pebbo/netguard.py`): it blocks TCP connections and UDP datagrams to public addresses unless a host is explicitly allowed, including those asyncio makes through the Windows IOCP proactor, and refuses to look up a name nobody entered before a resolver is asked (decision 201). `pebbo.runtime` sets the switches for the telemetry of ONNX Runtime and Hugging Face before those libraries load. The events that ONNX Runtime hands to Windows can only be switched off once it is loaded, so `pebbo.voice.quiet_onnx` does that before anything else uses it ([what stays open](running.md#other-programs)). When it is installed, it calls the connection functions that are in place at that moment, so the stricter test guard stays in force while a test runs a `pebbo` command. Every request to the language model or to another instance follows the rules of `pebbo.local_http` (decision 152): no proxy, no redirect, no credentials in the address, and a connection only to addresses that were looked up and checked for this request, all of which must be at home (`netguard.is_home_address`, a narrower list than the guard's own). `local_http` holds an answer in memory, so `limit`, the longest answer in bytes, has to be named with every request, and the whole answer must arrive within twice the `timeout` for one wait (decision 207). `tests/test_bounded_answers.py` checks these limits against a service that sends any bytes a test wants, with and without TLS (`raw_service.py`). Setup, doctor, the warm-up, the model router, creating the Ollama model, `llm_request` (actions and routines), the app chat (`chat.py`) and requests to another instance (`instances/peers.py`) use `local_http` itself. The streamed voice answers use Pipecat's Ollama service with an HTTP client that applies the same rules (`voice/local_llm.py`). Use one of the two for a new request to a service at home instead of a client of your own. The one exception is the request to an [outside provider](providers.md) (`providers/wire.py`, decision 166): it builds on the connection of `local_http` with the same rules, except that every address of its host must be on the public internet. The address of a host name is looked up before each request, which can take a moment with `.local` names. Calendar subscriptions, model downloads and integrations keep their own clients, because they may reach hosts the owner allowed. Code that connects by name to a service at home registers the name in `Store.home_names`, which works like `Store.public_hosts` but opens no address; `local_http` does the same for its own single look-up. `core/tests/test_name_lookups.py` counts what reaches the resolver, with a stand-in below the guard (`counting_resolver.py`), and `test_parallel.py` repeats that in every worker. Never weaken or bypass the guard. If a feature needs an external service, test it against a local fake. `core/tests/fake_ollama.py` stands in for the language model on 127.0.0.1, so tests run Pebbo's real requests and parsing.

### Tests of the voice pipeline

`core/tests/voice_stage.py` runs scenes through the real pipeline with stand-ins for the models, the microphone and the loudspeaker. A busy computer must not change what a scene shows:

- Each step of the person waits until the pipeline has handled the one before. Voice detection overtakes a transcript that is still on its way, so to test that order, send the transcript after the speech that overtakes it.
- `Stage.silence()` sends a marker through the whole pipeline before each look. Do not wait for a fixed time instead: on Windows an `asyncio.sleep` below 16 ms takes no time while the event loop is busy.
- A test about how long someone may take stops `Stage.clock` and lets time pass with `advance()`. The clock covers the pause after an unfinished sentence, the wait for a transcript, Pipecat's own limits for a turn, the pause after a stop word that may mean a timer (`pebbo.voice.timer_stop`), the minute in which a public announcement has to begin, the silence after which a conversation ends, the wait to learn who spoke (`pebbo.routines.talk`) and, in `pebbo.voice.wake`, how long Pebbo stays awake after a goodbye and the 4 seconds in which "Hey" and "Pebbo" still make one call. The time limits for model requests still run in real time.
- Pebbo waits 0.6 s to learn whose voice a sentence was. On the stage and in the `Room` of `test_turn_speakers.py` it waits up to 10 s for the stand-in. To test a voice that is recognised too late, hold it back with `Room.hold()`.
- If a test fails while `fake_ollama` stands in for the model, also outside the stage, pytest shows how many connections the stand-in accepted and which of them it had not read or answered within a second. This appears as a note on the error or, if the stand-in runs in a fixture, as output of the teardown. When a request got no answer, find out where it got stuck before you change anything, and do not raise the time limit for the test.
- Code that waits for the person in a module the clock does not cover yet gets that module into `Clock.rules`, and its scene stops the clock. Do not shorten the wait for the test and sleep through it instead: such a scene passes or fails with the load of the computer. A scene that is not about the length of a wait may still shorten it, as the timer scenes do with the pause after a stop word.

### Browser tests of the home stack

`core/tests/test_homestack_browser.py` shows with a real browser which requests the [local page of the home stack](home-stack.md#the-local-page-in-the-browser) stops. It is skipped, also in CI, unless `PEBBO_TEST_BROWSER` names a Chromium program that is already on the computer, best the `chrome-headless-shell` that Playwright installs. Pebbo downloads none. Run it after every change to `gateway.py` or the files in `container/browser/`:

```text
PEBBO_TEST_BROWSER=<path of chrome-headless-shell> uv run pytest tests/test_homestack_browser.py
```

The Python guards do not reach into another program, so the test limits the browser itself: an empty profile in a temporary folder, no name resolution (`--host-resolver-rules`), background services off, and as its proxy a stand-in on loopback that notes and refuses every request. The names in the tests end in `.invalid`. Never point the test at a browser profile in use, and never remove one of these limits. The first test is the control: every way out has to reach the stand-in without the gateway, otherwise its absence behind the gateway would prove nothing.

## Dependency safety

- Only versions that have been public for at least 7 days are installed: `minimumReleaseAge` in `pnpm-workspace.yaml` and `exclude-newer` in `core/pyproject.toml`.
- pnpm does not run install scripts of dependencies unless they are explicitly allowed.
- Lock files (`pnpm-lock.yaml`, `core/uv.lock`) are committed. Dependabot proposes updates with the same 7-day cooldown.
- `core/uv.lock` must resolve for both Windows and Linux on x86-64 (`required-environments` in `core/pyproject.toml`), because the CI runs only on Linux. An update that ships wheels for one of them only fails to lock.
- Check the licence and the outbound behaviour of every new dependency before adding it.
- Container images follow the same rules: `core/src/pebbo/homestack/images.py` pins each one by digest with its audit day, and a test fails for a version younger than 7 days. Starting the home stack never downloads anything. See [updating a pin](home-stack.md#updating-a-pin).

## Agent skills

Skills for coding agents live in `.agents/skills/<name>/` (read by Codex). `.claude/skills/<name>` is a symlink to each of them (read by Claude Code). The skills in there are Matt Pocock's engineering and productivity skills (MIT, see `.agents/skills/LICENSE-mattpocock-skills`), copied from [mattpocock/skills](https://github.com/mattpocock/skills) at commit `abeeaf9` (version 1.3.2) without running its installer. Update them by copying a newer version over them.

The repository configuration the skills read (issue tracker, triage labels, glossary and decision layout) is in [`docs/agents/`](agents/), summarised in the `## Agent skills` section of `AGENTS.md`.

- On Windows without Developer Mode, git checks the symlinks out as small text files. Replace each with a directory junction, which needs no extra rights, and keep git from reporting it:

  ```powershell
  Get-ChildItem .agents\skills -Directory | ForEach-Object { Remove-Item ".claude\skills\$($_.Name)" -ErrorAction SilentlyContinue; cmd /c mklink /J ".claude\skills\$($_.Name)" $_.FullName }
  git ls-files .claude/skills | ForEach-Object { git update-index --skip-worktree $_ }
  Add-Content .git\info\exclude "/.claude/skills/*/*"
  ```

- `code-review` has the same name as a skill built into Claude Code; inside this repository the project skill is used.
- The HTML report of `improve-codebase-architecture` loads Tailwind and Mermaid from public CDNs when opened in a browser. It is a development aid, not part of Pebbo.

