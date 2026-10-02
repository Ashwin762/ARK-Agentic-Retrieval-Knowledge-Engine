import React, { useEffect, useRef, useState } from 'react';
import { ChatMessage, HistoryTurn, TraceEvent, EvidenceItem } from './types/chat';
import { ChatWindow } from './components/ChatWindow';
import { ChatInput } from './components/ChatInput';
import {
  streamChatMessage,
  createAgentTask,
  routeIntent,
  streamAgentEvents,
  getApproval,
  approveRequest,
  denyRequest,
  resumeTask,
  cancelTask,
} from './services/api';
import { translateAgentEvent } from './utils/translateAgentEvent';
import { mapAgentResultToEvidence } from './utils/mapAgentResultToEvidence';

/**
 * Picks which observation to render: the LAST one that came from a
 * REAL tool call (tool_name set), skipping any trailing no-tool
 * reasoning/narration observation that follows it. Mirrors the
 * backend's own app.agent_runtime._derive_final_answer() selection
 * rule exactly (that function is the authoritative fix and is
 * deterministically tested there; this is the matching client-side
 * pick so the live-rendered message agrees with it) -- real bug this
 * fixes: a plan's second, no-tool step pre-announcing failure ran
 * (and was shown) even after the plan's first step, a real
 * launch_application call, had already succeeded.
 */
function pickResultObservation(observations: any[]): any | null {
  if (!observations || observations.length === 0) return null;
  const toolObservations = observations.filter((o) => o && o.tool_name);
  return toolObservations.length > 0 ? toolObservations[toolObservations.length - 1] : observations[observations.length - 1];
}

function formatAgentTaskOutput(output: any, finalAnswerFallback?: string | null): string {
  if (output == null) return finalAnswerFallback || 'Done.';
  if (typeof output === 'string') return output;
  if (typeof output === 'object') {
    // 'message' is the plain-language convention a tool opts into when
    // its raw structured fields (PIDs, paths, ...) aren't fit to show a
    // user directly -- checked before 'answer' (the older, still-used
    // convention for document/audio Q&A tools) so a tool can provide
    // either without the two ever conflicting.
    if (typeof output.message === 'string' && output.message.trim()) {
      return output.message;
    }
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
function settleAgentTask(
  task: any,
  opts: { viaHumanDeny?: boolean } = {}
): { content: string; isError: boolean; confidence: number | null; evidence: EvidenceItem[] } {
  if (opts.viaHumanDeny) {
    return { content: 'Denied -- I stopped before doing that.', isError: false, confidence: null, evidence: [] };
  }
  if (task.status === 'stopped' && typeof task.error === 'string' && task.error.includes('blocked by policy (DENY)')) {
    return { content: `Not allowed: ${task.error}`, isError: false, confidence: null, evidence: [] };
  }
  if (task.status === 'completed') {
    const observations = task.result?.observations || [];
    const resultObservation = pickResultObservation(observations);
    const output = resultObservation?.output ?? null;
    // Reuses the SAME orchestrator-path rendering (VerificationPanel/
    // EvidencePanel in MessageBubble.tsx) -- no new UI. Only populated
    // when the tool's own real output actually carries these fields
    // (search_web, ask_document, discover_and_answer); a tool like
    // launch_application that carries neither yields {confidence: null,
    // evidence: []}, which those components already render as nothing.
    const { confidence, evidence } = mapAgentResultToEvidence(output);
    return { content: formatAgentTaskOutput(output, task.result?.final_answer), isError: false, confidence, evidence };
  }
  return {
    content: `Something went wrong: ${task.error || task.result?.failure_reason || 'The task did not complete.'}`,
    isError: true,
    confidence: null,
    evidence: [],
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

    const { content, isError, confidence, evidence } = settleAgentTask(task, opts);
    setMessages((prev) =>
      prev.map((m) =>
        m.id === messageId
          ? {
              ...m,
              content,
              isError,
              confidence,
              evidence,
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

    // Backend, live-tool-registry-based decision -- see app.intent_router.
    // Preserves the old behavior for attachments exactly: has_attachment
    // deterministically routes to "chat" there, no LLM call spent on it.
    const route = await routeIntent(text, !!file);

    if (route === 'agent') {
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
