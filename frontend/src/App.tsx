import React, { useEffect, useRef, useState } from 'react';
import { ChatMessage, HistoryTurn, TraceEvent } from './types/chat';
import { ChatWindow } from './components/ChatWindow';
import { ChatInput } from './components/ChatInput';
import {
  streamChatMessage,
  createAgentTask,
  streamAgentEvents,
  getApproval,
  approveRequest,
  denyRequest,
  resumeTask,
  cancelTask,
} from './services/api';
import { translateAgentEvent } from './utils/translateAgentEvent';

// Small, boring keyword check -- not a classifier. If the goal mentions
// anything one of ARK's real tools works with, try the real Agent
// Runtime first; otherwise go straight to the existing orchestrator
// chat path. The user just types naturally either way.
const AGENT_TOOL_TRIGGER_WORDS = [
  'sandbox', 'file', 'files', 'folder', 'directory',
  'write', 'delete', 'remove',
  'python', 'script', 'code',
  'document', 'documents', 'watched',
  'discover', 'find',
];

function looksLikeAgentToolRequest(text: string): boolean {
  const lower = text.toLowerCase();
  return AGENT_TOOL_TRIGGER_WORDS.some((w) => lower.includes(w));
}

function formatAgentTaskOutput(output: any, finalAnswerFallback?: string | null): string {
  if (output == null) return finalAnswerFallback || 'Done.';
  if (typeof output === 'string') return output;
  if (typeof output === 'object') {
    if (typeof output.answer === 'string') {
      return output.chosen_file ? `${output.answer}\n\n(from: ${output.chosen_file})` : output.answer;
    }
    try {
      return JSON.stringify(output, null, 2);
    } catch {
      return String(output);
    }
  }
  return String(output);
}

/** Turns a terminal (or human-denied) task response into message content. */
function settleAgentTask(task: any, opts: { viaHumanDeny?: boolean } = {}): { content: string; isError: boolean } {
  if (opts.viaHumanDeny) {
    return { content: 'Denied -- I stopped before doing that.', isError: false };
  }
  if (task.status === 'stopped' && typeof task.error === 'string' && task.error.includes('blocked by policy (DENY)')) {
    return { content: `Not allowed: ${task.error}`, isError: false };
  }
  if (task.status === 'completed') {
    const observations = task.result?.observations || [];
    const lastOutput = observations.length > 0 ? observations[observations.length - 1].output : null;
    return { content: formatAgentTaskOutput(lastOutput, task.result?.final_answer), isError: false };
  }
  return {
    content: `Something went wrong: ${task.error || task.result?.failure_reason || 'The task did not complete.'}`,
    isError: true,
  };
}

export const App: React.FC = () => {
  const [messages, setMessages] = useState<ChatMessage[]>([]);
  const [isLoading, setIsLoading] = useState(false);
  const [globalError, setGlobalError] = useState<string | null>(null);

  // messageId -> unsubscribe function for that message's live event stream.
  const activeStreamsRef = useRef<Record<string, () => void>>({});

  useEffect(() => {
    return () => {
      Object.values(activeStreamsRef.current).forEach((unsubscribe) => unsubscribe());
    };
  }, []);

  const stopStreamFor = (messageId: string) => {
    const unsubscribe = activeStreamsRef.current[messageId];
    if (unsubscribe) {
      unsubscribe();
      delete activeStreamsRef.current[messageId];
    }
  };

  /** Applies a task snapshot (from submit/resume/cancel) to its message: either
   * renders the inline approval request, or settles the message as done. */
  const applyAgentOutcome = (messageId: string, task: any, opts: { viaHumanDeny?: boolean } = {}) => {
    if (!opts.viaHumanDeny && task.status === 'waiting_for_approval') {
      getApproval(task.pending_approval_id)
        .then((approval) => {
          setMessages((prev) =>
            prev.map((m) =>
              m.id === messageId
                ? {
                    ...m,
                    agentTask: {
                      taskId: task.task_id,
                      statusLine: m.agentTask?.statusLine || 'This needs your permission -- see below.',
                      isTerminal: false,
                      pendingApproval: approval,
                    },
                  }
                : m
            )
          );
        })
        .catch((err: any) => {
          setGlobalError(`Could not load the approval details: ${err.message || String(err)}`);
        });
      return;
    }

    const { content, isError } = settleAgentTask(task, opts);
    setMessages((prev) =>
      prev.map((m) =>
        m.id === messageId
          ? {
              ...m,
              content,
              isError,
              isStreaming: false,
              agentTask: m.agentTask
                ? { ...m.agentTask, isTerminal: true, pendingApproval: null }
                : { taskId: task.task_id, statusLine: '', isTerminal: true, pendingApproval: null },
            }
          : m
      )
    );
    stopStreamFor(messageId);
    setIsLoading(false);
  };

  const startAgentEventStream = (taskId: string, messageId: string) => {
    const unsubscribe = streamAgentEvents(
      taskId,
      (evt) => {
        const line = translateAgentEvent(evt);
        if (!line) return;
        setMessages((prev) =>
          prev.map((m) =>
            m.id === messageId && m.agentTask && !m.agentTask.isTerminal
              ? { ...m, agentTask: { ...m.agentTask, statusLine: line } }
              : m
          )
        );
      },
      () => {
        /* stream ended (task reached a terminal state, or hit the server's time ceiling) */
      },
      (err) => {
        console.warn('Agent event stream error:', err);
      }
    );
    activeStreamsRef.current[messageId] = unsubscribe;
  };

  const handleInlineApprove = async (messageId: string, approvalId: string, reason?: string) => {
    const approveResp = await approveRequest(approvalId, reason);
    const resumed = await resumeTask(approveResp.task_id, approvalId);
    applyAgentOutcome(messageId, resumed);
  };

  const handleInlineDeny = async (messageId: string, approvalId: string, reason?: string) => {
    const denyResp = await denyRequest(approvalId, reason);
    const cancelled = await cancelTask(denyResp.task_id, reason || 'Denied by user');
    applyAgentOutcome(messageId, cancelled, { viaHumanDeny: true });
  };

  const runOrchestratorChat = async (
    text: string,
    assistantMsgId: string,
    historyTurns: HistoryTurn[],
    file?: File | null
  ) => {
    await streamChatMessage(
      text,
      historyTurns,
      (progressEvent: TraceEvent) => {
        setMessages((prev) =>
          prev.map((m) =>
            m.id === assistantMsgId ? { ...m, trace: [...(m.trace || []), progressEvent] } : m
          )
        );
      },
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
      },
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
      },
      file
    );
  };

  const handleAgentToolFlow = async (goal: string, messageId: string, historyTurns: HistoryTurn[]) => {
    let task: any;
    try {
      task = await createAgentTask(goal);
    } catch {
      // Agent Runtime unreachable or rejected the request outright --
      // the old chat path can still try to answer.
      await runOrchestratorChat(goal, messageId, historyTurns);
      return;
    }

    const needsApproval = task.status === 'waiting_for_approval';
    const policyDenied =
      task.status === 'stopped' &&
      typeof task.error === 'string' &&
      task.error.includes('blocked by policy (DENY)');
    const toolWasUsed = (task.result?.tool_calls_count ?? 0) > 0;

    if (!needsApproval && !policyDenied && !toolWasUsed) {
      // Nothing tool-shaped here -- the richer orchestrator chat path
      // (general_chat/document_qa/web_search) is the better fit.
      await runOrchestratorChat(goal, messageId, historyTurns);
      return;
    }

    startAgentEventStream(task.task_id, messageId);
    applyAgentOutcome(messageId, task);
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

    const historyTurns: HistoryTurn[] = messages.map((m) => ({
      role: m.role,
      content: m.content,
      category: m.category || null,
    }));

    setMessages([...messages, userMsg, initialAssistantMsg]);
    setIsLoading(true);

    if (!file && looksLikeAgentToolRequest(text)) {
      setMessages((prev) =>
        prev.map((m) =>
          m.id === assistantMsgId
            ? { ...m, agentTask: { taskId: '', statusLine: 'Thinking about what you need...', isTerminal: false } }
            : m
        )
      );
      try {
        await handleAgentToolFlow(text, assistantMsgId, historyTurns);
      } finally {
        setIsLoading(false);
      }
      return;
    }

    await runOrchestratorChat(text, assistantMsgId, historyTurns, file);
  };

  const handleClear = () => {
    Object.values(activeStreamsRef.current).forEach((unsubscribe) => unsubscribe());
    activeStreamsRef.current = {};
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

      <main className="chat-main-area">
        <ChatWindow
          messages={messages}
          isLoading={isLoading}
          onSuggestionClick={(s) => handleSendMessage(s)}
          onApproveInline={handleInlineApprove}
          onDenyInline={handleInlineDeny}
        />
      </main>

      <footer className="chat-footer">
        <ChatInput onSendMessage={handleSendMessage} isLoading={isLoading} />
      </footer>
    </div>
  );
};

export default App;
