import React from 'react';
import { nextTheme, setTheme, themeLabel, useDisplay } from '../display';

// One click moves to the next theme (Dark -> Black -> Navy). Its label and tooltip
// name the theme in words; on narrow windows only the icon shows.
export const ThemeButton: React.FC = () => {
  const { theme } = useDisplay();
  const next = nextTheme(theme);
  return (
    <button
      type="button"
      className="home-btn theme-btn"
      data-theme-name={theme}
      onClick={() => setTheme(next)}
      aria-label={`Theme: ${themeLabel(theme)}. Switch to ${themeLabel(next)}.`}
      title={`Switch to ${themeLabel(next)}`}
    >
      <span aria-hidden="true">◐</span>
      <span className="theme-btn-name">{themeLabel(theme)}</span>
    </button>
  );
};
