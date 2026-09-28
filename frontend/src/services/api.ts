import { ChatApiRequest, ChatApiResponse, HistoryTurn, TraceEvent } from '../types/chat';
import { ApprovalRequestInfo } from '../types/approval';

const API_BASE_URL = (import.meta as any).env?.VITE_API_BASE_URL || 'http://localhost:8000';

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
      throw new Error(errData.error || errData.message || `HTTP ${response.status}: ${response.statusText}`);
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
    throw new Error(errData.error || errData.message || `HTTP ${response.status}: ${response.statusText}`);
  }

  return response.json();
}

export async function streamChatMessage(
  message: string,
  history: HistoryTurn[],
  onProgress: (event: TraceEvent) => void,
  onComplete: (response: ChatApiResponse) => void,
  onError: (error: Error) => void,
  file?: File | null
): Promise<void> {
  try {
    if (file) {
      const resp = await sendChatMessage(message, history, file);
      if (resp.trace && resp.trace.length > 0) {
        resp.trace.forEach((t) => onProgress(t));
      }
      onComplete(resp);
      return;
    }

    const payload: ChatApiRequest = {
      message,
      conversation_history: history,
    };

    const response = await fetch(`${API_BASE_URL}/api/v1/chat/stream`, {
      method: 'POST',
      headers: {
        'Content-Type': 'application/json',
      },
      body: JSON.stringify(payload),
    });

    if (!response.ok) {
      const errData = await response.json().catch(() => ({}));
      throw new Error(errData.error || errData.message || `HTTP ${response.status}: ${response.statusText}`);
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
  const response = await fetch(`${API_BASE_URL}/api/v1/agent/approvals/${approvalId}/approve`, {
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
