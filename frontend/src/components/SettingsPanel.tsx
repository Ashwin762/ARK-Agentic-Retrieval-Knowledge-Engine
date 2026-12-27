import React, { useEffect, useState } from 'react';
import {
  getSettingsFlags,
  saveSettingsFlags,
  getSettingsAllowlists,
  SettingsFlagInfo,
} from '../services/api';

interface SettingsPanelProps {
  onClose: () => void;
}

const ALLOWLIST_LABELS: Record<string, string> = {
  launchable_apps: 'Launchable apps',
  watched_dirs: 'Watched folders',
  screen_capture_denylist: 'Apps never captured on screen (passwords, etc.)',
  browser_allowed_domains: 'Allowed browser domains',
  input_target_apps: 'Apps desktop input may target',
};

/**
 * Phase 5 item 2: the ONLY place a flag can be toggled -- a local,
 * authenticated UI action (this screen, reachable only by a human
 * clicking it) with an explicit confirmation dialog before any save.
 * Every save always reports "restart required": nothing here ever
 * takes effect until ARK restarts (see app.local_settings's own
 * docstring) -- this screen tells the truth about that rather than
 * pretending a live toggle just happened.
 */
export const SettingsPanel: React.FC<SettingsPanelProps> = ({ onClose }) => {
  const [flags, setFlags] = useState<Record<string, SettingsFlagInfo>>({});
  const [allowlists, setAllowlists] = useState<Record<string, unknown>>({});
  const [pending, setPending] = useState<Record<string, boolean>>({});
  const [loading, setLoading] = useState(true);
  const [notice, setNotice] = useState<string | null>(null);
  const [saving, setSaving] = useState(false);

  const load = () => {
    setLoading(true);
    Promise.all([getSettingsFlags(), getSettingsAllowlists()])
      .then(([f, a]) => {
        setFlags(f);
        setAllowlists(a);
        setPending({});
      })
      .finally(() => setLoading(false));
  };

  useEffect(() => {
    load();
  }, []);

  const toggled = (name: string, current: boolean) => pending[name] !== undefined ? pending[name] : current;

  const handleToggle = (name: string, currentSaved: boolean) => {
    setPending((prev) => ({ ...prev, [name]: !toggled(name, currentSaved) }));
  };

  const hasChanges = Object.keys(pending).length > 0;

  const handleSave = async () => {
    if (!hasChanges) return;
    const summary = Object.entries(pending)
      .map(([name, value]) => `${value ? 'Enable' : 'Disable'} ${flags[name]?.description || name}`)
      .join('\n');
    const confirmed = window.confirm(
      `Save these changes? ARK must be restarted before they take effect.\n\n${summary}`
    );
    if (!confirmed) return;

    setSaving(true);
    try {
      const result = await saveSettingsFlags(pending);
      if (result.success) {
        setNotice(result.message || 'Saved. Restart ARK for these changes to take effect.');
        load();
      } else {
        setNotice(result.error || 'Could not save settings.');
      }
    } catch (e: any) {
      setNotice(e.message || 'Could not save settings.');
    } finally {
      setSaving(false);
    }
  };

  return (
    <div className="full-panel-overlay">
      <div className="full-panel">
        <div className="full-panel-header">
          <h2>Settings</h2>
          <button type="button" className="home-btn" onClick={onClose}>Close</button>
        </div>

        {loading ? (
          <p className="home-card-empty">Loading...</p>
        ) : (
          <>
            {notice && <div className="settings-notice">{notice}</div>}

            <section className="settings-section">
              <h3>Capability flags</h3>
              <p className="settings-help">
                Every flag is OFF by default. Toggling one here only changes what will be saved --
                nothing takes effect until ARK restarts.
              </p>
              <ul className="settings-flag-list">
                {Object.entries(flags).map(([name, info]) => {
                  const willBeOn = toggled(name, info.saved);
                  return (
                    <li key={name} className="settings-flag-row">
                      <label className="settings-flag-label">
                        <input
                          type="checkbox"
                          checked={willBeOn}
                          onChange={() => handleToggle(name, info.saved)}
                        />
                        <span>{info.description}</span>
                      </label>
                      <span className="settings-flag-status">
                        {info.active ? 'active now' : 'inactive now'}
                        {info.restart_required && !pending[name] ? ' · restart required' : ''}
                        {pending[name] !== undefined && pending[name] !== info.saved ? ' · will need a restart' : ''}
                      </span>
                    </li>
                  );
                })}
              </ul>
              <button type="button" className="home-btn settings-save-btn" disabled={!hasChanges || saving} onClick={handleSave}>
                {saving ? 'Saving...' : 'Save changes'}
              </button>
            </section>

            <section className="settings-section">
              <h3>Allowlists (read-only)</h3>
              <p className="settings-help">These are managed elsewhere in ARK's config files; shown here for visibility only.</p>
              {Object.entries(allowlists).map(([key, value]) => (
                <details key={key} className="settings-allowlist">
                  <summary>{ALLOWLIST_LABELS[key] || key}</summary>
                  <pre className="settings-allowlist-json">{JSON.stringify(value, null, 2)}</pre>
                </details>
              ))}
            </section>
          </>
        )}
      </div>
    </div>
  );
};
