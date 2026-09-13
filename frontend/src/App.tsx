import React, { useState, useEffect } from 'react';
import { ChatMessage, HistoryTurn, TraceEvent } from './types/chat';
import { ApprovalRequestInfo } from './types/approval';
import { ChatWindow } from './components/ChatWindow';
import { ChatInput } from './components/ChatInput';
import { ApprovalCard } from './components/ApprovalCard';
import {
  streamChatMessage,
  listApprovals,
  approveRequest,
  denyRequest,
  resumeTask,
  cancelTask,
} from './services/api';

export const App: React.FC = () => {
  const [messages, setMessages] = useState<ChatMessage[]>([]);
  const [isLoading, setIsLoading] = useState(false);
  const [globalError, setGlobalError] = useState<string | null>(null);
  const [approvals, setApprovals] = useState<ApprovalRequestInfo[]>([]);

  // Periodically check for pending approvals from the Local Agent Host
  const refreshApprovals = async () => {
    try {
      const pending = await listApprovals('pending');
      setApprovals(pending);
    } catch {
      // Backend may be offline or not exposing host endpoint in chat-only mode
    }
  };

  useEffect(() => {
    refreshApprovals();
    const interval = setInterval(refreshApprovals, 5000);
    return () => clearInterval(interval);
  }, []);

  const handleApprove = async (approvalId: string, reason?: string) => {
    try {
      const req = await approveRequest(approvalId, reason);
      // Resume the corresponding task
      if (req.task_id) {
        await resumeTask(req.task_id, approvalId);
      }
      await refreshApprovals();
    } catch (err: any) {
      setGlobalError(`Approval error: ${err.message || String(err)}`);
      throw err;
    }
  };

  const handleDeny = async (approvalId: string, reason?: string) => {
    try {
      const req = await denyRequest(approvalId, reason);
      // Cancel the corresponding task if desired
      if (req.task_id) {
        await cancelTask(req.task_id, reason || 'Denied by user');
      }
      await refreshApprovals();
    } catch (err: any) {
      setGlobalError(`Denial error: ${err.message || String(err)}`);
      throw err;
    }
  };

  const handleSendMessage = async (text: string, file?: File | null) => {
    setGlobalError(null);

    const userMessageId = `user_${Date.now()}`;
    const userMsg: ChatMessage = {
      id: userMessageId,
      role: 'user',
      content: file ? `${text ? text + ' ' : ''}[Attached: ${file.name}]` : text,
      timestamp: new Date().toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' }),
    };

    const assistantMsgId = `assistant_${Date.now()}`;
    const initialAssistantMsg: ChatMessage = {
      id: assistantMsgId,
      role: 'assistant',
      content: '',
      trace: [],
      isStreaming: true,
      timestamp: new Date().toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' }),
    };

    const nextMessages = [...messages, userMsg, initialAssistantMsg];
    setMessages(nextMessages);
    setIsLoading(true);

    const historyTurns: HistoryTurn[] = messages.map((m) => ({
      role: m.role,
      content: m.content,
      category: m.category || null,
    }));

    await streamChatMessage(
      text,
      historyTurns,
      // On real-time progress event
      (progressEvent: TraceEvent) => {
        setMessages((prev) =>
          prev.map((m) =>
            m.id === assistantMsgId
              ? {
                  ...m,
                  trace: [...(m.trace || []), progressEvent],
                }
              : m
          )
        );
      },
      // On completion
      (response) => {
        setMessages((prev) =>
          prev.map((m) =>
            m.id === assistantMsgId
              ? {
                  ...m,
                  content: response.message,
                  category: response.category,
                  routingReason: response.routing_reason,
                  confidence: response.confidence,
                  evidence: response.evidence || [],
                  verification: response.verification || null,
                  knowledgeGap: response.knowledge_gap || null,
                  generatedFiles: response.metadata?.generated_files || [],
                  metadata: response.metadata || {},
                  trace: response.trace && response.trace.length > 0 ? response.trace : m.trace,
                  isStreaming: false,
                  isError: !response.success,
                }
              : m
          )
        );
        setIsLoading(false);
        refreshApprovals();
      },
      // On error
      (err) => {
        console.error('Streaming error:', err);
        setMessages((prev) =>
          prev.map((m) =>
            m.id === assistantMsgId
              ? {
                  ...m,
                  content: `Error: ${err.message || 'Failed to communicate with ARK backend.'}`,
                  isStreaming: false,
                  isError: true,
                }
              : m
          )
        );
        setGlobalError(err.message || 'ARK server communication error.');
        setIsLoading(false);
        refreshApprovals();
      },
      file
    );
  };

  const handleClear = () => {
    setMessages([]);
    setGlobalError(null);
  };

  return (
    <div className="ark-app-layout">
      <header className="ark-header">
        <div className="header-content">
          <div className="brand-group">
            <h1 className="brand-title">🧠 ARK</h1>
            <p className="brand-subtitle">Agentic Retrieval &amp; Knowledge Engine</p>
          </div>
          <div className="header-actions">
            {approvals.length > 0 && (
              <span className="pending-approvals-badge">
                ⚠️ {approvals.length} Approval{approvals.length > 1 ? 's' : ''} Pending
              </span>
            )}
            {messages.length > 0 && (
              <button type="button" className="clear-btn" onClick={handleClear}>
                🗑️ Clear Chat
              </button>
            )}
          </div>
        </div>
      </header>

      {globalError && (
        <div className="global-error-banner">
          <span>⚠️ {globalError}</span>
          <button type="button" onClick={() => setGlobalError(null)}>×</button>
        </div>
      )}

      {/* Pending Approvals Section */}
      {approvals.length > 0 && (
        <section className="approvals-container">
          <div className="approvals-header">
            <h3 className="approvals-section-title">Pending Human Consent Requests</h3>
          </div>
          <div className="approvals-list">
            {approvals.map((req) => (
              <ApprovalCard
                key={req.approval_id}
                approval={req}
                onApprove={handleApprove}
                onDeny={handleDeny}
              />
            ))}
          </div>
        </section>
      )}

      <main className="chat-main-area">
        <ChatWindow
          messages={messages}
          isLoading={isLoading}
          onSuggestionClick={(s) => handleSendMessage(s)}
        />
      </main>

      <footer className="chat-footer">
        <ChatInput onSendMessage={handleSendMessage} isLoading={isLoading} />
      </footer>
    </div>
  );
};

export default App;
