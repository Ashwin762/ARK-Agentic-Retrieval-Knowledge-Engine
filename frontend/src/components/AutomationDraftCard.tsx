import React, { useState } from 'react';
import { Automation, AutomationDraft, getAutomations, saveAutomations, AutomationsState } from '../services/settingsApi';
import { AutomationEditor } from './settings/AutomationEditor';

// Demo automation, Part 2: an automation typed or spoken in the chat is shown back
// here in plain English, editable, and saved only by a click on Save. Voice can't
// save, edit or switch one on: nothing a voice command does reaches this button.

export const AutomationDraftCard: React.FC<{ draft: AutomationDraft }> = ({ draft }) => {
  const [value, setValue] = useState<Automation>(draft.draft as Automation);
  const [opts, setOpts] = useState<AutomationsState | null>(null);
  const [editing, setEditing] = useState(false);
  const [state, setState] = useState<'draft' | 'saving' | 'saved' | 'dismissed'>('draft');
  const [err, setErr] = useState<string | null>(null);

  const edit = async () => {
    setErr(null);
    try {
      setOpts(opts || await getAutomations());
      setEditing(true);
    } catch (e: any) {
      setErr(e.message);
    }
  };
  const save = async () => {
    setState('saving'); setErr(null);
    try {
      const current = await getAutomations();
      await saveAutomations([...(current.automations as Automation[]), value]);
      setState('saved');
    } catch (e: any) {
      setErr(e.message);
      setState('draft');
    }
  };

  if (state === 'dismissed') return <div className="automation-draft automation-draft--done">Not saved.</div>;
  if (state === 'saved') {
    return (
      <div className="automation-draft automation-draft--done" role="status">
        Saved &ldquo;{value.name}&rdquo;. It&apos;s on: when it triggers, ARK prepares a plan card and waits for you.
        Change or remove it in Settings &rsaquo; Automations.
      </div>
    );
  }
  return (
    <div className="automation-draft" data-card-kind="automation-draft">
      <div className="automation-draft-head">
        <strong>New automation: {value.name}</strong>
        <span className="plan-tag-click">Saved only by a click</span>
      </div>
      {!editing && (
        <>
          <p className="automation-draft-summary">{draft.summary}</p>
          {draft.how === 'model' && <p className="ark-hint">ARK's model worked this out from your words; check it before you save.</p>}
        </>
      )}
      {editing && opts && (
        <AutomationEditor value={value} onChange={setValue} kinds={opts.kinds} setups={opts.setups}
          apps={opts.known_apps} maxSteps={opts.max_steps} />
      )}
      <div className="ark-row automation-draft-actions">
        <button type="button" className="home-btn automation-save" disabled={state === 'saving' || !value.name.trim()} onClick={save}>
          {state === 'saving' ? 'Saving...' : 'Save automation'}
        </button>
        {!editing && <button type="button" className="btn-secondary" onClick={edit}>Edit</button>}
        <button type="button" className="btn-secondary" onClick={() => setState('dismissed')}>Don&apos;t save</button>
      </div>
      {err && <p className="ark-error">{err}</p>}
    </div>
  );
};
