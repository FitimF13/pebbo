# Smart home and music

Pebbo controls the home through [Home Assistant](https://www.home-assistant.io) and plays music through [Music Assistant](https://music-assistant.io), which Home Assistant integrates. Both talk to Pebbo through the Model Context Protocol (MCP): Home Assistant has a built-in MCP server, and Pebbo uses every tool it offers like one of its own tools. There are no command words. After every sentence, Pebbo's action agent reads the conversation and the tools' descriptions and decides whether one of them fits, for example "Mach das Licht im Wohnzimmer an" or "Pause die Musik".

Pebbo connects only to MCP servers on private or loopback addresses unless the owner explicitly allows a public address for a server. What Home Assistant and Music Assistant contact themselves, for example a music service or the cloud of a device, is decided by their own settings, not by Pebbo.

Menu names are given in English with the German Home Assistant labels in brackets. They can differ slightly between Home Assistant versions.

The steps below connect a Home Assistant you already run, with Music Assistant in it if you want music. Pebbo cannot install either of them yet; a [home stack](home-stack.md) of its own is in preparation.

## 1. Enable Home Assistant's MCP server

1. In Home Assistant open **Settings > Devices & services** (Einstellungen > Geräte & Dienste) and choose **Add integration** (Integration hinzufügen).
2. Search for **Model Context Protocol Server** and add it.
3. The server is reachable at `https://<home-assistant>:8123/api/mcp` once Home Assistant has HTTPS, see [use HTTPS](#use-https). Pebbo should use the device control set at `https://<home-assistant>:8123/api/mcp/assist`: it contains only the devices exposed to Assist. The full **Home Assistant** set is meant for administrators and can reach every entity, so do not give it to Pebbo. For the home's Home Assistant Pebbo refuses it, see [the address of the home's Home Assistant](#the-address-of-the-homes-home-assistant).

### Use HTTPS

Pebbo sends an access token only over `https://`. This holds for every server, also on the home network and on the same computer, and there is no switch for it: only a certificate shows that the server at the stored address is the right one. So give Home Assistant HTTPS before you connect it. No cloud service is needed.

1. Decide on a name for Home Assistant, for example `home.example.net`, that your router or your local name server resolves to its local IP address. A certificate can also be made for a fixed IP address.
2. Get a certificate for exactly that name. It can come from a public authority, if you own the domain, or from a small authority of your own that you create with a tool on your computer. Keep the key of your own authority private.
3. Give Home Assistant the certificate and its key, for example with `ssl_certificate` and `ssl_key` under `http:` in its `configuration.yaml`, or put a reverse proxy with HTTPS in front of it. Follow Home Assistant's own documentation for this. Everything else that uses Home Assistant needs the `https://` address from then on.
4. If the certificate comes from your own authority, add the authority's certificate (never its key) to the trusted authorities of the computer that runs Pebbo: on Windows to **Trusted Root Certification Authorities**, on Linux to the system's CA certificates.
5. Open `https://home.example.net:8123` on that computer. The browser must show Home Assistant without a warning and without another address appearing.

Then use `https://home.example.net:8123/api/mcp/assist` with Pebbo.

What Pebbo checks on every connection, also after a restart: the certificate is valid now, comes from an authority this computer trusts, and is made for the name or IP address you entered. Pebbo does not remember a certificate from the first contact. It follows no redirect with a token, not even on the same host, so enter the address at which the server answers directly.

Limits: this way has been tested with stand-ins on one computer, not yet with a real Home Assistant. Pebbo only reads the certificates the computer already has and lets no part of the system fetch missing ones. So the server has to send its intermediate certificates itself, and on Windows a public authority the computer has never used can be missing. On macOS Pebbo reads OpenSSL's certificate file and not the keychain; this has not been tried.

A server that needs no token can still be added with an `http://` address on the home network. A public address always needs HTTPS.

### A key belongs in the token field, not in the address

Some servers can take a key as a part of the address, after a `?` or a `#`, or a user name and password before an `@`. An address is not kept like a key: it is shown, copied and written to logs, also by other programs. So:

- **New addresses:** Pebbo stores no address with a user name or password, or with anything after `?` or `#`, neither with `http://` nor with `https://`. What such a part is called is up to the server, so Pebbo cannot tell a key from a harmless setting and makes no exceptions. Enter the address without it and the key as the access token, which Pebbo stores encrypted and sends as `Authorization: Bearer`. A server that takes its key, its password or a setting in the address only cannot be connected.
- **An entry from an earlier version** stays stored exactly as it is, but it is blocked like [an entry with `http://` and a token](#an-entry-with-http-from-an-earlier-version), over `https://` as well. Pebbo sends nothing to it and does not look up its name, whether at the start, after a restore, with **Neu verbinden**, for a command, a routine or an approval. It stays so until you correct the address.
- **What you see:** the control centre and its API show `…@`, `?…` or `#…` instead of that part, and `pebbo doctor`, `pebbo setup` and the review of a restored backup only say that there is one and what to do. You can still rename such an entry, change who may use it, turn it off and remove it.
- **A key in the path cannot be recognised.** Pebbo cannot tell it from the name of a folder, for example in `https://example.net/mcp/<key>`. It connects to such an address and shows all of it, so whoever sees it can use the key. That includes a password with a `/` if what stands before the `/` can be read as a server and its port, as in `https://alex:2026/x@example.net`. If a server offers only such an address, create one for Pebbo alone and have it revoked on the server as soon as somebody else may have seen it.

To put it right, create a new key on the server, choose **Adresse ändern** and enter the `https://` address without that part. Enter the new key in the same form if it asks for a token, otherwise with **Token ändern**. Nothing goes along to the corrected address: not the key from the address, not a stored token, not what you allowed for its devices and tools, and no approval. For the home's Home Assistant choose **Als Home Assistant führen** again, and approve each routine that waits, as described for [an entry with `http://`](#an-entry-with-http-from-an-earlier-version). Then delete the old key on the server: the old part is not encrypted in Pebbo's local database, and it can still be found there and in earlier backups after the change.

### An entry with http:// from an earlier version

An entry with an `http://` address and a token stays stored as it is, but it is blocked: Pebbo sends nothing to it, whether at the start, with **Neu verbinden**, for a command, a routine or an approval, or after a restore. The control centre and `pebbo doctor` say so, and a routine that needs it is shown as **Gesperrt**. To use it again:

1. Set up HTTPS as above and check the address in the browser.
2. Create a **new** token in Home Assistant (step 3 below).
3. In Pebbo choose **Adresse ändern** and enter the `https://` address and the new token. Pebbo never takes the old token along and does not accept it for the new address.
4. Choose **Als Home Assistant führen** again. What you allowed for the old address does not hold for the new one, neither for a tool nor for a device: such a rule stays in the list as not current and can only make things stricter, so set relaxed rules again. Each active routine that uses this server shows **Wartet auf Freigabe** and does nothing until you approve it in the control centre. A paused one stays paused and needs your approval to run again: the control centre says so there and offers **Freigeben und fortsetzen** instead of **Fortsetzen**. Nothing from the meantime is caught up, and all other routines go on. The same holds whenever you change the address of a server.
5. Delete the old token in Home Assistant yourself.

## 2. Choose which devices Pebbo may use

Pebbo can use exactly the entities that are exposed to Assist.

1. Open **Settings > Voice assistants** (Einstellungen > Sprachassistenten).
2. On the Assist card, select the line with the number of exposed entities (for example "12 entities exposed") to open the **Expose** tab (Freigeben).
3. Choose **Expose entities** (Entitäten freigeben), select the lights, switches, covers and media players Pebbo may use, and confirm.
4. Turn off **Expose new entities** if new devices should not appear in Pebbo automatically.

Voice identifies people, it does not authenticate them. Pebbo therefore does not open a lock, an alarm, a door, a garage door or a gate on a spoken sentence: the call is held until the owner approves it, see [approvals](approvals.md). The owner approves it in the [phone app](phone.md#approving-on-the-phone) or in the [control centre](approvals.md#deciding-in-the-control-centre). Exposing these devices is still a decision to take with care, because everything exposed to Assist is visible to Pebbo.

## 3. Create an access token

Pebbo signs in with a long-lived access token.

1. Ideally create a separate Home Assistant user for Pebbo under **Settings > People > Users** (Einstellungen > Personen > Benutzer), so the token can be revoked on its own.
2. Signed in as that user, open your **profile** (bottom left), tab **Security** (Sicherheit).
3. Under **Long-lived access tokens** (Langlebige Zugangstoken) choose **Create token** (Token erstellen), name it "Pebbo" and copy it. Home Assistant shows it only once.

The MCP server's option **Require an administrator account** is on by default. If Pebbo reports that the server refused the token, either use a token of an administrator or switch this option off in the integration's settings.

## 4. Add it in Pebbo

1. Open Pebbo's control centre, section **Integrationen**.
2. Enter a name (for example "Home Assistant"), the address from step 1 (for example `https://home.example.net:8123/api/mcp/assist`) and the token from step 3.
3. Choose who may use it:
   - **Haushalt** (default): recognised household members.
   - **Nur Besitzer**: only the owner.
   - **Alle, auch Gäste**: also unknown voices, for example for music. Device states are still never told to guests.
4. Switch on **Das ist das Home Assistant dieses Haushalts**. Only then does Pebbo judge each action by the device it reaches. Without it every action of this integration waits for the owner's approval, see [approvals](approvals.md#naming-the-homes-home-assistant). The same can be set later with **Als Home Assistant führen**.
5. Choose **Hinzufügen**. Pebbo connects, lists the tools and shows **Verbunden** with the number of tools. A server that cannot be reached or refuses the token shows the reason instead, and the conversation goes on without its tools.

From the command line, `pebbo setup --home-assistant-url <address> --home-assistant-token-file <file>` does the same for the household and names the entry as the home's Home Assistant. The token comes from a file, so it never appears in the shell history. An existing entry keeps its name, permission and on/off switch, and a different address needs its own token.

The token is stored only in Pebbo's local database, encrypted with the instance's key (see [stored credentials](running.md#stored-credentials-and-their-key)). The control centre can replace it with **Token ändern** but never shows it again. **Adresse ändern** changes the address, see [a stored token stays with its address](#a-stored-token-stays-with-its-address). A new address is a server you have not named yet, so choose **Als Home Assistant führen** again afterwards. **Neu verbinden** lists the tools again, for example after exposing more devices in Home Assistant. Pebbo also reconnects to all servers when it starts.

### The address of the home's Home Assistant

The integration named as the home's Home Assistant (step 4) is used only with the devices exposed to Assist. Its address may not be `/api/mcp`, Home Assistant's set that reaches every entity. The same rule holds in the control centre, in its API, in `pebbo setup`, in `pebbo doctor` and where Pebbo connects:

- Adding such an entry, naming an entry with this address, and moving a named entry to it are refused before anything is stored and before the server is contacted. No token is saved, and the answer says to use the address that ends in `/api/mcp/assist`, in German and English, without the token.
- The path is read the way a server or a proxy in front of it may read it: `/api/mcp/`, `//api/mcp`, `/api/./mcp`, `/api/%6Dcp`, `/API/MCP` and the same with a query are all this address.
- An entry that an earlier version stored like this stays as it is: Pebbo changes neither its address nor its token nor that it is named. Pebbo does not connect to it, lists no tools, reads no devices, runs no action and lets no public host through the network guard for it, also after a restart. It shows the reason. You can change its address, withdraw **Als Home Assistant führen**, switch it off, rename it, change who may use it, or remove it. A new token, naming it again, switching it on and another way to write the same address are refused until then. For an entry called "Home Assistant", `pebbo setup --home-assistant-url <address>` also moves it to `/api/mcp/assist` and names it. An `https://` entry keeps its token for this one correction, an `http://` one needs HTTPS and a new token.
- Withdrawing **Als Home Assistant führen** from such an entry does not turn it into an ordinary server that is asked for every entity. Nobody set it up as one. Pebbo remembers that the word was taken back for this entry at this address and keeps refusing it, also after a restart, until its address is corrected or it is removed. To use that address as an ordinary server on purpose, remove the entry and add it again without naming it.
- Correcting the address and going back does not turn it into such a server either. Once an entry was refused for this address, changing its address back to it is refused before anything is stored, however the path is written and whatever the request says about the token, also after a restart and from another address in between. This holds for the same host and port as they are written: Pebbo compares the text, in lower case, and looks nothing up. Another name or IP address for the same Home Assistant, or another port, is another server to Pebbo, so do not move such an entry to `/api/mcp` under another name of your Home Assistant. Should the entry have that address again without the API, Pebbo does not connect to it. Naming the corrected address ends this: from then on the next point holds for it. The same holds through a [restored backup](backup.md#restore-a-backup): its review shows such an entry as one Pebbo does not connect to, never as the home's Home Assistant, and offers to leave out the whole entry but not the word alone.
- A named Home Assistant with the right address cannot be moved to `/api/mcp` either, unless the same request withdraws the word and gives the token again.
- After the address was corrected, name it as the home's Home Assistant again. Until then every action waits for the owner.
- **Als Home Assistant führen** holds for one address. When the address of a named entry changes and the same request does not name it, the word is put down, and it does not come back when the entry gets the earlier address again. Name it again, or name it in the request that changes the address.

What this rule does not cover: Pebbo only knows this one address of Home Assistant, and tells servers apart by host and port as written. Other paths are yours, for example behind a reverse proxy, and are used as entered. Pebbo cannot see which set of devices answers there. A server you never named as the home's Home Assistant is not checked either, whatever its path, and stays what you set it up as: every one of its actions waits for the owner's approval, but Pebbo reads the device list it offers. So do not add Home Assistant's `/api/mcp` as an ordinary server.

### A stored token stays with its address

A stored token is sent only to the address it was stored for. Changing the address of an entry that has a token, also one that cannot be read at the moment, is refused unless the same request says what happens to the token: in the control centre you type the token for the new address into the second field of **Adresse ändern**, and the API takes `token` with the new token, or an empty one to remove it. This holds for another scheme, host, port or user name and for another path on the same server, because a different service can answer there. The stored token is never shown and never filled in.

The one exception is the correction Pebbo asks for: an `https://` entry it refuses because of `/api/mcp` keeps its token when it moves to exactly `/api/mcp/assist` on the same server, without a query. `pebbo setup` follows the same rule: for any other address, also another path on the same host, it needs the token again.

### When the connection ends

A refused token, a certificate that is not right and an answer that redirects a request with a token end the connection at once, also when Pebbo only notices during a command. The integration shows the reason, its tools are gone, and Pebbo sends nothing more to it until you change the entry, choose **Neu verbinden** or restart Pebbo. A server that turns down a single request is still connected.

**When the server is just away,** for example because Home Assistant restarts or was off when Pebbo started, the integration shows **Nicht erreichbar**:

- With an `https://` address Pebbo connects again by itself: after 5 seconds, then after twice as long each time, up to every 5 minutes. Each attempt makes the same checks as any other connection. If the server then refuses the token, shows a wrong certificate or redirects, Pebbo stops trying.
- With an `http://` address, which only a server without credentials can have, Pebbo makes no attempts in the background. If its tools were already known, the next command or reading of the devices that is answered ends the outage. Otherwise choose **Neu verbinden**.
- Changing the entry, turning it off, removing it and **Neu verbinden** count at once, also during an attempt.
- Pebbo says that Home Assistant cannot be reached and does not guess how the devices are. Without a readable device list an action still needs the owner, as [the rules](approvals.md) say.
- Nothing is caught up afterwards: no command and no step of a routine. A request that waits for an approval still runs only after a yes, and only while it is valid.

## How Pebbo uses it

- **Actions:** each Home Assistant tool appears to Pebbo as `<name>_<tool>`, for example `home_assistant_HassTurnOn`, with Home Assistant's description and parameters. When the action agent picks one, the registry checks the permission, Pebbo calls the tool and says Home Assistant's short answer, or "Erledigt." when there is none, right after its own answer. A failed call is "Das hat nicht geklappt." If the server cannot be reached and nothing was sent, Pebbo names it and says that it did nothing.
- **Device states:** if the server offers Home Assistant's `GetLiveContext` tool, Pebbo does not offer it as an action. Instead, for a recognised household member, it adds a compact list of the exposed devices and their states, grouped by room, to the conversation context (refreshed at most every 30 seconds, after every device action, and cut to about 1200 characters). That lets Pebbo answer "Ist das Licht im Wohnzimmer an?" truthfully. The action agent and the routine teacher get the same list, so they pass a device's exact name and a room as the area: "Mach das Licht im Wohnzimmer an" becomes `HassTurnOn` with `name: Deckenlicht, area: Wohnzimmer` instead of a device called "Wohnzimmer", which Home Assistant does not find. Guests never get this list.
- **A second look before acting:** a small model sometimes picks a tool for a question such as "Ist die Stehlampe noch an?". Before an integration's tool runs in a conversation, a separate short request to the model reads the sentence again together with what the call would do ("Stehlampe ausschalten"), and the tool runs only if the person asks for exactly that now. In doubt, or if the request fails, nothing happens and Pebbo says so (decision 103). If you speak again, say "Stopp" or the conversation ends before the tool has started, it is not started (decision 100). Tools the server marks as read-only (`readOnlyHint`) run without it. Routines run without it as well, because the person agreed when saving them.
- **Speaking again before it is done:** Pebbo answers while it still decides, so you can speak again before the device was told anything. "Mhm", "okay" or "danke", another single word that is no stop word, and Pebbo's own voice in the microphone change nothing. At the end of a new request they belong to it. A single other word such as "Morgen" right before a new request could change what it means ("Morgen ... mach das Küchenlicht an"), and it could also be someone else's. Pebbo then does nothing for that request and asks you to say it again in one sentence. This holds until nobody has spoken for 5 seconds, or until a "Stopp" or "Warte mal". A word that Pebbo itself said in the last 8 seconds counts as its own voice: if Pebbo just said "morgen", a "Morgen" from you has no effect, and neither has one that is followed by more than 5 seconds of silence. The next request can then act at once, without that word. With anything else Pebbo does not start the action, and if it was not a stop, it says after its next answer that it left it undone. It says this only to the same recognised person, in the same conversation. There are two limits:
  - **Pebbo has to notice that you speak.** If you have begun to speak when the call is about to be sent, Pebbo waits until it has understood you (up to 4 seconds after you stop, 10 seconds in all). If it does not understand you, it does nothing more for that request and says so, whatever is said later. After such a wait Pebbo reads the device list once more from Home Assistant before it judges the call. For the initial check without a wait, a reading of the last 30 seconds is used, except for a request to play something, which always reads the list again ([choosing a player](#choosing-a-player)). The voice detection needs about 0.2 seconds to notice speech, so a "Stopp" begun in the very last moment comes too late.
  - **A call that was sent is not taken back.** Pebbo cannot undo what a device has done. Say what you want instead, for example to switch it off again.
- **Approvals:** right before a tool runs, Pebbo checks what the call reaches in the device list. Lights, switches, media players and the like run at once. Locks, alarms, doors, gates, valves, scripts and devices of an unknown kind wait for the owner's approval, a device that is not in the list is refused, and without a current device list every device action waits, except a request to play something, which is refused. The owner can set this per device and per tool. All of this holds only for the integration named as the home's Home Assistant (step 4); every action of any other server waits for the owner. What Pebbo checked before connecting to the server is checked once more right before the call is sent: the phone or voice it came from, the person's role, the tool, the rules, a given approval and the targets in a device list read in that session. See [approvals](approvals.md).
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
| Comes while the device list cannot be read, or Home Assistant offers no device list (`GetLiveContext`) | "Welche Lautsprecher bereit sind, sehe ich gerade nicht. Versuch es bitte später noch einmal." If Home Assistant did not answer at all: "Home Assistant ist gerade nicht erreichbar. Getan habe ich nichts." |

- An unavailable player still counts in its room: with two players of which one is off the network, Pebbo asks which one is meant.
- A group is a player with a name of its own in Home Assistant. Ask for it by that name. Pebbo does not check whether each member of the group is available.
- Pebbo reads the device list for each such request, and once more in the connection that sends it. The [last check](approvals.md#what-an-approval-is-bound-to) before every call to an integration then goes by that second list. If the player went away, the request now fits another or a second player, or a permission was withdrawn in between, nothing is sent. Without the list nothing is sent either, also if the second reading fails or takes too long, and no approval changes that.
- This also holds for a request that waited for a yes. It then ends as `invalid`, and the person has to ask again.
- In a routine, a request to play something passes the same checks on every run. The owner's approval of the routine never covers it, because Pebbo does not spell out such a step when it reads the routine back: if a rule makes it wait for the owner, it waits on every run. If it needs no approval, it does not depend on the routine once the run has started: pausing or changing the routine while the step connects does not stop it.
- What was withdrawn comes first: someone who may no longer use the integration hears that and nothing about the player. A rule that refuses the tool or the player always gets the same answer, "Das darf ich nicht.", whether the player exists, is available or can be read at all ([the owner's rules](approvals.md#the-owners-rules)).
- Home Assistant's device list names a player, its room and its kind, but carries no identifier. Pebbo therefore notices a player that got another name, another room or a namesake, not one that was replaced by another player with the same name in the same room.
- Pausing, resuming, skipping, the volume and switching a player on or off work as before, also for several players at once.
- This holds for the integration named as the home's Home Assistant (step 4). A request to any other server waits for the owner's approval and is then sent as approved, without a look at its players. The last check before sending applies there as well.

There is no default player per person or room yet. That a request was sent does not prove that music is heard: the choice was tested with simulated players only, not with a real Home Assistant, Music Assistant or loudspeaker.

## Other MCP servers

Any MCP server with Streamable HTTP can be added the same way. Pebbo applies the same rules to it: its tools get the server's permission, its address must be in the home network and its token is never shown again. Check what a server's tools can do before adding it. Pebbo cannot look into these tools, so each call waits for the owner's approval until the owner makes a rule for the tool ([approvals](approvals.md#the-owners-rules)). A server that offers tools with Home Assistant's names and a device list is no exception. Its device actions wait even with a rule that allows them, until the owner names it as the home's Home Assistant, because Pebbo cannot tell whether a lock is among the devices. The rule holds for the tool as it is listed then: its name, description and parameters, not what it does.

Pebbo shortens tool names and replaces some punctuation with underscores. If two names in the same list become identical, Pebbo skips both. Built-in tools keep their names. The first integration to register a name keeps it across restarts, even when switched off or unreachable, until the owner removes the integration. The control centre warns beside the affected server. If two updates start together for one server, the second waits for the first. Other tools remain available. Give the other server or tool a distinct name near the beginning and reconnect.

An approval or a routine refers to the original MCP tool name on that server. Another tool with the same shortened name cannot take its place. If the original name changes, review the new tool and teach the routine again. An older step without such a reference can also get it from the owner's [device review](approvals.md#reviewing-an-older-routine). Changing the token or permission of the same entry does not change the tool's identity, and permissions and approvals still apply. A new address is another server: a routine that uses the entry needs a new preview and approval there. Replacing the token alone does not cancel a pending approval. As before, renaming a server can change the prefix of the tool name. A routine that uses the old prefix then reports the tool as unavailable.

Older routines keep their approvals. Before matching an older step or an owner's rule for a tool, Pebbo tries every enabled server. A failed connection counts as an attempt. A cancelled check needs another try. Pebbo uses the last successful tool list of each server, including servers now offline. For example, “Home” does not compete with “Home 2” for a tool it never listed. If a server has never answered, a listed tool with a longer matching server prefix takes precedence. An equally long or longer possible prefix needs a list to settle the choice. Reconnect the matching servers first. If the name still clashes, give the servers distinct prefixes.

Once a live tool is unambiguous and its server entry existed when the routine was created, Pebbo records the server and original tool name. An update from either server can settle the choice. Before this first match, removing a competing server or replacing a tool under the same shortened name can affect which tool the routine uses. Protected steps still require the approved settings. An older rule for a tool carries over only if the tool and settings match at the first unambiguous check.

### Public addresses

An MCP server outside the home network is refused unless **Öffentliche Adresse erlauben** is switched on for it. Only then does Pebbo add exactly that host to its network guard. The control centre shows every allowed public host next to its server ("Öffentliche Adresse erlaubt: …"), and the host is removed from the guard again when the server is switched off, changed or removed. Withdrawing permission takes effect even while a server is still sending its tool list. Public access is off by default and is unnecessary for Home Assistant at home.

It is allowed for one host, compared as written: in lower case, without a dot at its end, with an IPv6 address in its short form (`[2001:db8:0:0:0:0:0:1]` and `[2001:db8::1]` are one host) and without looking anything up, so a name and the IP address behind it are two hosts. When the address of an entry changes to another host, it is switched off unless the same change allows it again: in the control centre with the switch in **Adresse ändern**, which is off as soon as the address names another host, and in the API with `allow_public`. The switch in **Adresse ändern** is on by itself only for the host it is stored for. That is the host the control centre shows as allowed ("Öffentliche Adresse erlaubt: …"), and for an entry that is switched off or that Pebbo does not connect to, where nothing is let through and that line is missing, the host of its address: the switch shows what is stored and what holds again once the entry is switched on or corrected. The API says both, `public_host` for what is let through now and `allowed_host` for what is stored. For every other address the switch is off, and off is then what holds after saving, unless you switch it on for the address typed there. What the page shows before saving and what holds afterwards are the same. An address from an earlier version that can be read as more than one server names no host for which anything was allowed: when it changes, what was allowed ends, also for a request that does not mention it. A request that does not mention it, also one that only gives or removes the token, never opens the network guard for the new host, and going back to the earlier host does not bring it back. Another path or port on the same host keeps it, also for an entry that is switched off or not connected to. A refused change leaves address, token and this switch as they were.

### Addresses have to be clear

A browser, Python and the operating system do not read every address the same way. So a new address is taken only if all of them find the same server in it: `http://` or `https://`, as the host a name of letters, digits, hyphens, underscores and dots or an IP address in its usual notation (`192.168.1.20`, `[fd00::20]`), and optionally a port. Refused before anything is stored or contacted are a backslash, a space or a character that cannot be printed anywhere in the address, also in its path, a host that is a number in another notation (`0x7f.1`, `127.1`, `2130706433`), letters outside ASCII or `%` in the host (write an international name in its `xn--` form), a dot at the end of the host, an IPv4 address or a zone inside an IPv6 address, an empty port and more than one `@`. Nothing is looked up for this check. Apart from that the path stays yours.

An entry that an earlier version stored with such an address stays as it is. Pebbo does not connect to it and lets no host through the network guard for it, the control centre and `pebbo doctor` say why, and you can correct its address, switch it off or remove it. `pebbo setup --home-assistant-url` refuses such an address as well.

## Troubleshooting

| Shown in the control centre | Meaning |
| --- | --- |
| Noch nicht verbunden. | Pebbo has just started and has not reached the server yet. The page updates by itself. |
| Nicht erreichbar | Pebbo could not connect. Check the address, the port and that Home Assistant is running. |
| Der Server hat den Zugangstoken abgelehnt. | The token is wrong, revoked, or its user is not an administrator while the server requires one. |
| Diese Adresse liegt nicht im Heimnetz. | The address resolves to a public IP. Use the local address of Home Assistant. For a server that really is outside the home network, switch on **Öffentliche Adresse erlauben** in **Adresse ändern**. It is off again after a change to another host. |
| Diese Adresse lässt sich nicht eindeutig lesen. | The address can be read as more than one server, see [addresses have to be clear](#addresses-have-to-be-clear). Write it as `http://host:port/path`. |
| Diese Adresse finde ich nicht. | The host name cannot be resolved. Use the IP address instead, for example `192.168.1.20`. |
| Diese Adresse erreicht in Home Assistant alle Entitäten. | The home's Home Assistant has the address `/api/mcp`, or had it when **Als Home Assistant führen** was withdrawn. Change it to end in `/api/mcp/assist` with **Adresse ändern**, then choose **Als Home Assistant führen** again. |
| Der gespeicherte Zugangstoken gilt nur für die bisherige Adresse. | The address was changed without a token for the new one. Type the token for the new address into the second field of **Adresse ändern**. |

At `DEBUG`, Pebbo logs that a tool of an integration is called, with the number of the server and the name of the tool. It never logs the arguments of a call, what the server answered or a token, at any level: an argument can be a code or a name, and an answer the state of a device. An error of a call is logged with its kind only, and errors that the MCP client library reports show their kind and their place in the code, also at `DEBUG`.
