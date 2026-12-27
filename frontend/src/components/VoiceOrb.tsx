import React from 'react';
import { VoiceState } from '../hooks/useJarvisVoice';

interface VoiceOrbProps {
  state: VoiceState;
  label?: string;
}

const STATE_LABELS: Record<VoiceState, string> = {
  idle: 'Idle',
  listening: 'Listening',
  transcribing: 'Transcribing',
  thinking: 'Thinking',
  speaking: 'Speaking',
};

/** Centered animated orb -- pure CSS (no canvas, no animation library).
 * Each state maps to a distinct CSS class driving color/pulse/speed via
 * index.css's .voice-orb rules. */
export const VoiceOrb: React.FC<VoiceOrbProps> = ({ state, label }) => {
  return (
    <div className="voice-orb-wrapper" role="status" aria-live="polite">
      <div className={`voice-orb voice-orb--${state}`}>
        <div className="voice-orb-core" />
        <div className="voice-orb-ring voice-orb-ring--1" />
        <div className="voice-orb-ring voice-orb-ring--2" />
      </div>
      <div className="voice-orb-label">{label || STATE_LABELS[state]}</div>
    </div>
  );
};
