import React, { useState } from 'react';
import { AppSettings, saveAppSettings } from '../../services/settingsApi';
import { connectGoogle, createAgentTask } from '../../services/api';
import { FolderList, MicTest, ModelChoice, SAFETY_TEXT, WakeWordControl } from './SettingsControls';

// First-run wizard (P2): mic test -> wake word -> watched folders (none by
// default) -> LLM choice -> optional Google (off by default) -> safety ->
// try a sample command. Shown until first_run_complete is saved.

const STEPS = ['Microphone', 'Wake word', 'Folders', 'Language model', 'Google (optional)', 'Safety', 'Try it'];

export const FirstRunWizard: React.FC<{ initial: AppSettings; onDone: () => void }> = ({ initial, onDone }) => {
  const [step, setStep] = useState(0);
  const [settings, setSettings] = useState(initial);
  const [sample, setSample] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [googleMsg, setGoogleMsg] = useState<string | null>(null);

  const finish = async () => {
    await saveAppSettings({ first_run_complete: true });
    onDone();
  };

  const trySample = async () => {
    setBusy(true);
    setSample(null);
    try {
      const task = await createAgentTask('what time is it');
      setSample(task?.result?.final_answer || 'Done.');
    } catch (e: any) {
      setSample(`ARK couldn't answer yet (${e.message}). You can try again from the main window.`);
    } finally {
      setBusy(false);
    }
  };

  const connect = async () => {
    setGoogleMsg('A browser window will open to sign in with Google...');
    const r = await connectGoogle();
    setGoogleMsg(r.success ? `Connected${r.email ? ` as ${r.email}` : ''} (read-only).` : r.error || 'Not connected.');
  };

  const body = [
    <>
      <p>ARK listens only while you hold the hotkey or after its wake word. Let's check your microphone.</p>
      <MicTest />
    </>,
    <>
      <p>Say the wake word to start talking, or use the hotkey. You can change this any time.</p>
      <WakeWordControl settings={settings} onSaved={setSettings} />
    </>,
    <>
      <p>ARK can search and answer questions about documents in folders you choose. It starts with none.</p>
      <FolderList settings={settings} onSaved={setSettings} />
    </>,
    <>
      <p>ARK needs a language model to understand requests.</p>
      <ModelChoice settings={settings} onSaved={setSettings} />
    </>,
    <>
      <p>Optionally let ARK read (never change) your Google Calendar and Gmail. This is off unless you connect it.</p>
      {settings.google.enabled ? (
        <button type="button" className="home-btn" onClick={connect}>Connect Google (read-only)</button>
      ) : (
        <p className="ark-hint">To use Google, first turn on “Google Calendar and Gmail, read-only” in Settings → Optional capabilities (needs a restart).</p>
      )}
      {googleMsg && <p className="ark-hint">{googleMsg}</p>}
    </>,
    <>
      <p className="ark-safety">{SAFETY_TEXT}</p>
      <ul className="ark-hint">
        <li>Simple things like the time or a timer just happen, or ask a quick “yes?”.</li>
        <li>Anything risky shows a card on screen; only a click approves it, never your voice.</li>
        <li>Deleting files is always refused.</li>
      </ul>
    </>,
    <>
      <p>Try it: hold <b>{settings.assistant.hotkey}</b> and say “what time is it”, or click below.</p>
      <button type="button" className="home-btn" disabled={busy} onClick={trySample}>{busy ? 'Asking...' : 'Ask “what time is it?”'}</button>
      {sample && <p className="ark-sample">ARK: {sample}</p>}
    </>,
  ][step];

  return (
    <div className="ark-modal-backdrop">
      <div className="ark-modal ark-wizard" role="dialog" aria-label="Set up ARK">
        <h2>Set up ARK</h2>
        <ol className="ark-steps">
          {STEPS.map((s, i) => <li key={s} className={i === step ? 'active' : i < step ? 'done' : ''}>{s}</li>)}
        </ol>
        <div className="ark-step-body">{body}</div>
        <div className="ark-row ark-actions">
          {step > 0 && <button type="button" className="home-btn" onClick={() => setStep(step - 1)}>Back</button>}
          <span style={{ flex: 1 }} />
          {step < STEPS.length - 1 ? (
            <button type="button" className="home-btn primary" onClick={() => setStep(step + 1)}>
              {step === 4 && !settings.google.connected ? 'Skip' : 'Next'}
            </button>
          ) : (
            <button type="button" className="home-btn primary" onClick={finish}>Finish</button>
          )}
        </div>
      </div>
    </div>
  );
};
