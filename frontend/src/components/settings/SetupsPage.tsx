import React, { useEffect, useState } from 'react';
import { Setup, SetupsState, getSetups, saveSetups } from '../../services/settingsApi';

// Demo Part 4: personalised setups. Say or type a setup's name ("Study",
// "start study") and ARK shows an ordinary plan card for it: open these apps,
// place their windows, set the volume and brightness. Nothing runs without the
// card's approvals. The server checks every setup strictly; anything it
// rejects is shown here and nothing is saved.

const POSITION_LABEL: Record<string, string> = {
  left: 'Left half', right: 'Right half', top_left: 'Top left', top_right: 'Top right',
  bottom_left: 'Bottom left', bottom_right: 'Bottom right', maximize: 'Full screen', center: 'Centre',
};

const blank = (): Setup => ({ name: '', apps: [], layout: [], volume: null, brightness: null });

export const SetupsPage: React.FC = () => {
  const [state, setState] = useState<SetupsState | null>(null);
  const [editing, setEditing] = useState<{ index: number; setup: Setup } | null>(null);
  const [msg, setMsg] = useState<string | null>(null);
  const [err, setErr] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  const load = () => getSetups().then(setState).catch((e) => setErr(e.message));
  useEffect(() => { load(); }, []);

  if (!state) return <p className="ark-hint">{err || 'Loading setups...'}</p>;
  const label = (id: string) => state.known_apps.find((a) => a.id === id)?.label || id;

  const persist = async (list: Setup[], ok: string) => {
    setBusy(true); setErr(null); setMsg(null);
    try {
      await saveSetups(list);
      await load();
      setEditing(null);
      setMsg(ok);
    } catch (e: any) {
      setErr(e.message);
    } finally {
      setBusy(false);
    }
  };

  const save = () => {
    if (!editing) return;
    const list = [...state.setups];
    if (editing.index < 0) list.push(editing.setup); else list[editing.index] = editing.setup;
    persist(list, `Saved. Say or type "${editing.setup.name}" to use it.`);
  };

  if (editing) {
    const s = editing.setup;
    const set = (patch: Partial<Setup>) => setEditing({ ...editing, setup: { ...s, ...patch } });
    const toggleApp = (id: string) => {
      const on = s.apps.includes(id);
      set({
        apps: on ? s.apps.filter((a) => a !== id) : [...s.apps, id],
        layout: on ? s.layout.filter((l) => l.app !== id) : s.layout,
      });
    };
    const place = (id: string, position: string) => {
      const rest = s.layout.filter((l) => l.app !== id);
      set({ layout: position ? [...rest, { app: id, position }] : rest });
    };
    const level = (key: 'volume' | 'brightness', title: string) => (
      <div className="ark-row setup-level">
        <label>
          <input type="checkbox" checked={s[key] !== null}
            onChange={(e) => set({ [key]: e.target.checked ? 50 : null } as Partial<Setup>)} />
          {' '}Set the {title}
        </label>
        {s[key] !== null && (
          <>
            <input type="range" min={0} max={100} step={5} value={s[key] as number} aria-label={`${title} level`}
              onChange={(e) => set({ [key]: Number(e.target.value) } as Partial<Setup>)} />
            <span className="setup-level-value">{s[key]}%</span>
          </>
        )}
      </div>
    );
    return (
      <div className="setups-edit">
        <h3>{editing.index < 0 ? 'New setup' : `Edit ${state.setups[editing.index].name}`}</h3>
        <label className="ark-row">
          Name
          <input value={s.name} maxLength={30} placeholder="Study" onChange={(e) => set({ name: e.target.value })} />
        </label>
        <p className="ark-hint">Letters, digits and spaces. You start it by saying or typing this name.</p>
        <h3>Apps to open</h3>
        {state.known_apps.map((a) => (
          <div key={a.id} className="ark-row setup-app">
            <label>
              <input type="checkbox" checked={s.apps.includes(a.id)} onChange={() => toggleApp(a.id)} /> {a.label}
            </label>
            {s.apps.includes(a.id) && (
              <select aria-label={`Where ${a.label} goes`}
                value={s.layout.find((l) => l.app === a.id)?.position || ''}
                onChange={(e) => place(a.id, e.target.value)}>
                <option value="">Leave the window where it opens</option>
                {state.positions.map((p) => <option key={p} value={p}>{POSITION_LABEL[p] || p}</option>)}
              </select>
            )}
          </div>
        ))}
        <p className="ark-hint">Only apps on ARK&apos;s known-app list. Rewind can put windows back but won&apos;t close apps it opened.</p>
        <h3>Sound and screen</h3>
        {level('volume', 'volume')}
        {level('brightness', 'brightness')}
        <div className="ark-row">
          <button type="button" className="home-btn" disabled={busy || !s.name.trim()} onClick={save}>Save setup</button>
          <button type="button" className="btn-secondary" disabled={busy} onClick={() => { setEditing(null); setErr(null); }}>Cancel</button>
        </div>
        {err && <p className="ark-error">{err}</p>}
      </div>
    );
  }

  return (
    <>
      <h3>Setups</h3>
      <p className="ark-hint">
        A setup opens your apps, places their windows and sets the volume and brightness in one go. Say or type its
        name, for example &quot;Study&quot; or &quot;start study&quot;. ARK shows the plan and asks before each step,
        as usual.
      </p>
      {state.problems.length > 0 && (
        <div className="ark-error">
          <p>Some saved setups were rejected and won&apos;t run:</p>
          <ul>{state.problems.map((p) => <li key={p}>{p}</li>)}</ul>
        </div>
      )}
      {state.setups.length === 0 && <p className="ark-hint setups-empty">No setups yet.</p>}
      <ul className="setups-list">
        {state.setups.map((s, i) => (
          <li key={s.name} className="setups-item">
            <div>
              <strong>{s.name}</strong>
              <div className="ark-hint">
                {[
                  s.apps.length ? `Opens ${s.apps.map(label).join(', ')}` : '',
                  s.volume !== null ? `volume ${s.volume}%` : '',
                  s.brightness !== null ? `brightness ${s.brightness}%` : '',
                ].filter(Boolean).join(' · ')}
              </div>
            </div>
            <div className="ark-row">
              <button type="button" className="btn-secondary" disabled={busy}
                onClick={() => { setMsg(null); setEditing({ index: i, setup: JSON.parse(JSON.stringify(s)) }); }}>Edit</button>
              <button type="button" className="btn-secondary" disabled={busy}
                onClick={() => persist(state.setups.filter((_, j) => j !== i), `Removed ${s.name}.`)}>Remove</button>
            </div>
          </li>
        ))}
      </ul>
      {state.setups.length < 10 && (
        <button type="button" className="home-btn" disabled={busy}
          onClick={() => { setMsg(null); setEditing({ index: -1, setup: blank() }); }}>New setup</button>
      )}
      {msg && <p className="ark-hint">{msg}</p>}
      {err && <p className="ark-error">{err}</p>}
    </>
  );
};
