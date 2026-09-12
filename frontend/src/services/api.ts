import { ChatApiRequest, ChatApiResponse, HistoryTurn, TraceEvent } from '../types/chat';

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
