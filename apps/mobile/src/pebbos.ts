/**
 * The Pebbos this phone is paired with (decision 170). Each has its own access in its own place of the
 * secure storage, and its own address and token for every request. One is shown at a time, and only
 * that one is asked for anything.
 */
import { createContext, useContext } from 'react';
import { localAddress } from '@pebbo/contracts';
import { loadCredentials, type Credentials } from './pairing';
import type { ValueStore } from './storage';

/** One place in the secure storage. */
export interface Place {
  slot: number;
  store: ValueStore;
}

export interface PairedPebbo extends Place {
  credentials: Credentials;
}

export interface StoredPebbos {
  pebbos: PairedPebbo[];
  /** Places that could not be read. There may be a pairing in them. */
  unreadable: number[];
  /** The place of the one that was shown last. */
  selected: number | undefined;
}

/** Read every place. One that fails leaves the others alone. */
export async function loadPebbos(stores: ValueStore[], selection: ValueStore): Promise<StoredPebbos> {
  const places = stores.map((store, slot) => ({ slot, store }));
  const read = await Promise.allSettled(places.map(({ store }) => loadCredentials(store)));
  const pebbos: PairedPebbo[] = [];
  const unreadable: number[] = [];
  places.forEach((place, index) => {
    const result = read[index];
    if (result?.status !== 'fulfilled') unreadable.push(place.slot);
    else if (result.value) pebbos.push({ ...place, credentials: result.value });
  });
  const selected = Number.parseInt((await selection.load().catch(() => null)) ?? '', 10);
  return { pebbos, unreadable, selected: Number.isNaN(selected) ? undefined : selected };
}

/** Where a new pairing goes. A place that cannot be read is used only if there is no other. */
export function freePlace(stores: ValueStore[], pebbos: PairedPebbo[], unreadable: number[]): Place | undefined {
  const open = stores.map((store, slot) => ({ slot, store })).filter(({ slot }) => !pebbos.some((pebbo) => pebbo.slot === slot));
  return open.find(({ slot }) => !unreadable.includes(slot)) ?? open[0];
}

/** An address as people know it: without the scheme, and without the port every Pebbo has at first. */
const shortAddress = (address: string) => new URL(address).host.replace(/:8100$/, '');

/** What to call each of them. Without a name it is its address. Equal names get theirs added. */
export function namesOf(pebbos: PairedPebbo[]): string[] {
  const names: string[] = [];
  for (const { credentials } of pebbos) {
    const { instance, address } = credentials;
    const alike = pebbos.filter((other) => other.credentials.instance === instance).length > 1;
    const short = shortAddress(address);
    const name = instance === undefined ? short : alike ? `${instance} (${short})` : instance;
    // The same address too, in two networks: only the order is left to tell them apart.
    let unique = name;
    for (let number = 2; names.includes(unique); number += 1) unique = `${name} ${number}`;
    names.push(unique);
  }
  return names;
}

/** The place in `pebbos` of one with this address as typed or scanned, or -1. */
export function indexAt(pebbos: PairedPebbo[], address: string): number {
  try {
    const wanted = localAddress(address);
    return pebbos.findIndex(({ credentials }) => credentials.address === wanted);
  } catch {
    return -1;
  }
}

/** For the screens: which Pebbos there are and which one is shown. */
export interface Pebbos {
  names: string[];
  shown: number;
  /** Whether there is more than one, also if the access to another cannot be read. */
  several: boolean;
  select(index: number): void;
  /** Pair one more. Missing if every place is taken. */
  add: (() => void) | undefined;
  /** Whether the access to some Pebbo could not be read. */
  unreadable: boolean;
}

/** Empty in the demo. */
export const PebbosContext = createContext<Pebbos | undefined>(undefined);

export const usePebbos = () => useContext(PebbosContext);
