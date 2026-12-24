# Smart home and music

Pebbo controls the home through [Home Assistant](https://www.home-assistant.io) and plays music through [Music Assistant](https://music-assistant.io), which Home Assistant integrates. Both talk to Pebbo through the Model Context Protocol (MCP): Home Assistant has a built-in MCP server, and Pebbo uses every tool it offers like one of its own tools. There are no command words. After every sentence, Pebbo's action agent reads the conversation and the tools' descriptions and decides whether one of them fits, for example "Mach das Licht im Wohnzimmer an" or "Pause die Musik".

Everything stays in the home network: Pebbo connects only to MCP servers on private or loopback addresses unless the owner explicitly allows a public address for a server.

Menu names are given in English with the German Home Assistant labels in brackets. They can differ slightly between Home Assistant versions.

The steps below connect a Home Assistant you already run. Without one, Pebbo can install its own, together with Music Assistant, sealed from the internet and prepared with an account, a token and the MCP server: see [home stack](home-stack.md). Steps 2 and 4 then still apply.

## 1. Enable Home Assistant's MCP server

1. In Home Assistant open **Settings > Devices & services** (Einstellungen > Geräte & Dienste) and choose **Add integration** (Integration hinzufügen).
2. Search for **Model Context Protocol Server** and add it.
3. The server is reachable at `http://<home-assistant>:8123/api/mcp`. Pebbo should use the device control set at `http://<home-assistant>:8123/api/mcp/assist`: it contains only the devices exposed to Assist. The full **Home Assistant** set is meant for administrators and can reach every entity, so do not give it to Pebbo.

## 2. Choose which devices Pebbo may use

Pebbo can use exactly the entities that are exposed to Assist.

1. Open **Settings > Voice assistants** (Einstellungen > Sprachassistenten).
2. On the Assist card, select the line with the number of exposed entities (for example "12 entities exposed") to open the **Expose** tab (Freigeben).
3. Choose **Expose entities** (Entitäten freigeben), select the lights, switches, covers and media players Pebbo may use, and confirm.
4. Turn off **Expose new entities** if new devices should not appear in Pebbo automatically.

Voice identifies people, it does not authenticate them. Pebbo therefore does not open a lock, an alarm, a door, a garage door or a gate on a spoken sentence: the call is held until the owner approves it, see [approvals](approvals.md). The screens to approve are not built yet, so for now such a request does not run. Exposing these devices is still a decision to take with care, because everything exposed to Assist is visible to Pebbo.

## 3. Create an access token

Pebbo signs in with a long-lived access token.

1. Ideally create a separate Home Assistant user for Pebbo under **Settings > People > Users** (Einstellungen > Personen > Benutzer), so the token can be revoked on its own.
2. Signed in as that user, open your **profile** (bottom left), tab **Security** (Sicherheit).
3. Under **Long-lived access tokens** (Langlebige Zugangstoken) choose **Create token** (Token erstellen), name it "Pebbo" and copy it. Home Assistant shows it only once.

The MCP server's option **Require an administrator account** is on by default. If Pebbo reports that the server refused the token, either use a token of an administrator or switch this option off in the integration's settings.

## 4. Add it in Pebbo

1. Open Pebbo's control centre, section **Integrationen**.
2. Enter a name (for example "Home Assistant"), the address from step 1 (for example `http://192.168.1.20:8123/api/mcp/assist`) and the token from step 3.
3. Choose who may use it:
   - **Haushalt** (default): recognised household members.
   - **Nur Besitzer**: only the owner.
   - **Alle, auch Gäste**: also unknown voices, for example for music. Device states are still never told to guests.
4. Switch on **Das ist das Home Assistant dieses Haushalts**. Only then does Pebbo judge each action by the device it reaches. Without it every action of this integration waits for the owner's approval, see [approvals](approvals.md#naming-the-homes-home-assistant). The same can be set later with **Als Home Assistant führen**.
5. Choose **Hinzufügen**. Pebbo connects, lists the tools and shows **Verbunden** with the number of tools. A server that cannot be reached or refuses the token shows the reason instead, and the conversation goes on without its tools.

From the command line, `pebbo setup --home-assistant-url <address> --home-assistant-token-file <file>` does the same for the household and names the entry as the home's Home Assistant. The token comes from a file, so it never appears in the shell history. An existing entry keeps its name, permission and on/off switch, and a different address needs its own token.

The token is stored only in Pebbo's local database, encrypted with the instance's key (see [stored credentials](running.md#stored-credentials-and-their-key)). The control centre can replace it with **Token ändern** but never shows it again. **Neu verbinden** lists the tools again, for example after exposing more devices in Home Assistant. Pebbo also reconnects to all servers when it starts.

## How Pebbo uses it

- **Actions:** each Home Assistant tool appears to Pebbo as `<name>_<tool>`, for example `home_assistant_HassTurnOn`, with Home Assistant's description and parameters. When the action agent picks one, the registry checks the permission, Pebbo calls the tool and says Home Assistant's short answer, or "Erledigt." when there is none, right after its own answer. A failed call is "Das hat nicht geklappt."
- **Device states:** if the server offers Home Assistant's `GetLiveContext` tool, Pebbo does not offer it as an action. Instead, for a recognised household member, it adds a compact list of the exposed devices and their states, grouped by room, to the conversation context (refreshed at most every 30 seconds, after every device action, and cut to about 1200 characters). That lets Pebbo answer "Ist das Licht im Wohnzimmer an?" truthfully. The action agent and the routine teacher get the same list, so they pass a device's exact name and a room as the area: "Mach das Licht im Wohnzimmer an" becomes `HassTurnOn` with `name: Deckenlicht, area: Wohnzimmer` instead of a device called "Wohnzimmer", which Home Assistant does not find. Guests never get this list.
- **A second look before acting:** a small model sometimes picks a tool for a question such as "Ist die Stehlampe noch an?". Before an integration's tool runs in a conversation, a separate short request to the model reads the sentence again together with what the call would do ("Stehlampe ausschalten"), and the tool runs only if the person asks for exactly that now. In doubt, or if the request fails, nothing happens and Pebbo says so (decision 103). If you speak again, say "Stopp" or the conversation ends before the tool has started, it is not started (decision 100). Tools the server marks as read-only (`readOnlyHint`) run without it. Routines run without it as well, because the person agreed when saving them.
- **Speaking again before it is done:** Pebbo answers while it still decides, so you can speak again before the device was told anything. "Mhm", "okay" or "danke", another single word that is no stop word, and Pebbo's own voice in the microphone change nothing. At the end of a new request they belong to it. A single other word such as "Morgen" right before a new request could change what it means ("Morgen ... mach das Küchenlicht an"), and it could also be someone else's. Pebbo then does nothing for that request and asks you to say it again in one sentence. This holds until nobody has spoken for 5 seconds, or until a "Stopp" or "Warte mal". A word that Pebbo itself said in the last 8 seconds counts as its own voice: if Pebbo just said "morgen", a "Morgen" from you has no effect, and neither has one that is followed by more than 5 seconds of silence. The next request can then act at once, without that word. With anything else Pebbo does not start the action, and if it was not a stop, it says after its next answer that it left it undone. It says this only to the same recognised person, in the same conversation. There are two limits:
  - **Pebbo has to notice that you speak.** If you have begun to speak when the call is about to be sent, Pebbo waits until it has understood you (up to 4 seconds after you stop, 10 seconds in all). If it does not understand you, it does nothing more for that request and says so, whatever is said later. After such a wait Pebbo reads the device list once more from Home Assistant before it judges the call. Without a wait, a reading of the last 30 seconds is used, except for a request to play something, which always reads the list again ([choosing a player](#choosing-a-player)). The voice detection needs about 0.2 seconds to notice speech, so a "Stopp" begun in the very last moment comes too late.
  - **A call that was sent is not taken back.** Pebbo cannot undo what a device has done. Say what you want instead, for example to switch it off again.
- **Approvals:** right before a tool runs, Pebbo checks what the call reaches in the device list. Lights, switches, media players and the like run at once. Locks, alarms, doors, gates, valves, scripts and devices of an unknown kind wait for the owner's approval, a device that is not in the list is refused, and without a current device list every device action waits, except a request to play something, which is refused. The owner can set this per device and per tool. All of this holds only for the integration named as the home's Home Assistant (step 4); every action of any other server waits for the owner. See [approvals](approvals.md).
- **In routines:** the read-back names the device and what happens to it, worked out from the call and the device list. Turning a lock "off" unlocks it in Home Assistant, so Pebbo says "Haustür aufschliessen", also when the call switches off the whole room: "alles im Bereich Flur ausschalten (auch Haustür aufschliessen)". Unknown devices and rooms are refused, and locks, alarms, garage doors and gates need the owner's approval, checked again on every run ([safety rules](routines.md#safety-rules)).
- **Honest answers:** Pebbo's answer is written while the action agent decides, so it may not claim a device action ("Die Küche ist jetzt dunkel", "Erledigt"). Such sentences are dropped; the tool's own result ("Erledigt." or "Das hat nicht geklappt.") follows the answer. Without any device list, Pebbo says that it cannot control devices yet.
- **Not used:** `GetDateTime`, because Pebbo knows the time itself.

## Music through Music Assistant

Music Assistant connects music services such as Spotify and YouTube Music to speakers such as Sonos, Chromecast, AirPlay and Bluetooth boxes. It needs its own Music Assistant server (version 2.4 or newer). On Home Assistant OS the integration can install it as an app.

1. Install the Music Assistant server and add your music providers and speakers there.
2. In Home Assistant add the **Music Assistant** integration (Settings > Devices & services > Add integration). Every Music Assistant player and group becomes a media player entity in Home Assistant.
3. Expose these media players to Assist (step 2 above).
4. Click **Neu verbinden** for Home Assistant in Pebbo's control centre.

Pebbo then uses Home Assistant's media tools for the exposed players, such as pausing, resuming, skipping and the volume, and, where Home Assistant offers it for the player, searching and playing music ("Spiel etwas Jazz im Wohnzimmer"). Name the players after their rooms in Home Assistant, so "im Wohnzimmer" finds the right one.

### Choosing a player

A request to search and play (`HassMediaSearchAndPlay`) is sent only if its name, its room or both lead to exactly one player that is available now. Pebbo does not leave the choice to Home Assistant and never takes another player instead:

| The request | What Pebbo does |
| --- | --- |
| Names one available player, or a room with exactly one | Sends it |
| Names a player that is unavailable, or whose state is unknown | "Dieser Lautsprecher ist gerade nicht erreichbar." |
| Fits several players, for example a name two of them share or a room with two | "Das passt auf mehrere Lautsprecher. Welchen meinst du?" |
| Names neither a player nor a room, also if the home has only one player | "Auf welchem Lautsprecher soll ich das abspielen?" |
| Names a player that does not exist, or not in that room | "Dieses Gerät finde ich nicht." |
| Comes while the device list cannot be read, or Home Assistant offers no device list (`GetLiveContext`) | "Welche Lautsprecher bereit sind, sehe ich gerade nicht. Versuch es bitte später noch einmal." |

- An unavailable player still counts in its room: with two players of which one is off the network, Pebbo asks which one is meant.
- A group is a player with a name of its own in Home Assistant. Ask for it by that name. Pebbo does not check whether each member of the group is available.
- Pebbo reads the device list for each such request, and once more in the same session right before sending it. If the player went away, the request now fits another or a second player, or a permission was withdrawn in between, nothing is sent. Without the list nothing is sent either, and no approval changes that.
- This also holds for a request that waited for a yes. Right before it is sent, everything that yes is bound to is worked out again with the list just read, including the phone the request came from, the phone that said yes and the five minutes the request lasts ([approvals](approvals.md#what-an-approval-is-bound-to)). A phone that was unpaired meanwhile ends the request, also if the same person has paired another one since, and so does the end of the five minutes while Pebbo connects.
- A step of a routine that runs on the owner's approval of the routine is a different case. Right before it is sent, Pebbo compares the player and what it needs with the list just read, but does not read the routine again: a routine that is paused or changed in that moment, or whose approver stops being the owner, does not stop a step that is already connecting.
- What was withdrawn comes first: someone who may no longer use the integration hears that and nothing about the player. A rule that refuses the tool or the player always gets the same answer, "Das darf ich nicht.", whether the player exists, is available or can be read at all ([the owner's rules](approvals.md#the-owners-rules)).
- Home Assistant's device list names a player, its room and its kind, but carries no identifier. Pebbo therefore notices a player that got another name, another room or a namesake, not one that was replaced by another player with the same name in the same room.
- Pausing, resuming, skipping, the volume and switching a player on or off work as before, also for several players at once.
- This holds for the integration named as the home's Home Assistant (step 4). A request to any other server waits for the owner's approval and is then sent as approved, without a look at its players. The check of the phones right before sending applies there as well.

There is no default player per person or room yet. That a request was sent does not prove that music is heard: the choice was tested with simulated players only, not with a real Home Assistant, Music Assistant or loudspeaker.

## Other MCP servers

Any MCP server with Streamable HTTP can be added the same way. Pebbo applies the same rules to it: its tools get the server's permission, its address must be in the home network and its token is never shown again. Check what a server's tools can do before adding it. Pebbo cannot look into these tools, so each call waits for the owner's approval until the owner makes a rule for the tool ([approvals](approvals.md#the-owners-rules)). A server that offers tools with Home Assistant's names and a device list is no exception. Its device actions wait even with a rule that allows them, until the owner names it as the home's Home Assistant, because Pebbo cannot tell whether a lock is among the devices. The rule holds for the tool as it is listed then: its name, description and parameters, not what it does.

### Public addresses

An MCP server outside the home network is refused unless **Öffentliche Adresse erlauben** is switched on for it. Only then does Pebbo add exactly that host to its network guard. The control centre shows every allowed public host next to its server ("Öffentliche Adresse erlaubt: …"), and the host is removed from the guard again when the server is switched off, changed or removed. This is off by default and not needed for Home Assistant at home.

## Troubleshooting

| Shown in the control centre | Meaning |
| --- | --- |
| Noch nicht verbunden. | Pebbo has just started and has not reached the server yet. The page updates by itself. |
| Nicht erreichbar | Pebbo could not connect. Check the address, the port and that Home Assistant is running. |
| Der Server hat den Zugangstoken abgelehnt. | The token is wrong, revoked, or its user is not an administrator while the server requires one. |
| Diese Adresse liegt nicht im Heimnetz. | The address resolves to a public IP. Use the local address of Home Assistant. |
| Diese Adresse finde ich nicht. | The host name cannot be resolved. Use the IP address instead, for example `192.168.1.20`. |

Pebbo logs tool calls with their arguments only at `DEBUG` and never logs tokens.
