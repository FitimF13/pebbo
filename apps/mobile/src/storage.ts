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

export const secureCredentials = secureValue('pebbo.credentials');
// Not a secret, but one more storage module is not worth it for a single word.
export const languageStore = secureValue('pebbo.language');
