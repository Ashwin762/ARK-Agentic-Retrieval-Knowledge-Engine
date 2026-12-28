// Theme and snow: applied at once, remembered in this window (localStorage, read by
// the startup script in index.html so the first paint already has the right theme)
// and saved to ARK's settings so the assistant overlay follows the theme. Looks only.
import { useEffect, useState } from 'react';
import { DisplaySettings, saveDisplay } from './services/settingsApi';

export type ThemeName = DisplaySettings['theme'];
export const THEMES: { id: ThemeName; label: string }[] = [
  { id: 'dark', label: 'Dark' },
  { id: 'black', label: 'Black' },
  { id: 'navy', label: 'Navy' },
];
const THEME_KEY = 'ark_theme';
const SNOW_KEY = 'ark_snow';
const EVENT = 'ark:display';

const isTheme = (t: unknown): t is ThemeName => t === 'dark' || t === 'black' || t === 'navy';

function stored(key: string): string | null {
  try {
    return localStorage.getItem(key);
  } catch {
    return null;
  }
}

function store(key: string, value: string) {
  try {
    localStorage.setItem(key, value);
  } catch {
    /* private mode: the choice lasts for this session only */
  }
}

export function readTheme(): ThemeName {
  const t = stored(THEME_KEY);
  return isTheme(t) ? t : 'dark';
}

export function readSnow(): boolean {
  return stored(SNOW_KEY) !== 'off';
}

export function themeLabel(t: ThemeName): string {
  return THEMES.find((x) => x.id === t)?.label || 'Dark';
}

export function nextTheme(t: ThemeName): ThemeName {
  const i = THEMES.findIndex((x) => x.id === t);
  return THEMES[(i + 1) % THEMES.length].id;
}

function paint(t: ThemeName) {
  document.documentElement.setAttribute('data-theme', t);
  document.documentElement.style.backgroundColor = '';
}

export function setTheme(t: ThemeName, save = true) {
  paint(t);
  store(THEME_KEY, t);
  window.dispatchEvent(new Event(EVENT));
  if (save) saveDisplay({ theme: t }).catch(() => { /* backend not reachable: the window still remembers it */ });
}

export function setSnow(on: boolean, save = true) {
  store(SNOW_KEY, on ? 'on' : 'off');
  window.dispatchEvent(new Event(EVENT));
  if (save) saveDisplay({ snow: on }).catch(() => {});
}

/** On start: this window's own choice wins (and is passed on to the overlay); with none
 *  yet, the saved settings are used. */
export function adoptSavedDisplay(saved?: DisplaySettings) {
  if (!saved) return;
  const local = stored(THEME_KEY), localSnow = stored(SNOW_KEY);
  if (isTheme(local)) {
    if (local !== saved.theme) saveDisplay({ theme: local }).catch(() => {});
  } else if (isTheme(saved.theme)) {
    setTheme(saved.theme, false);
  }
  if (localSnow === null) setSnow(saved.snow !== false, false);
  else if ((localSnow !== 'off') !== saved.snow) saveDisplay({ snow: localSnow !== 'off' }).catch(() => {});
}

export function useDisplay(): { theme: ThemeName; snow: boolean } {
  const [state, setState] = useState(() => ({ theme: readTheme(), snow: readSnow() }));
  useEffect(() => {
    const update = () => setState({ theme: readTheme(), snow: readSnow() });
    window.addEventListener(EVENT, update);
    window.addEventListener('storage', update);
    return () => {
      window.removeEventListener(EVENT, update);
      window.removeEventListener('storage', update);
    };
  }, []);
  return state;
}
