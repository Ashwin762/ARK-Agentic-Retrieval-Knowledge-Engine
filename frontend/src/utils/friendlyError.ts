/**
 * Phase 5 item 5: replaces raw/technical errors with plain messages.
 * No stack trace or raw exception text from here ever reaches the UI --
 * anything that looks like one falls through to a single generic line.
 */
export interface FriendlyError {
  message: string;
  canRetry: boolean;
  offerOllama?: boolean;
  offerReconnectGoogle?: boolean;
}

function looksLikeStackTrace(text: string): boolean {
  const lower = text.toLowerCase();
  return (
    lower.includes('traceback (most recent call last)') ||
    /\bfile ".*", line \d+/.test(lower) ||
    /at \S+ \(.*:\d+:\d+\)/.test(text)
  );
}

export function friendlyErrorMessage(raw: unknown): FriendlyError {
  const text = raw instanceof Error ? raw.message : String(raw ?? '');
  const lower = text.toLowerCase();

  if (lower.includes('429') || lower.includes('rate limit') || lower.includes('rate_limit')) {
    // ARK's own per-client limit (app/rate_limiter.py) is not the model's: switching to
    // a local model would not help, so it gets its own message and no Ollama hint.
    if (lower.includes('per client') || lower.includes('slow down')) {
      return {
        message: "That's a lot of requests in one minute. Wait a few seconds and try again.",
        canRetry: true,
      };
    }
    // nothing retries by itself, so the message says when to try, not that it is retrying
    const match = text.match(/(?:retry|try again)[^\d]{0,20}(\d+(?:\.\d+)?)\s*s(?:ec(?:ond)?s?)?\b/i);
    return {
      message: match ? `The model's rate limit was reached. Try again in ${Math.ceil(Number(match[1]))} s.`
        : "The model's rate limit was reached. Wait a few seconds and try again.",
      canRetry: true,
      offerOllama: true,
    };
  }

  if (
    lower.includes('failed to fetch') ||
    lower.includes('networkerror') ||
    lower.includes('net::err') ||
    lower.includes('offline')
  ) {
    return {
      message: "Can't reach ARK's server right now. Check your connection and try again.",
      canRetry: true,
    };
  }

  if (
    (lower.includes('microphone') || lower.includes('mic ') || lower.includes(' mic')) &&
    (lower.includes('permission') || lower.includes('notallowed') || lower.includes('denied'))
  ) {
    return {
      message: 'ARK needs microphone access for voice input. Check your browser or system permissions and try again.',
      canRetry: false,
    };
  }

  if (
    lower.includes('google') &&
    (lower.includes('token') || lower.includes('expired') || lower.includes('invalid_grant') || lower.includes('reconnect'))
  ) {
    return {
      message: 'Your Google connection has expired. Reconnect Google to keep using Calendar and Gmail.',
      canRetry: false,
      offerReconnectGoogle: true,
    };
  }

  if (!text.trim()) {
    return { message: "ARK didn't return a response. Try asking again.", canRetry: true };
  }

  if (looksLikeStackTrace(text)) {
    return { message: 'Something went wrong on ARK\'s end. Try again.', canRetry: true };
  }

  return { message: text, canRetry: true };
}

/**
 * The friendly message plus, when applicable, the one extra line Phase
 * 5 item 5 asks for: offering the local Ollama provider on a rate limit,
 * or pointing at Reconnect on an expired Google token. Kept separate
 * from friendlyErrorMessage() itself so callers that only need the
 * message (e.g. a short status line) aren't forced to carry this too.
 */
export function friendlyErrorMessageWithHint(raw: unknown): string {
  const friendly = friendlyErrorMessage(raw);
  if (friendly.offerOllama) {
    return `${friendly.message} If you have a local Ollama model configured, ARK can use it instead -- set ARK_MODEL_PROVIDER=ollama and restart.`;
  }
  if (friendly.offerReconnectGoogle) {
    return `${friendly.message} Open the Google card on Home and click Reconnect.`;
  }
  return friendly.message;
}
