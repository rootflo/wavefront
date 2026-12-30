import { useState } from 'react';

/** The outcome of the last connection test, kept in this browser so the status survives a reload. */
export interface ConnectionTest {
  ok: boolean;
  /** Milliseconds since the epoch. */
  at: number;
}

/** A copy in another namespace has the same id and connects elsewhere, so it has a result of its own. */
const storageKey = (datasourceId: string, namespace?: string) =>
  `wavefront-datasource-test:${namespace ? `${namespace}/` : ''}${datasourceId}`;

const readTest = (datasourceId: string, namespace?: string): ConnectionTest | null => {
  try {
    const raw = localStorage.getItem(storageKey(datasourceId, namespace));
    if (!raw) return null;
    const parsed = JSON.parse(raw) as Partial<ConnectionTest>;
    return typeof parsed.ok === 'boolean' && typeof parsed.at === 'number' ? { ok: parsed.ok, at: parsed.at } : null;
  } catch {
    return null;
  }
};

export const useConnectionTest = (datasourceId: string | undefined, namespace?: string) => {
  const [test, setTest] = useState<ConnectionTest | null>(() =>
    datasourceId ? readTest(datasourceId, namespace) : null
  );

  const recordTest = (ok: boolean) => {
    const next = { ok, at: Date.now() };
    setTest(next);
    if (!datasourceId) return;
    try {
      localStorage.setItem(storageKey(datasourceId, namespace), JSON.stringify(next));
    } catch {
      // Storage can be blocked; the status then lasts until the page reloads.
    }
  };

  return [test, recordTest] as const;
};
