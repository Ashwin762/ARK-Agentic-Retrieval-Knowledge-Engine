import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { useDisplay } from '../display';
import { Snow, useSnowAllowed } from './Snow';

// ARK's own intro (demo voice, Part 3). Original artwork: file tiles drawn with
// CSS that tidy into a grid, get swept back to where they were, then settle as
// the ARK wordmark -- "See it first. Undo it after." Then Ask / Approve / Rewind,
// the user's name, and an optional first setup.
// Only transform and opacity animate (smooth at 60 fps); prefers-reduced-motion
// shows each scene's final frame. Skip is always visible; Esc skips; Enter or
// the right arrow goes on.

export const INTRO_SEEN_KEY = 'ark_intro_seen_v1';
export const USER_NAME_KEY = 'ark_user_name';

export function storedUserName(): string {
  try {
    return (window.localStorage.getItem(USER_NAME_KEY) || '').trim();
  } catch {
    return '';
  }
}

// ARK in a 4x5 cell font: 12 + 12 + 10 = 34 cells, one per tile (a 17 x 2 grid).
const LETTERS = [
  ['.XX.', 'X..X', 'XXXX', 'X..X', 'X..X'],
  ['XXX.', 'X..X', 'XXX.', 'X.X.', 'X..X'],
  ['X..X', 'X.X.', 'XX..', 'X.X.', 'X..X'],
];
const STAGE_W = 560;
const STAGE_H = 300;
const TILE_W = 30;
const TILE_H = 38;
const KINDS = ['doc', 'sheet', 'image', 'note', 'tmp'] as const;

interface Pose { x: number; y: number; r: number; s: number }

function rand(seed: number) {
  // small deterministic generator: the same scatter every time
  let t = seed;
  return () => {
    t = (t * 1664525 + 1013904223) % 4294967296;
    return t / 4294967296;
  };
}

function useReducedMotion(): boolean {
  const [reduced, setReduced] = useState(() =>
    typeof window !== 'undefined' && !!window.matchMedia && window.matchMedia('(prefers-reduced-motion: reduce)').matches);
  useEffect(() => {
    if (!window.matchMedia) return;
    const mq = window.matchMedia('(prefers-reduced-motion: reduce)');
    const on = () => setReduced(mq.matches);
    mq.addEventListener?.('change', on);
    return () => mq.removeEventListener?.('change', on);
  }, []);
  return reduced;
}

const TileField: React.FC<{ reduced: boolean; onDone: () => void }> = ({ reduced, onDone }) => {
  const cells = useMemo(() => {
    const out: { x: number; y: number }[] = [];
    const cell = 14, gap = 4, letterGap = 18;
    const width = 3 * (4 * cell + 3 * gap) + 2 * letterGap;
    const left = (STAGE_W - width) / 2, top = (STAGE_H - (5 * cell + 4 * gap)) / 2 - 10;
    LETTERS.forEach((rows, li) => rows.forEach((row, ry) => row.split('').forEach((c, cx) => {
      if (c === 'X') out.push({ x: left + li * (4 * cell + 3 * gap + letterGap) + cx * (cell + gap), y: top + ry * (cell + gap) });
    })));
    return out;
  }, []);
  const n = cells.length;
  const scattered: Pose[] = useMemo(() => {
    const r = rand(7);
    return Array.from({ length: n }, () => ({ x: 10 + r() * (STAGE_W - TILE_W - 20), y: 10 + r() * (STAGE_H - TILE_H - 20),
      r: (r() - 0.5) * 50, s: 1 }));
  }, [n]);
  const grid: Pose[] = useMemo(() => {
    const cols = Math.ceil(n / 2), rows = Math.ceil(n / cols), gx = 31, gy = 52;
    const left = (STAGE_W - (cols - 1) * gx - TILE_W) / 2, top = (STAGE_H - (rows - 1) * gy - TILE_H) / 2;
    return Array.from({ length: n }, (_, i) => ({ x: left + (i % cols) * gx, y: top + Math.floor(i / cols) * gy, r: 0, s: 0.78 }));
  }, [n]);
  const word: Pose[] = useMemo(() => cells.map((c) => ({ x: c.x - (TILE_W - 14) / 2, y: c.y - (TILE_H - 14) / 2, r: 0, s: 0.47 })), [cells]);

  // phases: 0 scattered, 1 grid, 2 swept back, 3 wordmark
  const [phase, setPhase] = useState(reduced ? 3 : 0);
  const [sweep, setSweep] = useState(false);
  useEffect(() => {
    if (reduced) { const t = setTimeout(onDone, 2500); return () => clearTimeout(t); }
    const timers = [
      setTimeout(() => setPhase(1), 300),        // drift into the grid (settled by ~1.6 s)
      setTimeout(() => setSweep(true), 2650),    // hold the neat grid for a beat, then the line sweeps back...
      setTimeout(() => setPhase(2), 2750),       // ...and the tiles return to where they were
      setTimeout(() => setSweep(false), 3550),
      setTimeout(() => setPhase(3), 3700),       // then settle as the wordmark (~4.9 s), tagline after
      setTimeout(onDone, 7400),
    ];
    return () => timers.forEach(clearTimeout);
  }, [reduced, onDone]);

  const poses = phase === 1 ? grid : phase === 3 ? word : scattered;
  return (
    <div className={`intro-stage ${phase === 3 ? 'intro-stage--word' : ''}`} style={{ width: STAGE_W, height: STAGE_H }} data-phase={phase} aria-hidden="true">
      {poses.map((p, i) => {
        // swept back right-to-left, the way the line travels
        const delay = phase === 2 ? Math.round((1 - grid[i].x / STAGE_W) * 380) : phase === 3 ? i * 10 : i * 9;
        return (
          <div key={i} className={`intro-tile intro-tile--${KINDS[i % KINDS.length]}`}
            style={{ transform: `translate(${p.x}px, ${p.y}px) rotate(${p.r}deg) scale(${p.s})`, transitionDelay: `${delay}ms` }} />
        );
      })}
      <div className={`intro-sweep ${sweep ? 'intro-sweep--on' : ''}`} />
      <p className={`intro-tagline ${phase === 3 ? 'intro-tagline--on' : ''}`}>See it first. Undo it after.</p>
    </div>
  );
};

const AskScene: React.FC = () => (
  <div className="intro-scene">
    <div className="intro-bubble intro-bubble--you">When do supplier invoices get paid?</div>
    <div className="intro-bubble intro-bubble--ark">
      Within 30 days of receipt.
      <span className="intro-source">Source: Handbook, page 2</span>
    </div>
    <h2>Ask</h2>
    <p>Answers come with where they came from.</p>
  </div>
);

const ApproveScene: React.FC = () => (
  <div className="intro-scene">
    <div className="intro-mini-card">
      <strong>Organises 38 files into 5 folders</strong>
      {['Make folder Invoices', 'Move invoice-0142.pdf', 'Move holiday.jpg', 'Recycle setup.tmp'].map((s, i) => (
        <label key={s} className={i === 3 ? 'intro-step intro-step--off' : 'intro-step'}>
          <input type="checkbox" checked={i !== 3} readOnly tabIndex={-1} /> {s}
        </label>
      ))}
      <span className="intro-mini-btn">Approve 3 of 4</span>
    </div>
    <h2>Approve</h2>
    <p>You see every step first. Untick anything you don't want.</p>
  </div>
);

const RewindScene: React.FC = () => (
  <div className="intro-scene">
    <div className="intro-rewind" aria-hidden="true">
      {Array.from({ length: 8 }, (_, i) => <span key={i} className={`intro-rw-tile intro-rw-tile--${i}`} />)}
      <span className="intro-rw-label">↶ Rewind</span>
    </div>
    <h2>Rewind</h2>
    <p>Changed your mind? Put it back, step by step.</p>
  </div>
);

interface Props {
  onClose: () => void;
  onCreateSetup: () => void;
}

export const IntroSequence: React.FC<Props> = ({ onClose, onCreateSetup }) => {
  const reduced = useReducedMotion();
  const snowAllowed = useSnowAllowed(useDisplay().snow);
  const [step, setStep] = useState(0);         // 0 tiles, 1 ask, 2 approve, 3 rewind, 4 name, 5 setup
  // demo_start --name: the intro's name field starts with that name (it can still be changed)
  const [name, setName] = useState(() => storedUserName() || (new URLSearchParams(window.location.search).get('name') || '').slice(0, 40));
  const primary = useRef<HTMLButtonElement>(null);
  const nameInput = useRef<HTMLInputElement>(null);
  const last = 5;

  const finish = useCallback((then?: () => void) => {
    try {
      window.localStorage.setItem(INTRO_SEEN_KEY, '1');
      window.localStorage.setItem('ark_onboarding_seen_v1', '1');
    } catch { /* blocked storage: it shows again next time */ }
    onClose();
    then?.();
  }, [onClose]);

  const saveName = () => {
    try {
      const clean = name.replace(/\s+/g, ' ').trim().slice(0, 40);
      if (clean) window.localStorage.setItem(USER_NAME_KEY, clean);
      else window.localStorage.removeItem(USER_NAME_KEY);
    } catch { /* stays unnamed */ }
  };
  const next = useCallback(() => {
    if (step === 4) saveName();
    if (step < last) setStep((s) => s + 1); else finish();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [step, name, finish]);
  const tilesDone = useCallback(() => setStep((s) => (s === 0 ? 1 : s)), []);

  useEffect(() => {
    const t = setTimeout(() => (step === 4 ? nameInput.current : primary.current)?.focus(), 60);
    return () => clearTimeout(t);
  }, [step]);
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape') { e.preventDefault(); if (step === 4) saveName(); finish(); }
      else if (e.key === 'ArrowRight' && step !== 4) { e.preventDefault(); next(); }
    };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [step, next, finish]);

  return (
    <div className={`intro ${reduced ? 'intro--reduced' : ''}`} role="dialog" aria-modal="true" aria-label="Welcome to ARK">
      <Snow active={snowAllowed} contained />
      <button type="button" className="intro-skip" onClick={() => { if (step === 4) saveName(); finish(); }}>Skip intro</button>
      <div className="intro-body" key={step}>
        {step === 0 && <TileField reduced={reduced} onDone={tilesDone} />}
        {step === 1 && <AskScene />}
        {step === 2 && <ApproveScene />}
        {step === 3 && <RewindScene />}
        {step === 4 && (
          <form className="intro-scene" onSubmit={(e) => { e.preventDefault(); next(); }}>
            <h2>What should I call you?</h2>
            <input ref={nameInput} className="intro-name" value={name} maxLength={40} placeholder="Your name"
              aria-label="Your name" onChange={(e) => setName(e.target.value)} />
            <p>Stays on this computer. You can leave it empty.</p>
          </form>
        )}
        {step === 5 && (
          <div className="intro-scene">
            <h2>{storedUserName() ? `Nice to meet you, ${storedUserName()}.` : 'All set.'}</h2>
            <p>Want a first setup? Say its name, like &quot;Study&quot;, and ARK opens your apps, places the windows and
              sets the volume, asking before each step.</p>
          </div>
        )}
      </div>
      <div className="intro-foot">
        <div className="intro-dots" aria-hidden="true">
          {Array.from({ length: last + 1 }, (_, i) => <span key={i} className={i === step ? 'on' : ''} />)}
        </div>
        {step === 5 ? (
          <div className="intro-actions">
            <button type="button" className="btn-secondary" onClick={() => finish()}>Not now</button>
            <button ref={primary} type="button" className="intro-next" onClick={() => finish(onCreateSetup)}>Create a setup</button>
          </div>
        ) : (
          <button ref={primary} type="button" className="intro-next" onClick={next}>
            {step === 4 ? 'Continue' : 'Next'}
          </button>
        )}
      </div>
    </div>
  );
};
