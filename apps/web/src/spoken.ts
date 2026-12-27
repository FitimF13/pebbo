import type { HealthResponse } from '@pebbo/contracts';
import { createContext, useEffect, useState } from 'react';
import { isLanguage, type Language } from './i18n';

const REFRESH_MS = 4000;

/**
 * The language the core listens and speaks in, whatever this page displays. Nobody knows it while the
 * core does not answer or is an older one. Then the page names no language and marks none.
 */
export const SpokenLanguage = createContext<Language | undefined>(undefined);

async function read(): Promise<Language | undefined> {
  try {
    const response = await fetch('/health');
    if (!response.ok) return undefined;
    const { language } = (await response.json()) as Partial<HealthResponse>;
    return isLanguage(language) ? language : undefined;
  } catch {
    return undefined;
  }
}

/**
 * Asks the core for its language: again whenever `conversation` changes, because a restart that
 * changes the language ends it, and regularly while the control centre is `open`.
 */
export function useSpokenLanguage(conversation: string, open: boolean): Language | undefined {
  const [spoken, setSpoken] = useState<Language>();
  useEffect(() => {
    let started = 0;
    let shown = 0;
    const ask = async () => {
      const ticket = ++started;
      const answer = await read();
      // A slow old answer must not replace a newer one.
      if (ticket < shown) return;
      shown = ticket;
      setSpoken(answer);
    };
    void ask();
    const interval = open ? window.setInterval(() => void ask(), REFRESH_MS) : undefined;
    return () => {
      shown = Infinity;
      window.clearInterval(interval);
    };
  }, [conversation, open]);
  return spoken;
}
