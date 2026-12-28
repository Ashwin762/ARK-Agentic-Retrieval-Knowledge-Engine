import { ChatApiRequest, ChatApiResponse, HistoryTurn, TraceEvent } from '../types/chat';
import { ApprovalRequestInfo, PlanSelection } from '../types/approval';

import { browserApiBase } from './apiBase';

// P1.5: ?backend=http://127.0.0.1:<port> (loopback only) from the Electron
// window, else VITE_API_BASE_URL, else http://localhost:8000 -- see apiBase.ts.
const API_BASE_URL = browserApiBase();

export async function sendChatMessage(
  message: string,
  history: HistoryTurn[],
  file?: File | null
): Promise<ChatApiResponse> {
  if (file) {
    const formData = new FormData();
    formData.append('message', message);
    formData.append('conversation_history', JSON.stringify(history));
    formData.append('file', file);

    const response = await fetch(`${API_BASE_URL}/api/v1/chat/upload`, {
      method: 'POST',
      body: formData,
    });

    if (!response.ok) {
      const errData = await response.json().catch(() => ({}));
      throw new Error((typeof errData.detail === "string" ? errData.detail : "") || errData.error || errData.message || `HTTP ${response.status}: ${response.statusText}`);
    }

    return response.json();
  }

  const payload: ChatApiRequest = {
    message,
    conversation_history: history,
  };

  const response = await fetch(`${API_BASE_URL}/api/v1/chat`, {
    method: 'POST',
    headers: {
      'Content-Type': 'application/json',
    },
    body: JSON.stringify(payload),
  });

  if (!response.ok) {
    const errData = await response.json().catch(() => ({}));
    throw new Error((typeof errData.detail === "string" ? errData.detail : "") || errData.error || errData.message || `HTTP ${response.status}: ${response.statusText}`);
  }

  return response.json();
}

export async function streamChatMessage(
  message: string,
  history: HistoryTurn[],
  onProgress: (event: TraceEvent) => void,
  onComplete: (response: ChatApiResponse) => void,
  onError: (error: Error) => void,
  file?: File | null,
  onToken?: (delta: string) => void,
  signal?: AbortSignal
): Promise<void> {
  try {
    let response: Response;
    if (file) {
      // Demo review: an attached file streams its real stages too (reading, retrieval, answer, checks).
      const form = new FormData();
      form.append('message', message);
      form.append('conversation_history', JSON.stringify(history));
      form.append('file', file);
      response = await fetch(`${API_BASE_URL}/api/v1/chat/upload/stream`, { method: 'POST', body: form, signal });
    } else {
      const payload: ChatApiRequest = {
        message,
        conversation_history: history,
      };
      response = await fetch(`${API_BASE_URL}/api/v1/chat/stream`, {
        method: 'POST',
        headers: {
          'Content-Type': 'application/json',
        },
        body: JSON.stringify(payload),
        signal,
      });
    }

    if (!response.ok) {
      const errData = await response.json().catch(() => ({}));
      throw new Error((typeof errData.detail === "string" ? errData.detail : "") || errData.error || errData.message || `HTTP ${response.status}: ${response.statusText}`);
    }

    if (!response.body) {
      throw new Error('ReadableStream not supported or empty response body');
    }

    const reader = response.body.getReader();
    const decoder = new TextDecoder('utf-8');
    let buffer = '';

    while (true) {
      const { done, value } = await reader.read();
      if (done) break;

      buffer += decoder.decode(value, { stream: true });

      const frames = buffer.split(/\r?\n\r?\n/);
      buffer = frames.pop() || '';

      for (const frame of frames) {
        const trimmed = frame.trim();
        if (!trimmed || trimmed.startsWith(':')) continue;

        let eventType = 'message';
        let dataStr = '';

        const lines = trimmed.split(/\r?\n/);
        for (const line of lines) {
          if (line.startsWith('event:')) {
            eventType = line.slice(6).trim();
          } else if (line.startsWith('data:')) {
            dataStr = line.slice(5).trim();
          }
        }

        if (!dataStr) continue;

        try {
          const parsed = JSON.parse(dataStr);
          if (eventType === 'progress') {
            onProgress(parsed as TraceEvent);
          } else if (eventType === 'token') {
            if (onToken && typeof parsed.delta === 'string') onToken(parsed.delta);
          } else if (eventType === 'complete') {
            onComplete(parsed as ChatApiResponse);
          } else if (eventType === 'error') {
            onError(new Error(parsed.error || parsed.message || 'ARK execution failed.'));
          }
        } catch (jsonErr) {
          console.warn('Failed to parse SSE JSON data:', dataStr, jsonErr);
        }
      }
    }
  } catch (err: any) {
    if (err?.name === 'AbortError') return; // Stopped on purpose (kill switch) -- not a real error.
    onError(err instanceof Error ? err : new Error(String(err)));
  }
}

// =============================================================================
// Phase 0.8: Agent Approvals & Control Plane API
// =============================================================================

export async function listApprovals(
  status?: string,
  taskId?: string
): Promise<ApprovalRequestInfo[]> {
  const params = new URLSearchParams();
  if (status) params.append('status', status);
  if (taskId) params.append('task_id', taskId);

  const query = params.toString() ? `?${params.toString()}` : '';
  const response = await fetch(`${API_BASE_URL}/api/v1/agent/approvals${query}`);

  if (!response.ok) {
    const errData = await response.json().catch(() => ({}));
    throw new Error(errData.detail || errData.message || `HTTP ${response.status}`);
  }

  return response.json();
}

export async function getApproval(approvalId: string): Promise<ApprovalRequestInfo> {
  const response = await fetch(`${API_BASE_URL}/api/v1/agent/approvals/${approvalId}`);
  if (!response.ok) {
    const errData = await response.json().catch(() => ({}));
    throw new Error(errData.detail || errData.message || `HTTP ${response.status}`);
  }
  return response.json();
}

export async function approveRequest(
  approvalId: string,
  reason?: string
): Promise<ApprovalRequestInfo> {
  // S1: a click in this window approves through the Settings router's
  // window-only route (X-ARK-Settings header + this window's Origin), which
  // records it as an on-screen click. The agent API's approve endpoint needs
  // a click proof that only ARK's own overlay card has.
  const response = await fetch(`${API_BASE_URL}/api/v1/settings/approvals/${encodeURIComponent(approvalId)}/approve`, {
    method: 'POST',
    headers: {
      'Content-Type': 'application/json',
      'X-ARK-Settings': '1',
    },
    body: JSON.stringify({ reason }),
  });

  if (!response.ok) {
    const errData = await response.json().catch(() => ({}));
    throw new Error(errData.detail || errData.message || `HTTP ${response.status}`);
  }

  return response.json();
}

/** B1: approve only the ticked steps of a plan card (a click in this window).
 * Returns { approved, approval_id, task_id, changes, skipped, approval }: when
 * `approved` is false a prediction changed and `approval` is the new card. */
export async function approveSelection(
  approvalId: string,
  selection: PlanSelection,
  reason?: string
): Promise<any> {
  if (selection.anotherWay) return requestAnotherWay(approvalId);
  if (selection.branch) return chooseBranch(approvalId, selection);
  const response = await fetch(
    `${API_BASE_URL}/api/v1/settings/approvals/${encodeURIComponent(approvalId)}/approve-selection`,
    {
      method: 'POST',
      headers: { 'Content-Type': 'application/json', 'X-ARK-Settings': '1' },
      body: JSON.stringify({ selected: selection.selected, digest: selection.digest, reason }),
    }
  );
  if (!response.ok) {
    const errData = await response.json().catch(() => ({}));
    throw new Error(errData.detail || errData.message || `HTTP ${response.status}`);
  }
  return response.json();
}

/** B4: "Show me another way" on a folder-organising card (a click in this
 * window). Approves nothing: the server makes one organiser call and replaces
 * the card. Returns the approveSelection shape with approved = false and
 * `approval` = the new card (two ways side by side, or one card with a note). */
export async function requestAnotherWay(approvalId: string): Promise<any> {
  const response = await fetch(
    `${API_BASE_URL}/api/v1/settings/approvals/${encodeURIComponent(approvalId)}/another-way`,
    { method: 'POST', headers: { 'Content-Type': 'application/json', 'X-ARK-Settings': '1' }, body: '{}' }
  );
  if (!response.ok) {
    const errData = await response.json().catch(() => ({}));
    throw new Error(errData.detail || errData.message || `HTTP ${response.status}`);
  }
  return { ...(await response.json()), approved: false };
}

/** B4: "Choose A/B" on a branch card (a click in this window). The choice is
 * that branch's own plan approval, bound to its own digest; the other branch is
 * discarded. Returns the approveSelection shape. */
export async function chooseBranch(approvalId: string, selection: PlanSelection): Promise<any> {
  const response = await fetch(
    `${API_BASE_URL}/api/v1/settings/approvals/${encodeURIComponent(approvalId)}/choose-branch`,
    {
      method: 'POST',
      headers: { 'Content-Type': 'application/json', 'X-ARK-Settings': '1' },
      body: JSON.stringify({
        branch: selection.branch,
        digest: selection.digest,
        selected: selection.selected.length ? selection.selected : undefined,
      }),
    }
  );
  if (!response.ok) {
    const errData = await response.json().catch(() => ({}));
    throw new Error(errData.detail || errData.message || `HTTP ${response.status}`);
  }
  return response.json();
}

export async function denyRequest(
  approvalId: string,
  reason?: string
): Promise<ApprovalRequestInfo> {
  const response = await fetch(`${API_BASE_URL}/api/v1/agent/approvals/${approvalId}/deny`, {
    method: 'POST',
    headers: {
      'Content-Type': 'application/json',
    },
    body: JSON.stringify({ reason }),
  });

  if (!response.ok) {
    const errData = await response.json().catch(() => ({}));
    throw new Error(errData.detail || errData.message || `HTTP ${response.status}`);
  }

  return response.json();
}

export async function resumeTask(taskId: string, approvalId: string): Promise<any> {
  const response = await fetch(`${API_BASE_URL}/api/v1/agent/tasks/${taskId}/resume`, {
    method: 'POST',
    headers: {
      'Content-Type': 'application/json',
    },
    body: JSON.stringify({ approval_id: approvalId }),
  });

  if (!response.ok) {
    const errData = await response.json().catch(() => ({}));
    throw new Error(errData.detail || errData.message || `HTTP ${response.status}`);
  }

  return response.json();
}

export async function cancelTask(taskId: string, reason?: string): Promise<any> {
  const response = await fetch(`${API_BASE_URL}/api/v1/agent/tasks/${taskId}/cancel`, {
    method: 'POST',
    headers: {
      'Content-Type': 'application/json',
    },
    body: JSON.stringify({ reason }),
  });

  if (!response.ok) {
    const errData = await response.json().catch(() => ({}));
    throw new Error(errData.detail || errData.message || `HTTP ${response.status}`);
  }

  return response.json();
}

// =============================================================================
// Phase 5 item 4: kill switch.
// =============================================================================
export async function killSwitch(): Promise<{
  success: boolean;
  cancelled_tasks: string[];
  cancelled_approvals: string[];
  speech_stopped: boolean;
}> {
  const response = await fetch(`${API_BASE_URL}/api/v1/agent/kill-switch`, { method: 'POST' });
  if (!response.ok) {
    const errData = await response.json().catch(() => ({}));
    throw new Error(errData.detail || errData.message || `HTTP ${response.status}`);
  }
  return response.json();
}

// =============================================================================
// Phase 5 item 3: activity log.
// =============================================================================
export interface ActivityLogEntry {
  id: string;
  timestamp: number;
  tool_name: string;
  capability: string;
  risk_level: string;
  decision: string;
  human_decision: string | null;
  result_status: string;
  task_id: string | null;
}

export async function getActivityLog(filters: {
  toolName?: string;
  decision?: string;
  resultStatus?: string;
  limit?: number;
} = {}): Promise<ActivityLogEntry[]> {
  const params = new URLSearchParams();
  if (filters.toolName) params.append('tool_name', filters.toolName);
  if (filters.decision) params.append('decision', filters.decision);
  if (filters.resultStatus) params.append('result_status', filters.resultStatus);
  if (filters.limit) params.append('limit', String(filters.limit));
  const query = params.toString() ? `?${params.toString()}` : '';
  const response = await fetch(`${API_BASE_URL}/api/v1/agent/activity-log${query}`);
  if (!response.ok) return [];
  const data = await response.json();
  return data.entries || [];
}

export async function clearActivityLog(): Promise<{ success: boolean }> {
  const response = await fetch(`${API_BASE_URL}/api/v1/agent/activity-log/clear`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ confirm: true }),
  });
  if (!response.ok) {
    const errData = await response.json().catch(() => ({}));
    throw new Error(errData.detail || errData.message || `HTTP ${response.status}`);
  }
  return response.json();
}

// =============================================================================
// Phase 5 item 2: Settings screen (human-only).
// =============================================================================
export interface SettingsFlagInfo {
  description: string;
  active: boolean;
  saved: boolean;
  restart_required: boolean;
}

export async function getSettingsFlags(): Promise<Record<string, SettingsFlagInfo>> {
  const response = await fetch(`${API_BASE_URL}/api/v1/settings/flags`);
  if (!response.ok) return {};
  const data = await response.json();
  return data.flags || {};
}

export async function saveSettingsFlags(
  flags: Record<string, boolean>
): Promise<{ success: boolean; message?: string; error?: string; restart_required?: boolean }> {
  const response = await fetch(`${API_BASE_URL}/api/v1/settings/flags`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ flags, confirm: true }),
  });
  return response.json();
}

export async function getSettingsAllowlists(): Promise<Record<string, unknown>> {
  const response = await fetch(`${API_BASE_URL}/api/v1/settings/allowlists`);
  if (!response.ok) return {};
  const data = await response.json();
  return data.allowlists || {};
}

/**
 * Asks the backend's live-tool-registry-based router which flow should
 * handle a chat message: "agent" (the Agent Runtime task flow) or "chat"
 * (the existing orchestrator chat flow). Replaces the old hardcoded
 * AGENT_TOOL_TRIGGER_WORDS keyword list -- see app.intent_router's own
 * docstring for the real routing/attachment-preservation reasoning.
 *
 * Never throws on a routing failure -- falls back to "chat" locally too
 * (on top of the backend's own fail-safe-to-chat behavior), so a network
 * hiccup degrades to the old chat experience rather than blocking the
 * whole send.
 */
export async function routeIntent(message: string, hasAttachment: boolean): Promise<'agent' | 'chat'> {
  try {
    const response = await fetch(`${API_BASE_URL}/api/v1/agent/route-intent`, {
      method: 'POST',
      headers: {
        'Content-Type': 'application/json',
      },
      body: JSON.stringify({ message, has_attachment: hasAttachment }),
    });
    if (!response.ok) return 'chat';
    const data = await response.json();
    return data.route === 'agent' ? 'agent' : 'chat';
  } catch {
    return 'chat';
  }
}

export async function createAgentTask(goal: string): Promise<any> {
  const response = await fetch(`${API_BASE_URL}/api/v1/agent/tasks`, {
    method: 'POST',
    headers: {
      'Content-Type': 'application/json',
    },
    body: JSON.stringify({ goal }),
  });

  if (!response.ok) {
    const errData = await response.json().catch(() => ({}));
    throw new Error(errData.detail || errData.message || `HTTP ${response.status}`);
  }

  return response.json();
}

/**
 * Subscribes to GET /api/v1/agent/events/stream for one task's real,
 * live SSE events (the backlog first, then genuinely new events as they
 * arrive -- e.g. after an inline Approve/Deny click resumes the task).
 * Returns an unsubscribe function.
 */
// =============================================================================
// Jarvis mode (voice UI): bridges to the two additive backend endpoints in
// api/main.py (app.voice_web_bridge). Neither call can approve anything --
// a transcript is just handed back as text for the normal send flow.
// =============================================================================

/** Sends a recorded voice clip to the backend's existing Groq Whisper
 * transcription path. Never throws on a bad clip -- returns
 * {success:false, error} instead, matching the backend's own contract. */
export async function transcribeAudio(blob: Blob): Promise<{ success: boolean; text?: string; error?: string }> {
  const formData = new FormData();
  const ext = blob.type.includes('webm') ? 'webm' : blob.type.includes('wav') ? 'wav' : 'webm';
  formData.append('file', blob, `voice_command.${ext}`);

  const response = await fetch(`${API_BASE_URL}/api/v1/voice/transcribe`, {
    method: 'POST',
    body: formData,
  });

  if (!response.ok) {
    const errData = await response.json().catch(() => ({}));
    return { success: false, error: errData.detail || errData.error || `HTTP ${response.status}` };
  }
  return response.json();
}

/** Speaks text aloud via the backend's existing local SAPI TTS. The
 * request resolves only once the utterance finishes -- deliberate, see
 * app.voice_web_bridge.speak_text's docstring. Never throws. */
export async function speakText(text: string): Promise<void> {
  try {
    await fetch(`${API_BASE_URL}/api/v1/voice/speak`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ text }),
    });
  } catch {
    // TTS is a nice-to-have for the demo, never worth surfacing as an error.
  }
}

/** Manual barge-in: interrupts any in-progress speakText() call. Called
 * right before a new push-to-talk/wake-word capture starts. Never
 * throws -- see app.voice_web_bridge.stop_speaking's docstring. */
export async function stopSpeaking(): Promise<void> {
  try {
    await fetch(`${API_BASE_URL}/api/v1/voice/stop-speaking`, { method: 'POST' });
  } catch {
    // Best-effort -- worst case the current utterance just finishes normally.
  }
}

export interface AgentStatusInfo {
  status: string;
  is_running: boolean;
  model_provider: string;
  permission_mode: string;
  sandbox_dir: string;
}

/** Reads the Agent Host's status chips data. Falls back to safe
 * placeholder values on any failure -- status chips are informational,
 * never worth blocking or erroring the rest of the UI over. */
export async function getAgentStatus(): Promise<AgentStatusInfo> {
  try {
    const response = await fetch(`${API_BASE_URL}/api/v1/agent/status`);
    if (!response.ok) throw new Error(`HTTP ${response.status}`);
    return response.json();
  } catch {
    return { status: 'unreachable', is_running: false, model_provider: 'unknown', permission_mode: 'local', sandbox_dir: 'unknown' };
  }
}

// =============================================================================
// Phase 4: Google Calendar + Gmail connection management (read-only).
// These three calls only ever manage the OAuth connection itself --
// the real calendar_today/calendar_upcoming/gmail_unread_summary data
// reads still go through the normal agent task + approval flow, never
// through these endpoints.
// =============================================================================
export interface GoogleStatus {
  allowed: boolean;
  connected: boolean;
  email: string | null;
}

export async function getGoogleStatus(): Promise<GoogleStatus> {
  try {
    const response = await fetch(`${API_BASE_URL}/api/v1/google/status`);
    if (!response.ok) throw new Error(`HTTP ${response.status}`);
    return response.json();
  } catch {
    return { allowed: false, connected: false, email: null };
  }
}

export async function connectGoogle(): Promise<{ success: boolean; email?: string; error?: string }> {
  const response = await fetch(`${API_BASE_URL}/api/v1/google/connect`, { method: 'POST' });
  return response.json();
}

export async function disconnectGoogle(): Promise<{ success: boolean; error?: string }> {
  const response = await fetch(`${API_BASE_URL}/api/v1/google/disconnect`, { method: 'POST' });
  return response.json();
}

export interface DueReminder {
  id: string;
  text: string;
  fire_at: string;
  status: string;
}

/** Polled by DueRemindersToast -- reminders whose fire_at has passed and that haven't been acknowledged yet. */
export async function getDueReminders(): Promise<DueReminder[]> {
  try {
    const response = await fetch(`${API_BASE_URL}/api/v1/agent/reminders/due`);
    if (!response.ok) return [];
    return response.json();
  } catch {
    return [];
  }
}

// P2: while the tray assistant holds the alert lease it is the only one
// that toasts, speaks and acknowledges reminders (app/alert_owner.py).
export async function getReminderAlertOwner(): Promise<string | null> {
  try {
    const response = await fetch(`${API_BASE_URL}/api/v1/agent/reminders/owner`);
    if (!response.ok) return null;
    const body = await response.json();
    return typeof body.owner === 'string' ? body.owner : null;
  } catch {
    return null;
  }
}

export async function acknowledgeReminder(reminderId: string): Promise<void> {
  try {
    await fetch(`${API_BASE_URL}/api/v1/agent/reminders/${encodeURIComponent(reminderId)}/acknowledge`, {
      method: 'POST',
    });
  } catch {
    // Best-effort -- a failed acknowledge just means this reminder may show again next poll, not a crash.
  }
}

export function streamAgentEvents(
  taskId: string,
  onEvent: (event: Record<string, any>) => void,
  onDone: () => void,
  onError: (error: Error) => void
): () => void {
  const controller = new AbortController();

  (async () => {
    try {
      const response = await fetch(
        `${API_BASE_URL}/api/v1/agent/events/stream?task_id=${encodeURIComponent(taskId)}`,
        { signal: controller.signal }
      );

      if (!response.ok) {
        throw new Error(`HTTP ${response.status}: ${response.statusText}`);
      }
      if (!response.body) {
        throw new Error('ReadableStream not supported or empty response body');
      }

      const reader = response.body.getReader();
      const decoder = new TextDecoder('utf-8');
      let buffer = '';

      while (true) {
        const { done, value } = await reader.read();
        if (done) break;

        buffer += decoder.decode(value, { stream: true });
        const frames = buffer.split(/\r?\n\r?\n/);
        buffer = frames.pop() || '';

        for (const frame of frames) {
          const trimmed = frame.trim();
          if (!trimmed || trimmed.startsWith(':')) continue;

          let dataStr = '';
          for (const line of trimmed.split(/\r?\n/)) {
            if (line.startsWith('data:')) dataStr = line.slice(5).trim();
          }
          if (!dataStr) continue;

          try {
            onEvent(JSON.parse(dataStr));
          } catch (jsonErr) {
            console.warn('Failed to parse agent event JSON:', dataStr, jsonErr);
          }
        }
      }

      onDone();
    } catch (err: any) {
      if (err?.name !== 'AbortError') {
        onError(err instanceof Error ? err : new Error(String(err)));
      }
    }
  })();

  return () => controller.abort();
}

// Demo automation: the cards automations have prepared and that wait for the user.
export interface WaitingAutomationCard { id: string; name: string; task_id: string; reason: string; status: string; files: number }
export async function getWaitingAutomationCards(): Promise<WaitingAutomationCard[]> {
  const response = await fetch(`${API_BASE_URL}/api/v1/agent/automations/waiting`);
  if (!response.ok) throw new Error(`HTTP ${response.status}`);
  return (await response.json()).waiting || [];
}
export async function getAgentTask(taskId: string): Promise<any> {
  const response = await fetch(`${API_BASE_URL}/api/v1/agent/tasks/${encodeURIComponent(taskId)}`);
  if (!response.ok) throw new Error(`HTTP ${response.status}`);
  return response.json();
}

export interface RunProgress { step?: number; total?: number; action?: string }

// Which step of an approved plan is running now (display only).
export async function getRunProgress(taskId: string): Promise<RunProgress> {
  try {
    const r = await fetch(`${API_BASE_URL}/api/v1/agent/tasks/${encodeURIComponent(taskId)}/progress`);
    return r.ok ? await r.json() : {};
  } catch {
    return {};
  }
}

export function progressLine(p: RunProgress): string | null {
  if (!p.step || !p.total) return null;
  const action = (p.action || '').trim();
  return `Step ${Math.min(p.step, p.total)} of ${p.total}${action ? ' -- ' + action : ''}`;
}

// The same check the server's draft endpoint makes first (app.automations.looks_like_automation).
export function looksLikeAutomation(text: string): boolean {
  return /^(?:whenever|when a|when an|when new|each time|every time|every|each|at \d)|\bautomatic(?:ally)?\b/i.test((text || '').trim());
}

// ── Live panel and Research with ARK (display and Stop/Pause only) ─────────
export interface LiveStep { text: string; at: number }
export interface LiveShow { source: number; kind: 'file' | 'web'; title: string; where?: string; at: number }
export interface LiveRecord {
  request?: string;
  kind?: 'research' | 'plan';
  action?: string;
  done?: LiveStep[];
  show?: LiveShow[];
  counts?: Record<string, number>;
  elapsed?: number;
  finished?: boolean;
  paused?: boolean;
  stopping?: boolean;
  status?: string | null;
  progress?: RunProgress;
}

export async function getTaskLive(taskId: string): Promise<LiveRecord> {
  try {
    const r = await fetch(`${API_BASE_URL}/api/v1/agent/tasks/${encodeURIComponent(taskId)}/live`);
    return r.ok ? await r.json() : {};
  } catch {
    return {};
  }
}

export async function controlTask(taskId: string, action: 'pause' | 'continue' | 'stop'): Promise<boolean> {
  try {
    const r = await fetch(`${API_BASE_URL}/api/v1/agent/tasks/${encodeURIComponent(taskId)}/control`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ action }),
    });
    return r.ok;
  } catch {
    return false;
  }
}

export interface ResearchSource {
  n: number;
  kind: 'file' | 'web';
  name?: string;
  path?: string;
  where?: string;
  unit?: string;
  num?: number;
  ext?: string;
  title?: string;
  site?: string;
  url?: string;
  date?: string;
  excerpt?: string;
}
export interface ResearchBriefing {
  question: string;
  short_answer: string;
  explanation: string[];
  key_points: { text: string; cites: number[] }[];
  disagreements: { text: string; cites: number[] }[];
  not_found: string[];
  evidence: 'strong' | 'moderate' | 'weak';
  evidence_note: string;
  coverage: string;
  web_note: string;
  notes: string[];
  removed?: Record<string, number>;
  seconds?: number;
}
export interface ResearchResult {
  taskId: string;
  briefing: ResearchBriefing;
  sources: ResearchSource[];
  webUsed: boolean;
}

/** Where ARK's own viewer opens a cited source (a PDF jumps to the cited page). */
export function sourceViewerUrl(taskId: string, s: ResearchSource): string {
  if (s.kind === 'web') return s.url || '';
  const base = `${API_BASE_URL}/api/v1/agent/research/${encodeURIComponent(taskId)}/source/${s.n}`;
  return s.ext === '.pdf' && s.unit === 'page' && s.num ? `${base}#page=${s.num}` : base;
}
