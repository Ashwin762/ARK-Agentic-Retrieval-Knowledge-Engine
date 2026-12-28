import React, { useEffect, useMemo, useState } from 'react';
import {
  PrivateItem,
  ResearchSettings,
  confirmFolderReview,
  controlResearchIndex,
  getResearchSettings,
  pickFolder,
  savePrivateItems,
  startFolderReview,
} from '../../services/settingsApi';

// Settings > Research: what laptop research may read.
//  1. Before any file is opened: a list of folders with document counts (names
//     only) and suggested private ones; nothing is indexed until you confirm.
//  2. Private folders, files and name patterns: never opened, indexed, sent to
//     the model or named on screen. Hidden here too unless you press Show.
//  3. The index: honest coverage, Pause, and Delete index.

function mb(bytes: number): string {
  return `${(bytes / 1024 / 1024).toFixed(1)} MB`;
}

export const ResearchPage: React.FC = () => {
  const [rs, setRs] = useState<ResearchSettings | null>(null);
  const [msg, setMsg] = useState<string | null>(null);
  const [err, setErr] = useState<string | null>(null);
  const [ticked, setTicked] = useState<Record<string, boolean>>({});
  const [showNames, setShowNames] = useState(false);
  const [pattern, setPattern] = useState('');
  const [filePath, setFilePath] = useState('');

  const load = async () => {
    try {
      const r = await getResearchSettings();
      setRs(r);
      setTicked((prev) => {
        if (Object.keys(prev).length || !r.review.folders) return prev;
        const out: Record<string, boolean> = {};
        r.review.folders.forEach((f) => { out[f.path] = f.suggest_private; });
        return out;
      });
    } catch (e: any) {
      setErr(e.message || String(e));
    }
  };
  useEffect(() => {
    void load();
    const t = setInterval(load, 2000);
    return () => clearInterval(t);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  const act = async (fn: () => Promise<any>, ok: string) => {
    setErr(null);
    setMsg(null);
    try {
      await fn();
      setMsg(ok);
      await load();
    } catch (e: any) {
      setErr(e.message || String(e));
    }
  };

  const privateItems = rs?.private || [];
  const addItem = (item: PrivateItem) =>
    act(() => savePrivateItems([...privateItems, item]), 'Marked private. Anything already indexed there was removed.');
  const removeItem = (i: number) =>
    act(() => savePrivateItems(privateItems.filter((_, j) => j !== i)), 'Removed from the private list.');

  const reviewFolders = rs?.review.folders || [];
  const tickedCount = useMemo(() => reviewFolders.filter((f) => ticked[f.path]).length, [reviewFolders, ticked]);

  if (!rs) return <p className="ark-hint">{err || 'Loading…'}</p>;
  const cov = rs.index.coverage;

  return (
    <div className="research-settings">
      <h3>Research with ARK</h3>
      {!rs.full_disk && (
        <p className="ark-hint">
          Laptop research is off. It needs the full-disk opt-in, which scripts/demo_start.py switches on for its own
          processes only (the default stays off). The demo folder needs it too.
        </p>
      )}

      {rs.full_disk && !rs.reviewed && (
        <section className="research-review">
          <h3>Step 1: review your folders</h3>
          <p className="ark-hint">
            Before ARK opens any file, check this list of folders with document counts (names only, nothing is opened)
            and tick the ones to keep private. Suggested ones are ticked: IDs, bank, salary, medical, work and similar.
          </p>
          {rs.review.state !== 'ready' && (
            <button type="button" className="home-btn" disabled={rs.review.state === 'scanning'}
              onClick={() => act(startFolderReview, 'Listing folders (names only)…')}>
              {rs.review.state === 'scanning' ? 'Listing folders…' : 'List my folders'}
            </button>
          )}
          {rs.review.state === 'ready' && (
            <>
              <p className="ark-hint">
                {rs.review.documents?.toLocaleString()} documents in {reviewFolders.length} folders
                ({rs.review.seconds} s). {tickedCount} ticked as private.
              </p>
              <div className="review-list" role="group" aria-label="Folders to keep private">
                {reviewFolders.map((f) => (
                  <label key={f.path} className={`review-row${f.suggest_private ? ' review-row--suggested' : ''}`}>
                    <input type="checkbox" checked={!!ticked[f.path]}
                      onChange={(e) => setTicked({ ...ticked, [f.path]: e.target.checked })} />
                    <span className="review-name">{f.folder}</span>
                    <span className="review-count">{f.documents.toLocaleString()}</span>
                    {f.suggest_private && <span className="review-tag">suggested private</span>}
                  </label>
                ))}
              </div>
              <div className="ark-row">
                <button type="button" className="btn-approve"
                  onClick={() => act(() => confirmFolderReview([
                    ...privateItems,
                    ...reviewFolders.filter((f) => ticked[f.path]).map((f) => ({ kind: 'folder' as const, value: f.path })),
                  ]), 'Confirmed. Indexing has started (names first, then contents).')}>
                  Confirm and start indexing
                </button>
              </div>
            </>
          )}
          {rs.review.state === 'error' && <p className="ark-error">Couldn't list folders ({rs.review.error}).</p>}
        </section>
      )}

      <section>
        <h3>Private</h3>
        <p className="ark-hint">
          Never opened, indexed, sent to the model or named on screen. Marking something private removes it from the
          index at once. Checked on the real path, so shortcuts, junctions and letter case don't get around it.
        </p>
        <div className="ark-row">
          <span>{privateItems.length} private item{privateItems.length === 1 ? '' : 's'}</span>
          {privateItems.length > 0 && (
            <button type="button" className="home-btn" onClick={() => setShowNames(!showNames)}>
              {showNames ? 'Hide names' : 'Show names'}
            </button>
          )}
        </div>
        {showNames && (
          <ul className="private-list">
            {privateItems.map((p, i) => (
              <li key={`${p.kind}:${p.value}`}>
                <span className="private-kind">{p.kind}</span> <span className="private-value">{p.value}</span>
                <button type="button" className="home-btn" onClick={() => removeItem(i)}>Remove</button>
              </li>
            ))}
          </ul>
        )}
        <div className="ark-row">
          <button type="button" className="home-btn" onClick={async () => {
            const f = await pickFolder();
            if (f) void addItem({ kind: 'folder', value: f });
          }}>Add a folder…</button>
          <input aria-label="File path to keep private" placeholder="C:\path\to\file.pdf" value={filePath}
            onChange={(e) => setFilePath(e.target.value)} />
          <button type="button" className="home-btn" disabled={!filePath.trim()}
            onClick={() => { void addItem({ kind: 'file', value: filePath.trim() }); setFilePath(''); }}>Add file</button>
          <input aria-label="Name pattern to keep private" placeholder="*salary*" value={pattern}
            onChange={(e) => setPattern(e.target.value)} />
          <button type="button" className="home-btn" disabled={!pattern.trim()}
            onClick={() => { void addItem({ kind: 'pattern', value: pattern.trim() }); setPattern(''); }}>Add pattern</button>
        </div>
      </section>

      <section>
        <h3>Index</h3>
        <p className="ark-hint">
          Kept only in ARK's data folder on this laptop, readable by your Windows user only; never in git or logs.
          Names first, then contents (Documents, Desktop and Downloads first), then local embeddings. Low priority,
          paused on battery and while ARK works on a task. Always skipped: Windows, Program Files, AppData, the
          recycle bin, hidden and system folders, .git, node_modules, virtual environments, credential and key files,
          .env, browser and password data, online-only cloud files.
        </p>
        <p><strong>Status:</strong> {rs.index.allowed ? (rs.index.pause || rs.index.state) : rs.index.why}</p>
        {cov && (
          <ul className="index-coverage">
            <li>Searched {cov.searched.toLocaleString()} of {cov.documents.toLocaleString()} documents; {cov.skipped.toLocaleString()} skipped
              {Object.keys(cov.skip_reasons).length > 0 && (
                <> ({Object.entries(cov.skip_reasons).map(([k, v]) => `${v.toLocaleString()} ${k}`).join(', ')})</>
              )}
            </li>
            {cov.not_read_yet > 0 && <li>{cov.not_read_yet.toLocaleString()} not read yet (their names are searchable)</li>}
            <li>{cov.passages.toLocaleString()} passages; {cov.embedded.toLocaleString()} with embeddings</li>
            <li>{cov.folders.toLocaleString()} folders · index size {mb(cov.index_bytes)} · last name scan {cov.scan_seconds} s</li>
          </ul>
        )}
        <div className="ark-row">
          {rs.index.pause === 'paused by you' ? (
            <button type="button" className="home-btn" onClick={() => act(() => controlResearchIndex('resume'), 'Resumed.')}>Resume</button>
          ) : (
            <button type="button" className="home-btn" disabled={!rs.index.allowed}
              onClick={() => act(() => controlResearchIndex('pause'), 'Paused.')}>Pause indexing</button>
          )}
          <button type="button" className="btn-deny" disabled={!cov}
            onClick={() => { if (window.confirm('Delete the research index? Your files are not touched.')) void act(() => controlResearchIndex('delete'), 'Index deleted.'); }}>
            Delete index
          </button>
        </div>
        <p className="ark-hint">The demo folder (C:\ARK-shots\demo\Research) is always available as a one-click scope on the home screen.</p>
      </section>
      {msg && <p className="ark-note" role="status">{msg}</p>}
      {err && <p className="ark-error" role="alert">{err}</p>}
    </div>
  );
};
