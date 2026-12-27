import { useCallback, useEffect, useRef, useState } from 'react';
import { transcribeAudio, speakText, stopSpeaking } from '../services/api';

export type VoiceState = 'idle' | 'listening' | 'transcribing' | 'thinking' | 'speaking';

// Push-to-talk is hard-capped so it can never become an open mic, same
// bounded-capture principle as the existing backend's
// app.voice_capture.MAX_COMMAND_SECONDS (7s) -- a little more generous
// here since a typed-equivalent voice command in a browser demo may run
// a bit longer, but still a hard ceiling, never "until released" alone
// if the user forgets to release it.
const MAX_RECORDING_MS = 15000;

// Web-console wake phrase: "Hey ARK" -- deliberately NOT the backend CLI's
// pretrained openWakeWord "Hey Jarvis" model (app/voice_wake.py, untouched
// by this file or anything else in this repo). The browser's own
// SpeechRecognition has no concept of a custom wake model -- it just
// transcribes whatever it hears -- so this matches tolerantly against the
// real mis-transcriptions "Hey ARK" produces in practice (confirmed
// phonetically plausible: ARK said quickly is often heard as "arc", "art",
// spelled out as "are k", or with the leading "he" dropped as "a ark").
const WAKE_PHRASE_VARIANTS = ['hey ark', 'hey arc', 'hey art', 'hey are k', 'a ark'];

// Matches a sentence-ending run of .!? followed by whitespace or the end
// of the string -- used to find COMPLETE sentences in streamed text so
// speech only ever plays a finished sentence, never a mid-word fragment.
const SENTENCE_BOUNDARY_RE = /[.!?]+(?:\s+|$)/g;

/**
 * Looks for any wake-phrase variant inside a (lowercased) transcript and
 * returns what follows it in the SAME utterance, if anything. Punctuation
 * is stripped first so "hey ark," matches the same as "hey ark".
 */
function matchWakePhrase(rawTranscript: string): { matched: boolean; remainder: string } {
  const normalized = rawTranscript
    .toLowerCase()
    .replace(/[.,!?;:]/g, '')
    .replace(/\s+/g, ' ')
    .trim();

  for (const variant of WAKE_PHRASE_VARIANTS) {
    const idx = normalized.indexOf(variant);
    if (idx !== -1) {
      const remainder = normalized.slice(idx + variant.length).trim();
      return { matched: true, remainder };
    }
  }
  return { matched: false, remainder: '' };
}

interface UseJarvisVoiceOptions {
  /** Called with the final transcript once a command clip is
   * transcribed. The caller decides what happens next (the normal
   * handleSendMessage flow) -- this hook never touches chat state. */
  onTranscript: (text: string) => void;
  muted: boolean;
}

interface UseJarvisVoiceResult {
  voiceState: VoiceState;
  setThinking: (thinking: boolean) => void;
  micError: string | null;
  wakeWordEnabled: boolean;
  wakeWordSupported: boolean;
  setWakeWordEnabled: (enabled: boolean) => void;
  startPushToTalk: () => void;
  stopPushToTalk: () => void;
  isRecording: boolean;
  speak: (text: string) => Promise<void>;
  /** True only inside the Electron shell -- the command bar's wake-word
   * checkbox should show as read-only (tray-controlled) in this case. */
  isElectronVoice: boolean;
  /** Feeds the LATEST full text of a still-streaming reply (keyed by
   * messageId) -- speaks each newly-COMPLETED sentence, one at a time,
   * via the same speak()/barge-in as everything else. Safe to call on
   * every token; a sentence already spoken is never repeated. */
  speakStreamingDelta: (messageId: string, fullTextSoFar: string) => void;
  /** Call once when a streamed reply finishes -- speaks any trailing
   * remainder that never ended in sentence punctuation, and marks
   * `messageId` fully spoken (own bookkeeping only; callers that also
   * de-dupe a separate "speak the final answer" effect should still add
   * their own id to their own already-spoken set). */
  finishStreamingSpeech: (messageId: string, fullText: string) => void;
}

function getSpeechRecognitionCtor(): any {
  if (typeof window === 'undefined') return null;
  return (window as any).SpeechRecognition || (window as any).webkitSpeechRecognition || null;
}

/** True only inside the Electron shell (preload.js's contextBridge --
 * undefined in the plain browser, so every branch below is a no-op
 * there). Wake-word listening in Electron runs via app.voice_wake_service
 * (Python, sounddevice) in the main process, never this file's own
 * SpeechRecognition-based listener -- see that effect's own guard below. */
function getArkElectronBridge(): any {
  if (typeof window === 'undefined') return null;
  return (window as any).ark?.isElectron ? (window as any).ark : null;
}

export function useJarvisVoice({ onTranscript, muted }: UseJarvisVoiceOptions): UseJarvisVoiceResult {
  const [voiceState, setVoiceState] = useState<VoiceState>('idle');
  const [micError, setMicError] = useState<string | null>(null);
  const [wakeWordEnabled, setWakeWordEnabledState] = useState(false);
  const [isRecording, setIsRecording] = useState(false);

  const arkElectron = getArkElectronBridge();
  const wakeWordSupported = !!arkElectron || !!getSpeechRecognitionCtor();

  const mediaRecorderRef = useRef<MediaRecorder | null>(null);
  const chunksRef = useRef<Blob[]>([]);
  const stopTimerRef = useRef<number | null>(null);
  const recognitionRef = useRef<any>(null);
  const streamRef = useRef<MediaStream | null>(null);

  // Sentence-by-sentence streaming speech (see speakStreamingDelta/
  // finishStreamingSpeech below). speechGenerationRef is bumped at every
  // real barge-in trigger point (push-to-talk start, Electron wake-word
  // capture start) -- enqueueSentenceSpeech captures the generation at
  // enqueue time and skips a stale sentence rather than speak over a
  // reply the user already interrupted.
  const speechGenerationRef = useRef(0);
  const speechQueueRef = useRef<Promise<void>>(Promise.resolve());
  const spokenCharsRef = useRef<Record<string, number>>({});

  const clearStopTimer = () => {
    if (stopTimerRef.current !== null) {
      window.clearTimeout(stopTimerRef.current);
      stopTimerRef.current = null;
    }
  };

  const stopPushToTalk = useCallback(() => {
    clearStopTimer();
    const recorder = mediaRecorderRef.current;
    if (recorder && recorder.state !== 'inactive') {
      recorder.stop();
    }
  }, []);

  const startPushToTalk = useCallback(async () => {
    if (isRecording) return;
    setMicError(null);
    // Manual barge-in: if ARK is still speaking a previous reply, cut it
    // off immediately rather than let it talk over the next command.
    // Best-effort/fire-and-forget -- never blocks starting the mic. Also
    // drops any still-queued streaming-speech sentences from that reply
    // (see speechGenerationRef's own comment above).
    speechGenerationRef.current += 1;
    stopSpeaking();
    try {
      const stream = await navigator.mediaDevices.getUserMedia({ audio: true });
      streamRef.current = stream;
      const recorder = new MediaRecorder(stream);
      chunksRef.current = [];

      recorder.ondataavailable = (e: BlobEvent) => {
        if (e.data && e.data.size > 0) chunksRef.current.push(e.data);
      };

      recorder.onstop = async () => {
        setIsRecording(false);
        stream.getTracks().forEach((t) => t.stop());
        streamRef.current = null;

        if (chunksRef.current.length === 0) {
          setVoiceState('idle');
          return;
        }

        const blob = new Blob(chunksRef.current, { type: recorder.mimeType || 'audio/webm' });
        setVoiceState('transcribing');
        try {
          const result = await transcribeAudio(blob);
          if (result.success && result.text && result.text.trim()) {
            onTranscript(result.text.trim());
          } else {
            setMicError(result.error || "Didn't catch a clear command -- please try again or type instead.");
            setVoiceState('idle');
          }
        } catch (err: any) {
          setMicError(err?.message || 'Voice transcription failed -- please try again or type instead.');
          setVoiceState('idle');
        }
      };

      mediaRecorderRef.current = recorder;
      recorder.start();
      setIsRecording(true);
      setVoiceState('listening');
      stopTimerRef.current = window.setTimeout(() => stopPushToTalk(), MAX_RECORDING_MS);
    } catch (err: any) {
      setMicError('Microphone unavailable -- voice input is off, typing still works.');
      setVoiceState('idle');
      setIsRecording(false);
    }
  }, [isRecording, onTranscript, stopPushToTalk]);

  // Wake-word layer: the browser's own continuous speech recognition
  // listens for "Hey ARK" (tolerant match, see matchWakePhrase) as a
  // convenience trigger. Two cases, both from the SAME utterance's own
  // transcript:
  //   - Words follow the wake phrase in the same utterance ("Hey ARK,
  //     what is ARK's architecture?") -- that remainder IS the command,
  //     used directly, no re-recording.
  //   - Nothing follows ("Hey ARK" alone) -- falls through to the SAME
  //     startPushToTalk() capture-and-transcribe path the mic button
  //     uses, so the command still goes through the real backend Whisper
  //     call (app.audio_mode.transcribe_audio, reused unmodified).
  useEffect(() => {
    if (arkElectron) return; // Electron's own wake-word listener (below) owns this instead
    const Ctor = getSpeechRecognitionCtor();
    if (!wakeWordEnabled || !Ctor) {
      if (recognitionRef.current) {
        try { recognitionRef.current.stop(); } catch { /* already stopped */ }
        recognitionRef.current = null;
      }
      return;
    }

    const recognition = new Ctor();
    recognition.continuous = true;
    recognition.interimResults = true;
    recognition.lang = 'en-US';

    recognition.onresult = (event: any) => {
      for (let i = event.resultIndex; i < event.results.length; i++) {
        const result = event.results[i];
        const transcript: string = result[0].transcript;
        const { matched, remainder } = matchWakePhrase(transcript);
        if (!matched) continue;
        // Wait for a final result before acting, UNLESS there's already
        // a non-empty remainder in an interim result -- that case is
        // low-risk to act on early (a command is already present) and
        // keeps latency down; a bare wake phrase with no remainder yet
        // is worth waiting on in case more words are still coming in.
        if (!result.isFinal && !remainder) continue;

        try { recognition.stop(); } catch { /* ignore */ }
        if (remainder) {
          onTranscript(remainder);
        } else {
          startPushToTalk();
        }
        return;
      }
    };

    recognition.onerror = (event: any) => {
      if (event.error === 'not-allowed' || event.error === 'service-not-allowed') {
        setMicError('Microphone permission denied -- wake-word listening is off, typing still works.');
        setWakeWordEnabledState(false);
      }
      // Any other error (e.g. transient 'no-speech') is swallowed --
      // onend below restarts listening while the toggle stays on.
    };

    recognition.onend = () => {
      // Browsers end a continuous session after a while on their own --
      // restart automatically as long as the toggle is still on, so
      // "always listening for the wake word" actually holds.
      if (wakeWordEnabled && recognitionRef.current === recognition) {
        try { recognition.start(); } catch { /* already starting */ }
      }
    };

    recognitionRef.current = recognition;
    try {
      recognition.start();
    } catch {
      setMicError('Could not start wake-word listening -- use the mic button or type instead.');
      setWakeWordEnabledState(false);
    }

    return () => {
      try { recognition.stop(); } catch { /* ignore */ }
      if (recognitionRef.current === recognition) recognitionRef.current = null;
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [wakeWordEnabled]);

  // Electron wake-word layer: app.voice_wake_service (Python, sounddevice)
  // runs in the main process and is turned on/off from the TRAY, not
  // here -- this effect only ever listens for its events, it never
  // starts/stops the child process itself. On "transcript", the text is
  // already fully captured+transcribed by the Python side, so it goes
  // straight to onTranscript (no second browser-side capture).
  useEffect(() => {
    if (!arkElectron) return;
    arkElectron.getWakeWordStatus().then((running: boolean) => setWakeWordEnabledState(running)).catch(() => {});
    const unsubscribe = arkElectron.onVoiceEvent((payload: any) => {
      if (payload.event === 'state') {
        if (payload.state === 'capturing') {
          // Barge-in: a fresh wake-word capture is starting -- drop any
          // still-queued streaming-speech sentences from the PREVIOUS
          // reply (the backend's own stop-speaking call, fired by
          // main.js at this same transition, cuts off whatever is
          // CURRENTLY playing; this stops the queue from continuing
          // into the next queued sentence once that cut-off utterance
          // resolves).
          speechGenerationRef.current += 1;
        }
        setVoiceState(payload.state === 'capturing' || payload.state === 'transcribing' ? 'transcribing' : payload.state);
      } else if (payload.event === 'transcript' && typeof payload.text === 'string' && payload.text.trim()) {
        setVoiceState('thinking');
        onTranscript(payload.text.trim());
      } else if (payload.event === 'error') {
        setMicError(payload.message || 'Wake-word listening hit an error.');
        setVoiceState('idle');
      } else if (payload.event === 'service_toggled') {
        setWakeWordEnabledState(Boolean(payload.running));
      }
    });
    return unsubscribe;
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [arkElectron]);

  // Electron hold-to-talk: each hotkey press toggles the SAME
  // startPushToTalk/stopPushToTalk this file already exposes for the
  // mouse-held mic button -- see main.js's registerPttHotkey for why a
  // true press/release binding isn't possible via globalShortcut.
  useEffect(() => {
    if (!arkElectron) return;
    const unsubscribe = arkElectron.onPttToggle(() => {
      if (isRecording) {
        stopPushToTalk();
      } else {
        startPushToTalk();
      }
    });
    return unsubscribe;
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [arkElectron, isRecording]);

  const setWakeWordEnabled = useCallback((enabled: boolean) => {
    if (arkElectron) {
      setMicError('Wake-word listening is turned on/off from the tray icon in the desktop app.');
      return;
    }
    if (enabled && !wakeWordSupported) {
      setMicError("This browser doesn't support wake-word listening -- use the mic button instead.");
      return;
    }
    setMicError(null);
    setWakeWordEnabledState(enabled);
  }, [wakeWordSupported, arkElectron]);

  const setThinking = useCallback((thinking: boolean) => {
    setVoiceState((prev) => {
      if (thinking) return 'thinking';
      return prev === 'thinking' ? 'idle' : prev;
    });
  }, []);

  const speak = useCallback(async (text: string) => {
    if (muted || !text || !text.trim()) return;
    setVoiceState('speaking');
    try {
      await speakText(text);
    } finally {
      setVoiceState('idle');
    }
  }, [muted]);

  // Serial queue: sentences are always spoken one at a time, in order,
  // via the SAME speak() (and therefore the same barge-in/mute/voice-
  // state behavior) as a single full-reply utterance. A sentence
  // enqueued before a barge-in is silently dropped once its turn comes,
  // rather than played after the interruption.
  const enqueueSentenceSpeech = useCallback((text: string) => {
    const myGeneration = speechGenerationRef.current;
    speechQueueRef.current = speechQueueRef.current
      .then(() => {
        if (speechGenerationRef.current !== myGeneration) return;
        return speak(text);
      })
      .catch(() => {});
  }, [speak]);

  const speakStreamingDelta = useCallback((messageId: string, fullTextSoFar: string) => {
    const spokenUpTo = spokenCharsRef.current[messageId] || 0;
    const unspoken = fullTextSoFar.slice(spokenUpTo);
    const matches = Array.from(unspoken.matchAll(SENTENCE_BOUNDARY_RE));
    let consumed = 0;
    for (const m of matches) {
      const end = (m.index ?? 0) + m[0].length;
      const sentence = unspoken.slice(consumed, end).trim();
      if (sentence) enqueueSentenceSpeech(sentence);
      consumed = end;
    }
    if (consumed > 0) {
      spokenCharsRef.current[messageId] = spokenUpTo + consumed;
    }
  }, [enqueueSentenceSpeech]);

  const finishStreamingSpeech = useCallback((messageId: string, fullText: string) => {
    const spokenUpTo = spokenCharsRef.current[messageId] || 0;
    const remainder = fullText.slice(spokenUpTo).trim();
    if (remainder) enqueueSentenceSpeech(remainder);
    spokenCharsRef.current[messageId] = fullText.length;
  }, [enqueueSentenceSpeech]);

  useEffect(() => {
    return () => {
      clearStopTimer();
      if (streamRef.current) streamRef.current.getTracks().forEach((t) => t.stop());
      if (recognitionRef.current) {
        try { recognitionRef.current.stop(); } catch { /* ignore */ }
      }
    };
  }, []);

  return {
    voiceState,
    setThinking,
    micError,
    wakeWordEnabled,
    wakeWordSupported,
    setWakeWordEnabled,
    startPushToTalk,
    stopPushToTalk,
    isRecording,
    speak,
    isElectronVoice: !!arkElectron,
    speakStreamingDelta,
    finishStreamingSpeech,
  };
}
