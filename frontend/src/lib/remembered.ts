import { useCallback, useState } from "react";

// Filters people pick on one page should still be there when they come back from another page. They are kept in
// sessionStorage: they survive moving between pages and a reload, and go away when the browser tab is closed or the
// person signs out (so one account's filters never show up for the next).
const PREFIX = "remembered:";

export function readRemembered(name: string): unknown {
  try {
    const raw = sessionStorage.getItem(PREFIX + name);
    return raw == null ? undefined : JSON.parse(raw);
  } catch {
    return undefined; // storage blocked or the value is not JSON
  }
}

export function writeRemembered(name: string, value: unknown): void {
  try {
    if (value === undefined) sessionStorage.removeItem(PREFIX + name);
    else sessionStorage.setItem(PREFIX + name, JSON.stringify(value));
  } catch {
    /* storage blocked: the filters just are not remembered */
  }
}

export function clearRemembered(): void {
  try {
    for (const k of Object.keys(sessionStorage)) if (k.startsWith(PREFIX)) sessionStorage.removeItem(k);
  } catch {
    /* storage blocked */
  }
}

/** useState whose value is kept (see above) under `name`. `valid` says whether a stored value is still usable. */
export function useRemembered<T>(name: string, fallback: T, valid: (v: unknown) => v is T): [T, (next: T) => void] {
  const [value, setValue] = useState<T>(() => {
    const stored = readRemembered(name);
    return valid(stored) ? stored : fallback;
  });
  const set = useCallback(
    (next: T) => {
      setValue(next);
      writeRemembered(name, next);
    },
    [name],
  );
  return [value, set];
}
