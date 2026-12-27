import React, { useEffect, useState } from 'react';
import { TraceEvent } from '../types/chat';

interface ExecutionTraceProps {
  trace: TraceEvent[];
  isStreaming?: boolean;
  isError?: boolean;
}

// Demo review: long stage details (the planner can echo remembered notes) are cut to
// one readable line, and exception class names are left out.
function shortDetail(detail: string): string {
  const s = detail.replace(/\s*\(\w*(Error|Exception)\)/g, '').replace(/\s+/g, ' ').trim();
  return s.length > 140 ? s.slice(0, 139) + '…' : s;
}

export const ExecutionTrace: React.FC<ExecutionTraceProps> = ({ trace, isStreaming, isError }) => {
  // Open while ARK works; folded once the answer is in (one click opens it again).
  const [isOpen, setIsOpen] = useState(!!isStreaming);
  useEffect(() => {
    if (!isStreaming) setIsOpen(false);
  }, [isStreaming]);

  if (!trace || trace.length === 0) {
    if (isStreaming) {
      return (
        <div className="execution-trace-panel streaming-init">
          <div className="trace-header">
            <span className="trace-title">
              <span className="live-dot-pulse"></span> 🧠 ARK Execution
            </span>
            <span className="trace-status-tag">Initializing...</span>
          </div>
        </div>
      );
    }
    return null;
  }

  const latestEvent = trace[trace.length - 1];

  return (
    <div className={`execution-trace-panel ${isStreaming ? 'is-streaming' : isError ? 'is-failed' : 'is-complete'}`}>
      <div className="trace-header" role="button" tabIndex={0} aria-expanded={isOpen} onClick={() => setIsOpen(!isOpen)}
        onKeyDown={(e) => { if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); setIsOpen(!isOpen); } }}>
        <div className="trace-header-left">
          <span className="trace-toggle-arrow">{isOpen ? '▼' : '▶'}</span>
          <span className="trace-title">
            {isStreaming ? (
              <>
                <span className="live-dot-pulse"></span> 🧠 ARK Execution
              </>
            ) : (
              <>🧠 How ARK worked</>
            )}
          </span>
          <span className="trace-event-count">({trace.length} stages)</span>
        </div>

        <div className="trace-header-right">
          {isStreaming ? (
            <span className="trace-status-tag live">
              Active: <strong>{latestEvent.stage}</strong>
            </span>
          ) : isError ? (
            <span className="trace-status-tag failed">Stopped</span>
          ) : (
            <span className="trace-status-tag complete">✓ Complete</span>
          )}
        </div>
      </div>

      {isOpen && (
        <div className="trace-timeline">
          {trace.map((event, index) => {
            const isLast = index === trace.length - 1;
            const isCurrentActive = isStreaming && isLast;

            return (
              <div
                key={index}
                className={`trace-step ${isCurrentActive ? 'step-active' : 'step-done'}`}
              >
                <div className="step-indicator">
                  {isCurrentActive ? (
                    <span className="step-spinner"></span>
                  ) : (
                    <span className="step-check">✓</span>
                  )}
                </div>

                <div className="step-body">
                  <div className="step-top-line">
                    <span className="step-stage">{event.stage}</span>
                    {typeof event.elapsed === 'number' && (
                      <span className="step-elapsed">+{event.elapsed.toFixed(2)}s</span>
                    )}
                  </div>

                  {event.detail && (
                    <div className="step-detail" title={event.detail}>{shortDetail(event.detail)}</div>
                  )}
                </div>
              </div>
            );
          })}
        </div>
      )}
    </div>
  );
};
