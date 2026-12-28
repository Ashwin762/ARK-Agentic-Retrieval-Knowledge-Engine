import React, { useEffect, useState } from 'react';
import {
  Automation, AutomationsState, getAutomations, runAutomationNow, saveAutomations, setAutomationsPaused,
} from '../../services/settingsApi';
import { AutomationEditor, blankAutomation } from './AutomationEditor';

// Demo automation, Part 3: the Automations page. Each automation is one trigger
// (a new file, a time, or Run now) and 1-5 steps. When it triggers, ARK prepares a
// plan card and waits for you; it never approves or runs anything by itself.
// Removing an automation removes only its saved definition, never any file.

const RESULT_LABEL: Record<string, string> = {
  completed: 'Done', stopped: 'Cancelled', cancelled: 'Cancelled', denied: 'Cancelled', failed: "Didn't finish",
  missing: 'Card closed', skipped: 'Skipped',
};

function when(at: number | null): string {
  if (!at) return '';
  const d = new Date(at * 1000);
  return d.toLocaleString([], { weekday: 'short', hour: '2-digit', minute: '2-digit' });
}

export const AutomationsPage: React.FC = () => {
  const [state, setState] = useState<AutomationsState | null>(null);
  const [editing, setEditing] = useState<{ index: number; value: Automation } | null>(null);
  const [msg, setMsg] = useState<string | null>(null);
  const [err, setErr] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  const load = () => getAutomations().then(setState).catch((e) => setErr(e.message));
  useEffect(() => { load(); const t = setInterval(load, 5000); return () => clearInterval(t); }, []);

  if (!state) return <p className="ark-hint">{err || 'Loading automations...'}</p>;

  const act = async (fn: () => Promise<any>, ok: string) => {
    setBusy(true); setErr(null); setMsg(null);
    try {
      const out = await fn();
      if (out && out.automations) setState(out); else await load();
      setMsg(ok);
      return true;
    } catch (e: any) {
      setErr(e.message);
      return false;
    } finally {
      setBusy(false);
    }
  };
  const list = state.automations as Automation[];
  const save = async () => {
    if (!editing) return;
    const next = [...list];
    if (editing.index < 0) next.push(editing.value); else next[editing.index] = editing.value;
    if (await act(() => saveAutomations(next), `Saved "${editing.value.name}".`)) setEditing(null);
  };

  if (editing) {
    return (
      <div className="automations-edit">
        <h3>{editing.index < 0 ? 'New automation' : `Edit ${list[editing.index].name}`}</h3>
        <AutomationEditor value={editing.value} onChange={(value) => setEditing({ ...editing, value })}
          kinds={state.kinds} setups={state.setups} apps={state.known_apps} maxSteps={state.max_steps} />
        <div className="ark-row">
          <button type="button" className="home-btn" disabled={busy || !editing.value.name.trim()} onClick={save}>Save automation</button>
          <button type="button" className="btn-secondary" disabled={busy} onClick={() => { setEditing(null); setErr(null); }}>Cancel</button>
        </div>
        {err && <p className="ark-error">{err}</p>}
      </div>
    );
  }

  return (
    <>
      <h3>Automations</h3>
      <p className="ark-hint">
        An automation watches a folder or a clock and prepares a plan card for you. It never approves or runs anything
        by itself, and it only works while ARK is open. You can also type or say one, for example &quot;whenever a PDF
        lands in Downloads, move it to Documents/PDFs&quot;.
      </p>
      <label className="ark-row automations-pause">
        <input type="checkbox" checked={state.paused} disabled={busy}
          onChange={(e) => act(() => setAutomationsPaused(e.target.checked), e.target.checked ? 'All automations are paused.' : 'Automations are on again.')} />
        {' '}Pause all automations
      </label>
      {state.problems.length > 0 && (
        <div className="ark-error">
          <p>Some saved automations were rejected and won&apos;t run:</p>
          <ul>{state.problems.map((p) => <li key={p}>{p}</li>)}</ul>
        </div>
      )}
      {list.length === 0 && <p className="ark-hint automations-empty">No automations yet.</p>}
      <ul className="automations-list">
        {state.automations.map((a, i) => (
          <li key={a.id} className={`automations-item ${a.enabled && !state.paused ? '' : 'automations-item--off'}`} data-automation={a.name}>
            <div className="automations-main">
              <strong>{a.name}</strong>
              <div className="ark-hint">{a.trigger_text}</div>
              <ol className="automations-steps">{a.steps_text.map((s, k) => <li key={k}>{s}</li>)}</ol>
              <div className="automations-last">
                {a.waiting ? 'A card is waiting for you in the chat.'
                  : a.last_result ? `Last run: ${RESULT_LABEL[a.last_result.status] || a.last_result.text}${a.last_result.at ? ` · ${when(a.last_result.at)}` : ''}`
                    : 'Not run yet.'}
              </div>
            </div>
            <div className="automations-actions">
              <label className="automations-switch">
                <input type="checkbox" checked={a.enabled} disabled={busy} aria-label={`${a.name} on or off`}
                  onChange={() => act(() => saveAutomations(list.map((x, j) => (j === i ? { ...x, enabled: !x.enabled } : x))),
                    `${a.name} is ${a.enabled ? 'off' : 'on'}.`)} />
                {a.enabled ? ' On' : ' Off'}
              </label>
              <button type="button" className="btn-secondary" disabled={busy || a.waiting || state.paused}
                onClick={() => act(() => runAutomationNow(a.id), `Prepared a plan card for "${a.name}" in the chat. Nothing runs until you approve it.`)}>Run now</button>
              <button type="button" className="btn-secondary" disabled={busy}
                onClick={() => { setMsg(null); setEditing({ index: i, value: JSON.parse(JSON.stringify(list[i])) }); }}>Edit</button>
              <button type="button" className="btn-secondary" disabled={busy}
                onClick={() => {
                  if (window.confirm(`Remove the automation "${a.name}"? Only the automation is removed; no files are touched.`)) {
                    act(() => saveAutomations(list.filter((_, j) => j !== i)), `Removed ${a.name}. No files were touched.`);
                  }
                }}>Remove</button>
            </div>
          </li>
        ))}
      </ul>
      <button type="button" className="home-btn" disabled={busy}
        onClick={() => { setMsg(null); setEditing({ index: -1, value: blankAutomation() }); }}>New automation</button>
      {msg && <p className="ark-hint">{msg}</p>}
      {err && <p className="ark-error">{err}</p>}
    </>
  );
};
