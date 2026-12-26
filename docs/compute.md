# Compute devices and the always-on box

Pebbo's language model can run on several computers. The owner lists them in the control centre, section **Rechner**, in the order Pebbo should try them. Use **Move up** to move any computer, including this one, one place at a time. The order survives a restart. When upgrading from a version that always showed the core computer first, Pebbo keeps that computer first and the others in their previous order. You can then move any of them. Pebbo checks every 20 seconds which ones answer and starts each new conversation on the first reachable one. If the gaming PC is switched off, Pebbo carries on with the next computer, usually a smaller model with simpler answers, and switches back when the gaming PC is on again.

## Typical setup

| Computer | Runs | Model |
| --- | --- | --- |
| Always-on mini PC (the core) | Pebbo core, speech recognition on the CPU (Whisper `small`), Pocket TTS, Ollama | a small model, for example `ministral-3:3b` |
| Gaming PC (worker, optional) | Ollama only | `pebbo-ministral` (Ministral 3 8B) |

1. **On the gaming PC**, let Ollama accept connections from the home network: set the environment variable `OLLAMA_HOST=0.0.0.0` (and `OLLAMA_NUM_PARALLEL=2`), restart Ollama and allow it through the firewall for private networks. Create the Pebbo model there once with `uv run pebbo download-models` or `ollama create`.
2. **On the always-on box**, run the core as usual. Without an NVIDIA GPU, Pebbo automatically uses a small Whisper model on the CPU (`PEBBO_WHISPER_CPU_MODEL`, default `small`). Run `uv run pebbo download-models` once on the box so that model is there. Point `PEBBO_LLM_MODEL` at the box's small model; a model that exists in Ollama is kept as it is.
3. **In the control centre**, section **Rechner**, add the gaming PC with its address (for example `http://192.168.1.30`) and the model `pebbo-ministral`, and move it to the top. "Dieser Rechner" (the box) stays as the fallback.

Computers must be on the home network or a private VPN. Ollama has no sign-in, so it must never be reachable from the internet.

The address of a compute device is `localhost` or an IP address at home: `127.x.x.x`, `10.x.x.x`, `172.16.x.x` to `172.31.x.x`, `192.168.x.x`, `169.254.x.x`, the VPN range `100.64.0.0/10`, or IPv6 `::1`, `fc00::/7` and `fe80::/10`. It starts with `http://` or `https://` and has no user name, password, `?` or `#`. Pebbo sends what people say straight to that address: it uses no proxy and follows no redirect, for the spoken answers, the app chat and the decisions alike.

## After an update: an address Pebbo no longer accepts

Earlier versions stored addresses that this rule excludes, for example one with a user name and password, with `?` or `#`, with a host name, or `0.0.0.0`. Pebbo checks every stored address again each time it reads it. A computer with such an address stays in the list with its name, model and place, but Pebbo does not use it, does not contact it and does not show or log its address. The control centre marks it as not used, `pebbo doctor` reports it as `compute_device_<number>`, and the log of `pebbo serve` mentions it once. Pebbo keeps thinking on the other computers.

Nothing is changed for you. To use the computer again, open the control centre on the computer the core runs on, go to **Rechner**, type its address into the field of that entry and choose **Adresse speichern**. This needs no internet connection and the computer does not have to be switched on. Or remove the entry. Both overwrite the address that was stored. If Ollama on that computer asked for a user name and password through a proxy of your own, Pebbo cannot use it this way: let Ollama answer on the home network as described above.

The address of **Dieser Rechner** is the setting `llm_base_url`. If the stored value is no longer accepted, `pebbo serve`, `download-models` and `setup` stop and name the setting, without repeating its value. `pebbo doctor` reports it and, until it is corrected, checks no address at all: not the stored one and not the default `127.0.0.1:11434` in its place. Replace it with `uv run pebbo setup --set llm_base_url=http://127.0.0.1:11434/v1`, or remove it with `uv run pebbo setup --unset llm_base_url` to use the default. The previous file stays as `settings.json.bak`, with the earlier address in it: if that address held a password, delete this file yourself once Pebbo works. Only the setting you name is replaced or removed. If another stored value is not accepted either, name it as well.

A [restored backup](backup.md#restore-a-backup) can bring such addresses back. They are treated the same way, and the restored instance stays held back until you reviewed and released it.

## What changes on the box alone

- Answers come from the small model: shorter and less nuanced. Memory, reminders, routines, devices and the app work the same, because they run in the core.
- Speech recognition on the CPU is slower (about one second for a short sentence on an N100-class CPU, to be measured) and less accurate.
- Routines and due reminders never need a language model.
