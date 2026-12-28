import React, { useEffect, useState } from 'react';
import {
  AppSettings,
  KnownApp,
  PolicyRow,
  clearAllData,
  exportDiagnostics,
  getAppSettings,
  getPolicy,
  RehearseMode,
  Site,
  getSites,
  saveSites,
  saveAppSettings,
  setRehearseMode,
} from '../../services/settingsApi';
import { connectGoogle, disconnectGoogle } from '../../services/api';
import { SettingsPanel } from '../SettingsPanel';
import { FolderList, ModelChoice, SAFETY_TEXT, WakeWordControl } from './SettingsControls';
import { PermissionsPage } from './PermissionsPage';
import { LedgerPage } from './LedgerPage';
import { SetupsPage } from './SetupsPage';
import { AutomationsPage } from './AutomationsPage';
import { ResearchPage } from './ResearchPage';
import { THEMES, setSnow, setTheme, useDisplay } from '../../display';

// Settings window (P2): replaces hand-editing ~/.ark/assistant.json and the
// config/*.json files. Risk tiers are fixed and shown read-only (Safety);
// what ARK may do without asking is the user's choice (Permissions, S1),
// within ARK's fixed safety rules.

const TABS = ['General', 'Voice', 'Folders', 'Apps', 'Setups', 'Automations', 'Model', 'Google', 'Permissions', 'Activity', 'Research', 'Safety', 'Privacy'] as const;
type Tab = (typeof TABS)[number];

export const AppSettingsWindow: React.FC<{ onClose: () => void; initialTab?: string }> = ({ onClose, initialTab }) => {
  const [tab, setTab] = useState<Tab>(() => (TABS as readonly string[]).includes(initialTab || '') ? (initialTab as Tab) : 'General');
  const [settings, setSettings] = useState<AppSettings | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [note, setNote] = useState<string | null>(null);

  useEffect(() => {
    getAppSettings().then(setSettings).catch((e) => setError(e.message));
  }, []);

  const save = async (changes: Record<string, unknown>, ok = 'Saved.') => {
    setError(null);
    setNote(null);
    try {
      setSettings(await saveAppSettings(changes));
      setNote(ok);
    } catch (e: any) {
      setError(e.message);
    }
  };

  return (
    <div className="ark-modal-backdrop">
      <div className="ark-modal ark-settings" role="dialog" aria-label="ARK settings">
        <div className="ark-row">
          <h2 style={{ flex: 1 }}>Settings</h2>
          <button type="button" className="home-btn" onClick={onClose}>Close</button>
        </div>
        <nav className="ark-tabs">
          {TABS.map((t) => (
            <button key={t} type="button" className={t === tab ? 'active' : ''} onClick={() => { setTab(t); setNote(null); setError(null); }}>{t}</button>
          ))}
        </nav>
        {!settings ? (
          <p className="ark-hint">{error || 'Loading...'}</p>
        ) : (
          <div className="ark-step-body">
            {tab === 'General' && <General settings={settings} save={save} setSettings={setSettings} />}
            {tab === 'Voice' && <Voice settings={settings} save={save} />}
            {tab === 'Folders' && <FolderList settings={settings} onSaved={setSettings} />}
            {tab === 'Apps' && <Apps settings={settings} save={save} />}
            {tab === 'Setups' && <SetupsPage />}
            {tab === 'Automations' && <AutomationsPage />}
            {tab === 'Model' && <ModelChoice settings={settings} onSaved={setSettings} />}
            {tab === 'Google' && <Google settings={settings} reload={() => getAppSettings().then(setSettings)} />}
            {tab === 'Permissions' && <PermissionsPage />}
            {tab === 'Activity' && <LedgerPage />}
            {tab === 'Research' && <ResearchPage />}
            {tab === 'Safety' && <Safety />}
            {tab === 'Privacy' && <Privacy />}
          </div>
        )}
        {note && <p className="ark-hint">{note}</p>}
        {error && settings && <p className="ark-error">{error}</p>}
      </div>
    </div>
  );
};

type SaveFn = (changes: Record<string, unknown>, ok?: string) => Promise<void>;

const General: React.FC<{ settings: AppSettings; save: SaveFn; setSettings: (s: AppSettings) => void }> = ({ settings, save, setSettings }) => {
  const [hotkey, setHotkey] = useState(settings.assistant.hotkey);
  return (
    <>
      <LookSetting />
      <h3>Hotkey</h3>
      <div className="ark-row">
        <input value={hotkey} onChange={(e) => setHotkey(e.target.value)} placeholder="ctrl+alt+space" />
        <button type="button" className="home-btn" onClick={() => save({ assistant: { hotkey } }, 'Hotkey saved. ARK switches to it within a few seconds.')}>Save</button>
      </div>
      <p className="ark-hint">Hold it while you speak. Use + between keys, e.g. ctrl+alt+a.</p>
      <h3>Wake word</h3>
      <WakeWordControl settings={settings} onSaved={setSettings} />
      <label className="ark-row">
        Sensitivity
        <input type="range" min={0.3} max={0.8} step={0.05} defaultValue={settings.assistant.wake_threshold}
          onMouseUp={(e) => save({ assistant: { wake_threshold: Number((e.target as HTMLInputElement).value) } }, 'Saved (applies after a restart).')} />
        <span className="ark-hint">lower = wakes more easily</span>
      </label>
      <RehearseSetting settings={settings} setSettings={setSettings} />
      <h3>Intro</h3>
      <div className="ark-row">
        <button type="button" className="home-btn" onClick={() => window.dispatchEvent(new Event('ark:replay-intro'))}>Replay intro</button>
      </div>
    </>
  );
};

// Where the live panel sits while ARK works (Research with ARK, plan runs). Looks only.
const PanelCorner: React.FC = () => {
  const [corner, setCorner] = useState(() => (localStorage.getItem('ark_panel_corner') === 'top-left' ? 'top-left' : 'top-right'));
  const pick = (c: string) => { localStorage.setItem('ark_panel_corner', c); setCorner(c); };
  return (
    <>
      <h3>Live panel</h3>
      <div className="ark-row" role="radiogroup" aria-label="Live panel position">
        {[['top-right', 'Top right'], ['top-left', 'Top left']].map(([id, label]) => (
          <label key={id} className={`theme-option${corner === id ? ' theme-option--on' : ''}`}>
            <input type="radio" name="ark-panel" checked={corner === id} onChange={() => pick(id)} /> {label}
          </label>
        ))}
      </div>
      <p className="ark-hint">While ARK works, the window becomes a small panel in this corner. It stays on top, never takes your keyboard, and can be dragged.</p>
    </>
  );
};

// How ARK looks. Changes apply at once; the assistant overlay follows the theme too.
const LookSetting: React.FC = () => {
  const { theme, snow } = useDisplay();
  return (
    <>
      <h3>Theme</h3>
      <div className="ark-row theme-choice" role="radiogroup" aria-label="Theme">
        {THEMES.map((t) => (
          <label key={t.id} className={`theme-option${theme === t.id ? ' theme-option--on' : ''}`}>
            <input type="radio" name="ark-theme" value={t.id} checked={theme === t.id} onChange={() => setTheme(t.id)} />
            <span className={`theme-swatch theme-swatch--${t.id}`} aria-hidden="true" />
            {t.label}
          </label>
        ))}
      </div>
      <h3>Snow</h3>
      <div className="ark-row" role="radiogroup" aria-label="Snow">
        <label className={`theme-option${snow ? ' theme-option--on' : ''}`}>
          <input type="radio" name="ark-snow" checked={snow} onChange={() => setSnow(true)} /> On
        </label>
        <label className={`theme-option${!snow ? ' theme-option--on' : ''}`}>
          <input type="radio" name="ark-snow" checked={!snow} onChange={() => setSnow(false)} /> Off
        </label>
      </div>
      <p className="ark-hint">Light snow on the home screen and the intro. It stops while ARK works, and is off when Windows asks for less motion.</p>
      <PanelCorner />
    </>
  );
};

// B3: when ARK rehearses a plan on a shadow copy before showing its card
const RehearseSetting: React.FC<{ settings: AppSettings; setSettings: (s: AppSettings) => void }> = ({ settings, setSettings }) => {
  const [msg, setMsg] = useState<string | null>(null);
  const change = async (mode: RehearseMode) => {
    setMsg(null);
    try {
      const out = await setRehearseMode(mode);
      setSettings({ ...settings, rehearse_plans: out.rehearse_plans });
      setMsg('Saved.');
    } catch (e: any) {
      setMsg(e.message);
    }
  };
  return (
    <>
      <h3>Rehearse plans before showing them</h3>
      <label className="ark-row">
        <select
          aria-label="Rehearse plans before showing them"
          value={settings.rehearse_plans || 'automatic'}
          onChange={(e) => change(e.target.value as RehearseMode)}
        >
          <option value="automatic">Automatic (recommended)</option>
          <option value="always">Always</option>
          <option value="never">Never</option>
        </select>
      </label>
      <p className="ark-hint">
        ARK runs a plan&apos;s file steps on a throwaway copy first and shows the folder tree it ends with. Automatic does
        this for plans with 10 or more steps, any recycle, or a move to another drive.
      </p>
      {msg && <p className="ark-hint">{msg}</p>}
    </>
  );
};

const Voice: React.FC<{ settings: AppSettings; save: SaveFn }> = ({ settings, save }) => {
  const a = settings.assistant;
  return (
    <>
      <label className="ark-row">
        Voice
        <select value={a.tts_voice} onChange={(e) => save({ assistant: { tts_voice: e.target.value } })}>
          <option value="">Windows default</option>
          {settings.voices.map((v) => <option key={v} value={v}>{v}</option>)}
        </select>
      </label>
      <label className="ark-row">
        Speed
        <input type="range" min={0.8} max={1.6} step={0.05} defaultValue={a.tts_rate}
          onMouseUp={(e) => save({ assistant: { tts_rate: Number((e.target as HTMLInputElement).value) } })} />
      </label>
      <label className="ark-row">
        Engine
        <select value={a.tts_engine} onChange={(e) => save({ assistant: { tts_engine: e.target.value } })}>
          <option value="winrt">Windows speech (recommended)</option>
          <option value="pyttsx3">Windows speech, classic</option>
        </select>
      </label>
    </>
  );
};

const Apps: React.FC<{ settings: AppSettings; save: SaveFn }> = ({ settings, save }) => {
  const [apps, setApps] = useState<KnownApp[]>(settings.known_apps);
  const [draft, setDraft] = useState({ id: '', label: '', path: '' });
  return (
    <>
      <p className="ark-hint">Apps ARK may open after a quick yes (“open notepad”). Any other app needs a click on the approval card.</p>
      <ul className="ark-list">
        {apps.map((app) => (
          <li key={app.id}>
            <span title={app.paths.join('\n')}>{app.label} <code>{app.id}</code></span>
            <button type="button" onClick={() => { const next = apps.filter((x) => x.id !== app.id); setApps(next); save({ known_apps: next }); }}>Remove</button>
          </li>
        ))}
      </ul>
      <div className="ark-row">
        <input value={draft.id} onChange={(e) => setDraft({ ...draft, id: e.target.value })} placeholder="id, e.g. paint" style={{ width: 90 }} />
        <input value={draft.label} onChange={(e) => setDraft({ ...draft, label: e.target.value })} placeholder="name" style={{ width: 110 }} />
        <input value={draft.path} onChange={(e) => setDraft({ ...draft, path: e.target.value })} placeholder="C:\\path\\to\\app.exe" />
        <button type="button" className="home-btn" disabled={!draft.id || !draft.path}
          onClick={async () => {
            const next = [...apps, { id: draft.id.trim().toLowerCase(), label: draft.label || draft.id, paths: [draft.path.trim()] }];
            await save({ known_apps: next }, 'App added.');
            setApps(next);
            setDraft({ id: '', label: '', path: '' });
          }}>Add</button>
      </div>
      <SiteList />
    </>
  );
};

// Demo voice: the sites "open <name>" may open. Plain https addresses only; the
// server checks each one and saves nothing if any is refused.
const SiteList: React.FC = () => {
  const [sites, setSites] = useState<Site[] | null>(null);
  const [draft, setDraft] = useState({ name: '', url: 'https://' });
  const [msg, setMsg] = useState<string | null>(null);
  useEffect(() => { getSites().then((r) => setSites(r.sites)).catch((e) => setMsg(e.message)); }, []);
  const store = async (next: Site[], ok: string) => {
    setMsg(null);
    try { const r = await saveSites(next); setSites(r.sites); setMsg(ok); return true; }
    catch (e: any) { setMsg(e.message); return false; }
  };
  if (!sites) return <p className="ark-hint">{msg || 'Loading sites...'}</p>;
  return (
    <>
      <h3>Sites</h3>
      <p className="ark-hint">Say or type &quot;open&quot; and a name below, for example &quot;open {sites[0]?.name || 'YouTube'}&quot;. ARK asks before opening it.</p>
      <ul className="ark-list">
        {sites.map((site) => (
          <li key={site.name}>
            <span title={site.url}>{site.name} <code>{site.url}</code></span>
            <button type="button" onClick={() => store(sites.filter((x) => x.name !== site.name), `Removed ${site.name}.`)}>Remove</button>
          </li>
        ))}
      </ul>
      <div className="ark-row">
        <input value={draft.name} onChange={(e) => setDraft({ ...draft, name: e.target.value })} placeholder="name" style={{ width: 130 }} aria-label="Site name" />
        <input value={draft.url} onChange={(e) => setDraft({ ...draft, url: e.target.value })} placeholder="https://..." aria-label="Site address" />
        <button type="button" className="home-btn" disabled={!draft.name.trim() || draft.url.length < 12}
          onClick={async () => {
            if (await store([...sites, { name: draft.name.trim(), url: draft.url.trim() }], 'Site added.')) setDraft({ name: '', url: 'https://' });
          }}>Add</button>
      </div>
      {msg && <p className="ark-hint">{msg}</p>}
    </>
  );
};

const Google: React.FC<{ settings: AppSettings; reload: () => void }> = ({ settings, reload }) => {
  const [msg, setMsg] = useState<string | null>(null);
  if (!settings.google.enabled) {
    return <p className="ark-hint">Google is off. Turn on “Google Calendar and Gmail, read-only” under Safety → Optional capabilities, then restart ARK.</p>;
  }
  return (
    <>
      <p>Status: {settings.google.connected ? 'connected (read-only)' : 'not connected'}</p>
      {settings.google.connected ? (
        <button type="button" className="home-btn" onClick={async () => { const r = await disconnectGoogle(); setMsg(r.success ? 'Disconnected.' : r.error || 'Failed.'); reload(); }}>Disconnect</button>
      ) : (
        <button type="button" className="home-btn" onClick={async () => { setMsg('Opening Google sign-in...'); const r = await connectGoogle(); setMsg(r.success ? 'Connected.' : r.error || 'Not connected.'); reload(); }}>Connect (read-only)</button>
      )}
      {msg && <p className="ark-hint">{msg}</p>}
    </>
  );
};

const Safety: React.FC = () => {
  const [rows, setRows] = useState<PolicyRow[]>([]);
  const [showFlags, setShowFlags] = useState(false);
  useEffect(() => {
    getPolicy().then((p) => setRows(p.tools)).catch(() => setRows([]));
  }, []);
  return (
    <>
      <p className="ark-safety">{SAFETY_TEXT}</p>
      <p className="ark-hint">Each action's risk tier and ARK's default. Risk tiers are fixed; what ARK may do without asking is under Permissions.</p>
      <table className="ark-policy">
        <thead><tr><th>Action</th><th>Risk</th><th>ARK will</th></tr></thead>
        <tbody>
          {rows.map((r) => (
            <tr key={r.tool}>
              <td>{r.tool.replace(/_/g, ' ')}</td>
              <td className={`risk-${r.risk}`}>{r.risk}</td>
              <td>{r.decision === 'allow' ? 'just do it' : r.decision === 'deny' ? 'refuse' : r.risk === 'high' || r.risk === 'critical' ? 'ask, click to approve' : 'ask (yes or click)'}</td>
            </tr>
          ))}
        </tbody>
      </table>
      <button type="button" className="home-btn" onClick={() => setShowFlags(true)}>Optional capabilities...</button>
      {showFlags && <SettingsPanel onClose={() => setShowFlags(false)} />}
    </>
  );
};

const Privacy: React.FC = () => {
  const [includeLogs, setIncludeLogs] = useState(false);
  const [confirm, setConfirm] = useState('');
  const [msg, setMsg] = useState<string | null>(null);

  const download = async () => {
    setMsg(null);
    try {
      const blob = await exportDiagnostics(includeLogs);
      const url = URL.createObjectURL(blob);
      const a = document.createElement('a');
      a.href = url;
      a.download = `ark-diagnostics-${new Date().toISOString().slice(0, 10)}.zip`;
      a.click();
      URL.revokeObjectURL(url);
      setMsg('Diagnostics saved. They contain no transcripts, keys or document contents.');
    } catch (e: any) {
      setMsg(`Couldn't export: ${e.message}`);
    }
  };

  const clear = async () => {
    try {
      const r = await clearAllData();
      setMsg(`Cleared ${r.cleared.length} items. Quit ARK from the tray and start it again.`);
      setConfirm('');
    } catch (e: any) {
      setMsg(`Couldn't clear: ${e.message}`);
    }
  };

  return (
    <>
      <h3>Export diagnostics</h3>
      <p className="ark-hint">For troubleshooting: startup checks, versions, settings and error lines. Never transcripts, keys or the contents of your files.</p>
      <label className="ark-row">
        <input type="checkbox" checked={includeLogs} onChange={(e) => setIncludeLogs(e.target.checked)} />
        Also include full log files (redacted, but they can mention file names)
      </label>
      <button type="button" className="home-btn" onClick={download}>Export diagnostics...</button>
      <h3>Clear all data</h3>
      <p className="ark-hint">Deletes your settings, document indexes, notes, reminders, logs, watched-folder list and saved keys. ARK itself and its downloaded models stay.</p>
      <div className="ark-row">
        <input value={confirm} onChange={(e) => setConfirm(e.target.value)} placeholder='type CLEAR to confirm' />
        <button type="button" className="home-btn danger" disabled={confirm !== 'CLEAR'} onClick={clear}>Clear all data</button>
      </div>
      {msg && <p className="ark-hint">{msg}</p>}
    </>
  );
};
