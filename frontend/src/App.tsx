import React, { useEffect, useRef, useState } from 'react';
import { ChatMessage, HistoryTurn, TraceEvent, EvidenceItem } from './types/chat';
import { ChatWindow } from './components/ChatWindow';
import { ChatInput } from './components/ChatInput';
import { JarvisBar } from './components/JarvisBar';
import { StatusChips } from './components/StatusChips';
import { PromptChips } from './components/PromptChips';
import { HomePanel } from './components/HomePanel';
import { VoiceOrb } from './components/VoiceOrb';
import { ActivityEntry } from './components/RecentActivityCard';
import { DueRemindersToast } from './components/DueRemindersToast';
import { useJarvisVoice } from './hooks/useJarvisVoice';
import { useTodaysPlan } from './hooks/useTodaysPlan';
import {
  streamChatMessage,
  createAgentTask,
  routeIntent,
  streamAgentEvents,
  getApproval,
  approveRequest,
  approveSelection,
  denyRequest,
  resumeTask,
  cancelTask,
  killSwitch,
  stopSpeaking,
} from './services/api';
import { translateAgentEvent } from './utils/translateAgentEvent';
import { PlanSelection } from './types/approval';
import { mapAgentResultToEvidence } from './utils/mapAgentResultToEvidence';
import { AppSettingsWindow } from './components/settings/AppSettingsWindow';
import { FirstRunWizard } from './components/settings/FirstRunWizard';
import { AppSettings, getAppSettings } from './services/settingsApi';
import { ActivityLogPanel } from './components/ActivityLogPanel';
import { KillSwitchButton } from './components/KillSwitchButton';
import { OnboardingModal } from './components/OnboardingModal';
import { PendingApprovalsPanel } from './components/PendingApprovalsPanel';
import { friendlyErrorMessage, friendlyErrorMessageWithHint } from './utils/friendlyError';

const ONBOARDING_SEEN_KEY = 'ark_onboarding_seen_v1';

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
    content: friendlyErrorMessageWithHint(task.error || task.result?.failure_reason || ''),
    isError: true,
    confidence: null,
    evidence: [],
  };
}

export const App: React.FC = () => {
  const [messages, setMessages] = useState<ChatMessage[]>([]);
  const [isLoading, setIsLoading] = useState(false);
  const [globalError, setGlobalError] = useState<string | null>(null);
  const [voiceMuted, setVoiceMuted] = useState(false);
  const [showHome, setShowHome] = useState(true);
  const todaysPlan = useTodaysPlan();

  // Present only inside the Electron desktop shell (undefined in the plain
  // browser at :5173) -- see electron/preload.js. Purely a window resize;
  // no agent/tool/approval behavior depends on this.
  const electronBridge = typeof window !== 'undefined' ? (window as any).ark : undefined;
  const [electronExpanded, setElectronExpanded] = useState(false);

  // messageId -> unsubscribe function for that message's live event stream.
  const activeStreamsRef = useRef<Record<string, () => void>>({});

  // Phase 5 item 4 (kill switch): one AbortController per in-flight
  // /api/v1/chat/stream call, keyed by its assistant message id, so the
  // kill switch can actually interrupt the fetch stream client-side
  // (not just stop listening to it).
  const chatAbortControllersRef = useRef<Record<string, AbortController>>({});

  // Phase 5 item 5 (error UX retry): the original request behind each
  // assistant message id, so a "Retry" click can resend exactly what
  // was asked the first time.
  const originalRequestRef = useRef<Record<string, { text: string; file: File | null }>>({});

  // P2: "#settings" opens the Settings window (tray -> Settings).
  const [showSettings, setShowSettings] = useState(() => typeof window !== 'undefined' && window.location.hash === '#settings');
  // P2 first-run wizard: shown until the user finishes it (or on "#setup").
  const [wizard, setWizard] = useState<AppSettings | null>(null);
  useEffect(() => {
    getAppSettings()
      .then((s) => {
        if (!s.first_run_complete || window.location.hash === '#setup') setWizard(s);
      })
      .catch(() => {
        /* settings API unavailable (older backend / not loopback): no wizard */
      });
  }, []);
  const [showActivityLog, setShowActivityLog] = useState(false);
  const [showOnboarding, setShowOnboarding] = useState(() => {
    try {
      return window.localStorage.getItem(ONBOARDING_SEEN_KEY) !== '1';
    } catch {
      return false;
    }
  });

  const dismissOnboarding = () => {
    setShowOnboarding(false);
    try {
      window.localStorage.setItem(ONBOARDING_SEEN_KEY, '1');
    } catch {
      /* no-op: a private window or blocked storage just means this shows again next time */
    }
  };

  const handleRetryMessage = (messageId: string) => {
    const original = originalRequestRef.current[messageId];
    if (!original) return;
    handleSendMessage(original.text, original.file);
  };

  const handleKillSwitch = async () => {
    // 1. Interrupt every in-flight chat stream fetch, and every agent
    // task's SSE poll, client-side.
    Object.values(chatAbortControllersRef.current).forEach((c) => c.abort());
    chatAbortControllersRef.current = {};
    Object.values(activeStreamsRef.current).forEach((unsubscribe) => unsubscribe());
    activeStreamsRef.current = {};

    // 2. Backend: cancel every active task, cancel every pending
    // approval, stop local speech.
    try {
      await killSwitch();
    } catch (e) {
      console.warn('Kill switch backend call failed:', e);
    }

    // 3. Redundant client-side speech stop (in case the backend call
    // above failed) and stop listening (wake word + any in-progress
    // push-to-talk recording).
    try {
      await stopSpeaking();
    } catch {
      /* no-op */
    }
    jarvisVoice.setWakeWordEnabled(false);
    jarvisVoice.stopPushToTalk();

    // 4. Mark every still-in-flight message as terminal and stopped, so
    // nothing shows a stale "thinking"/approval/streaming state.
    setMessages((prev) =>
      prev.map((m) =>
        m.role === 'assistant' && (m.isStreaming || (m.agentTask && !m.agentTask.isTerminal))
          ? {
              ...m,
              content: m.content || 'Stopped.',
              isStreaming: false,
              agentTask: m.agentTask ? { ...m.agentTask, isTerminal: true, pendingApproval: null } : m.agentTask,
            }
          : m
      )
    );
    setIsLoading(false);
  };

  // Jarvis mode: assistant message ids that originated from a voice
  // command (mic button or wake word), so the reply can be spoken back
  // and an approval prompt can be announced -- typed messages are never
  // added here, so they never trigger speech. Separate "already spoken"
  // sets stop a reply or approval notice from being spoken more than
  // once as messages/polling re-render.
  const voiceOriginMessageIdsRef = useRef<Set<string>>(new Set());
  const spokenApprovalForMessageIdsRef = useRef<Set<string>>(new Set());
  const spokenFinalForMessageIdsRef = useRef<Set<string>>(new Set());

  const handleTranscript = (text: string) => {
    const messageId = handleSendMessage(text, null, { isVoice: true });
    return messageId;
  };

  const jarvisVoice = useJarvisVoice({ onTranscript: handleTranscript, muted: voiceMuted });

  useEffect(() => {
    jarvisVoice.setThinking(isLoading);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [isLoading]);

  // Speaks "I need your approval on screen." once per voice-started task
  // that reaches an approval card, and speaks the final reply once per
  // voice-started task that settles. Approval itself is NEVER touched
  // here -- this effect only reads message state and calls speak(); the
  // click in ApprovalCard remains the only way anything gets approved
  // (see handleInlineApprove/handleInlineDeny below, both unchanged).
  useEffect(() => {
    for (const m of messages) {
      if (!voiceOriginMessageIdsRef.current.has(m.id)) continue;

      if (
        m.agentTask?.pendingApproval &&
        !spokenApprovalForMessageIdsRef.current.has(m.id)
      ) {
        spokenApprovalForMessageIdsRef.current.add(m.id);
        jarvisVoice.speak("I need your approval on screen.");
        continue;
      }

      if (
        !m.isStreaming &&
        m.content &&
        !m.agentTask?.pendingApproval &&
        !spokenFinalForMessageIdsRef.current.has(m.id)
      ) {
        spokenFinalForMessageIdsRef.current.add(m.id);
        jarvisVoice.speak(m.content);
      }
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [messages]);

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
          setGlobalError(friendlyErrorMessage(err.message || err).message);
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

  const handleInlineApprove = async (
    messageId: string,
    approvalId: string,
    reason?: string,
    selection?: PlanSelection
  ) => {
    if (selection) {
      // B1: some plan steps unticked; resume on the new card if it was approved,
      // otherwise show the new card (a prediction changed) and wait.
      const out = await approveSelection(approvalId, selection, reason);
      if (out.approved) {
        applyAgentOutcome(messageId, await resumeTask(out.task_id, out.approval_id));
      } else {
        applyAgentOutcome(messageId, {
          status: 'waiting_for_approval',
          task_id: out.task_id,
          pending_approval_id: out.approval_id,
        });
      }
      return;
    }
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
    const abortController = new AbortController();
    chatAbortControllersRef.current[assistantMsgId] = abortController;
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
        // Streamed sentence-by-sentence speech only ever covers text
        // already seen via "token" events -- flush whatever's left
        // (e.g. a final sentence with no closing punctuation, or the
        // whole reply if a non-streaming category like image_analysis
        // never emitted any token events at all) against the complete
        // event's own authoritative text, then mark this message as
        // already spoken so the separate "speak the final answer once
        // done" effect below never speaks it a second time.
        if (voiceOriginMessageIdsRef.current.has(assistantMsgId)) {
          jarvisVoice.finishStreamingSpeech(assistantMsgId, response.message || '');
          spokenFinalForMessageIdsRef.current.add(assistantMsgId);
        }
        // An empty reply from a theoretically "successful" call is still
        // something the user should see as a problem, not silence --
        // same friendly "didn't return a response" message as a real
        // empty-LLM-response error (Phase 5 item 5).
        const isEmptyReply = response.success && !(response.message || '').trim();
        setMessages((prev) =>
          prev.map((m) =>
            m.id === assistantMsgId
              ? {
                  ...m,
                  content: isEmptyReply ? friendlyErrorMessage('').message : response.message,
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
                  isError: !response.success || isEmptyReply,
                }
              : m
          )
        );
        setIsLoading(false);
      },
      (err) => {
        console.error('Streaming error:', err);
        const friendlyMessage = friendlyErrorMessageWithHint(err.message || 'Failed to communicate with ARK backend.');
        setMessages((prev) =>
          prev.map((m) =>
            m.id === assistantMsgId
              ? {
                  ...m,
                  content: friendlyMessage,
                  isStreaming: false,
                  isError: true,
                }
              : m
          )
        );
        setIsLoading(false);
      },
      file,
      (delta: string) => {
        setMessages((prev) =>
          prev.map((m) => {
            if (m.id !== assistantMsgId) return m;
            const newContent = (m.content || '') + delta;
            if (voiceOriginMessageIdsRef.current.has(assistantMsgId)) {
              jarvisVoice.speakStreamingDelta(assistantMsgId, newContent);
            }
            return { ...m, content: newContent };
          })
        );
      },
      abortController.signal
    );
    delete chatAbortControllersRef.current[assistantMsgId];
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

  const handleSendMessage = (text: string, file?: File | null, opts: { isVoice?: boolean } = {}): string => {
    setGlobalError(null);
    setShowHome(false);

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

    if (opts.isVoice) {
      voiceOriginMessageIdsRef.current.add(assistantMsgId);
    }

    originalRequestRef.current[assistantMsgId] = { text, file: file || null };

    const historyTurns: HistoryTurn[] = messages.map((m) => ({
      role: m.role,
      content: m.content,
      category: m.category || null,
    }));

    setMessages((prev) => [...prev, userMsg, initialAssistantMsg]);
    setIsLoading(true);

    runSendFlow(text, file, assistantMsgId, historyTurns);
    return assistantMsgId;
  };

  const runSendFlow = async (
    text: string,
    file: File | null | undefined,
    assistantMsgId: string,
    historyTurns: HistoryTurn[]
  ) => {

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

  // Last 5 real agent-tool-shaped assistant messages this session, newest
  // first -- no fetch, no fabrication, straight from existing message
  // state. A pending approval is called out by name; otherwise the
  // reply's own text (truncated) stands in for "what happened".
  const recentActivity: ActivityEntry[] = messages
    .filter((m) => m.role === 'assistant' && m.agentTask)
    .slice(-5)
    .reverse()
    .map((m) => ({
      id: m.id,
      label: m.agentTask?.pendingApproval
        ? `Approval requested: ${m.agentTask.pendingApproval.tool_name}`
        : (m.content ? m.content.slice(0, 60) : m.agentTask?.statusLine || 'Task'),
      timestamp: m.timestamp,
    }));

  return (
    <div className="ark-app-layout">
      <header className="ark-header">
        <div className="header-content">
          <div className="brand-group">
            {!showHome && <VoiceOrb state={jarvisVoice.voiceState} label="" />}
            <div>
              <h1 className="brand-title">🧠 ARK</h1>
              <p className="brand-subtitle">Agentic Retrieval &amp; Knowledge Engine</p>
            </div>
          </div>
          <div className="header-actions">
            <StatusChips voiceOn={!voiceMuted} />
            {electronBridge && (
              <button
                type="button"
                className="home-btn"
                onClick={() => {
                  if (electronExpanded) {
                    electronBridge.collapse();
                  } else {
                    electronBridge.expand();
                  }
                  setElectronExpanded(!electronExpanded);
                }}
              >
                {electronExpanded ? '⤓ Compact' : '⤢ Expand'}
              </button>
            )}
            {!showHome && (
              <button type="button" className="home-btn" onClick={() => setShowHome(true)}>
                🏠 Home
              </button>
            )}
            {messages.length > 0 && (
              <button type="button" className="clear-btn" onClick={handleClear}>
                🗑️ Clear Chat
              </button>
            )}
            <button type="button" className="home-btn" onClick={() => setShowActivityLog(true)}>
              📋 Activity
            </button>
            <button type="button" className="home-btn" onClick={() => setShowSettings(true)}>
              ⚙ Settings
            </button>
            <KillSwitchButton onActivate={handleKillSwitch} />
          </div>
        </div>
      </header>

      {showSettings && <AppSettingsWindow onClose={() => setShowSettings(false)} />}
      {wizard && <FirstRunWizard initial={wizard} onDone={() => setWizard(null)} />}
      {showActivityLog && <ActivityLogPanel onClose={() => setShowActivityLog(false)} />}
      {showOnboarding && !wizard && <OnboardingModal onDismiss={dismissOnboarding} />}

      <PendingApprovalsPanel
        excludeIds={messages
          .map((m) => m.agentTask?.pendingApproval?.approval_id)
          .filter((id): id is string => Boolean(id))}
      />

      {globalError && (
        <div className="global-error-banner">
          <span>⚠️ {globalError}</span>
          <button type="button" onClick={() => setGlobalError(null)}>×</button>
        </div>
      )}

      <DueRemindersToast />

      <main className="chat-main-area">
        {showHome ? (
          <HomePanel
            key="home"
            voiceState={jarvisVoice.voiceState}
            voiceOn={!voiceMuted}
            planItems={todaysPlan.items}
            onAddPlanItem={todaysPlan.addItem}
            onTogglePlanItem={todaysPlan.toggleItem}
            onDeletePlanItem={todaysPlan.deleteItem}
            onBriefMe={(message) => handleSendMessage(message, null, { isVoice: true })}
            onPromptPick={(p) => handleSendMessage(p)}
            onGoogleAsk={(message) => handleSendMessage(message)}
            recentActivity={recentActivity}
            disabled={isLoading}
          />
        ) : (
          <ChatWindow
            key="conversation"
            messages={messages}
            isLoading={isLoading}
            onSuggestionClick={(s) => handleSendMessage(s)}
            onApproveInline={handleInlineApprove}
            onDenyInline={handleInlineDeny}
            onRetry={handleRetryMessage}
          />
        )}
      </main>

      <footer className="chat-footer">
        {/* Home screen already has its own "Quick actions" card with the
            same chips -- skip the duplicate row there to save vertical
            space (matters most at 1366x768); still shown once the
            conversation view takes over. */}
        {!showHome && <PromptChips onPick={(p) => handleSendMessage(p)} disabled={isLoading} />}
        <JarvisBar
          voiceState={jarvisVoice.voiceState}
          isRecording={jarvisVoice.isRecording}
          micError={jarvisVoice.micError}
          wakeWordEnabled={jarvisVoice.wakeWordEnabled}
          wakeWordSupported={jarvisVoice.wakeWordSupported}
          isElectronVoice={jarvisVoice.isElectronVoice}
          muted={voiceMuted}
          onMicDown={jarvisVoice.startPushToTalk}
          onMicUp={jarvisVoice.stopPushToTalk}
          onWakeWordToggle={jarvisVoice.setWakeWordEnabled}
          onMuteToggle={() => setVoiceMuted((prev) => !prev)}
        />
        <ChatInput onSendMessage={handleSendMessage} isLoading={isLoading} />
      </footer>
    </div>
  );
};

export default App;
