/** The texts about a person's own voice, in both languages (screens/VoiceSection.tsx). */
import type { VoiceAgreedVia, VoiceStatus } from '@pebbo/contracts';

export const voiceDe = {
  title: 'Deine Stimme',
  /** What `VOICE_TERMS` stands for. If the meaning changes, so must the name in the contract. */
  terms:
    'Wenn du zustimmst, speichert Pebbo einen Fingerabdruck deiner Stimme auf dem Computer, auf dem es läuft. Eine Aufnahme wird nie gespeichert. Pebbo erkennt dich daran und wird genauer mit dem, was du sagst. Du kannst das jederzeit pausieren oder zurücknehmen.',
  states: {
    on: 'Pebbo darf dich an der Stimme erkennen.',
    paused: 'Pausiert. Pebbo erkennt dich nicht und lernt nichts dazu. Deine Stimme bleibt gespeichert.',
    ask: 'Pebbo hat eine Stimme von dir gespeichert, aber keine Zustimmung festgehalten. Darum wird sie nicht verwendet. Stimm zu oder lösche sie.',
    off: 'Pebbo erkennt dich nicht an der Stimme und speichert nichts davon.',
  } satisfies Record<VoiceStatus, string>,
  introduce: (name: string) =>
    `Pebbo kennt deine Stimme noch nicht. Sag «Hey Pebbo, ich bin ${name} und du darfst dir meine Stimme merken» und lass die Anfrage im Kontrollzentrum bestätigen.`,
  agreed: (when: string, way: string) => `Zugestimmt: ${when}, ${way}`,
  ways: { conversation: 'im Gespräch', phone: 'am Handy', 'control centre': 'im Kontrollzentrum' } satisfies Record<VoiceAgreedVia, string>,
  child: 'Pebbo speichert keine Stimmen von Kindern.',
  childStored: 'Pebbo hat noch eine Stimme von dir gespeichert. Sie wird nicht verwendet, und du kannst sie löschen.',
  otherTerms: 'Pebbo fragt nach etwas, das diese App noch nicht erklären kann. Aktualisiere zuerst die App.',
  agree: 'Zustimmen',
  pause: 'Stimmerkennung pausieren',
  resume: 'Stimmerkennung fortsetzen',
  withdraw: 'Zurücknehmen und Stimme löschen',
  remove: 'Gespeicherte Stimme löschen',
  withdrawTitle: 'Stimme löschen?',
  withdrawText:
    'Pebbo löscht deine Stimme und deine Zustimmung und erkennt dich nicht mehr. Willst du später wieder erkannt werden, stimmst du neu zu und stellst dich neu vor.',
  confirm: 'Löschen',
  saved: {
    agree: 'Du hast zugestimmt.',
    pause: 'Die Stimmerkennung ist pausiert.',
    resume: 'Die Stimmerkennung läuft wieder.',
    withdraw: 'Deine Stimme ist gelöscht.',
  },
  lost: 'Ob Pebbo deine Stimme erkennt, liess sich nicht laden.',
  reload: 'Stand der Stimme nochmals laden',
};

export const voiceEn: typeof voiceDe = {
  title: 'Your voice',
  terms:
    'If you agree, Pebbo stores a fingerprint of your voice on the computer it runs on. A recording is never stored. Pebbo recognises you by it and gets more accurate with what you say. You can pause this or take it back at any time.',
  states: {
    on: 'Pebbo may recognise you by your voice.',
    paused: 'Paused. Pebbo does not recognise you and learns nothing new. Your voice stays stored.',
    ask: 'Pebbo has stored a voice of yours, but no consent. So it is not used. Agree or delete it.',
    off: 'Pebbo does not recognise your voice and stores nothing of it.',
  },
  introduce: (name) =>
    `Pebbo does not know your voice yet. Say “Hey Pebbo, ich bin ${name} und du darfst dir meine Stimme merken” and have the request confirmed in the control centre.`,
  agreed: (when, way) => `Agreed: ${when}, ${way}`,
  ways: { conversation: 'in a conversation', phone: 'on a phone', 'control centre': 'in the control centre' },
  child: 'Pebbo stores no voices of children.',
  childStored: 'Pebbo still has a voice of yours stored. It is not used, and you can delete it.',
  otherTerms: 'Pebbo asks for something this app cannot explain yet. Update the app first.',
  agree: 'Agree',
  pause: 'Pause voice recognition',
  resume: 'Resume voice recognition',
  withdraw: 'Take back and delete voice',
  remove: 'Delete stored voice',
  withdrawTitle: 'Delete your voice?',
  withdrawText:
    'Pebbo deletes your voice and your consent and no longer recognises you. To be recognised again later, you agree and introduce yourself anew.',
  confirm: 'Delete',
  saved: {
    agree: 'You agreed.',
    pause: 'Voice recognition is paused.',
    resume: 'Voice recognition is running again.',
    withdraw: 'Your voice is deleted.',
  },
  lost: 'Whether Pebbo recognises your voice could not be loaded.',
  reload: 'Load the state of your voice again',
};
