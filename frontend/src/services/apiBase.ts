// Which backend the console talks to.
//
// P1.5: the ARK launcher runs the one backend on a free loopback port and
// the Electron window opens the console with ?backend=http://127.0.0.1:<port>.
// Only loopback http URLs are accepted from the query string (never a remote
// host), and the choice is remembered for the session so in-app navigation
// keeps it. Without it: VITE_API_BASE_URL, then the old http://localhost:8000.

const LOOPBACK_URL = /^http:\/\/(127\.0\.0\.1|localhost):(\d{2,5})$/;
const STORAGE_KEY = 'ark.backendUrl';

export interface KeyValueStore {
  getItem(key: string): string | null;
  setItem(key: string, value: string): void;
}

export function isLoopbackBackend(url: string | null | undefined): url is string {
  if (!url) return false;
  const m = LOOPBACK_URL.exec(url);
  if (!m) return false;
  const port = Number(m[2]);
  return port > 0 && port < 65536;
}

export function resolveApiBase(search: string, storage: KeyValueStore | null, envBase?: string): string {
  let fromQuery: string | null = null;
  try {
    fromQuery = new URLSearchParams(search).get('backend');
  } catch {
    fromQuery = null;
  }
  if (isLoopbackBackend(fromQuery)) {
    try {
      storage?.setItem(STORAGE_KEY, fromQuery);
    } catch {
      /* storage unavailable: still use it for this page load */
    }
    return fromQuery;
  }
  let remembered: string | null = null;
  try {
    remembered = storage?.getItem(STORAGE_KEY) ?? null;
  } catch {
    remembered = null;
  }
  if (isLoopbackBackend(remembered)) return remembered;
  return envBase || 'http://localhost:8000';
}

export function browserApiBase(): string {
  let storage: KeyValueStore | null = null;
  try {
    storage = window.sessionStorage;
  } catch {
    storage = null;
  }
  const search = typeof window !== 'undefined' ? window.location.search : '';
  return resolveApiBase(search, storage, (import.meta as any).env?.VITE_API_BASE_URL);
}
