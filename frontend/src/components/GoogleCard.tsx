import React, { useEffect, useState } from 'react';
import { getGoogleStatus, connectGoogle, disconnectGoogle, GoogleStatus } from '../services/api';

interface GoogleCardProps {
  /** Sends a normal (non-voice) agent request through the exact same
   * handleSendMessage path a typed message uses -- "Show today's
   * events" is just a pre-filled question, not a new capability. */
  onAsk: (message: string) => void;
  disabled: boolean;
}

const PRIVACY_NOTICE =
  'Reads event titles, times, and location from your calendar, and sender/subject/date/' +
  'a short snippet from unread email -- never attachments or full message bodies. Every ' +
  'read still needs your approval on screen. Nothing is ever sent or changed.';

/**
 * Connect/disconnect state + a quiet "Show today's events" trigger.
 * This card never reads calendar/email data itself -- it only manages
 * the OAuth connection (GET/POST /api/v1/google/*) and, for the "Show
 * today's events" button, sends a normal chat message that goes through
 * the SAME agent task + approval flow as anything typed, exactly like
 * BriefMeCard already does for headlines.
 */
export const GoogleCard: React.FC<GoogleCardProps> = ({ onAsk, disabled }) => {
  const [status, setStatus] = useState<GoogleStatus | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const refresh = () => {
    getGoogleStatus().then(setStatus);
  };

  useEffect(() => {
    refresh();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  const handleConnect = async () => {
    setBusy(true);
    setError(null);
    try {
      const result = await connectGoogle();
      if (!result.success) setError(result.error || 'Could not connect.');
      refresh();
    } finally {
      setBusy(false);
    }
  };

  const handleDisconnect = async () => {
    setBusy(true);
    setError(null);
    try {
      const result = await disconnectGoogle();
      if (!result.success) setError(result.error || 'Could not disconnect.');
      refresh();
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="home-card home-card--google">
      <div className="home-card-title">📅 Google Calendar &amp; Gmail</div>
      <div className="home-card-body">
        {status === null ? (
          <p className="home-card-empty">…</p>
        ) : !status.allowed ? (
          <p className="home-card-empty">Off -- set ARK_ALLOW_GOOGLE=1 to enable this integration.</p>
        ) : status.connected ? (
          <>
            <div className="google-status-row google-status-row--connected">
              <span className="google-status-dot google-status-dot--connected" />
              Connected{status.email ? ` as ${status.email}` : ''}
            </div>
            <button type="button" className="google-action-btn" onClick={() => onAsk("what's on my calendar today")} disabled={disabled}>
              Show today's events
            </button>
            <button type="button" className="google-action-btn google-action-btn--secondary" onClick={handleDisconnect} disabled={busy}>
              {busy ? 'Working…' : 'Disconnect'}
            </button>
          </>
        ) : (
          <>
            <div className="google-status-row">
              <span className="google-status-dot" />
              Not connected
            </div>
            <button type="button" className="google-action-btn" onClick={handleConnect} disabled={busy}>
              {busy ? 'Connecting… (check your browser)' : 'Connect'}
            </button>
          </>
        )}
        {error && <div className="google-card-error">⚠️ {error}</div>}
        <p className="google-privacy-notice">{PRIVACY_NOTICE}</p>
      </div>
    </div>
  );
};
