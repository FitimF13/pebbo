/** What the app keeps on the phone, all in the Keychain (iOS) or the Keystore (Android), never in plain storage. */
import * as SecureStore from 'expo-secure-store';

/** One stored value. */
export interface ValueStore {
  load(): Promise<string | null>;
  save(value: string): Promise<void>;
  clear(): Promise<void>;
}

// Only on this device, not in backups or on other devices of the same account.
const OPTIONS: SecureStore.SecureStoreOptions = { keychainAccessible: SecureStore.WHEN_UNLOCKED_THIS_DEVICE_ONLY };

function secureValue(key: string): ValueStore {
  return {
    load: () => SecureStore.getItemAsync(key, OPTIONS),
    save: (value) => SecureStore.setItemAsync(key, value, OPTIONS),
    clear: () => SecureStore.deleteItemAsync(key, OPTIONS),
  };
}

/**
 * The access to each paired Pebbo, in a place of its own, so that nothing done to one touches another.
 * The places are fixed because the secure storage cannot list what it holds. The first is the only one
 * of apps from before several Pebbos, so their pairing stands as it is.
 */
export const securePairings = ['pebbo.credentials', 'pebbo.credentials.2', 'pebbo.credentials.3', 'pebbo.credentials.4'].map(
  secureValue,
);
/** The place of the Pebbo that was shown last. */
export const selectionStore = secureValue('pebbo.selected');
// Not a secret, but one more storage module is not worth it for a single word.
export const languageStore = secureValue('pebbo.language');
