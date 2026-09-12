import React from 'react';
import { ChatMessage } from '../types/chat';
import { ExecutionTrace } from './ExecutionTrace';
import { EvidencePanel } from './EvidencePanel';
import { VerificationPanel } from './VerificationPanel';

interface MessageBubbleProps {
  message: ChatMessage;
}

export const MessageBubble: React.FC<MessageBubbleProps> = ({ message }) => {
  const isUser = message.role === 'user';

  const formatCategory = (cat: string) => {
    return cat.replace(/_/g, ' ');
  };

  return (
    <div className={`message-row ${isUser ? 'user-row' : 'assistant-row'}`}>
      <div className="message-container">
        {/* Message Header */}
        <div className="message-header">
          <div className="sender-group">
            <span className="sender-tag">
              {isUser ? '👤 You' : '🧠 ARK Engine'}
            </span>
            <span className="timestamp">{message.timestamp}</span>
          </div>

          {!isUser && message.category && (
            <div className="header-meta">
              <span className="category-pill" title={message.routingReason || undefined}>
                {formatCategory(message.category)}
              </span>
            </div>
          )}
        </div>

        {/* Message Content Bubble */}
        <div
          className={`message-bubble ${
            isUser ? 'user-bubble' : 'assistant-bubble'
          } ${message.isError ? 'error-bubble' : ''}`}
        >
          {/* Phase 2: Real-time Execution Trace */}
          {!isUser && message.trace && message.trace.length > 0 && (
            <ExecutionTrace trace={message.trace} isStreaming={message.isStreaming} />
          )}

          {/* Assistant Answer or Streaming indicator */}
          {message.content ? (
            <div className="message-text">{message.content}</div>
          ) : (
            !isUser &&
            message.isStreaming && (
              <div className="streaming-placeholder">
                <span className="spinner-inline"></span>
                <span>ARK is reasoning and retrieving...</span>
              </div>
            )
          )}

          {/* Phase 3: Post-Execution Knowledge Intelligence (only when response is complete) */}
          {!isUser && !message.isStreaming && !message.isError && (
            <div className="message-intelligence-section">
              {/* Knowledge Gap Alert */}
              {message.knowledgeGap && message.knowledgeGap.detected && (
                <div className="knowledge-gap-alert">
                  <div className="gap-alert-header">
                    <span className="gap-icon">⚠️</span>
                    <strong className="gap-title">Knowledge Gap Detected</strong>
                  </div>
                  <p className="gap-message">
                    {message.knowledgeGap.message ||
                      'ARK could not find sufficient grounded evidence to answer this query with full confidence.'}
                  </p>
                </div>
              )}

              {/* Verification & Confidence Metrics */}
              {(message.verification || message.confidence != null) && (
                <VerificationPanel
                  verification={message.verification}
                  confidence={message.confidence}
                />
              )}

              {/* Grounded Evidence Sources */}
              {message.evidence && message.evidence.length > 0 && (
                <EvidencePanel evidence={message.evidence} />
              )}

              {/* Generated Files & Artifacts */}
              {message.generatedFiles && message.generatedFiles.length > 0 && (
                <div className="artifacts-section">
                  <span className="artifacts-label">Generated Files:</span>
                  <div className="artifact-pills">
                    {message.generatedFiles.map((file, idx) => (
                      <span key={idx} className="artifact-pill">
                        📊 {file}
                      </span>
                    ))}
                  </div>
                </div>
              )}
            </div>
          )}
        </div>
      </div>
    </div>
  );
};
