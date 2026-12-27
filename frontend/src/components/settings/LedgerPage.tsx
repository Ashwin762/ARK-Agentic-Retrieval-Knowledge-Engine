import React, { useEffect, useState } from 'react';
import { LedgerRow, LedgerView, RewindScope, approveFromWindow, getLedger, setUndoRetention, startRewind,
  undoFromLedger } from '../../services/settingsApi';
import { getApproval, resumeTask } from '../../services/api';

// Settings > Activity (R1, docs/proposal_rewind.md section 2): what ARK did,
// newest first, with before/after for each change and an Undo button. Undo
// starts the normal undo flow; if putting it back needs an approval, the
// Approve button here is a click in ARK's own window (channel "click").
// Shows paths and values from ARK's protected local undo history only;
// never file contents or window titles.

const SINCE: Record<string, number> = { 'Last hour': 3600, Today: 86400, 'Last 7 days': 7 * 86400, All: 0 };

function when(ts: number): string {
  return new Date(ts * 1000).toLocaleString();
}

function fmt(v: Record<string, any> | undefined): string {
  if (!v) return '';
  return Object.entries(v)
    .filter(([, x]) => x !== undefined)
    .map(([k, x]) => `${k.replace(/_/g, ' ')}: ${x === null ? '(none)' : Array.isArray(x) ? x.join(', ') : String(x)}`)
    .join('; ');
}

export const LedgerPage: React.FC = () => {
  const [view, setView] = useState<LedgerView | null>(null);
  const [range, setRange] = useState('Today');
  const [origin, setOrigin] = useState('');
  const [taskId, setTaskId] = useState('');
  const [open, setOpen] = useState<string | null>(null);
  const [msg, setMsg] = useState<string | null>(null);
  const [pending, setPending] = useState<{ taskId: string; approvalId: string; label: string } | null>(null);
  // R2: a rewind card -- what will be restored / skipped / can't be undone; confirmed only by this click
  const [rewindCard, setRewindCard] = useState<{ taskId: string; approvalId: string; restore: string[]; skip: string[];
    cannotUndo: string[] } | null>(null);
  const [days, setDays] = useState(14);

  const load = async () => {
    try {
      const since = SINCE[range] ? Date.now() / 1000 - SINCE[range] : undefined;
      const v = await getLedger({ since, origin: origin || undefined, task_id: taskId || undefined });
      setView(v);
      setDays(v.journal.retention_days);
    } catch (e: any) {
      setMsg(e.message);
    }
  };
  useEffect(() => { load(); }, [range, origin, taskId]);

  const undo = async (row: LedgerRow) => {
    setMsg(null);
    try {
      const task = await undoFromLedger(row.undo_id as string);
      if (task.status === 'waiting_for_approval' && task.pending_approval_id) {
        setPending({ taskId: task.task_id, approvalId: task.pending_approval_id, label: row.summary || row.tool_name });
      } else {
        setMsg(task.result?.final_answer || task.error || 'Done.');
      }
      load();
    } catch (e: any) {
      setMsg(e.message);
    }
  };

  const rewind = async (scope: RewindScope) => {
    setMsg(null);
    try {
      const task = await startRewind(scope);
      if (task.status === 'waiting_for_approval' && task.pending_approval_id) {
        const appr: any = await getApproval(task.pending_approval_id);
        const a = appr.arguments || {};
        setRewindCard({ taskId: task.task_id, approvalId: task.pending_approval_id, restore: a.restore || [],
          skip: a.skip || [], cannotUndo: a.cannot_undo || [] });
      } else {
        setMsg(task.result?.final_answer || task.error || 'Nothing to rewind.');
      }
    } catch (e: any) {
      setMsg(e.message);
    }
  };

  const confirmRewind = async () => {
    if (!rewindCard) return;
    try {
      await approveFromWindow(rewindCard.approvalId, 'rewind confirmed in the Activity page');
      const done = await resumeTask(rewindCard.taskId, rewindCard.approvalId);
      const obs = done?.result?.observations || [];
      setMsg(obs.length ? (obs[obs.length - 1].output?.message || 'Done.') : (done?.result?.final_answer || 'Done.'));
    } catch (e: any) {
      setMsg(e.message);
    }
    setRewindCard(null);
    load();
  };

  const approve = async () => {
    if (!pending) return;
    try {
      await approveFromWindow(pending.approvalId, 'undo approved in the Activity page');
      await resumeTask(pending.taskId, pending.approvalId);
      setMsg(`Undone: ${pending.label}`);
    } catch (e: any) {
      setMsg(e.message);
    }
    setPending(null);
    load();
  };

  const saveDays = async () => {
    try {
      await setUndoRetention(days);
      setMsg(`ARK keeps undo history for ${days} days.`);
      load();
    } catch (e: any) {
      setMsg(e.message);
    }
  };

  if (!view) return <p className="ark-hint">{msg || 'Loading...'}</p>;
  const j = view.journal;

  return (
    <>
      <p className={view.audit_chain.intact ? 'ark-hint' : 'ark-error'}>Activity log: {view.audit_text}.{' '}
        Undo history: {view.journal_text}.</p>
      <p className="ark-hint">
        Undo history: {j.entries} actions, {(j.bytes / 1024).toFixed(0)} KB
        {j.oldest ? `, oldest from ${when(j.oldest)}` : ''}. ARK can undo things up to {j.retention_days} days old.
      </p>
      <div className="ark-row">
        <label>Keep undo history for{' '}
          <input type="number" min={1} max={90} value={days} onChange={(e) => setDays(Number(e.target.value))}
                 style={{ width: 56 }} aria-label="Days to keep undo history" /> days</label>
        <button type="button" className="home-btn" onClick={saveDays}>Save</button>
      </div>
      <div className="ark-row">
        <select value={range} onChange={(e) => setRange(e.target.value)} aria-label="Time range">
          {Object.keys(SINCE).map((k) => <option key={k}>{k}</option>)}
        </select>
        <select value={origin} onChange={(e) => setOrigin(e.target.value)} aria-label="Started from">
          <option value="">From anywhere</option>
          <option value="voice">Voice</option>
          <option value="hotkey">Hotkey</option>
          <option value="window">This window</option>
          <option value="agent">Agent</option>
        </select>
        <input value={taskId} onChange={(e) => setTaskId(e.target.value.trim())} placeholder="task id (optional)"
               aria-label="Task id" />
      </div>
      {msg && <p className="ark-hint">{msg}</p>}
      {rewindCard && (
        <div className="ark-modal-backdrop">
          <div className="ark-modal" role="dialog" aria-label="Confirm rewind">
            <h3>Put these back?</h3>
            {rewindCard.restore.length > 0 && <><h4>Will be put back ({rewindCard.restore.length})</h4>
              <ul>{rewindCard.restore.map((x, i) => <li key={i}>{x}</li>)}</ul></>}
            {rewindCard.skip.length > 0 && <><h4>Will be left alone</h4>
              <ul>{rewindCard.skip.map((x, i) => <li key={i}>{x}</li>)}</ul></>}
            {rewindCard.cannotUndo.length > 0 && <><h4>Can't be undone</h4>
              <ul>{rewindCard.cannotUndo.map((x, i) => <li key={i}>{x}</li>)}</ul></>}
            <p className="ark-hint">Each step is still checked against your permissions as it runs.</p>
            <div className="ark-row">
              <button type="button" className="home-btn" onClick={confirmRewind}>Put them back</button>
              <button type="button" className="home-btn" onClick={() => setRewindCard(null)}>Cancel</button>
            </div>
          </div>
        </div>
      )}
      {pending && (
        <div className="ark-row">
          <span>Putting back "{pending.label}" needs your OK.</span>
          <button type="button" className="home-btn" onClick={approve}>Approve</button>
          <button type="button" className="home-btn" onClick={() => setPending(null)}>Not now</button>
        </div>
      )}
      <table className="ark-policy">
        <thead><tr><th>When</th><th>What</th><th>How</th><th>Undo</th></tr></thead>
        <tbody>
          {view.rows.length === 0 && <tr><td colSpan={4}>Nothing in this range.</td></tr>}
          {view.rows.map((r, idx) => (
            <React.Fragment key={r.id}>
              {r.rewind_id && (idx === 0 || view.rows[idx - 1].rewind_id !== r.rewind_id) && (
                <tr><td colSpan={4} className="ark-hint">
                  Rewind {r.rewind_id}{' '}
                  <button type="button" className="link-btn" onClick={() => rewind({ scope: 'redo', rewind_id: r.rewind_id as string })}>
                    Redo this rewind</button>
                </td></tr>
              )}
              <tr onClick={() => setOpen(open === r.id ? null : r.id)} style={{ cursor: 'pointer' }}>
                <td>{when(r.timestamp)}</td>
                <td>{r.summary || r.tool_name.replace(/_/g, ' ')}{r.tainted ? ' (after reading untrusted content)' : ''}</td>
                <td>{[r.origin, r.result === 'skipped_by_user' ? 'skipped by you' : r.decision === 'allow' ? 'just happened' : r.approval_channel ? `approved by ${r.approval_channel}` : r.result]
                  .filter(Boolean).join(', ')}</td>
                <td>
                  {r.reversible && r.undo_state === 'can undo' && r.undo_id ? (
                    <button type="button" className="link-btn" onClick={(e) => { e.stopPropagation(); undo(r); }}>Undo</button>
                  ) : r.undo_state}
                </td>
              </tr>
              {open === r.id && (
                <tr><td colSpan={4} className="ark-hint">
                  {r.diff && <>{r.diff.program ? `${r.diff.program}: ` : ''}{r.diff.setting ? `${r.diff.setting}: ` : ''}
                    before: {fmt(r.diff.before)} -&gt; after: {fmt(r.diff.after)}{' '}</>}
                  <button type="button" className="link-btn" onClick={() => rewind({ scope: 'since', since: Math.floor(r.timestamp) })}>
                    Rewind to here</button>
                  {r.task_id && r.task_id.startsWith('task_') && (
                    <button type="button" className="link-btn" onClick={() => rewind({ scope: 'request', task_id: r.task_id as string })}>
                      Undo this request</button>
                  )}
                </td></tr>
              )}
            </React.Fragment>
          ))}
        </tbody>
      </table>
    </>
  );
};
