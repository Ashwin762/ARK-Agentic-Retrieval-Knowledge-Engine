import React, { useState } from 'react';
import { VerificationMetrics } from '../types/chat';

interface VerificationPanelProps {
  verification?: VerificationMetrics | null;
  confidence?: number | null;
}

export const VerificationPanel: React.FC<VerificationPanelProps> = ({
  verification,
  confidence: propConfidence,
}) => {
  const [isExpanded, setIsExpanded] = useState(false);

  const effectiveConfidence =
    verification?.confidence != null
      ? verification.confidence
      : propConfidence != null
      ? propConfidence
      : null;

  const hasSubMetrics =
    verification != null &&
    (verification.faithfulness != null ||
      verification.relevance != null ||
      verification.completeness != null);

  // If no confidence and no verification metrics, don't render anything
  if (effectiveConfidence == null && !hasSubMetrics && verification?.passed == null) {
    return null;
  }

  const getScoreColor = (score: number) => {
    if (score >= 0.75) return 'score-high';
    if (score >= 0.5) return 'score-med';
    return 'score-low';
  };

  const formatPct = (val: number) => `${Math.round(val * 100)}%`;

  return (
    <div className="verification-panel">
      <div className="verification-summary-bar">
        <div className="verification-summary-left">
          <span className="verification-icon">🛡️</span>
          <span className="verification-label">Evaluation &amp; Confidence</span>
          {effectiveConfidence != null && (
            <span className={`confidence-pill ${getScoreColor(effectiveConfidence)}`}>
              {formatPct(effectiveConfidence)} Confidence
            </span>
          )}
          {verification?.passed != null && (
            <span className={`status-pill ${verification.passed ? 'status-pass' : 'status-review'}`}>
              {verification.passed ? '✓ Grounded' : '⚠️ Review Needed'}
            </span>
          )}
        </div>

        {hasSubMetrics && (
          <button
            type="button"
            className="verification-toggle-btn"
            onClick={() => setIsExpanded(!isExpanded)}
            aria-expanded={isExpanded}
          >
            {isExpanded ? '▲ Hide Metrics' : '▼ Details'}
          </button>
        )}
      </div>

      {effectiveConfidence != null && (
        <div className="confidence-meter-container">
          <div
            className={`confidence-meter-bar ${getScoreColor(effectiveConfidence)}`}
            style={{ width: `${Math.min(Math.max(effectiveConfidence * 100, 4), 100)}%` }}
          />
        </div>
      )}

      {isExpanded && hasSubMetrics && (
        <div className="verification-metrics-grid">
          {verification?.faithfulness != null && (
            <div className="metric-card">
              <span className="metric-title">Faithfulness</span>
              <span className={`metric-value ${getScoreColor(verification.faithfulness)}`}>
                {formatPct(verification.faithfulness)}
              </span>
              <span className="metric-desc">Grounded in retrieved sources</span>
            </div>
          )}

          {verification?.relevance != null && (
            <div className="metric-card">
              <span className="metric-title">Relevance</span>
              <span className={`metric-value ${getScoreColor(verification.relevance)}`}>
                {formatPct(verification.relevance)}
              </span>
              <span className="metric-desc">Directly answers user query</span>
            </div>
          )}

          {verification?.completeness != null && (
            <div className="metric-card">
              <span className="metric-title">Completeness</span>
              <span className={`metric-value ${getScoreColor(verification.completeness)}`}>
                {formatPct(verification.completeness)}
              </span>
              <span className="metric-desc">Addresses all query aspects</span>
            </div>
          )}
        </div>
      )}
    </div>
  );
};
