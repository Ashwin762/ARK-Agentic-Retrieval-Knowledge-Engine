import React, { useState } from 'react';
import { ChatMessage, SourceItem } from '../types/chat';
import { ExecutionTrace } from './ExecutionTrace';

interface MessageBubbleProps {
  message: ChatMessage;
}

export const MessageBubble: React.FC<MessageBubbleProps> = ({ message }) => {
  const isUser = message.role === 'user';
  const [sourcesOpen, setSourcesOpen] = useState(false);

  const getConfidenceBadge = (confidence: number) => {
    const pct = Math.round(confidence * 100);
    let colorClass = 'conf-low';
    let icon = '❌';

    if (confidence >= 0.7) {
      colorClass = 'conf-high';
      icon = '✅';
    } else if (confidence >= 0.4) {
      colorClass = 'conf-med';
      icon = '⚠️';
    }

    return (
      <span className={`confidence-badge ${colorClass}`}>
        {icon} Confidence: {pct}%
      </span>
    );
  };

  return (
    <div className={`message-row ${isUser ? 'user-row' : 'assistant-row'}`}>
      <div className="message-container">
        <div className="message-header">
          <span className="sender-tag">
            {isUser ? '👤 You' : '🧠 ARK'}
          </span>
          <span className="timestamp">{message.timestamp}</span>
        </div>

        <div className={`message-bubble ${isUser ? 'user-bubble' : 'assistant-bubble'} ${message.isError ? 'error-bubble' : ''}`}>
          {/* Real-time Execution Trace */}
          {!isUser && message.trace && message.trace.length > 0 && (
            <ExecutionTrace trace={message.trace} isStreaming={message.isStreaming} />
          )}

          {/* Assistant Answer text or streaming placeholder */}
          {message.content ? (
            <div className="message-text">{message.content}</div>
          ) : (
            !isUser && message.isStreaming && (
              <div className="streaming-placeholder">
                <span className="spinner-inline"></span>
                <span>ARK is reasoning...</span>
              </div>
            )
          )}

          {!isUser && !message.isStreaming && (
            <div className="message-meta-section">
              {message.category && (
                <div className="meta-item">
                  <span className="meta-label">Routed:</span>
                  <span className="category-pill">{message.category.replace('_', ' ')}</span>
                  {message.routingReason && (
                    <span className="routing-reason">({message.routingReason})</span>
                  )}
                </div>
              )}

              {typeof message.confidence === 'number' && getConfidenceBadge(message.confidence)}

              {message.knowledgeGap && (
                <div className="gap-alert">
                  <strong>⚠️ Knowledge Gap Detected</strong>
                  {message.gapMessage && <p>{message.gapMessage}</p>}
                </div>
              )}

              {message.generatedFiles && message.generatedFiles.length > 0 && (
                <div className="files-section">
                  <span className="meta-label">Generated Artifacts:</span>
                  <div className="file-pills">
                    {message.generatedFiles.map((f, i) => (
                      <span key={i} className="file-pill">📁 {f}</span>
                    ))}
                  </div>
                </div>
              )}

              {message.sources && message.sources.length > 0 && (
                <div className="sources-section">
                  <button
                    type="button"
                    className="sources-toggle"
                    onClick={() => setSourcesOpen(!sourcesOpen)}
                  >
                    📚 {sourcesOpen ? 'Hide Sources' : `View Sources (${message.sources.length})`}
                  </button>

                  {sourcesOpen && (
                    <div className="sources-list">
                      {message.sources.map((src, i) => {
                        if (typeof src === 'string') {
                          return (
                            <div key={i} className="source-item string-source">
                              <span className="source-num">#{i + 1}</span> {src}
                            </div>
                          );
                        }
                        const item = src as SourceItem;
                        return (
                          <div key={i} className="source-item obj-source">
                            {item.title && (
                              <div className="source-title">
                                {item.url ? (
                                  <a href={item.url} target="_blank" rel="noreferrer">
                                    {item.title}
                                  </a>
                                ) : (
                                  <strong>{item.title}</strong>
                                )}
                              </div>
                            )}
                            {item.snippet && <div className="source-snippet">{item.snippet}</div>}
                          </div>
                        );
                      })}
                    </div>
                  )}
                </div>
              )}
            </div>
          )}
        </div>
      </div>
    </div>
  );
};
