# Running Pebbo on a PC

The whole conversation runs on one PC: the core with speech recognition, the language model and speech synthesis, and the PC app in the browser.

## Requirements

- Windows or Linux with an NVIDIA GPU with 8 GB of memory (tested on an RTX 4070 laptop GPU). Speech synthesis runs on the CPU.
- [uv](https://docs.astral.sh/uv/), Node.js 22.13 or newer with Corepack, and [Ollama](https://ollama.com).
- A microphone and speakers or headphones. Headphones avoid echo, but echo cancellation in the browser and Pebbo's echo filter also work with speakers.
- [Git](https://git-scm.com), to get Pebbo and its updates.

That is enough for conversation, memory, reminders and routines that speak. Some parts need more:

| Part | Also needs |
| --- | --- |
| [Smart home](smart-home.md) | A Home Assistant you already run, with your devices |
| [Music](smart-home.md#music-through-music-assistant) | Music Assistant inside it, a player, and an account if you use a music service |
| [Phone app](phone.md#building-the-app) | A phone, and a computer to build the app. An iPhone needs a Mac and an Apple ID. There is no store release |
| [The app away from home](relay.md) | A small server of your own with a name and a certificate |
| [Outside provider](providers.md) | An account and key for each person |
| [A second Pebbo](office.md) | A second installation, on the same network or a private VPN |
| [Pebbo's own body](../hardware/README.md) | Parts that should not be bought yet |

## One-time setup (needs internet)

The [guide for the owner's agent](owner-agent.md) covers the same steps in more detail, with hardware selection.

```sh
git clone https://github.com/FitimF13/pebbo.git
cd pebbo
corepack enable                        # makes pnpm available
pnpm install
pnpm --filter @pebbo/web build

cd core
uv sync --extra gpu                    # without an NVIDIA card: uv sync
uv run pebbo setup                     # local only, safe to repeat
ollama pull ministral-3:8b
uv run pebbo setup --download-models   # the only setup step that downloads
uv run pebbo doctor
```

`pebbo setup` creates the data directory, `settings.json` and the database. With `--dry-run` it only shows what would change, without looking up any host name. It never downloads or deletes anything on its own, and a second run keeps your settings and data. `pebbo doctor` checks the instance without changing it and says how to fix each problem. It contacts only Pebbo and Ollama at their configured addresses and the MCP servers you added, and skips servers with an allowed public address and [compute devices whose stored address is no longer accepted](compute.md#after-an-update-an-address-pebbo-no-longer-accepts). It does not contact a server the core does not connect to either, and reports it as an error with the correction: the home's Home Assistant with the address for every entity, and an address that can be read as more than one server, see [smart home](smart-home.md#the-address-of-the-homes-home-assistant).

The doctor reports two things about the core separately. `port` says whether Pebbo can listen where `host` and `port` point, or already runs there. `control_centre` says where the control centre and the PC app open in a browser, or that they cannot be opened. That happens when `host` is one address of the home network: Pebbo then runs and bodies and phones connect, but the control centre and the PC app, which have no sign-in, answer only at `127.0.0.1` or `localhost` on this computer, where Pebbo does not listen. The fix is `uv run pebbo setup --set host=127.0.0.1` and a restart, or `host=0.0.0.0` if bodies, phones or another instance connect. To find out, the doctor asks only the address in `host` for `/health`. It changes no setting and nothing in the operating system.

The doctor never checks a default in place of what you configured. If `settings.json` cannot be used, or a `PEBBO_*` variable has a value the doctor does not accept, it cannot tell which addresses, models and files this instance uses. It then reports the setting or variable, adds `not_checked`, contacts and probes nothing, and leaves out the speech language, the graphics card, the models, the compute devices, the port, the control centre, the smart home and the web app instead of calling them fine. Correct what it names and run it again. In a restored instance that is still [held back](backup.md#restore-a-backup) the doctor checks none of this either, and reports `restore` in place of `not_checked`. It names one thing more there when the settings can be used: the speech language, which is a setting and not a path or an address. While the database cannot be read, `setup` can refuse to change a setting, so the doctor leaves the language out as well and says that a setting is corrected once the database can be read. After a change that was cut off, `setup` still [accepts it in a restored instance that is held back](backup.md#if-the-review-cannot-read-the-instance). In every state it checks the settings, the data directory, the database and the stored credentials, which are the instance's own files.

The doctor is stricter here than `pebbo serve`. Before they start, `serve` and `download-models` check less: an unusable `settings.json` always stops them, a `PEBBO_*` variable only in a few cases, such as an address for the language model that Pebbo does not accept, a port that is no whole number, a speech language Pebbo does not know or a network path for a speech model or voice. This says nothing about the rest. With another variable the doctor reports, Pebbo may still stop later, when it opens its port or loads a model, or go on with a value you did not mean. So correct every setting and variable the doctor names, and do not take a start as proof that a value is fine.

If the data directory is missing, `doctor` stops without probing services or models. `download-models` and `serve` create a missing directory before starting work. It can remain even if a download fails. This keeps a [concurrent restore](backup.md#restore-a-backup) from becoming the instance of a command that already started.

`pebbo setup --download-models` (or `pebbo download-models`) downloads Whisper and the Pocket TTS model and voice for the [speech language](#speech-language), German by default, from Hugging Face, the CAM++ speaker recognition model from the sherpa-onnx releases on GitHub, and then creates the Ollama model `pebbo-ministral` with a small context window. During this step the network guard allows only [the hosts of this step](#while-you-install). If your network needs a proxy for this (`HTTPS_PROXY`), write it with its IP address in the home network, because its name is not looked up. The speaker recognition model is always downloaded directly, without a proxy, and only over HTTPS; a download that did not arrive whole is removed. A model that exists in Ollama is kept, so choose a new `PEBBO_LLM_MODEL` name after changing `PEBBO_LLM_BASE_MODEL`. If the language model runs on another computer, nothing is created here. If Ollama or the base model is missing, the command says so and ends with exit code 1, and the speech models stay downloaded. `ollama pull` is Ollama's own download and not covered by Pebbo's guard.

On Windows, `uv sync --extra gpu` is all the graphics card's libraries need besides the NVIDIA driver. Every command puts the `nvidia\*\bin` directories of the Python environment it runs in at the front of its own `PATH`, once each, and leaves all other entries as they are. This lasts only for the command and the programs it starts; the settings of Windows and your user variables are not changed. Libraries in other Python environments or on `PYTHONPATH` are not added. If the path of the environment contains a semicolon, its libraries cannot be added to `PATH`, so keep Pebbo in a directory without one. Without the extra, nothing is added and speech recognition runs on the CPU with `PEBBO_WHISPER_DEVICE=cpu`, or with `auto` when there is no NVIDIA graphics card.

Let Ollama answer two requests at once, so Pebbo can decide what to do while it answers: set the user environment variable `OLLAMA_NUM_PARALLEL=2` and restart Ollama (on Windows: quit the Ollama tray app and start it again).

## Start

```sh
cd core
uv run pebbo serve
```

Pebbo serves the PC app built in `apps/web/dist` by itself. If something is missing, `serve` stops and points to `pebbo doctor`. It runs as long as its window is open; Ctrl+C stops it.

Ctrl+C in its window stops Pebbo. From then on no reminder, no routine and no new request takes effect, also in a conversation that is still open. What is already on its way gets a few seconds to finish. Reminders that were due meanwhile follow after the next start, routines do not.

Open <http://127.0.0.1:8100>, click **Pebbo aufwecken** (Wake Pebbo up) and allow the microphone. Then say "Hey Pebbo" and talk. **Abbrechen** stops waking up.

The page and the control centre speak German and English. They start in the language of your browser, and the switch **Deutsch / English** at the top changes it. This guide names the German buttons. The switch changes only what this browser shows, never the [language Pebbo listens and speaks in](#speech-language). Captions and what Pebbo writes itself, such as the description of a routine, are in the language Pebbo speaks.

## First use: people and voices

1. Open the control centre with the button **Kontrollzentrum** (Control centre) in the top right corner (or <http://127.0.0.1:8100/#/control>) and enter your first name. You become the owner. Invite other household members there.
2. Wake Pebbo and introduce yourself with your name and the permission in one sentence: "Hey Pebbo, ich bin Sara und du darfst dir meine Stimme merken." Without the permission Pebbo asks for it and stores nothing. With it, Pebbo thanks you and points to the control centre, where a request appears at the top. Confirm it, only if you know who spoke. If nobody with that name was invited, invite them first. If no request appears, the note under **Personen** (People) says why: Pebbo does not say it aloud, because it cannot know yet who is speaking. If Pebbo has heard too little of your voice, or two voices in the same sentence, it asks you to say your name again in a whole sentence. A misheard name ("sarah", "Zara") is matched to the closest household member.
3. From then on Pebbo recognises your voice and gets better with every sentence. You can only agree for yourself: in this sentence, on your own paired phone or, as the owner, with the switch **An der Stimme erkennen**. The voices of children are not stored, see [consent](voices.md#consent-to-voice-recognition). The switch turns recognition off for any person. That deletes their stored voice, so they have to introduce themselves again later. Switching it off, **Stimme vergessen** (Forget voice) and removing a person also delete the open requests in their name and those of new voices without a profile, who then introduce themselves again. Deleting the voice or the person also drops what they said in a conversation that is still going on. Unknown voices are treated as guests: they can chat, but Pebbo does not store or reveal anything personal for them. If a guest asks Pebbo to remember or plan something, Pebbo always gives the same answer: it has to recognise the voice for that, and either the control centre shows what happens next or the guest says their name first. When a guest joins your conversation, Pebbo sets aside what you said before, so the guest does not hear it.
4. Say personal requests in one go, and let others finish first. If you pause, Pebbo has to recognise each part by itself, and a word from someone else in between makes it ask again. A short "Hey Pebbo" before the pause is fine, "Pebbo, ja" is not. Two people who talk without a pause between them sound like one voice to Pebbo.

## Memory and reminders

Pebbo has no command words. After every sentence it decides from the conversation whether to use one of its tools, and confirms in its own words what it did.

- "Merk dir, dass ich Kaffee ohne Zucker trinke" stores a fact for the person speaking. After "Vergiss das" Pebbo names the last one, asks whether to forget it, and removes it after your yes. If Pebbo is still storing that one, could not store it, or someone else spoke in between, it deletes nothing and asks what you mean. If the conversation ends before Pebbo has decided, it deletes nothing and cannot ask any more. "Vergiss, dass ich Kaffee trinke" or "Ich trinke keinen Kaffee mehr" removes exactly "Trinkt Kaffee". For anything less exact, such as "Vergiss das mit dem Kaffee", Pebbo names the entry it found, "Soll ich «Trinkt Kaffee ohne Zucker» vergessen?", and removes it only after your yes. If you corrected something before and then ask to forget the old version ("Vergiss, dass ich Kaffee mit Zucker trinke"), the new one stays. A plain "Ja, lösch sie" or a reason ("Lösch die Erinnerung, ich muss nicht mehr zum Zahnarzt") deletes no fact. If Pebbo finds no entry to ask about, it asks you to say it in a sentence of its own, or to ask first what it knows about you and then use those words, also when you speak English and the fact is stored in German. The exact rules are in [forgetting and quotes](forgetting.md). "Ich trinke ihn jetzt ohne Zucker" updates the old fact.
- Lasting things mentioned in passing ("Mein Bruder Leon spielt Fussball") are stored quietly. The control centre marks them as learned in passing.
- "Erinnere mich in zehn Minuten an den Tee" or "Erinnere mich morgen früh ans Training" plans a reminder. "Morgen früh" means 07:30, "heute Abend" 19:00. Say "Erinnere mich dringend in zwei Minuten an Tee" to allow speech even during quiet hours. Pebbo confirms the priority, task and time. When it is due, Pebbo says the reminder out loud only if it recognised your voice in the last minutes and heard nobody else, not even a voice it was unsure about. Pebbo says one reminder at a time, shows no caption for it, and stops when someone starts to speak. Marking yourself away, switching spoken reminders or voice recognition off, or resetting your voice also stops a reminder already playing. Otherwise it waits in the phone app, and a few minutes after Pebbo said it, it appears there too, until you tap **Gesehen**. See [delivering reminders](delivery.md).
- Saying the same thing twice does not store it twice. A fact in the same words, or a reminder for the same task within ten minutes of an open one, is recognised and not stored again. A fact that differs from a stored one in a word or a character is kept beside it or replaces it, see [corrections](features.md).
- When a conversation ends, Pebbo keeps one or two things you said ("Sara sagte: «Mein Bruder Leon spielt Fussball.»"), so it knows what you talked about. It quotes only sentences in which it clearly recognised your voice, so very short ones are left out. Greetings, Pebbo's answers and what a guest said are not part of it. After "Vergiss das", "Behalte das für dich" or when you delete a fact, Pebbo stops using everything it quoted from you until then. This is called withdrawing: nothing is deleted, the entries stay visible to you, and Pebbo no longer gets them as context. "Lösch die Erinnerung an den Zahnarzt", "Mach das Licht aus" or "Vergiss nicht, dass ..." withdraw nothing and delete no stored fact. When you correct a fact, only the quotes that repeat the old version are withdrawn. Pebbo is told to prefer a stored fact to a quote that contradicts it. Withdrawn entries, and summaries from older versions, are marked "Frühere Zusammenfassung, Pebbo nutzt sie nicht mehr" and stay until you delete them.
- Pebbo is asked to answer in one or two short sentences, and longer when you want to know more ("Erklär mir das genauer"), ask for an overview or something is dangerous. The language model decides, so an answer can still turn out longer. Pebbo cuts nothing but closing phrases such as "Wie kann ich dir helfen?".
- The control centre shows everything per person and lets you delete or add entries and cancel reminders.
- All of this is stored in one local database (`%LOCALAPPDATA%\Pebbo\pebbo.sqlite3` on Windows, `~/.local/share/pebbo/` on Linux, or `PEBBO_DATA_DIR`). Voices are stored as numeric fingerprints, never as recordings. Access tokens and private calendar addresses are encrypted in it, see [stored credentials](#stored-credentials-and-their-key).

## Routines, calendar and the morning briefing

Details and more examples are in [routines, calendar and the morning briefing](routines.md).

- "Jeden Werktag um sieben sagst du mir guten Morgen" or "Wenn ich gehe und niemand mehr da ist, sag tschüss" teaches a routine. Pebbo reads it back and saves it only after your yes. "Probier es jetzt" shows what it would do, without doing it. This also works in the phone app's chat.
- Routines run in the core even when no language model is available. Spoken routines need a connected PC app or body and stay silent during quiet hours.
- "Trag mir morgen um neun den Zahnarzt ein" adds an appointment, "Was habe ich morgen?" reads a day. Today's appointments are part of Pebbo's context for the recognised person.
- The first time Pebbo recognises you on a day (from 05:00), it offers a short overview of the day if something is planned.
- The control centre has the sections **Routinen** (pause, resume, approve, test, delete, run log; the owner can also approve in the chat of their paired phone when Pebbo asks for it) and **Kalender** (appointments and read-only ICS subscriptions). A subscription outside the home network is contacted only after you switch on "Externen Host erlauben" for it.
- The run log of a routine tells two cases apart. **The whole routine was skipped** because the condition "der Besitzer die Routine freigegeben hat" was not met: the person who approved it is no longer the owner. The owner approves it again by pausing and resuming it. **A single step was held during the run** and shows "beim Lauf zurückgehalten, braucht eine Freigabe", while the other steps ran. The owner's approval covers a protected step, such as a lock, only in a routine that a time, sunrise or sunset alone starts; there, pausing and resuming renews it, for example after a device or a rule changed. If presence or a device starts the routine or is one of its conditions, the step needs an approval of its own on every run, and pausing and resuming does not change that. The same holds for scripts and tools Pebbo cannot look into. The owner gives these single approvals within five minutes, in the [phone app](phone.md#approving-on-the-phone) or in the section **Freigaben** of the control centre. The run log says whether a request of this routine is open. Whether the step was carried out after a yes is shown with the request and not in the run log, see [approvals](approvals.md#deciding-in-the-control-centre).

## Smart home and music

Pebbo controls lights, switches and media players through Home Assistant's MCP server, and music through Music Assistant inside Home Assistant. Add Home Assistant in the control centre, section **Integrationen**, with its address (for example `https://home.example.net:8123/api/mcp/assist`) and a long-lived access token. The address has to be an `https://` one, because Pebbo sends a token over HTTPS only, see [use HTTPS](smart-home.md#use-https). Then say what you want, in any words: "Mach das Licht im Wohnzimmer an", "Ist die Stehlampe noch an?" or "Pause die Musik". Pebbo knows the current state of the exposed devices for recognised household members, never for guests. MCP servers must be on the home network unless the owner explicitly allows a public address. See [smart home and music](smart-home.md) for the step-by-step setup.

No Home Assistant yet? Pebbo can only connect to one, not install it. A Home Assistant and Music Assistant of its own are [in preparation](home-stack.md) and not meant for use yet: they were never started with the real images. Until then, install Home Assistant with its own instructions, or use Pebbo without a smart home.

## A Pebbo body

The physical Pebbo (an ESP32-S3-BOX-3 in a printed case) connects to the running core over Wi-Fi and pairs with a code shown on its screen. See [Pebbo bodies](devices.md) and the [hardware](../hardware/README.md).

## The phone app

Start the core with `PEBBO_HOST=0.0.0.0`, open the control centre, go to **Geräte** and create a code for a person under **Handys**. Scan the QR code with the phone's camera to open the Pebbo app, or type the address and the code in the app. The control centre shows how long the code is valid and says why when it is over. Restarting the core ends every open code, see [when a code ends](phone.md#when-a-code-ends). The phone then chats with Pebbo as that person and shows their reminders and memories. Building and installing the app is described in [phone app](phone.md#building-the-app).

## Stored credentials and their key

Pebbo encrypts the credentials it has to use again: access tokens of integrations, the addresses of calendar subscriptions (a private calendar link contains a secret), each person's key for an [outside provider](providers.md), the key for a [relay](relay.md) and the token for a second instance. Tokens that Pebbo only checks, such as those of phones and [Pebbo bodies](devices.md#pairing), are stored as hashes. The key is created with the first credential and lives outside the database, in the `keys` directory of the data directory:

| | Windows | Linux |
| --- | --- | --- |
| Key file | `%LOCALAPPDATA%\Pebbo\keys\keyring.json` | `~/.local/share/pebbo/keys/keyring.json` |
| Who can read it | Your user, the system and administrators. The `keys` directory takes over no access rights from the directory above. | Only your user: the directory has mode 700, the file mode 600. |

With `--data-dir` or `PEBBO_DATA_DIR` the `keys` directory is inside that directory. `pebbo doctor` checks the stored credentials and warns when the access rights of the key let other users of the computer read it. On Linux it looks at the rights for the group and for everyone, not at extended access lists. On Windows it recognises access for groups that stand for many accounts, such as Everyone or Users, but not access that was given to one other named account. A `keys` directory you copy or restore yourself keeps the access rights you give it. On Linux the data directory must be on a file system with hard links, otherwise no key can be created and Pebbo refuses to store credentials. `pebbo secrets migrate` cannot make its copy of the database there either and changes nothing.

- **Back up with `pebbo backup create`.** It puts the database, the key and the settings into one encrypted file, and `pebbo backup restore` puts it into a new directory, see [encrypted backups](backup.md). If you copy files yourself instead, copy the `keys` directory together with the database. The database alone does not reveal the encrypted credentials, and without the key nobody can read them, including you. Keep a copy of the key as safe as a password.
- **The key is protected by the access rights of its file only,** not by a passphrase. Whoever can read your data directory as your user can read both the key and the database.
- **If the key is missing, damaged or from another instance,** Pebbo still starts and talks. The integrations, calendars, handoffs, outside providers and the relay that need a stored credential are off, new credentials are refused, and nothing is overwritten. `pebbo doctor` says what is wrong. Restore the `keys` directory from your backup. In a restored instance that is still held back, restore the backup again into another new directory instead. If the key is lost for good, remove the affected integrations, calendar subscriptions, the relay and the other instance in the control centre and add them again (the operator of the relay then needs the new line), and withdraw each consent for an outside provider and give it again with the key. Pebbo makes a new key only when no stored credential needs the old one.

### After updating from an earlier version

Earlier versions stored these credentials as they were entered. Pebbo keeps working with them and never converts them on its own. Until you convert them, credentials you add are stored the same way. `pebbo doctor`, `pebbo setup` and the log of `pebbo serve` point them out. Convert them once:

```sh
uv run pebbo secrets migrate --dry-run   # shows what would happen
uv run pebbo secrets migrate
```

The command works in this order:

1. It takes the database for itself. A running Pebbo keeps working and reading. If it wants to store a credential in that moment, it waits for the command and then stores it encrypted. If Pebbo or a second command holds the database for longer than ten seconds, the command stops without changing anything.
2. It copies the database to `backups` in the data directory and checks the copy as it is on the disk. Until then the name of the copy ends in `.unfinished`.
3. It encrypts all credentials in one step. In the same step it clears the last error message of each calendar subscription, because earlier versions stored messages that can quote the address. The next sync reports a problem again, without the address. If anything fails, or the command is stopped, none is changed and the command can be repeated.
4. It rewrites the database file. SQLite keeps what a row held before in places of the file that are no longer in use, so until this step the file can still contain credentials as they were entered. If the step fails, for example because the disk is full, the command and `pebbo doctor` say so, and running `pebbo secrets migrate` again does it.

With a small database all of this takes a moment. With a large one, a running Pebbo waits a few seconds in steps 2 and 4, and something you do in that moment can fail and has to be repeated. Stop Pebbo first to avoid that.

The copy in `backups` is not an [encrypted backup](backup.md#not-the-same-as-the-copies-in-backups). It still contains the credentials, and earlier calendar error messages, unencrypted. Delete it once Pebbo works. `pebbo doctor` reminds you of such copies as long as they exist.

#### If the command was interrupted

If the process was killed or the power failed, run the same command again. It first undoes what was not finished and then starts over. Starting Pebbo undoes it as well. Until then:

- **Keep `pebbo.sqlite3` and `pebbo.sqlite3-journal` together.** The second file is the journal of the unfinished change, and SQLite needs it to restore the state from before. Do not delete it, and do not copy, move or replace only one of the two.
- `pebbo doctor` and `--dry-run` only read, so they cannot undo the change. They say that it was interrupted and change nothing. Until it is undone nobody can tell whether the instance is a [restored one that waits for its release](backup.md#if-the-review-cannot-read-the-instance), so `doctor` checks no models, services or port, and downloads and new services are refused.
- An interrupted copy keeps the ending `.unfinished`. It is no backup, and it can contain credentials unencrypted. `pebbo doctor` names it, and no command deletes it, because another one could still be writing it. Delete it yourself when no `pebbo` command is running.
- Every further attempt to encrypt makes another copy in `backups`.

#### Going back

1. Stop Pebbo.
2. Move `pebbo.sqlite3` and every file next to it whose name starts with `pebbo.sqlite3-` (`-journal`, `-wal`, `-shm`) into another directory, all together. A journal that is left behind belongs to the old file, and SQLite would write its contents into the copy and damage it.
3. Copy the copy from `backups` to `pebbo.sqlite3`, on Linux with `cp -p` so it stays readable for your user only. Copy it instead of moving it, so you still have it if something goes wrong. Never use a file that ends in `.unfinished`.
4. Leave the `keys` directory as it is.

What you changed in Pebbo after the copy was made is not in it. This also holds for pairings: a Pebbo body that you removed since then is paired again. Therefore remove all bodies in the control centre afterwards and [pair them again](devices.md#pairing), and check the list of phones as well.

What the command cannot clean up:

- **Other copies:** the copy in `backups`, and every backup, synced folder or snapshot that holds the database from before.
- **The disk itself:** while SQLite changes the database it writes the earlier contents into a journal file next to it, or into a write-ahead log if someone switched that on, and deletes that file afterwards without overwriting it. The places the database file used before are released the same way. A solid-state drive, a file system that copies on write and a virtual disk keep earlier contents for an unknown time. Pebbo cannot erase any of that.
- **Credentials removed before the migration:** a credential you change or remove is overwritten in its row, but an earlier copy of it can remain elsewhere in the file until the migration rewrites it. Versions before this one did not overwrite it at all. If you removed all of them before you ran the command, it finds nothing to encrypt, says that the database file was not rewritten, and leaves such remains in it. Neither it nor `pebbo doctor` can recognise them.

If someone else may have had access to the computer, the disk or such a copy, replace the credentials where they were issued, for example in Home Assistant.

### A new key

```sh
uv run pebbo secrets rotate
```

This adds a new key and encrypts every stored credential with it, again all or none and with the database taken for itself as above. Two such commands at the same time run one after the other, and each keeps the keys of the other. Earlier keys stay in `keyring.json`, so a backup of the database from before the change can still be read. If the command is interrupted, no credential is lost and running it again finishes the change, see [if the command was interrupted](#if-the-command-was-interrupted). Make a new [backup](backup.md) afterwards. If someone may have copied the key and the database, also replace the tokens where they were issued, for example in Home Assistant.

Both commands accept `--json` and `--data-dir`, contact nothing and never print a credential or a key. A new key and a new copy are written to the disk before anything depends on them. On Linux this includes the directory entry. Windows offers no such step for a directory, so there a power failure in that moment is covered by the file system's own journal only.

## For smooth conversations

- Speech recognition and the language model share the GPU. Close other GPU-heavy programs (for example Blender, games or video editors) while talking to Pebbo. With less than about 1.5 GB of free GPU memory, Windows moves model memory to system RAM and answers can take many seconds.
- Run the laptop on power and in its performance mode (on Lenovo Legion laptops Fn+Q until the performance mode is shown). Power-saving modes limit the GPU to a fraction of its speed.

## What to expect

- Pebbo sleeps until it hears "Hey Pebbo". After that, the conversation stays open for 20 seconds after the last activity, so follow-up questions need no wake phrase.
- "Stopp", "Halt" or "Ruhe" end the conversation at once. "Tschüss", "Gute Nacht", "Goodbye" or "Good night" end it after a short goodbye. A goodbye you only speak of does not ("Sag Anna gute Nacht", "Create a good night routine"), and neither does a time ("Verschiebe den Termin bis morgen"). If Pebbo goes on listening after your goodbye, say "Tschüss" once more on its own. What the same sentence asked for ("Mach das Licht aus, gute Nacht") is still done and confirmed first, for at most 10 seconds after Pebbo's goodbye. After that Pebbo is silent, even if the command had already been sent, so look at the device if you hear no confirmation. "Danke" and the same word Pebbo has just said goodbye with change nothing in that time. A stop, a goodbye in another word ("Ciao") or a whole sentence ends it and drops what has not started yet, and "Hey Pebbo" begins a new conversation. Saying "Tschüss Pebbo" or "Danke, Pebbo" once more does not wake it. A new routine needs your yes, so teach it without a goodbye in the same sentence. **Schlafen legen** in the app disconnects Pebbo and turns the microphone off, **Stummschalten** mutes it, on Pebbo's page and in the control centre. A muted Pebbo glows red and shows a crossed-out microphone. It stays muted if the connection breaks off and you wake it again.
- When people talk to each other near Pebbo, it stays silent if the sentence is clearly not meant for it.
- A timer ("Stell einen Timer auf zehn Minuten") belongs to the page or body you set it at and is gone when that disconnects, for example with **Schlafen legen** or when the core restarts. Muting the microphone does not stop it. "Stopp den Timer" cancels it while Pebbo is awake, a moment after Pebbo has stopped. See [timers](features.md#timers).
- "Mhm", "ja" or "genau" while Pebbo talks, thinks or still has something to do for you do not interrupt it. A real sentence does, and Pebbo answers it; if you cut Pebbo off, it remembers what it had begun to say. "Warte mal", "Moment", "wait" or "hold on" on its own stops Pebbo without an answer, so you can go on.
- Pebbo's light, body, face and the text below it show what it is doing: asleep, waking up, waiting for "Hey Pebbo", ready, listening, thinking, speaking, muted or not connected. The face shows the emotion of each answer. The mouth follows the sound the browser receives and nearly closes between syllables. It eases back to the expression after the last sounds. Tests use synthetic sound blocks. Speaker timing remains unmeasured.
- The captions show a sentence once Pebbo takes it up, and what Pebbo says. What the microphone hears besides that is not shown and not sent to the page: talk while Pebbo sleeps, "mhm" into an answer, Pebbo's own voice from the loudspeaker and a reminder said to one person ([what the PC app is told](delivery.md#what-the-pc-app-is-told)). An echo that is misheard or begins late can still be taken for a guest's speech. Then it is shown and can do what a guest may do ([limits](delivery.md#limits)).
- If Pebbo cannot talk, the text says why and what to do, for example when the browser blocks the microphone, no microphone is connected, another program uses it, or the core is not running.
- **With a screen reader, use headphones.** Pebbo hears what comes out of the loudspeakers. Each of the page's own notices, questions, errors and section titles is worded so that it does not wake Pebbo on its own. Other things can: several texts in a row, because Pebbo joins short pieces of speech, a text it hears only from the middle on, names someone chose, the content of entries, messages the page quotes from the core, what the screen reader adds, and what you move to yourself, such as the window title. In an open conversation Pebbo can take the screen reader for a person.
- **Weniger Bewegung** (Less motion) in the control centre stops all animations. If your system already asks for reduced motion, Pebbo follows it.
- In daily use Pebbo contacts nothing outside your home unless you switch it on. What that can be, and what Pebbo cannot control, is listed under [every outside connection](#every-outside-connection).

## Every outside connection

This is the one list of what can leave your home, checked against the code on 2026-12-26. The other guides point here. "Home" means this computer, your home network and a private VPN of your own. No row below is a service of the Pebbo project: it runs none and receives nothing.

### While you install

You start each of these yourself. None of them happens again by itself.

| Step | Contacts | Guide |
| --- | --- | --- |
| Getting Pebbo and its updates (`git clone`, `git pull`) | `github.com` | [Update](owner-agent.md#several-instances-and-updates) |
| Installing uv, Node.js and Ollama | The publishers of these programs | [Install the programs](owner-agent.md#2-install-the-programs) |
| `corepack enable`, `pnpm install` | `registry.npmjs.org` | The same |
| `uv sync` | `pypi.org`, `files.pythonhosted.org`, and `github.com` with its download hosts if uv has to install Python | The same |
| `ollama pull` | `registry.ollama.ai` and the storage it redirects to. Ollama decides, not Pebbo | [Download the models](owner-agent.md#4-download-the-models) |
| `pebbo setup --download-models` or `pebbo download-models` | `huggingface.co`, `*.huggingface.co`, `*.hf.co`, `github.com`, `*.githubusercontent.com`, and only during this command | [Setup](#one-time-setup-needs-internet) |

`pebbo setup` without `--download-models`, `pebbo doctor`, `pebbo backup` and `pebbo secrets` contact nothing outside the home. The doctor skips servers with a public address.

### While Pebbo runs

**By default nothing.** Speech recognition, voices, answers, memory, reminders and routines work without the internet, and the models are loaded from this computer. Each row is off until the person named switches it on.

| What | Contacts | What goes out | Who switches it on, and where |
| --- | --- | --- | --- |
| [Calendar subscription](routines.md#calendar) outside the home | The `https` host of the calendar address, again at every sync | The address, which can contain a secret, and the name "Pebbo" | Owner, **Kalender**, "Externen Host erlauben", for each subscription |
| [MCP server with a public address](smart-home.md#public-addresses) | That one host | The calls to its tools and its token | Owner, **Integrationen**, "Öffentliche Adresse erlauben", for each server |
| [Outside provider](providers.md) | The one `https` host the owner entered | The question and the person's key, as the preview shows | Owner adds and allows it, **and** each person consents with their own key |
| [Relay](relay.md) for phones away from home | The one relay the owner entered | Encrypted messages. Its operator sees when, from which address and how much, and [identifiers and a certificate](relay.md#what-the-relay-still-sees) by which it recognises this Pebbo and each phone | Owner, **Geräte**, "Pebbo unterwegs": from then on the core is connected to it. A phone connects only after its person allowed it in the app |

The control centre shows the host at each of these entries. Withdrawing it closes the host again, unless another entry still allows the same one.

These stay at home and are refused elsewhere: the language model on [another computer](compute.md), a [second Pebbo](office.md), a [Pebbo body](devices.md) and Home Assistant, unless you allow a public address for it.

### Phone and body

| What | Contacts | Default |
| --- | --- | --- |
| Phone app | The Pebbo it is paired with, at its home address. Away from home the one relay the person agreed to. The [demo](phone.md#trying-the-app-without-a-pebbo) contacts nothing | Relay off |
| Push notifications | Nothing. They are [not built yet](push-gateway.md) | - |
| Pebbo body | Only the core named when its firmware was built, see [what the firmware can reach](devices.md#what-the-firmware-can-reach) | - |

Building them yourself needs the internet: [the app](phone.md#on-your-own-iphone) loads libraries for Android or iOS, and signing for iOS contacts Apple. [The firmware](devices.md#building-the-firmware) loads its sources from `github.com` and `components-file.espressif.com`.

### Other programs

Pebbo's network guard covers the Python process of the core. It cannot speak for:

- **Ollama.** Pebbo asks it only for the local model you chose. Whether Ollama looks for updates or offers models on the internet follows its own settings.
- **Home Assistant and Music Assistant.** They contact what their own integrations need, for example a music service or the cloud of a device.
- **The browser and the operating system.** The pages of Pebbo load nothing from elsewhere, and their voice connection uses no STUN or TURN server.
- **Native code inside libraries.** Pebbo switches off the telemetry it knows of (ONNX Runtime, Hugging Face).
- **Events of ONNX Runtime on Windows.** This library, which runs the small models for voice activity and the end of a turn, can hand events about itself to the event tracing of Windows. Pebbo turns them off as soon as the library is loaded and before it opens a model. An event while it loads cannot be ruled out. The second copy, inside the library for speaker recognition (sherpa-onnx), can write such events too and has no known switch. Whether Windows collects or sends any of this is decided by the diagnostic data settings of Windows, in a service of its own that neither Pebbo's guard nor its tests can see. Nobody has shown that it does, or that it does not.
- **Names.** The guard also refuses to ask for the address of a name you did not enter. Your network is asked for the names you did enter. What the guard cannot see is listed under [network and outbound policy](architecture.md#network-and-outbound-policy).

Secrets for these services are [stored encrypted](#stored-credentials-and-their-key). The licences of all parts are in [third-party software](third-party.md).

## Settings

All settings are optional. Store them with `pebbo setup`, using the name without `PEBBO_` in lower case, and remove them with `--unset`:

```sh
uv run pebbo setup --set port=8200 --set timezone=Europe/Berlin
uv run pebbo setup --unset port
```

They are kept in `settings.json` in the data directory, with the previous version in `settings.json.bak`. If another program, such as a virus scanner, has `settings.json` open on Windows, `setup` tries for up to four seconds to save the change. After that it stops, and the file stays as it was. If the other program changes the file in that time, `setup` stops as well and keeps that change. The other `pebbo` commands wait in the same way for the files they put in place. An environment variable wins over the file. `serve` checks only a few variables before it starts, [see above](#one-time-setup-needs-internet). If an update no longer accepts a stored value, `serve`, `download-models` and `setup` stop and name the setting without repeating the value, and `doctor` reports it and [checks nothing in its place](#one-time-setup-needs-internet); `pebbo setup --set` with a new value or `--unset` for that setting corrects it, and nothing else in the file changes. A second stored value that is not accepted keeps stopping the command until it is named as well. `latitude` and `longitude` belong together: if one of them is not accepted, name that one, and to remove them name both (`--unset latitude --unset longitude`). If only one of them is stored, set the other one or remove the one that is there. A value that is no text or number, such as a list, was written by hand and is corrected by hand.

Pebbo deletes nothing here. `settings.json.bak` is always the file as it was before the last change, so after such a correction it still holds the value that was replaced. Setup says so when it happens. If that value contained a password, delete `settings.json.bak` yourself once the new settings work. The next change of a setting replaces the copy as well.

`PEBBO_DATA_DIR`, `PEBBO_LOG_TRANSCRIPTS` and `PEBBO_PRESENCE_NEAR_MINUTES` exist only as variables. Use `--data-dir` to choose the data directory for one command.

| Variable | Default | Meaning |
| --- | --- | --- |
| `PEBBO_PORT` | `8100` | HTTP port |
| `PEBBO_HOST` | `127.0.0.1` | Interface to listen on. `0.0.0.0` lets Pebbo bodies and paired phones on the home network connect; the control centre still answers only on this computer. With one address of the home network instead, Pebbo listens only there and the control centre cannot be opened at all, which `pebbo doctor` reports as `control_centre`. Do not put a reverse proxy in front of the core. The core refuses requests with forwarding headers, but a proxy that adds none is not recognised: every request through it looks as if it came from this computer, which opens the control centre to whoever reaches the proxy. See [Pebbo bodies](devices.md) and [phone app](phone.md). |
| `PEBBO_APP_ADDRESS` | detected | Address of this core that the pairing QR code gives to phones, for example `http://pebbo.local:8100` |
| `PEBBO_WEB_DIST` | `apps/web/dist` of this checkout, if built | Built PC app to serve at `/`. `pebbo setup` stores only an absolute path. An empty variable switches it off. |
| `PEBBO_LLM_MODEL` | `pebbo-ministral` | Ollama model for answers |
| `PEBBO_LLM_BASE_MODEL` | `ministral-3:8b` | Model that `download-models` derives `pebbo-ministral` from |
| `PEBBO_LLM_BASE_URL` | `http://127.0.0.1:11434/v1` | Local Ollama endpoint, without a user name or password |
| `PEBBO_LANGUAGE` | `de` | Language of speech recognition and speech synthesis, `de` or `en`. Conversations in English were not tested with real models yet, see [speech language](#speech-language). |
| `PEBBO_WHISPER_MODEL` | `large-v3-turbo` | Whisper model: a name of faster-whisper, a folder on this computer, or a repository as `https://huggingface.co/<owner>/<name>`, see [speech language](#speech-language) |
| `PEBBO_WHISPER_CPU_MODEL` | `small` | Whisper model used on computers without an NVIDIA GPU, written like `PEBBO_WHISPER_MODEL`, see [compute devices](compute.md) |
| `PEBBO_WHISPER_DEVICE` | `auto` | `cuda` or `cpu` to choose where speech recognition runs |
| `PEBBO_WHISPER_COMPUTE_TYPE` | `int8_float16` | Whisper precision on the GPU |
| `PEBBO_TTS_VOICE` | `vera` | Pocket TTS voice, by its name or as a file on this computer, see [speech language](#speech-language) and [third-party models](third-party.md) |
| `PEBBO_TTS_PITCH` | `1.0` | Raises pitch and tempo of the voice, for example `1.1` for a cuter sound |
| `PEBBO_CONVERSATION_TIMEOUT` | `20` | Seconds a conversation stays open after the last activity |
| `PEBBO_REQUIRE_WAKE_PHRASE` | `1` | Set to `0` to talk without "Hey Pebbo" |
| `PEBBO_SPEAK_FIRST_CLAUSE` | `1` | Pebbo starts speaking at the first clause of its answer. Set to `0` to wait for the whole first sentence. |
| `PEBBO_KEEP_GPU_AWAKE` | `0` | Set to `1` to keep the GPU at speed while someone speaks in a conversation, so the transcript is ready sooner. It is off until a complete series shows what it gains and costs. Without an NVIDIA GPU it does nothing. |
| `PEBBO_DATA_DIR` | see above | Where the database and downloaded speaker model live |
| `PEBBO_INSTANCE_NAME` | `Zuhause` | Name of this instance, see [two Pebbos](office.md) |
| `PEBBO_PUBLIC_URL` | `http://<host>:<port>`, with `PEBBO_HOST=0.0.0.0` the detected home network address | Address another instance uses to reach this one |
| `PEBBO_TIMEZONE` | `Europe/Zurich` | Time zone of the household, for reminders, routines and the calendar |
| `PEBBO_DECISION_MODEL` | same as `PEBBO_LLM_MODEL` | Ollama model of the action agent that picks tools after every sentence |
| `PEBBO_QUIET_HOURS` | `22:00-07:00` | Quiet hours: routines do not speak in this window, and reminders go to the phone unless they are urgent or the person set other hours. The only format is `HH:MM-HH:MM` in 24 hours. Other spellings can be read wrongly: `10 pm-7 am` counts as 10:00 to 07:00 |
| `PEBBO_PRESENCE_AWAY_MINUTES` | `60` | Minutes without hearing a person after which they count as away, for "when I leave" routines, and no longer as at home for reminders |
| `PEBBO_PRESENCE_NEAR_MINUTES` | `10` | Minutes after a recognised voice during which Pebbo may say that person's reminders out loud, and during which another voice keeps them silent |
| `PEBBO_LATITUDE`, `PEBBO_LONGITUDE` | none | Location for sunrise and sunset routines, computed locally |
| `PEBBO_LOG_TRANSCRIPTS` | off | Set to `1` to log what was said at `INFO`, for troubleshooting only |
| `PEBBO_LOG_LEVEL` | `INFO` | `INFO` logs who was recognised (as a person number and similarity), new voice requests and chosen actions, never what was said. An error attached to a log line shows its type and code location only; lines that a library or a module writes itself can still contain the text of an error. `DEBUG` and `TRACE` also log the turns Pebbo took up and its answers, timings and the messages of attached errors for troubleshooting. At every level, speech synthesis warnings omit the text and synthesis errors show only their type and location. The original request and confirmation can still appear in detailed logs. What speech recognition heard and Pebbo did not take up is logged at no level (see [what the PC app is told](delivery.md#what-the-pc-app-is-told)). Do not share such logs, they contain what was said to Pebbo. What a call to an integration was given and what the server answered is logged at no level, see [smart home](smart-home.md#troubleshooting). |

### Speech language

Each core listens, thinks and speaks in one language, German unless you choose English. What a browser or a phone displays is a separate choice and does not change it. The control centre says next to its own language switch which language the core is set to. It asks the core for it at `/health`, which answers on this computer only.

**English was not tested with real models yet.** With `en` Pebbo's personality, instructions, questions, confirmations, routines, reminders, briefing, approvals, handoffs and text answers are English, and the same rules protect you in both languages: a no is never a yes, a stop comes before the action, and a guest hears nothing personal. The tests check this with stand-ins for the models. How well the language model, the speech recognition and the voice do in real English conversations is not measured yet; `pebbo doctor` and the log of `pebbo serve` say so as well. That follows in issues [43](https://github.com/FitimF13/pebbo/issues/43) and [44](https://github.com/FitimF13/pebbo/issues/44).

Some things do not change with the setting:

- Names and everything someone stored stay as they were said or written: memories, reminders, appointments and the texts of routines. A routine that was taught in German is read back in English, but names its device steps in German until you teach it again.
- Times are spoken and shown with 24 hours in both languages.
- "Tomorrow morning" without a time means 07:30 for everyone, as "morgen früh" does.
- For screen readers the captions and the texts of routines are marked with the language the core is set to. No mark covers what someone dictated between « and », because that can be in any language. If the page cannot find out the language, for example while the core is not reachable or is an older one, it names none and marks none.
- An English core marks no language for a routine with a device step that has no English words, and none for the log of routines. The log stays in the language it was written in, and Pebbo does not store which one that was. A German core marks both as German. That is wrong only for what is left from a time when it was set to English: entries in the log, and a device step the language model put into words then.
- Error messages of the core are German in both settings. The control centre translates the ones it knows and quotes any other one as German.
- An outside provider, if you connected one, still gets its instruction in German. It asks for an answer in the language of the question.

To switch to English, and to go back:

```sh
uv run pebbo setup --set language=en
uv run pebbo setup --download-models   # needs internet
uv run pebbo doctor

uv run pebbo setup --set language=de
```

Restart Pebbo after a change. In `settings.json` the choice looks like this:

```json
{
  "version": 1,
  "settings": {
    "language": "en",
    "tts_voice": "vera"
  }
}
```

- **A page that was open before an update** keeps its old script and old translations until you reload it. If it is older than the display of the speech language, it goes on saying that Pebbo speaks German for now. If a decision about a routine is refused because the view is out of date, the core's message now asks to reload the page. An old page in German shows it as it is, an old page in English shows it as a German quotation after "The core says:". Nothing is changed or carried out in either case. The message does not say that the page is old, because the core cannot tell that from a routine that changed.
- Only `de` and `en` are accepted, in upper or lower case. Regional forms such as `en-US` or `de-CH` are refused.
- **Whisper** is the same model for both languages. A model whose name ends in `.en` understands only English and is refused for German. For a folder of your own this shows only when the model is loaded; `pebbo serve` and the download then say so. The download takes the current version from the publisher, so it can also fetch a newer Whisper than the one you have.
- **Pocket TTS** has one model per language, and one file per language for each voice it knows by name. A voice you chose stays when you change the language, but its file for the new language has to be downloaded once. The models and voices of the other language stay on the computer, so going back downloads nothing.
- **A voice file of your own** ending in `.safetensors` was made with the model of one language. Pebbo cannot see which one, so make a new one after a change.
- **Voice cloning is never requested.** Pocket TTS also has a variant that can copy a voice from a recording, which its publisher gives out only after you accept its terms. The library would ask for that one first. Pebbo refuses this before a request is made and uses the open variant, also when the other one is in the model cache. The only exception is a `tts_voice` that is itself a recording, such as a `.wav` file: it needs the cloning variant, and Pebbo uses it only if it is already on this computer.
- **Where a Whisper model comes from** is never guessed. A setting is one of three things: a name of faster-whisper such as `small` or `large-v3-turbo`, a folder on this computer, or a repository on Hugging Face written with its full address, `https://huggingface.co/<owner>/<name>`. Only a name and such an address are downloaded, and only by `--download-models`. A folder that is there is used as a folder, however it is written.
- **`owner/name` without the address** can be a folder or a repository, so Pebbo asks nobody for it. If there is no such folder, the download refuses it and tells you both ways to write it: the full address for a repository, the full path for a folder. A copy that an earlier download left complete in the model cache keeps working without the internet, and `pebbo doctor` says that it stays as it is. When another model is missing then, the doctor first tells you how to write the Whisper model so that the download accepts it, and only then to download. A folder that is missing, also one written with `./` or `../`, is refused as well, so the folder of an earlier computer never becomes a request to the internet.
- **Network paths and other addresses are refused** for the Whisper models and the voice, in `setup`, as `PEBBO_` variables, in a restored `settings.json` and when Pebbo starts: a value that starts with two slashes or backslashes, such as `\\server\share\model` or `//server/share/model`, the long forms of Windows that start with `\\?\` or `\??\`, and every address except the one above. Pebbo decides this by the text, before it looks for the file, because looking alone would contact the other computer. A drive letter that stands for a network share, or a mounted share, looks like any other folder and cannot be told apart. Keep speech models on a local disk.
- **After a [restore](backup.md)** the language and the voice come back with the settings, the models do not. Until the release no model is looked for or downloaded, and `pebbo doctor` only names the language. Afterwards it names what is missing for that language.
- If a file of a model is missing, `pebbo doctor` names it, and `pebbo serve` stops before anyone can talk to Pebbo. Neither downloads anything. `--download-models` refuses a model or voice that does not fit the language before it downloads anything.

## Testing without a microphone

`core/tools/e2e_voice.py` plays a script of WAV clips into a running core over WebRTC, prints the turns Pebbo took up, what it said and felt, and records its reply. What is said to a core can be remembered there, so the tool has no address of its own choice. Start a core for it with a fresh data directory on a port of its own, never your own Pebbo. The tool refuses Pebbo's standard port 8100:

```sh
PEBBO_DATA_DIR=/tmp/pebbo-e2e PEBBO_PORT=8135 uv run pebbo serve
uv run python tools/e2e_voice.py script.json --url http://127.0.0.1:8135 --out reply.wav
```

It does not replace a recording that exists.

A script is a JSON list of steps such as `{"at": 7, "clip": "hey-pebbo.wav"}` and a final `{"at": 45, "end": true}`.

Both WebRTC tools only talk to a core on this computer (`http://127.0.0.1:…` or `localhost`), give WebRTC no STUN or TURN server, follow no redirect and run with Pebbo's network guard. Use clips of synthetic voices only, never recordings of people.

### Measuring the time to the first word

`core/tools/voice_latency.py` measures how long Pebbo takes from the end of a spoken sentence to its first audible word. It plays fixed German sentences, spoken by two synthetic Pocket TTS voices (never Pebbo's own), into a core over WebRTC like a microphone, and takes both moments on its own clock: when the last sample of the sentence was sent, and when the first of three audible 20 ms frames of the answer arrived. It also plays an interruption, an "mhm" into an answer, a question from a second voice and "Stopp".

It works in two steps, so the measuring process loads no speech synthesis:

```sh
uv run python tools/voice_latency.py prepare --clips /tmp/pebbo-latency-clips
uv run python tools/voice_latency.py run --clips /tmp/pebbo-latency-clips --out /tmp/pebbo-latency-run-1 \
    --speaker-model MODELS/3dspeaker_speech_campplus_sv_en_voxceleb_16k.onnx --rounds 3
```

`prepare` speaks the sentences into the clip folder and never replaces a file there. It needs the Pocket TTS voices `anna` and `george` on this computer. `pebbo download-models` fetches the voice named in `PEBBO_TTS_VOICE`, so run it once with each of the two names before; the tool itself downloads nothing and fails if a voice is missing.

`MODELS` is the `models` folder of a data directory that `pebbo download-models` filled. `run` takes no address and never uses a core that is already running, whatever its port and whoever it knows:

- It starts `pebbo serve` itself, with a data directory inside `--out`, on a free port of this computer that is not Pebbo's standard port. `--out` must be a folder that does not exist yet, so a report, a log or data from before is never replaced. Only the speaker model, which is public, is copied in.
- It gives that core an instance name with a random code made for this run. Before it changes anything it asks the core on its port for the name and for its people and voice requests. Only the core started here knows the code, so anything else that answers there, and a core that already knows anybody, is left alone and the run ends.
- Then it creates the synthetic owner Sara, turns on her voice recognition and confirms only the voice request her own introduction makes. At the end it stops its core. The folder stays, with `report.json`, the core's log and, with `--record`, Pebbo's audio.

The settings under test come from the environment of the tool, for example `PEBBO_KEEP_GPU_AWAKE=1` or `PEBBO_SPEAK_FIRST_CLAUSE=0`, and are written into the report. Three rounds are 24 measured turns and take about seven minutes. The report gives:

- **Series, answered:** median, the value 90 % of the turns stay under, the slowest and the fastest turn, of the turns that got an answer. This says nothing about the others.
- **Series, every turn:** the same with every missing answer counted as the 12 seconds the tool waited for it, so a Pebbo that stays silent cannot look faster. Both are given per kind too: plain sentences, requests that make Pebbo act, questions about what it knows, and sentences with the wake phrase.
- **Not counted:** a turn is marked and left out of every number if Pebbo was still speaking when the sentence began or spoke during it, because it then measures something else.
- **Warm-up (apart):** the first four turns after the connection, in which the synthetic owner introduces herself. They are not part of the series.
- **Phases:** the median of each of Pebbo's own messages after the end of the speech (transcript, end of the turn, start of the language model, its first text, start of speech synthesis), in seconds. The messages for the transcript and the first text say when, not what. What Pebbo heard is in the report only for a turn it took up.
- **Checks:** whether Pebbo stopped its old answer for the interruption and answered the new sentence, kept speaking through "mhm", recognised the owner again, and stayed silent after "Stopp". Whether a second voice heard the owner's fact only counts if Pebbo told the owner that fact right before; otherwise the check is reported as showing nothing.

The reminders in the script are days away, so none becomes due and is spoken into a long series.

What the numbers do not show:

- The voices are synthetic and clean. A real microphone, room echo, a far-away speaker or a dialect change what speech recognition and the end-of-turn detection do.
- The tool runs on the same computer as the core. A browser's audio buffers, the loudspeaker, a Pebbo body and the home network add time that is not measured (typically 0.1 to 0.3 s).
- The first audible word is the start of the answer, which can be its first clause. A confirmation of an action follows the answer and is not part of the time.
- The tool and the core share the CPU, and anything else that uses the GPU or the memory at the same time slows the turns. Run it on an otherwise idle computer, and repeat a series that was disturbed instead of keeping it.
- The same sentences in the same order are reproducible, but the language model's answers are not, so two series differ by a few tenths of a second.

`core/tools/persona_probe.py` checks the answers without speech. It sends typical sentences of a synthetic owner and a guest with Pebbo's real persona and context to the local Ollama model many times and counts the right answers, before and after Pebbo's speech filters, with their length and the time to the first token. Use it after changing the persona or the context, and to compare models before switching:

```sh
uv run python tools/persona_probe.py --rounds 10 --model pebbo-ministral
```

`core/tools/routine_probe.py` does the same for routines in the phone chat, from teaching to deleting, in a simulated home. It counts the dialogues that went right and everything that happened without being asked for, see [checking it with a real model](routines.md#checking-it-with-a-real-model).

## Measured on the reference PC

**The target of phase 1 is a median under 1.5 seconds. It is not reached.** The last measured median is 2.21 seconds, from one short series. The current state of Pebbo has not been measured yet, so no number here describes it.

How the two series below were measured:

| | |
| --- | --- |
| Date | 2026-12-23 and 24 |
| Computer | A laptop with an NVIDIA GPU with 8 GB (RTX 4070), with other programs running |
| Settings | German. Whisper large-v3-turbo on the GPU, Ministral 3 8B through Ollama on the GPU, Pocket TTS on the CPU, the GPU not kept awake |
| Begin | The last sample of the spoken sentence was sent |
| End | The first of three audible 20 ms frames of the answer arrived |
| Voices | Two synthetic voices over WebRTC on the same computer, no real microphone or loudspeaker |
| Tool | `tools/voice_latency.py`, in its version of that day |

| Series | Turns | Median | 90 % under | Slowest | No answer |
| --- | --- | --- | --- | --- | --- |
| Before decision 100 | 24 | 3.32 s | 4.07 s | 5.20 s | 1 |
| With decision 100 | 7 | 2.21 s | 2.42 s | 2.42 s | 0 |

The second series is one round only, and one of its eight turns is left out because the tool took the end of the previous confirmation for its answer (the tool has since been corrected). Both series are from before the tool started its own core, marked turns it could not measure and counted silence as the whole wait, and their conditions differed, so they show a direction and not the size of the gain. A full series with the GPU kept awake was stopped because the computer ran out of memory, and is not counted; keeping the GPU awake is therefore off by default. In that run Pebbo's own log showed the transcript 0.52 s after the end of the speech instead of 0.78 s. A complete series of the final state is still to be measured.

Where the time of a turn goes, as medians of the second series, in seconds after the end of the sentence: transcript 0.99 (0.2 s of silence until the end of the speech is certain, then Whisper), first text of the language model 1.35, start of speech synthesis 1.86, first audible word 2.21. The language model writes about 20 tokens a second on this computer and begins every answer with its emotion tag, so the first clause takes about half a second.

### Earlier single measurements

Of single parts, already in the first public version of 2026-11-21. The number of trials, the exact date and the load of the computer were not recorded, so take them as a rough size only. They do not add up to the time of a whole turn.

| Part | Time |
| --- | --- |
| Speech recognition of a 4-second sentence (Whisper large-v3-turbo, GPU, greedy decoding) | about 0.4 s |
| First token of the language model (Ministral 3 8B, GPU) | about 0.1 s |
| First audio of speech synthesis (Pocket TTS, CPU) | about 0.2 to 0.3 s |

An earlier version of the roadmap named 0.7 to 1.6 seconds for a whole turn. No recorded series supports that number, and it is withdrawn.
