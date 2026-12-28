import React, { useEffect, useRef, useState } from 'react';
import { controlTask, getTaskLive, LiveRecord, sourceViewerUrl } from '../services/api';

/**
 * The live panel: what ARK is really doing right now, while the main window
 * is shrunk to a small always-on-top panel (Electron) or shown in a corner
 * (browser). Everything on it comes from the backend's live record, written
 * by the code doing the work at that moment -- no invented steps, no delays.
 * Pause waits before the next step; Stop ends the run within a second.
 * Sources the research shows are opened in ARK's own viewer windows.
 */

export interface LivePanelProps {
  taskId: string;
  request: string;
  inWindow: boolean;          // true when the whole (shrunk) window is the panel
  onClose?: () => void;
}

function fmt(seconds: number): string {
  const s = Math.max(0, Math.floor(seconds));
  return `${Math.floor(s / 60)}:${String(s % 60).padStart(2, '0')}`;
}

export const LivePanel: React.FC<LivePanelProps> = ({ taskId, request, inWindow }) => {
  const [live, setLive] = useState<LiveRecord>({});
  const [now, setNow] = useState(Date.now());
  const [busy, setBusy] = useState<'' | 'pause' | 'continue' | 'stop'>('');
  const startRef = useRef<number>(Date.now());
  const shownRef = useRef<Set<number>>(new Set());

  useEffect(() => {
    let alive = true;
    const tick = async () => {
      while (alive) {
        const rec = await getTaskLive(taskId);
        if (!alive) break;
        if (typeof rec.elapsed === 'number' && rec.elapsed > 0) {
          startRef.current = Date.now() - rec.elapsed * 1000;
        }
        setLive(rec);
        const bridge = (window as any).ark;
        for (const item of rec.show || []) {
          if (shownRef.current.has(item.at)) continue;
          shownRef.current.add(item.at);
          const url = sourceViewerUrl(taskId, {
            n: item.source,
            kind: item.kind,
            ext: (item as any).ext,
            unit: (item as any).unit,
            num: (item as any).num,
            url: (item as any).url,
          });
          if (bridge?.openSource && url) bridge.openSource({ url, title: item.title + (item.where ? ` (${item.where})` : '') });
        }
        await new Promise((r) => setTimeout(r, 250));
      }
    };
    void tick();
    const clock = setInterval(() => setNow(Date.now()), 500);
    return () => {
      alive = false;
      clearInterval(clock);
    };
  }, [taskId]);

  const press = async (action: 'pause' | 'continue' | 'stop') => {
    setBusy(action);
    await controlTask(taskId, action);
    setBusy('');
  };

  const done = live.done || [];
  const elapsed = live.finished && typeof live.elapsed === 'number' ? live.elapsed : (now - startRef.current) / 1000;
  const counts = live.counts || {};
  const current = live.stopping
    ? 'Stopping…'
    : live.paused
      ? 'Paused — press Continue to go on'
      : live.action || (live.progress?.action ? live.progress.action : 'Starting…');

  return (
    <div className={`live-panel${inWindow ? ' live-panel--window' : ''}`} role="region" aria-label="ARK is working">
      <div className="live-head">
        <span className="live-dot" aria-hidden="true" />
        <span className="live-title">{live.kind === 'research' ? 'Researching' : 'Working'}</span>
        <span className="live-elapsed" aria-label="Elapsed time">{fmt(elapsed)}</span>
      </div>
      <div className="live-request" title={request}>{live.request || request}</div>
      <div className="live-now" aria-live="polite">{current}</div>
      {typeof counts.documents === 'number' && (
        <div className="live-counts">
          {counts.searched?.toLocaleString()} of {counts.documents.toLocaleString()} documents searchable
          {counts.skipped ? ` · ${counts.skipped.toLocaleString()} skipped` : ''}
        </div>
      )}
      <ol className="live-done">
        {done.slice(-6).map((d) => (
          <li key={d.at}>
            <span className="live-check" aria-hidden="true">✓</span> {d.text}
          </li>
        ))}
      </ol>
      <div className="live-actions">
        {live.paused ? (
          <button type="button" className="btn-secondary" disabled={!!busy} onClick={() => press('continue')}>
            Continue
          </button>
        ) : (
          <button type="button" className="btn-secondary" disabled={!!busy || !!live.stopping} onClick={() => press('pause')}>
            Pause
          </button>
        )}
        <button type="button" className="btn-stop" disabled={!!busy || !!live.stopping} onClick={() => press('stop')}>
          Stop
        </button>
      </div>
    </div>
  );
};
