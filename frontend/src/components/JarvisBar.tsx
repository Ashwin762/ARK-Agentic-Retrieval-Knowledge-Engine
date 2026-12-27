import React from 'react';
import { VoiceOrb } from './VoiceOrb';
import { VoiceState } from '../hooks/useJarvisVoice';

interface JarvisBarProps {
  voiceState: VoiceState;
  isRecording: boolean;
  micError: string | null;
  wakeWordEnabled: boolean;
  wakeWordSupported: boolean;
  isElectronVoice: boolean;
  muted: boolean;
  onMicDown: () => void;
  onMicUp: () => void;
  onWakeWordToggle: (enabled: boolean) => void;
  onMuteToggle: () => void;
  liveTranscriptPreview?: string | null;
}

/** Mic button + wake-word toggle + mute toggle + the animated orb, all
 * living in one bar above the chat input. Graceful failure throughout:
 * any mic/voice problem shows micError as a one-line message here and
 * nowhere else disables -- typing keeps working regardless. */
export const JarvisBar: React.FC<JarvisBarProps> = ({
  voiceState,
  isRecording,
  micError,
  wakeWordEnabled,
  wakeWordSupported,
  isElectronVoice,
  muted,
  onMicDown,
  onMicUp,
  onWakeWordToggle,
  onMuteToggle,
}) => {
  return (
    <div className="jarvis-bar">
      <VoiceOrb state={voiceState} />

      <div className="jarvis-controls">
        <button
          type="button"
          className={`jarvis-mic-btn ${isRecording ? 'jarvis-mic-btn--active' : ''}`}
          onMouseDown={onMicDown}
          onMouseUp={onMicUp}
          onMouseLeave={() => isRecording && onMicUp()}
          onTouchStart={onMicDown}
          onTouchEnd={onMicUp}
          title="Hold to talk (push-to-talk)"
        >
          {isRecording ? '🔴' : '🎤'}
        </button>

        <label
          className={`jarvis-toggle ${!wakeWordSupported ? 'jarvis-toggle--disabled' : ''}`}
          title={isElectronVoice ? 'Turn this on/off from the ARK tray icon' : undefined}
        >
          <input
            type="checkbox"
            checked={wakeWordEnabled}
            disabled={!wakeWordSupported || isElectronVoice}
            onChange={(e) => onWakeWordToggle(e.target.checked)}
          />
          <span>Say "Hey ARK"{isElectronVoice ? ' (tray)' : ''}</span>
        </label>

        <button
          type="button"
          className="jarvis-mute-btn"
          onClick={onMuteToggle}
          title={muted ? 'Unmute spoken replies' : 'Mute spoken replies'}
        >
          {muted ? '🔇' : '🔊'}
        </button>
      </div>

      {micError && <div className="jarvis-mic-error">⚠️ {micError}</div>}
      {!wakeWordSupported && (
        <div className="jarvis-mic-hint">Wake-word listening needs Chrome or Edge -- push-to-talk always works here.</div>
      )}
    </div>
  );
};
