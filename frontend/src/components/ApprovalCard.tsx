import React, { useState, useEffect } from 'react';
import { ApprovalRequestInfo } from '../types/approval';

interface ApprovalCardProps {
  approval: ApprovalRequestInfo;
  onApprove: (approvalId: string, reason?: string) => Promise<void>;
  onDeny: (approvalId: string, reason?: string) => Promise<void>;
}

export const ApprovalCard: React.FC<ApprovalCardProps> = ({
  approval,
  onApprove,
  onDeny,
}) => {
  const [reason, setReason] = useState('');
  const [isSubmitting, setIsSubmitting] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [showDetails, setShowDetails] = useState(false);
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

  const handleApprove = async () => {
    if (isSubmitting || isExpired) return;
    setIsSubmitting(true);
    setError(null);
    try {
      await onApprove(approval.approval_id, reason.trim() || undefined);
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

        {/* set_ui_value always REPLACES the whole field (UIA ValuePattern.SetValue
            has no insert mode, and the empty-vs-nonempty state can't be read
            without reading the field, which the capability must never do). The
            human must see this in plain words before approving. */}
        {approval.tool_name === 'set_ui_value' && (
          <div className="approval-field">
            <span className="field-label">⚠️ Note:</span>
            <span className="field-value reason-text">
              This REPLACES ALL existing text in the target field (it does not append).
            </span>
          </div>
        )}

        <div className="approval-field">
          <span className="field-label">Reason:</span>
          <span className="field-value reason-text">{approval.reason}</span>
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
                onClick={handleApprove}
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
