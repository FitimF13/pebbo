# Home stack

Home Assistant and Music Assistant for one Pebbo, in containers on the owner's computer: pinned to audited
versions, reachable only from that computer and without a route to the internet.

This folder is the rendering of the default settings, kept for review. A test keeps it identical to what
`pebbo.homestack` writes into `<data directory>/home-stack/`. Do not edit it by hand. After a change in
`core/src/pebbo/homestack/` run, in `core/`:

```text
uv run python -m pebbo.homestack render ../deploy/home-stack
```

Audit, design, first sign-in, restart and recovery are described in
[docs/home-stack.md](../../docs/home-stack.md).

| File | Purpose |
| --- | --- |
| `compose.yaml` | The five containers and the two networks |
| `tools/netcheck.py` | Runs in `sandbox`: checks that the shared network has no route out, holds it, and ends when a later check fails |
| `tools/gateway.py` | Runs in `gateway`: the way from the loopback ports to the two services, with the policies that keep their pages on this computer |
| `tools/browser/` | The local page that `gateway` serves, and the script it puts in front of the services' pages |
| `tools/snapshot.py` | Runs in `snapshot`, without any network: archives and restores the data |
| `homeassistant/` | What a new Home Assistant starts with. The owner's from the first start on |

Pebbo starts the stack itself. To inspect it without starting anything:

```text
docker compose --file compose.yaml config
```
