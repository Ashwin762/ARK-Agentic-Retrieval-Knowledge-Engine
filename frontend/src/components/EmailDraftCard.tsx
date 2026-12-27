import React, { useState } from 'react';
import { ApprovalRequestInfo } from '../types/approval';

// Demo voice, Part 2: the compose_email approval as an editable draft. "Open in
// Gmail" approves the draft exactly as shown (a click; never voice). If the user
// edits anything, this card is withdrawn and the edited draft goes back through
// ARK as a new request, which shows a new card to approve. ARK never presses Send.

const ADDRESS = /^[A-Za-z0-9._%+-]{1,64}@[A-Za-z0-9-]{1,63}(?:\.[A-Za-z0-9-]{1,63})*\.[A-Za-z]{2,24}$/;

interface Props {
  approval: ApprovalRequestInfo;
  onApprove: (approvalId: string) => Promise<void>;
  onDeny: (approvalId: string, reason?: string) => Promise<void>;
  onResend?: (text: string, shown: string) => void;
}

export const EmailDraftCard: React.FC<Props> = ({ approval, onApprove, onDeny, onResend }) => {
  const a = (approval.arguments || {}) as Record<string, any>;
  const [to, setTo] = useState<string>(String(a.to || ''));
  const [subject, setSubject] = useState<string>(String(a.subject || ''));
  const [body, setBody] = useState<string>(String(a.body || ''));
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const pending = approval.status === 'pending';
  const edited = to !== String(a.to || '') || subject !== String(a.subject || '') || body !== String(a.body || '');
  const addressOk = ADDRESS.test(to.trim()) && !to.includes('..');

  const open = async () => {
    setError(null);
    if (!addressOk) { setError("That isn't an email address I can use."); return; }
    setBusy(true);
    try {
      if (!edited) {
        await onApprove(approval.approval_id);
      } else {
        await onDeny(approval.approval_id, 'Edited in the window');
        const clean = (s: string) => s.replace(/"/g, '\u201d');
        onResend?.(`email ${to.trim()} about "${clean(subject)}" saying "${clean(body)}"`, `Email draft to ${to.trim()} (edited)`);
      }
    } catch (e: any) {
      setError(e?.message || String(e));
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className={`plan-card email-draft approval-card-${approval.status}`} data-card-kind="email">
      <div className="plan-card-head">
        <h3 className="plan-card-title">Email draft to {String(a.to || '')}</h3>
        <span className="plan-tag plan-tag--click">Click only</span>
      </div>
      <p className="plan-card-sub">ARK opens it in Gmail. You check it there and press Send; ARK never sends it.</p>
      {a.spoken_address && (
        <p className="plan-needs-click">You said this address aloud. Check every letter before you open the draft.</p>
      )}
      <label className="email-field">
        <span>To</span>
        <input value={to} disabled={!pending || busy} onChange={(e) => setTo(e.target.value)} aria-label="To"
          className={addressOk ? '' : 'email-field--bad'} />
      </label>
      <label className="email-field">
        <span>Subject</span>
        <input value={subject} maxLength={150} disabled={!pending || busy} onChange={(e) => setSubject(e.target.value)}
          aria-label="Subject" />
      </label>
      <label className="email-field">
        <span>Body</span>
        <textarea value={body} maxLength={2000} rows={4} disabled={!pending || busy}
          onChange={(e) => setBody(e.target.value)} aria-label="Body" />
      </label>
      {error && <p className="ark-error">{error}</p>}
      {pending && (
        <div className="plan-actions">
          <button type="button" className="plan-approve" disabled={busy || !addressOk} onClick={open}>
            {edited ? 'Use my edits' : 'Open in Gmail'}
          </button>
          <button type="button" className="btn-deny" disabled={busy}
            onClick={() => onDeny(approval.approval_id, 'Cancelled in the window')}>Cancel</button>
        </div>
      )}
      {!pending && <p className="plan-card-sub">{approval.status === 'approved' || approval.status === 'consumed' ? 'Opened in Gmail.' : 'Not opened.'}</p>}
    </div>
  );
};
