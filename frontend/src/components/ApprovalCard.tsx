import React, { useState, useEffect } from 'react';
import { ApprovalRequestInfo, PlanSelection } from '../types/approval';
import { speakText } from '../services/api';
import { PlanCard } from './PlanCard';
import { EmailDraftCard } from './EmailDraftCard';

// Display only: the engine's default-ask reason in plain words. The decision and
// the stored reason are unchanged.
function plainReason(reason: string | null | undefined): string {
  const r = String(reason || '');
  if (/is unrecognized by policy and requires user approval by default/.test(r)) {
    return 'ARK asks you first before it does this.';
  }
  return r;
}

interface ApprovalCardProps {
  approval: ApprovalRequestInfo;
  // B1: `selection` is set when some plan-card steps were unticked
  onApprove: (approvalId: string, reason?: string, selection?: PlanSelection) => Promise<void>;
  onDeny: (approvalId: string, reason?: string) => Promise<void>;
  /** Demo voice: sends an edited email draft back through ARK as a new request. */
  onResend?: (text: string, shown: string) => void;
}

export const ApprovalCard: React.FC<ApprovalCardProps> = ({
  approval,
  onApprove,
  onDeny,
  onResend,
}) => {
  const [reason, setReason] = useState('');
  const [isSubmitting, setIsSubmitting] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [showDetails, setShowDetails] = useState(false);
  const [isReadingAloud, setIsReadingAloud] = useState(false);
  const [secondsRemaining, setSecondsRemaining] = useState<number>(() => {
    const rem = Math.max(0, Math.floor(approval.expires_at - Date.now() / 1000));
    return rem;
  });

  useEffect(() => {
    if (approval.status !== 'pending') return;

    const timer = setInterval(() => {
      const rem = Math.max(0, Math.floor(approval.expires_at - Date.now() / 1000));
      setSecondsRemaining(rem);
    }, 1000);

    return () => clearInterval(timer);
  }, [approval.expires_at, approval.status]);

  const isExpired = approval.status === 'pending' && secondsRemaining <= 0;

  const handleApprove = async (selection?: PlanSelection) => {
    if (isSubmitting || isExpired) return;
    setIsSubmitting(true);
    setError(null);
    try {
      await onApprove(approval.approval_id, reason.trim() || undefined, selection);
    } catch (err: any) {
      setError(err.message || 'Failed to approve request');
    } finally {
      setIsSubmitting(false);
    }
  };

  const handleDeny = async () => {
    if (isSubmitting) return;
    setIsSubmitting(true);
    setError(null);
    try {
      await onDeny(approval.approval_id, reason.trim() || undefined);
    } catch (err: any) {
      setError(err.message || 'Failed to deny request');
    } finally {
      setIsSubmitting(false);
    }
  };

  const riskClass = `risk-badge risk-${String(approval.risk_level).toLowerCase()}`;

  // Speaks the action, risk level, and arguments aloud -- NEVER calls
  // onApprove/onDeny. Approval still always requires the mouse/keyboard
  // click below; this button only reads the card's own content back, it
  // does not accept a spoken decision (see tests/
  // test_voice_approval_card_read_aloud_never_reaches_approve_endpoint
  // for the structural proof that no voice code path here can approve).
  const buildSpokenSummary = () => {
    const argPairs = Object.entries(approval.arguments || {})
      .map(([key, value]) => `${key}: ${typeof value === 'object' ? JSON.stringify(value) : value}`)
      .join(', ');
    const argsPart = argPairs ? ` Arguments: ${argPairs}.` : '';
    return (
      `This is a ${String(approval.risk_level).toLowerCase()} risk request to use ${approval.tool_name}. ` +
      `Reason: ${plainReason(approval.reason)}.${argsPart} ` +
      `This still needs your approval on screen -- voice cannot approve this.`
    );
  };

  const handleReadAloud = async () => {
    if (isReadingAloud) return;
    setIsReadingAloud(true);
    try {
      await speakText(buildSpokenSummary());
    } finally {
      setIsReadingAloud(false);
    }
  };

  if (approval.tool_name === 'compose_email') {
    return <EmailDraftCard approval={approval} onApprove={(id) => onApprove(id)} onDeny={onDeny} onResend={onResend} />;
  }

  // R3.5: plan / rewind / drift / red-line cards have their own formatted
  // layout (no raw arguments); approving uses the same click handlers.
  if (approval.card_view) {
    return (
      <PlanCard
        approval={approval}
        view={approval.card_view}
        isSubmitting={isSubmitting}
        isExpired={isExpired}
        error={error}
        onApprove={(selection) => handleApprove(selection)}
        onCancel={handleDeny}
      />
    );
  }

  const formatSeconds = (sec: number) => {
    const m = Math.floor(sec / 60);
    const s = sec % 60;
    return `${m}:${s < 10 ? '0' : ''}${s}`;
  };

  return (
    <div className={`approval-card approval-card-${approval.status}`}>
      <div className="approval-card-header">
        <div className="approval-title-group">
          <span className="approval-icon">🔐</span>
          <div>
            <h4 className="approval-title">Human Consent Required</h4>
            <p className="approval-subtitle">
              Task: <code>{approval.task_id}</code>
            </p>
          </div>
        </div>
        <div className="approval-badges">
          <span className={riskClass}>{String(approval.risk_level).toUpperCase()} RISK</span>
          {approval.status === 'pending' && !isExpired && (
            <span className="ttl-badge">⏱️ {formatSeconds(secondsRemaining)}</span>
          )}
          {(approval.status === 'expired' || isExpired) && (
            <span className="status-badge status-expired">EXPIRED</span>
          )}
          {approval.status === 'approved' && (
            <span className="status-badge status-approved">✓ APPROVED</span>
          )}
          {approval.status === 'denied' && (
            <span className="status-badge status-denied">✗ DENIED</span>
          )}
          {approval.status === 'consumed' && (
            <span className="status-badge status-consumed">CONSUMED</span>
          )}
        </div>
      </div>

      <div className="approval-body">
        <div className="approval-field">
          <span className="field-label">Action / Tool:</span>
          <span className="field-value">
            <strong>{approval.tool_name}</strong> (<code>{approval.capability}</code>)
          </span>
        </div>

        {/* Tool-defined warning (single source of truth on the ToolDefinition,
            attached by the /approvals serializer). Rendered verbatim so the
            card and the tool can never drift. */}
        {approval.approval_warning && (
          <div className="approval-field">
            <span className="field-label">⚠️ Note:</span>
            <span className="field-value reason-text">{approval.approval_warning}</span>
          </div>
        )}

        {/* Phase 3b: for a run_ui_sequence approval, the exact ordered list of
            actions, each line rendered server-side from the SIGNED discovery
            reference (never from planner-supplied text). Approving authorizes
            precisely these steps, in this order. */}
        {approval.sequence_preview && approval.sequence_preview.length > 0 && (
          <div className="approval-field">
            <span className="field-label">Actions to perform (in order):</span>
            <ol className="approval-sequence-list">
              {approval.sequence_preview.map((line, i) => (
                <li key={i}>{line}</li>
              ))}
            </ol>
          </div>
        )}

        <div className="approval-field">
          <span className="field-label">Reason:</span>
          <span className="field-value reason-text">{plainReason(approval.reason)}</span>
        </div>

        <div className="approval-hash-row">
          <span className="field-label">Action Hash:</span>
          <code className="action-hash" title={approval.action_hash}>
            {approval.action_hash.slice(0, 16)}...{approval.action_hash.slice(-8)}
          </code>
        </div>

        <div className="approval-details-toggle">
          <button
            type="button"
            className="toggle-details-btn"
            onClick={() => setShowDetails((prev) => !prev)}
          >
            {showDetails ? '▼ Hide Arguments' : '▶ Inspect Action Arguments'}
          </button>
          <button
            type="button"
            className="read-aloud-btn"
            onClick={handleReadAloud}
            disabled={isReadingAloud}
            title="Speaks the action, risk level, and arguments aloud. Does not approve or deny -- that still needs a click."
          >
            {isReadingAloud ? '🔊 Reading...' : '🔊 Read it to me'}
          </button>
        </div>

        {showDetails && (
          <div className="approval-arguments-view">
            <pre className="json-arguments">
              {JSON.stringify(approval.arguments, null, 2)}
            </pre>
          </div>
        )}

        {approval.status === 'pending' && !isExpired && (
          <div className="approval-input-section">
            <input
              type="text"
              className="approval-reason-input"
              placeholder="Optional consent or rejection note..."
              value={reason}
              onChange={(e) => setReason(e.target.value)}
              disabled={isSubmitting}
            />

            {error && <div className="approval-error-msg">⚠️ {error}</div>}

            <div className="approval-actions">
              <button
                type="button"
                className="btn-approve"
                onClick={() => handleApprove()}
                disabled={isSubmitting}
              >
                {isSubmitting ? 'Processing...' : '✓ Approve & Resume Execution'}
              </button>
              <button
                type="button"
                className="btn-deny"
                onClick={handleDeny}
                disabled={isSubmitting}
              >
                {isSubmitting ? 'Processing...' : '✕ Deny & Stop Task'}
              </button>
            </div>
          </div>
        )}

        {approval.status !== 'pending' && approval.resolution_reason && (
          <div className="approval-resolution-info">
            <span className="resolution-label">Resolution Note:</span>
            <span className="resolution-text">{approval.resolution_reason}</span>
          </div>
        )}
      </div>
    </div>
  );
};
