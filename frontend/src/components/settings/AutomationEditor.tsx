import React from 'react';
import { Automation, AutomationStep, AutomationTrigger } from '../../services/settingsApi';

// Demo automation: the one editor for an automation, used on the Automations page
// and on the draft card in the chat. It only edits a local copy; the server checks
// everything again when it is saved (a click), and on load and when it triggers.

export const DAYS = ['mon', 'tue', 'wed', 'thu', 'fri', 'sat', 'sun'];
const DAY_LABEL: Record<string, string> = { mon: 'Mon', tue: 'Tue', wed: 'Wed', thu: 'Thu', fri: 'Fri', sat: 'Sat', sun: 'Sun' };
const KIND_LABEL: Record<string, string> = {
  pdf: 'PDFs', image: 'Images', document: 'Documents', spreadsheet: 'Spreadsheets', presentation: 'Presentations',
  archive: 'Zip files', audio: 'Audio', video: 'Video', any: 'Any file',
};
const STEP_LABEL: Record<AutomationStep['type'], string> = {
  move: 'Move the new files to a folder', organise: 'Tidy a folder by file type', setup: 'Run a saved setup',
  open_app: 'Open an app', email_draft: 'Prepare an email draft (you send it)',
};

export const blankAutomation = (): Automation => ({
  id: '', name: '', enabled: true,
  trigger: { type: 'file', folder: '', kinds: ['pdf'], pattern: null },
  steps: [{ type: 'move', to: '' }],
});

function blankStep(type: AutomationStep['type'], setups: string[], apps: string[]): AutomationStep {
  switch (type) {
    case 'move': return { type, to: '' };
    case 'organise': return { type, folder: '' };
    case 'setup': return { type, name: setups[0] || '' };
    case 'open_app': return { type, app: apps[0] || '' };
    default: return { type: 'email_draft', to: '', subject: '', body: '' };
  }
}

const FolderInput: React.FC<{ label: string; value: string; onChange: (v: string) => void }> = ({ label, value, onChange }) => {
  const ark = (window as any).ark;
  return (
    <label className="ark-row automation-folder">
      {label}
      <input value={value} placeholder="C:\\Users\\you\\Downloads" onChange={(e) => onChange(e.target.value)} />
      {ark?.pickFolder && (
        <button type="button" className="btn-secondary"
          onClick={async () => { const p = await ark.pickFolder(); if (p) onChange(p); }}>Browse</button>
      )}
    </label>
  );
};

export const AutomationEditor: React.FC<{
  value: Automation;
  onChange: (a: Automation) => void;
  kinds: string[];
  setups: string[];
  apps: string[];
  maxSteps: number;
}> = ({ value: a, onChange, kinds, setups, apps, maxSteps }) => {
  const set = (patch: Partial<Automation>) => onChange({ ...a, ...patch });
  const setTrigger = (t: AutomationTrigger) => {
    // a move step needs a new-file trigger
    const steps = t.type === 'file' ? a.steps : a.steps.filter((s) => s.type !== 'move');
    set({ trigger: t, steps: steps.length ? steps : [blankStep('organise', setups, apps)] });
  };
  const setStep = (i: number, s: AutomationStep) => set({ steps: a.steps.map((x, j) => (j === i ? s : x)) });
  const t = a.trigger;
  const stepTypes = (Object.keys(STEP_LABEL) as AutomationStep['type'][])
    .filter((k) => k !== 'move' || t.type === 'file')
    .filter((k) => k !== 'setup' || setups.length > 0)
    .filter((k) => k !== 'open_app' || apps.length > 0);

  return (
    <div className="automation-editor">
      <label className="ark-row">
        Name
        <input value={a.name} maxLength={30} placeholder="Sort PDFs" onChange={(e) => set({ name: e.target.value })} />
      </label>

      <h4>When</h4>
      <div className="ark-row automation-trigger-kind" role="radiogroup" aria-label="When it starts">
        {([['file', 'A new file arrives'], ['time', 'At a time'], ['manual', 'Only when I press Run now']] as const).map(([k, l]) => (
          <label key={k}>
            <input type="radio" name="trigger" checked={t.type === k} onChange={() => setTrigger(
              k === 'file' ? { type: 'file', folder: '', kinds: ['pdf'], pattern: null }
                : k === 'time' ? { type: 'time', at: '18:00', days: [...DAYS] } : { type: 'manual' })} /> {l}
          </label>
        ))}
      </div>
      {t.type === 'file' && (
        <>
          <FolderInput label="In folder" value={t.folder} onChange={(folder) => setTrigger({ ...t, folder })} />
          <div className="ark-row automation-kinds">
            {kinds.map((k) => (
              <label key={k}>
                <input type="checkbox" checked={t.kinds.includes(k)} onChange={() => {
                  const on = t.kinds.includes(k);
                  const next = on ? t.kinds.filter((x) => x !== k) : [...t.kinds.filter((x) => x !== 'any'), k];
                  setTrigger({ ...t, kinds: k === 'any' && !on ? ['any'] : next.length ? next : ['any'] });
                }} /> {KIND_LABEL[k] || k}
              </label>
            ))}
          </div>
          <label className="ark-row">
            Name pattern (optional)
            <input value={t.pattern || ''} maxLength={60} placeholder="invoice*"
              onChange={(e) => setTrigger({ ...t, pattern: e.target.value || null })} />
          </label>
          <p className="ark-hint">ARK waits until a file has finished downloading, and puts files that arrive together on one card.</p>
        </>
      )}
      {t.type === 'time' && (
        <>
          <label className="ark-row">
            At
            <input type="time" value={t.at} onChange={(e) => setTrigger({ ...t, at: e.target.value })} />
          </label>
          <div className="ark-row automation-days">
            {DAYS.map((d) => (
              <label key={d}>
                <input type="checkbox" checked={t.days.includes(d)} onChange={() => setTrigger({
                  ...t, days: t.days.includes(d) ? t.days.filter((x) => x !== d) : DAYS.filter((x) => x === d || t.days.includes(x)),
                })} /> {DAY_LABEL[d]}
              </label>
            ))}
          </div>
          <p className="ark-hint">Only while ARK is open. If ARK was closed at that time, it offers the run once when it next starts.</p>
        </>
      )}

      <h4>Then</h4>
      {a.steps.map((s, i) => (
        <div key={i} className="automation-step">
          <div className="ark-row">
            <span className="automation-step-n">{i + 1}.</span>
            <select aria-label={`Step ${i + 1}`} value={s.type}
              onChange={(e) => setStep(i, blankStep(e.target.value as AutomationStep['type'], setups, apps))}>
              {stepTypes.concat(stepTypes.includes(s.type) ? [] : [s.type]).map((k) => <option key={k} value={k}>{STEP_LABEL[k]}</option>)}
            </select>
            {a.steps.length > 1 && (
              <button type="button" className="btn-secondary" aria-label={`Remove step ${i + 1}`}
                onClick={() => set({ steps: a.steps.filter((_, j) => j !== i) })}>Remove</button>
            )}
          </div>
          {s.type === 'move' && <FolderInput label="To folder" value={s.to} onChange={(to) => setStep(i, { ...s, to })} />}
          {s.type === 'organise' && <FolderInput label="Folder" value={s.folder} onChange={(folder) => setStep(i, { ...s, folder })} />}
          {s.type === 'setup' && (
            <select aria-label="Setup" value={s.name} onChange={(e) => setStep(i, { ...s, name: e.target.value })}>
              {setups.map((n) => <option key={n} value={n}>{n}</option>)}
            </select>
          )}
          {s.type === 'open_app' && (
            <select aria-label="App" value={s.app} onChange={(e) => setStep(i, { ...s, app: e.target.value })}>
              {apps.map((n) => <option key={n} value={n}>{n}</option>)}
            </select>
          )}
          {s.type === 'email_draft' && (
            <>
              <label className="ark-row">To<input value={s.to} onChange={(e) => setStep(i, { ...s, to: e.target.value })} /></label>
              <label className="ark-row">Subject<input value={s.subject} maxLength={150} onChange={(e) => setStep(i, { ...s, subject: e.target.value })} /></label>
              <label className="ark-row">Body<textarea value={s.body} maxLength={2000} rows={3} onChange={(e) => setStep(i, { ...s, body: e.target.value })} /></label>
            </>
          )}
        </div>
      ))}
      {a.steps.length < maxSteps && (
        <button type="button" className="btn-secondary"
          onClick={() => set({ steps: [...a.steps, blankStep(stepTypes.includes('organise') ? 'organise' : stepTypes[0], setups, apps)] })}>
          Add a step
        </button>
      )}
      <p className="ark-hint">When it starts, ARK only prepares a plan card. Nothing runs until you click Approve on it.</p>
    </div>
  );
};
