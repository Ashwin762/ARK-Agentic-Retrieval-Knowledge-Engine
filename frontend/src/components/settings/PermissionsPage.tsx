import React, { useEffect, useMemo, useState } from 'react';
import {
  PermDecision,
  PermEntry,
  PermRow,
  PermissionsView,
  PolicyChange,
  confirmPermissions,
  createGrant,
  getPermissions,
  revokeGrant,
  savePermissions,
} from '../../services/settingsApi';

// Settings > Permissions (S1, docs/proposal_system_control.md section 2).
// Every change goes through a confirmation dialog: the backend issues a
// one-time token for exactly the change shown, and saving needs it. ARK's
// fixed safety rules (the floor) are listed and can't be changed here.

const PROFILE_TEXT: Record<string, string> = {
  cautious: 'Asks before almost everything; clicking, typing and browser control are off.',
  balanced: 'Low-risk actions like moving a window just happen; everything else asks.',
  power_user: 'More just happens inside the folders, apps and sites you list. High-risk actions only with a list.',
};

const DECISION_TEXT: Record<string, string> = {
  allow: 'just do it',
  ask: 'ask first',
  deny: 'never',
  default: 'ARK default',
};

type Draft = Record<string, PermEntry>;

function scopeText(entry: PermEntry | null | undefined, kind: string | null): string {
  if (!entry || !kind) return '';
  const values = (entry as any)[kind] as string[] | undefined;
  return values && values.length ? values.join(', ') : '';
}

export const PermissionsPage: React.FC = () => {
  const [view, setView] = useState<PermissionsView | null>(null);
  const [profile, setProfile] = useState('balanced');
  const [draft, setDraft] = useState<Draft>({});
  const [error, setError] = useState<string | null>(null);
  const [note, setNote] = useState<string | null>(null);
  const [pending, setPending] = useState<{ token: string; changes: PolicyChange[]; loosening: boolean } | null>(null);
  const [showFloor, setShowFloor] = useState(false);

  const load = (v?: PermissionsView) => {
    const apply = (p: PermissionsView) => {
      setView(p);
      setProfile(p.profile);
      const d: Draft = {};
      p.capabilities.forEach((r) => { if (r.user) d[r.capability] = r.user; });
      setDraft(d);
    };
    if (v) apply(v);
    else getPermissions().then(apply).catch((e) => setError(e.message));
  };
  useEffect(() => load(), []);

  const groups = useMemo(() => {
    const out: Record<string, PermRow[]> = {};
    (view?.capabilities || []).forEach((r) => { (out[r.group] = out[r.group] || []).push(r); });
    return out;
  }, [view]);

  if (!view) return <p className="ark-hint">{error || 'Loading...'}</p>;

  const setDecision = (row: PermRow, value: string) => {
    const next = { ...draft };
    if (value === 'default') delete next[row.capability];
    else next[row.capability] = { ...(next[row.capability] || {}), decision: value as PermDecision };
    setDraft(next);
  };

  const setScope = (row: PermRow, text: string) => {
    if (!row.scope_kind) return;
    const entry = draft[row.capability];
    if (!entry) return;
    const values = text.split(',').map((v) => v.trim()).filter(Boolean);
    setDraft({ ...draft, [row.capability]: { ...entry, [row.scope_kind]: values } });
  };

  const review = async () => {
    setError(null);
    setNote(null);
    try {
      const r = await confirmPermissions(profile, draft);
      if (!r.changes.length) { setNote('Nothing changed.'); return; }
      setPending({ token: r.confirm_token, changes: r.changes, loosening: r.loosening });
    } catch (e: any) {
      setError(e.message);
    }
  };

  const confirm = async () => {
    if (!pending) return;
    try {
      load(await savePermissions(profile, draft, pending.token));
      setNote('Saved. ARK uses the new permissions right away.');
    } catch (e: any) {
      setError(e.message);
    }
    setPending(null);
  };

  return (
    <>
      {view.status.tampered && <p className="ark-error">{view.status.message}</p>}
      {view.rejected.length > 0 && (
        <p className="ark-error">Some saved settings were ignored: {view.rejected.join(' ')}</p>
      )}
      <h3>How much ARK does without asking</h3>
      <div className="ark-profiles">
        {view.profiles.map((p) => (
          <label key={p.id} className="ark-row">
            <input type="radio" name="ark-profile" checked={profile === p.id} onChange={() => setProfile(p.id)} />
            <span><strong>{p.label}</strong> <span className="ark-hint">{PROFILE_TEXT[p.id]}</span></span>
          </label>
        ))}
      </div>

      <p className="ark-hint">
        Change any line below. "Limit to" takes a comma-separated list of folders, app names (code.exe) or sites
        (github.com); when set, "just do it" only applies inside it.
        <button type="button" className="link-btn" onClick={() => setShowFloor(!showFloor)}>
          {showFloor ? 'Hide' : 'Show'} ARK's fixed safety rules
        </button>
      </p>
      {showFloor && (
        <ul className="ark-floor">
          {view.floor.map((f) => <li key={f.rule}><strong>{f.rule}</strong> {f.text}</li>)}
        </ul>
      )}

      {Object.entries(groups).map(([group, rows]) => (
        <div key={group}>
          <h4>{group}</h4>
          <table className="ark-policy">
            <thead><tr><th>Action</th><th>ARK default</th><th>Your setting</th><th>Limit to</th></tr></thead>
            <tbody>
              {rows.map((r) => {
                const entry = draft[r.capability];
                const preset = r.preset ? `${DECISION_TEXT[r.preset.decision]} (profile)` : DECISION_TEXT[r.default];
                return (
                  <tr key={r.capability} title={r.tools.map((t) => `${t.tool} (${t.risk}${t.experimental ? ', experimental' : ''})`).join(', ') || 'no tools yet'}>
                    <td>{r.label}</td>
                    <td>{preset}</td>
                    <td>
                      {r.locked === 'F2' ? <span title={r.lock_reason || ''}>never (fixed)</span> : (
                        <select value={entry ? entry.decision : 'default'} onChange={(e) => setDecision(r, e.target.value)}
                                aria-label={`Setting for ${r.label}`}>
                          <option value="default">ARK default</option>
                          {r.locked !== 'F1' && <option value="allow">just do it</option>}
                          <option value="ask">ask first</option>
                          <option value="deny">never</option>
                        </select>
                      )}
                      {r.locked === 'F1' && <span className="ark-hint"> click to approve, always</span>}
                    </td>
                    <td>
                      {r.scope_kind && entry && entry.decision === 'allow' ? (
                        <input value={scopeText(entry, r.scope_kind)} placeholder={r.scope_kind}
                               onChange={(e) => setScope(r, e.target.value)} aria-label={`Limit ${r.label} to`} />
                      ) : ''}
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      ))}

      <div className="ark-row">
        <button type="button" className="home-btn" onClick={review}>Review and save...</button>
        <button type="button" className="home-btn" onClick={() => load()}>Undo my edits</button>
      </div>
      {note && <p className="ark-hint">{note}</p>}
      {error && <p className="ark-error">{error}</p>}

      <TemporaryPermissions view={view} reload={() => load()} />

      {pending && (
        <div className="ark-modal-backdrop">
          <div className="ark-modal" role="dialog" aria-label="Confirm permission changes">
            <h3>Change what ARK may do?</h3>
            {pending.loosening && <p className="ark-error">This lets ARK do more without asking you.</p>}
            <ul>
              {pending.changes.map((c) => (
                <li key={c.capability}>{c.label || c.capability}: {c.from} &rarr; {c.to}</li>
              ))}
            </ul>
            <div className="ark-row">
              <button type="button" className="home-btn" onClick={confirm}>Confirm</button>
              <button type="button" className="home-btn" onClick={() => setPending(null)}>Cancel</button>
            </div>
          </div>
        </div>
      )}
    </>
  );
};

const TemporaryPermissions: React.FC<{ view: PermissionsView; reload: () => void }> = ({ view, reload }) => {
  const scoped = view.capabilities.filter((r) => r.scope_kind && !r.locked);
  const [capability, setCapability] = useState(scoped[0]?.capability || '');
  const [values, setValues] = useState('');
  const [minutes, setMinutes] = useState(15);
  const [msg, setMsg] = useState<string | null>(null);
  const kind = scoped.find((r) => r.capability === capability)?.scope_kind || '';

  const add = async () => {
    setMsg(null);
    try {
      await createGrant(capability, values.split(',').map((v) => v.trim()).filter(Boolean), minutes);
      setValues('');
      reload();
    } catch (e: any) {
      setMsg(e.message);
    }
  };

  return (
    <>
      <h3>Temporary permissions</h3>
      <p className="ark-hint">Let ARK just do one kind of action inside a list, for a while. They end when the time is up or ARK quits.</p>
      {view.grants.length === 0 && <p className="ark-hint">None active.</p>}
      <ul>
        {view.grants.map((g) => (
          <li key={g.id}>
            {g.capability} in {g.values.join(', ')} - {g.until_quit ? 'until ARK quits' : `${Math.ceil(g.remaining_seconds / 60)} min left`}
            {' '}<button type="button" className="link-btn" onClick={() => revokeGrant(g.id).then(reload)}>Revoke</button>
          </li>
        ))}
      </ul>
      <div className="ark-row">
        <select value={capability} onChange={(e) => setCapability(e.target.value)} aria-label="Temporary permission">
          {scoped.map((r) => <option key={r.capability} value={r.capability}>{r.label}</option>)}
        </select>
        <input value={values} onChange={(e) => setValues(e.target.value)} placeholder={kind} aria-label="Limit to" />
        <select value={minutes} onChange={(e) => setMinutes(Number(e.target.value))} aria-label="For how long">
          {view.grant_minutes.map((m) => <option key={m} value={m}>{m === 0 ? 'until ARK quits' : `${m} minutes`}</option>)}
        </select>
        <button type="button" className="home-btn" onClick={add}>Allow</button>
      </div>
      {msg && <p className="ark-error">{msg}</p>}
    </>
  );
};
