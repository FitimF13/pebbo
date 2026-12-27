# Store listing and release checklist

What a store release of the [phone app](phone.md) needs (decisions 29 to 32, 92 and 162): texts, review notes, permissions, data use, images, and the steps to build and sign. Nothing here has been submitted or uploaded, and no store account is set up.

- **Check before submitting** marks a store rule written down from memory and not looked up. Stores change their rules, so read the current one first.
- **Owner** marks steps only the project owner can do: they need an account, a key, money or a decision about publishing.
- `apps/mobile/src/store.test.ts` checks the length of the listing texts, that the question on iOS is quoted as the app asks it and is the only one in `app.json`, and that the list of [permissions switched off](#switched-off) is the one in `app.json`. It does not look into a built app.

## Listing texts

The limits are those of the two stores, the smaller one where both have the field. **Check before submitting:** all limits, and whether the name is still free. Keywords count in bytes here, so umlauts cannot push them over the limit.

The texts promise only what the app does today. Change them together with the app, above all when push notifications or English answers arrive.

### Name, at most 30

App Store and Google Play.

German:

```text
Pebbo
```

English:

```text
Pebbo
```

### Subtitle, at most 30

App Store only.

German:

```text
Dein Assistent für daheim
```

English:

```text
Your assistant at home
```

### Short description, at most 80

Google Play only.

German:

```text
Chatte mit deinem eigenen Pebbo zu Hause. Mit Demo, ohne Konto und Werbung.
```

English:

```text
Chat with your own Pebbo at home. Demo included, no account and no ads.
```

### Description, at most 4000

App Store and Google Play.

German:

```text
Mit dieser App schreibst du deinem Pebbo vom Handy aus. Pebbo ist ein frecher, warmherziger Assistent, der auf einem Computer bei dir zu Hause läuft.

Du brauchst dafür ein eigenes Pebbo. Das ist quelloffene Software, die du auf einem Computer in deinem Heimnetz einrichtest. Noch kein Pebbo? Dann schau dir die App in der Demo mit erfundenen Daten an. Sie braucht kein Konto und kein Netz.

Das kannst du mit der App:
• Chatten: Schreib Pebbo, was du wissen, planen oder loswerden willst.
• Erinnerungen: Sieh, was offen ist, und sag ab, was sich erledigt hat.
• Freigaben: Sag Ja oder Nein, bevor Pebbo etwas Heikles tut, zum Beispiel die Haustür aufschliessen.
• Gedächtnis: Sieh, was Pebbo über dich weiss, korrigiere es und lösche, was es vergessen soll.
• Listen: Sieh deine Listen, Aufgaben und Pläne, hake sie ab und ändere sie.

Gut zu wissen:
• Die App funktioniert im gleichen WLAN wie dein Pebbo. Für unterwegs brauchst du ein eigenes Relay, einen kleinen Server, der verschlüsselte Nachrichten weitergibt.
• Fällige Erinnerungen zeigt sie, solange sie geöffnet ist. Mitteilungen bei geschlossener App gibt es noch nicht.
• Pebbo antwortet im Moment auf Deutsch. Die App selbst gibt es auf Deutsch und Englisch.
• Pebbos Antworten schreibt ein Sprachmodell. Sie können falsch sein.

Deine Daten:
• Kein Konto, keine Werbung, keine Analyse.
• Die App verbindet sich nur mit dem Pebbo, mit dem du sie koppelst, und unterwegs mit dem Relay, das du erlaubst.
• Im Heimnetz ist diese Verbindung noch nicht verschlüsselt. Kopple das Handy nur in einem WLAN, dem du vertraust.
```

English:

```text
With this app you write to your Pebbo from your phone. Pebbo is a cheeky, warm assistant that runs on a computer in your home.

You need a Pebbo of your own. It is open-source software that you set up on a computer in your home network. No Pebbo yet? Then have a look at the app in the demo with made-up data. It needs no account and no network.

What you can do with the app:
• Chat: write to Pebbo what you want to know, plan or get off your chest.
• Reminders: see what is open, and cancel what is done.
• Approvals: say yes or no before Pebbo does something sensitive, such as unlocking the front door.
• Memory: see what Pebbo knows about you, correct it, and delete what it should forget.
• Lists: see your lists, tasks and plans, tick them off and change them.

Good to know:
• The app works on the same Wi-Fi as your Pebbo. To use it from elsewhere, you need a relay of your own, a small server that passes on encrypted messages.
• It shows due reminders while it is open. There are no notifications yet while it is closed.
• Pebbo answers in German for now. The app itself is available in German and English.
• Pebbo’s answers are written by a language model. They can be wrong.

Your data:
• No account, no ads, no analytics.
• The app connects only to the Pebbo you pair it with, and from elsewhere to the relay you allow.
• On the home network this connection is not encrypted yet. Pair the phone only on a Wi-Fi you trust.
```

### Keywords, at most 100

App Store only.

German:

```text
assistent,erinnerung,chat,zuhause,lokal,privat,roboter,gedächtnis,heimnetz,open source
```

English:

```text
assistant,reminder,chat,home,local,private,robot,memory,self-hosted,open source
```

## Notes for the review

To paste into the review notes. No sign-in is required, so no test account is needed.

```text
Pebbo is the companion app for a self-hosted assistant that runs on the user's own computer at home. There is no Pebbo server and no account, so the app contains a demo that needs neither.

1. Open the app. It shows the pairing screen.
2. Scroll down to "No Pebbo yet?" and tap "Try it without a Pebbo".
3. Chat: tap one of the three examples and send it. The answers are prepared examples and marked as such. Any other message is answered with the note that no language model runs in the demo. The demo answers in the language of the app. A real Pebbo answers in German for now.
4. Reminders: about 15 seconds after the start, "Drink a glass of water" becomes due and appears in a card at the top of the chat and of the reminders. If the reminders are open at that moment, the list below the card still shows it too, until you pull the list down or come back to it. Tap "Got it" on the card. Cancel "Water the plants" with the bin.
5. Approvals: a made-up request to unlock a front door. Tap "Approve" or "Turn down" and confirm. No door exists, only the result is shown.
6. Memory: delete an entry with the bin. Then tap "Lists" at the top and tick something off.
7. Settings: change how Pebbo reaches you or the language, or leave the demo.
8. "Leave demo" is at the bottom of every tab and returns to the pairing screen. Everything from the demo is then gone.

The demo sends nothing and asks for no permission. It also works in flight mode. A paired app connects to an address on the local network. That is when iOS asks for access to it. Use from elsewhere goes through a server the user runs, and is off until the user allows it in the settings.
```

What the demo cannot show: pairing, a lost connection and answers of a real language model. If a reviewer asks for them, a video with synthetic data is the way, not a Pebbo of the owner's that is open to the internet.

## Permissions

| Platform | Permission | Asked | Why |
| --- | --- | --- | --- |
| iOS | Local network (`NSLocalNetworkUsageDescription`) | By the system when the app first contacts a Pebbo, so never in the demo | To reach the paired Pebbo |
| Android | `INTERNET` | Never, granted on installation | To reach the paired Pebbo, and the relay the person allowed |
| Android | `VIBRATE` | Never, granted on installation | Short vibration when a message is sent, for a due reminder and for the result of pairing |

The question on iOS, from `apps/mobile/locales/`:

- German: "Pebbo verbindet sich in deinem Heimnetz mit deinem Pebbo."
- English: "Pebbo connects to your Pebbo on your home network."

The app asks for no notifications, microphone, camera, location, contacts or photos.

### Switched off

The build tools and packages bring these along, and the app uses none of them. `app.json` takes them out (`faceIDPermission`, `blockedPermissions`).

| Platform | Permission | Brought by |
| --- | --- | --- |
| iOS | Question for Face ID (`NSFaceIDUsageDescription`) | expo-secure-store |
| Android | `USE_BIOMETRIC`, `USE_FINGERPRINT` | `androidx.biometric`, a library of expo-secure-store |
| Android | `READ_EXTERNAL_STORAGE`, `WRITE_EXTERNAL_STORAGE` | Expo's project template and expo-file-system, which is part of Expo |
| Android | `SYSTEM_ALERT_WINDOW` (drawing over other apps) | Expo's project template |

How far this is proven: the manifests of all installed packages were searched, and those for release builds declare nothing else. Libraries that Gradle downloads, such as `androidx.biometric`, are not installed with the packages, so their manifests could not be read. Only the merged manifest of a real release build shows the complete list, see [step 4 for Android](#android).

Debug builds also declare `SYSTEM_ALERT_WINDOW`, from the debug manifests of React Native and of Expo's project template, and `ACCESS_LOCAL_NETWORK`, from the one of React Native, to reach the development server. Release builds do not. The app targets SDK 36. For that target Android 17 opens the local network with `INTERNET`, and Google advises against declaring or asking for `ACCESS_LOCAL_NETWORK` ([local network permission](https://developer.android.com/privacy-and-security/local-network-permission), read on 2026-12-26). **With target SDK 37** the app needs that permission on Android 17: it then has to explain and ask before its first request at home, also when it is already paired, and cope with a no and with a later withdrawal. **Check before submitting:** that a release build reaches a Pebbo on a real Android 17 phone ([issue 150](https://github.com/FitimF13/pebbo/issues/150)).

## Privacy and data use

What the code does, as the basis for the privacy policy and the stores' forms:

| Data | Where it goes | Source |
| --- | --- | --- |
| Address and name of each paired Pebbo, the phone's token and name there, name and role of the person, and which Pebbo was shown last | Stay on the phone in the Keychain or Keystore, not in backups | `src/pairing.ts`, `src/storage.ts` |
| Address of the relay the person allowed, with the phone's access there | Stays on the phone, in the same place. The access goes to the relay when the phone connects | `src/pairing.ts`, `src/relay/` |
| Everything in the rows below for the person's own Pebbo, when used from elsewhere | Encrypted through that relay, which its operator cannot read. They see when and from which internet address the phone connects, and how much it sends | `src/relay/` |
| Chosen language | Stays on the phone, in the same place | `src/i18n/index.tsx`, `src/storage.ts` |
| Pairing code and name of the phone | To the person's own Pebbo, once | `pair` in `src/api/client.ts` |
| Chat messages, which reminders and memories were deleted or seen, changes to the person's facts and lists, decisions about approvals and routines, whether Pebbo may recognise the person's voice, and the person's delivery settings such as "I am away" | To the person's own Pebbo | `createClient` in `src/api/client.ts` |
| Chat on the screen | Only in the app's memory, gone when it closes | `src/screens/ChatScreen.tsx`, `src/chat.ts` |
| Demo | Nowhere, only in the app's memory | `src/demo/` |

- The project operates no server for the app and receives nothing from it. There are no analytics, crash reports, ads, tracking or update service ([what the app contacts](phone.md#what-the-app-contacts)).
- As a Pebbo the app accepts only addresses on the local network and follows no redirects (`localAddress` in `packages/contracts/src/phone.ts`, `call` in `src/api/client.ts`). A relay is used only after the person agreed to its address, over TLS ([away from home](phone.md#away-from-home)).
- On the home network the connection is usually plain HTTP (decision 82). Where a form asks whether data is encrypted in transit, the answer is **no**.
- **Deleting:** a person deletes reminders and memories in the app or the control centre. Unpairing deletes the access to that Pebbo on the phone. On iOS, entries in the Keychain can outlast the removal of the app, so unpair first.
- What Pebbo itself stores on the owner's computer, and any external service the owner turns on there, is not part of the app. The policy should say so and link to the documentation.

Proposed answers for the forms. **Check before submitting:** the definitions of the stores, and the forms again if a dependency changes.

- **App Store privacy label:** "Data Not Collected". Neither the project nor anyone working for it can access what the app sends.
- **Google Play data safety:** no data shared. Whether data sent to the person's own computer counts as "collected" has to be read in Google's current definition. If it does: messages and the name of the phone, for the app's function only, not encrypted in transit.
- **Privacy manifest on iOS:** the ones that React Native and the Expo packages bring declare no tracking and no collected data, only reasons for using system functions such as the stored settings. Check the combined one in Xcode's privacy report of the archive.
- **Encryption (export rules):** besides the system's HTTPS and Keychain, the app carries standard encryption for the use from elsewhere (HPKE with P-256 and AES-256-GCM, ECDSA), from open-source libraries and code in `src/relay/`. So the answer is no longer that it uses only what the system brings. The owner has to read which declaration that needs.
- **Age rating:** answers come from the language model on the owner's computer and are not filtered by the app. Say so where a form asks about generated content. Google Play may ask for a way to report generated content in the app, which does not exist.

## Images

| Needed | State |
| --- | --- |
| App icon, 1024 × 1024 pixels without transparency, and an adaptive icon for Android | **Missing.** `app.json` names none, so a build carries the placeholder of the build tools. |
| Icon for the Google Play listing, 512 × 512 | Missing, made from the app icon |
| Splash screen | Missing. The build shows a placeholder on the background colour. |
| Feature graphic for Google Play, 1024 × 500 | Missing |
| Screenshots of an iPhone and, because `supportsTablet` is on, of an iPad | Missing, need a simulator or a device |
| Screenshots of an Android phone | Missing, need an emulator or a device |
| Icons inside the app | There: `apps/mobile/assets/icons/`, drawn for Pebbo |
| Concept picture of Pebbo | There: `lieferung-fm/`. A template for the icon, not a picture of the app |

**Check before submitting:** sizes and numbers of all images. Take the screenshots in the demo, in German and English: chat with an answer, reminders with one that is due, approvals, memory, settings. They then show synthetic data only, and the bar of the demo stays visible. The English pictures of the chat need a caption or a line in the listing that a real Pebbo answers in German for now, because the demo answers in English. Pictures of the tests on react-native-web are not screenshots of the app.

## Build and sign

Neither an Android nor an iOS build of the app has been made yet. What is checked is that the bundles for both platforms can be exported offline, and that `pnpm native --platform android --no-install` generates the Android project offline.

An installable Android build needs these versions, which change with Expo and React Native:

| Needed | Version | Set by |
| --- | --- | --- |
| Android SDK platform and build tools | 37 and 37.0.0 | `gradle/libs.versions.toml` in `react-native` |
| NDK | 27.1.12297006 | The same file |
| Android's Gradle plugin | 9.2.1 | The same file |
| Java | 17 | `@react-native/gradle-plugin` |
| Gradle | 9.4.1 | Expo's project template, in `gradle/wrapper/gradle-wrapper.properties` |
| Android libraries, among them those of React Native | As the packages name them | Downloaded by Gradle |

### Before every build

1. Start from a clean checkout of the release commit. Run `pnpm install --frozen-lockfile` and [`pnpm check`](development.md#checks).
2. Set `version` in `apps/mobile/app.json`, and raise `ios.buildNumber` and `android.versionCode`, which are not set yet, for every upload.
3. Compare the listing, the permissions and the data use on this page with the app.
4. Once English was tested with real models ([issue 43](https://github.com/FitimF13/pebbo/issues/43)), take out that it answers in German for now: both descriptions, step 3 of the notes for the review and the English pictures on this page, and `demo.chat` in `en.ts` and `demo.languageHint` in both files of `apps/mobile/src/i18n/`.

### Android

1. In `apps/mobile`: `pnpm native --platform android`. It generates `android/`, which is not in the repository.
2. **Replace the signing key.** The generated `android/app/build.gradle` signs release builds with the debug key everyone has. Create a key of your own with `keytool`, keep it and its passwords outside the repository, and name it in `signingConfigs`. Generating the project anew can overwrite this change.
3. In `android/`: `./gradlew assembleRelease` for an APK to install, or `./gradlew bundleRelease` for the bundle Google Play takes. The first build downloads Gradle, the Android libraries and missing parts of the SDK.
4. Check the certificate with `apksigner verify --print-certs`, and the permissions of the APK with `aapt2 dump permissions`. There must be none beyond the table above, except those the Android libraries declare for the app's own use.

### iOS

Needs a Mac with Xcode. For your own iPhone see [phone app](phone.md#on-your-own-iphone).

1. In `apps/mobile`: `pnpm native --platform ios`. It generates `ios/` and installs the CocoaPods.
2. Open `ios/Pebbo.xcworkspace`, choose the team under **Signing & Capabilities**, and archive with **Product > Archive**.
3. In the organizer, create the privacy report and validate the archive. Validating contacts Apple.

### Codemagic, optional

Decision 29 chose Codemagic for people without a Mac. It is not set up, and there is no configuration file, because nobody could test one. It is an external service that sees the source and, if it signs, the signing keys.

1. **Owner:** create the account and give it access to the repository only.
2. Use a macOS machine with Node 22 and the pinned pnpm, and run the same commands as above through the package scripts, which keep Expo's telemetry off.
3. Begin without signing and without a publishing step. Only the build result is then available to download from Codemagic.
4. **Owner:** add signing later, with the keys in Codemagic's encrypted storage and never in the repository.

### Only the owner

Accounts, fees, signing keys and the checks on real phones are in the one list of [what only the owner can do](owner-checks.md#what-only-the-owner-can-do). For the stores there is this as well:

- [ ] Decide on the name, the identifier `org.pebbo.app` (it cannot be changed after the first release) and the countries
- [ ] Approve the app icon and the listing texts
- [ ] Enter the addresses of the privacy policy and the support page. Neither exists yet.
- [ ] Answer the forms on data use, age rating and encryption, and sign for them
- [ ] Upload, submit and release
