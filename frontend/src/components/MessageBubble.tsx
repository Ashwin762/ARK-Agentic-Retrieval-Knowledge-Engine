import { BriefingCard } from './BriefingCard';
import { AutomationDraftCard } from './AutomationDraftCard';
import React from 'react';
import { ChatMessage } from '../types/chat';
import { PlanSelection } from '../types/approval';
import { ExecutionTrace } from './ExecutionTrace';
import { EvidencePanel } from './EvidencePanel';
import { VerificationPanel } from './VerificationPanel';
import { ApprovalCard } from './ApprovalCard';
import { renderMarkdown } from '../utils/renderMarkdown';

interface MessageBubbleProps {
  message: ChatMessage;
  onApproveInline?: (messageId: string, approvalId: string, reason?: string, selection?: PlanSelection) => Promise<void>;
  onDenyInline?: (messageId: string, approvalId: string, reason?: string) => Promise<void>;
  onRetry?: (messageId: string) => void;
  onRewind?: (taskId: string) => void;
  onResend?: (text: string, shown: string) => void;
}

export const MessageBubble: React.FC<MessageBubbleProps> = ({ message, onApproveInline, onDenyInline, onRetry, onRewind, onResend }) => {
  const isUser = message.role === 'user';

  const CATEGORY_LABELS: Record<string, string> = {
    document_qa: 'Document question', web_search: 'Web search', image_analysis: 'Image', code_analysis: 'Code',
    data_task: 'Data', audio_qa: 'Audio', general_chat: 'Chat',
  };
  const formatCategory = (cat: string) => CATEGORY_LABELS[cat] || cat.replace(/_/g, ' ');

  return (
    <div className={`message-row ${isUser ? 'user-row' : 'assistant-row'}`} data-task-id={message.agentTask?.taskId || undefined}>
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
            <ExecutionTrace trace={message.trace} isStreaming={message.isStreaming} isError={message.isError} />
          )}

          {/* Agent Runtime task: one live status line, and the approval
              request inline right here when one is needed -- no separate
              approvals section anywhere else on the page. */}
          {!isUser && message.agentTask && !message.agentTask.isTerminal && (
            <div className="agent-status-line">
              <span className="spinner-inline"></span>
              <span>{message.agentTask.statusLine}</span>
            </div>
          )}

          {!isUser && message.agentTask?.pendingApproval && (
            <ApprovalCard
              approval={message.agentTask.pendingApproval}
              onApprove={(approvalId, reason, selection) =>
                onApproveInline ? onApproveInline(message.id, approvalId, reason, selection) : Promise.resolve()
              }
              onDeny={(approvalId, reason) =>
                onDenyInline ? onDenyInline(message.id, approvalId, reason) : Promise.resolve()
              }
              onResend={onResend}
            />
          )}

          {!isUser && message.automationDraft?.draft && <AutomationDraftCard draft={message.automationDraft} />}

          {/* Demo review: what a run did, from its real step results, and "Rewind this" */}
          {!isUser && message.runDone && (
            <div className={`run-done${message.runDone.isRewind ? ' run-done--rewind' : ''}`} role="status">
              <span className="run-done-text">{message.runDone.text}</span>
              {message.runDone.rewind && onRewind && (
                <button type="button" className="btn-secondary rewind-this" onClick={() => onRewind(message.runDone!.taskId)}>
                  ↶ Rewind this
                </button>
              )}
            </div>
          )}

          {!isUser && message.research && <BriefingCard research={message.research} messageId={message.id} />}

          {/* Assistant Answer or Streaming indicator */}
          {message.content ? (
            <div className="message-text">{isUser ? message.content : renderMarkdown(message.content)}</div>
          ) : (
            !isUser &&
            message.isStreaming &&
            !message.agentTask && (
              <div className="streaming-placeholder">
                <span className="spinner-inline"></span>
                <span>ARK is reasoning and retrieving...</span>
              </div>
            )
          )}

          {!isUser && message.isError && onRetry && (
            <button type="button" className="home-btn retry-btn" onClick={() => onRetry(message.id)}>
              ↻ Retry
            </button>
          )}

          {/* Phase 3: Post-Execution Knowledge Intelligence (only when response is complete) */}
          {!isUser && !message.isStreaming && !message.isError &&
            ((message.knowledgeGap && message.knowledgeGap.detected) || message.verification || message.confidence != null ||
              (message.evidence && message.evidence.length > 0) || (message.generatedFiles && message.generatedFiles.length > 0)) && (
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
