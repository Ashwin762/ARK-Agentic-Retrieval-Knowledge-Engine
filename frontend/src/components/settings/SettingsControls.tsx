import React, { useEffect, useRef, useState } from 'react';
import {
  AppSettings,
  WatchedFolder,
  getWakeEvents,
  pickFolder,
  removeGroqKey,
  saveAppSettings,
  saveGroqKey,
} from '../../services/settingsApi';

// Pieces shared by the first-run wizard and the Settings window (P2).

// ── Mic test: live level meter from the default microphone ────────────
export const MicTest: React.FC<{ onHeard?: () => void }> = ({ onHeard }) => {
  const [level, setLevel] = useState(0);
  const [error, setError] = useState<string | null>(null);
  const [running, setRunning] = useState(false);
  const stopRef = useRef<() => void>(() => {});

  const start = async () => {
    setError(null);
    try {
      const stream = await navigator.mediaDevices.getUserMedia({ audio: true });
      const ctx = new AudioContext();
      const analyser = ctx.createAnalyser();
      analyser.fftSize = 1024;
      ctx.createMediaStreamSource(stream).connect(analyser);
      const data = new Float32Array(analyser.fftSize);
      let raf = 0;
      let heard = false;
      const tick = () => {
        analyser.getFloatTimeDomainData(data);
        let sum = 0;
        for (let i = 0; i < data.length; i++) sum += data[i] * data[i];
        const rms = Math.sqrt(sum / data.length);
        const value = Math.min(1, rms * 8);
        setLevel(value);
        if (value > 0.25 && !heard) {
          heard = true;
          onHeard?.();
        }
        raf = requestAnimationFrame(tick);
      };
      tick();
      setRunning(true);
      stopRef.current = () => {
        cancelAnimationFrame(raf);
        stream.getTracks().forEach((t) => t.stop());
        ctx.close();
        setRunning(false);
        setLevel(0);
      };
    } catch (e: any) {
      setError(e?.name === 'NotAllowedError' ? 'Microphone access was blocked.' : 'No microphone found.');
    }
  };

  useEffect(() => () => stopRef.current(), []);

  return (
    <div className="ark-mic-test">
      <div className="ark-meter" aria-label="Microphone level">
        <div className="ark-meter-fill" style={{ width: `${Math.round(level * 100)}%` }} />
      </div>
      {running ? (
        <button type="button" className="home-btn" onClick={() => stopRef.current()}>Stop test</button>
      ) : (
        <button type="button" className="home-btn" onClick={start}>Test microphone</button>
      )}
      <p className="ark-hint">{running ? 'Say something: the bar should move.' : 'Speak normally after starting the test.'}</p>
      {error && <p className="ark-error">{error}</p>}
    </div>
  );
};

// ── Wake word: on/off + "say it now" test ─────────────────────────────
export const WakeWordControl: React.FC<{ settings: AppSettings; onSaved: (s: AppSettings) => void }> = ({ settings, onSaved }) => {
  const [testing, setTesting] = useState(false);
  const [result, setResult] = useState<string | null>(null);
  const enabled = settings.assistant.wake_word_enabled;
  const phrase = settings.assistant.wakeword_model.replace(/_/g, ' ').replace(/\.onnx$/, '');

  const toggle = async () => onSaved(await saveAppSettings({ assistant: { wake_word_enabled: !enabled } }));

  const test = async () => {
    setTesting(true);
    setResult(null);
    const since = Date.now() / 1000 - 1;
    for (let i = 0; i < 20; i++) {
      await new Promise((r) => setTimeout(r, 1000));
      try {
        const { events } = await getWakeEvents(since);
        if (events.length) {
          setResult(`Heard it (confidence ${Math.round(events[events.length - 1].score * 100)}%).`);
          setTesting(false);
          return;
        }
      } catch {
        /* backend busy: keep waiting */
      }
    }
    setResult("Didn't hear it. Check the microphone, speak a little louder, or turn the wake word off and use the hotkey.");
    setTesting(false);
  };

  return (
    <div>
      <label className="ark-row">
        <input type="checkbox" checked={enabled} onChange={toggle} /> Listen for “{phrase}”
      </label>
      {enabled && (
        <>
          <button type="button" className="home-btn" disabled={testing} onClick={test}>
            {testing ? `Say “${phrase}” now...` : 'Test the wake word'}
          </button>
          {result && <p className="ark-hint">{result}</p>}
        </>
      )}
      <p className="ark-hint">The hotkey ({settings.assistant.hotkey}) always works, with or without the wake word.</p>
    </div>
  );
};

// ── Watched folders (none by default) ─────────────────────────────────
export const FolderList: React.FC<{ settings: AppSettings; onSaved: (s: AppSettings) => void }> = ({ settings, onSaved }) => {
  const [typed, setTyped] = useState('');
  const [error, setError] = useState<string | null>(null);
  const folders = settings.watched_folders;

  const save = async (next: WatchedFolder[]) => {
    setError(null);
    try {
      onSaved(await saveAppSettings({ watched_folders: next }));
      setTyped('');
    } catch (e: any) {
      setError(e.message);
    }
  };

  const add = async (path: string | null) => {
    if (path && path.trim()) await save([...folders, { path: path.trim(), label: '' }]);
  };

  return (
    <div>
      {folders.length === 0 && <p className="ark-hint">No folders yet. ARK only searches folders you add here.</p>}
      <ul className="ark-list">
        {folders.map((f) => (
          <li key={f.path}>
            <span title={f.path}>{f.label || f.path}</span>
            <button type="button" onClick={() => save(folders.filter((x) => x.path !== f.path))}>Remove</button>
          </li>
        ))}
      </ul>
      <div className="ark-row">
        <button type="button" className="home-btn" onClick={async () => add(await pickFolder())}>Choose folder...</button>
        <input value={typed} onChange={(e) => setTyped(e.target.value)} placeholder="or type a folder path" />
        <button type="button" className="home-btn" disabled={!typed.trim()} onClick={() => add(typed)}>Add</button>
      </div>
      {error && <p className="ark-error">{error}</p>}
    </div>
  );
};

// ── Language model: own Groq key (Credential Manager) or local Ollama ─
export const ModelChoice: React.FC<{ settings: AppSettings; onSaved: (s: AppSettings) => void }> = ({ settings, onSaved }) => {
  const [key, setKey] = useState('');
  const [ollamaModel, setOllamaModel] = useState(settings.llm.ollama_model);
  const [message, setMessage] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const provider = settings.llm.provider;

  const run = async (fn: () => Promise<AppSettings | void>, ok: string) => {
    setError(null);
    setMessage(null);
    try {
      const next = await fn();
      if (next) onSaved(next);
      setMessage(ok);
    } catch (e: any) {
      setError(e.message);
    }
  };

  return (
    <div>
      <label className="ark-row">
        <input type="radio" checked={provider === 'groq'}
          onChange={() => run(() => saveAppSettings({ llm: { provider: 'groq' } }), 'Using Groq.')} />
        My own Groq API key (fast, online)
      </label>
      {provider === 'groq' && (
        <div className="ark-indent">
          {settings.llm.groq_key_set ? (
            <p className="ark-hint">
              A key is saved in Windows Credential Manager.{' '}
              <button type="button" onClick={() => run(async () => { await removeGroqKey(); return undefined; }, 'Key removed.')}>Remove key</button>
            </p>
          ) : (
            <p className="ark-hint">Paste your key from console.groq.com. It's stored in Windows Credential Manager, never in a file.</p>
          )}
          <div className="ark-row">
            <input type="password" autoComplete="off" value={key} onChange={(e) => setKey(e.target.value)}
              placeholder={settings.llm.groq_key_set ? 'Replace key (gsk_...)' : 'gsk_...'} />
            <button type="button" className="home-btn" disabled={!key.trim()}
              onClick={() => run(async () => { await saveGroqKey(key.trim()); setKey(''); return undefined; }, 'Key saved securely.')}>
              Save key
            </button>
          </div>
        </div>
      )}
      <label className="ark-row">
        <input type="radio" checked={provider === 'ollama'}
          onChange={() => run(() => saveAppSettings({ llm: { provider: 'ollama' } }), 'Using Ollama on this PC.')} />
        Local model with Ollama (private, offline, needs a capable PC)
      </label>
      {provider === 'ollama' && (
        <div className="ark-indent ark-row">
          <input value={ollamaModel} onChange={(e) => setOllamaModel(e.target.value)} placeholder="model name, e.g. llama3.1:8b" />
          <button type="button" className="home-btn"
            onClick={() => run(() => saveAppSettings({ llm: { ollama_model: ollamaModel.trim() } }), 'Saved.')}>
            Save
          </button>
        </div>
      )}
      {message && <p className="ark-hint">{message}</p>}
      {error && <p className="ark-error">{error}</p>}
      {/* refresh key status after saving */}
      <KeyStatusRefresher trigger={message} onSaved={onSaved} />
    </div>
  );
};

const KeyStatusRefresher: React.FC<{ trigger: string | null; onSaved: (s: AppSettings) => void }> = ({ trigger, onSaved }) => {
  useEffect(() => {
    if (!trigger) return;
    import('../../services/settingsApi').then(({ getAppSettings }) => getAppSettings().then(onSaved).catch(() => {}));
  }, [trigger]); // eslint-disable-line react-hooks/exhaustive-deps
  return null;
};

export const SAFETY_TEXT = 'ARK asks before acting; dangerous actions need a click; deletes are refused.';
