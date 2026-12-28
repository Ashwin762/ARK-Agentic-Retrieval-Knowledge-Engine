import React, { useEffect, useMemo, useState } from 'react';

// Light, slow snowfall behind the home screen and the intro. Looks only.
// - at most MAX_FLAKES flakes, painted behind all content (z-index -1) and never
//   catching a click (pointer-events: none);
// - only transform and opacity animate, so the browser's compositor does the work;
// - gone while the window is hidden and when Windows asks for less motion.
export const MAX_FLAKES = 60;

function useReducedMotion(): boolean {
  const [reduced, setReduced] = useState(
    () => typeof window !== 'undefined' && !!window.matchMedia?.('(prefers-reduced-motion: reduce)').matches
  );
  useEffect(() => {
    const mq = window.matchMedia?.('(prefers-reduced-motion: reduce)');
    if (!mq) return;
    const on = () => setReduced(mq.matches);
    mq.addEventListener?.('change', on);
    return () => mq.removeEventListener?.('change', on);
  }, []);
  return reduced;
}

function useWindowVisible(): boolean {
  const [visible, setVisible] = useState(() => typeof document === 'undefined' || document.visibilityState !== 'hidden');
  useEffect(() => {
    const on = () => setVisible(document.visibilityState !== 'hidden');
    document.addEventListener('visibilitychange', on);
    return () => document.removeEventListener('visibilitychange', on);
  }, []);
  return visible;
}

/** True when snow may fall now: switched on, the window is showing, and no reduced motion. */
export function useSnowAllowed(enabled: boolean): boolean {
  const reduced = useReducedMotion();
  const visible = useWindowVisible();
  return enabled && visible && !reduced;
}

// A small fixed pseudo-random sequence, so the flakes don't jump on re-render.
function rand(seed: number): () => number {
  let s = seed >>> 0;
  return () => {
    s = (s * 1664525 + 1013904223) >>> 0;
    return s / 4294967296;
  };
}

interface Flake { x: number; size: number; duration: number; delay: number; drift: number; opacity: number }

function makeFlakes(count: number): Flake[] {
  const r = rand(20261230);
  return Array.from({ length: count }, () => ({
    x: r() * 100,
    size: 2 + r() * 3.5,
    duration: 14 + r() * 14,          // slow: 14-28 s from top to bottom
    delay: -r() * 28,                 // already falling when it appears
    drift: (r() - 0.5) * 80,          // gentle sideways drift, px
    opacity: 0.35 + r() * 0.5,
  }));
}

export const Snow: React.FC<{ active: boolean; contained?: boolean }> = ({ active, contained }) => {
  const [width, setWidth] = useState(() => (typeof window !== 'undefined' ? window.innerWidth : 1280));
  useEffect(() => {
    const on = () => setWidth(window.innerWidth);
    window.addEventListener('resize', on);
    return () => window.removeEventListener('resize', on);
  }, []);
  const count = Math.min(MAX_FLAKES, Math.max(16, Math.round(width / 32)));
  const flakes = useMemo(() => makeFlakes(count), [count]);
  if (!active) return null;
  return (
    <div className={`snow-layer${contained ? ' snow-layer--contained' : ''}`} aria-hidden="true" data-flakes={flakes.length}>
      {flakes.map((f, i) => (
        <span
          key={i}
          className="snow-flake"
          style={{
            left: `${f.x}%`,
            width: f.size,
            height: f.size,
            opacity: f.opacity,
            animationDuration: `${f.duration}s`,
            animationDelay: `${f.delay}s`,
            ['--drift' as string]: `${f.drift}px`,
          } as React.CSSProperties}
        />
      ))}
    </div>
  );
};
