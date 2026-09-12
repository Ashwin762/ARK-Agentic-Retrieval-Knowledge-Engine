import React, { useState } from 'react';
import { TraceEvent } from '../types/chat';

interface ExecutionTraceProps {
  trace: TraceEvent[];
  isStreaming?: boolean;
}

export const ExecutionTrace: React.FC<ExecutionTraceProps> = ({ trace, isStreaming }) => {
  const [isOpen, setIsOpen] = useState(true);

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
    <div className={`execution-trace-panel ${isStreaming ? 'is-streaming' : 'is-complete'}`}>
      <div className="trace-header" onClick={() => setIsOpen(!isOpen)}>
        <div className="trace-header-left">
          <span className="trace-toggle-arrow">{isOpen ? '▼' : '▶'}</span>
          <span className="trace-title">
            {isStreaming ? (
              <>
                <span className="live-dot-pulse"></span> 🧠 ARK Execution
              </>
            ) : (
              <>🧠 ARK Execution Trace</>
            )}
          </span>
          <span className="trace-event-count">({trace.length} stages)</span>
        </div>

        <div className="trace-header-right">
          {isStreaming ? (
            <span className="trace-status-tag live">
              Active: <strong>{latestEvent.stage}</strong>
            </span>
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
                    <div className="step-detail">{event.detail}</div>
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
