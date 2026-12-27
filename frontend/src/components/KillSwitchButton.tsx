import React, { useState } from 'react';

interface KillSwitchButtonProps {
  onActivate: () => Promise<void>;
}

/**
 * Phase 5 item 4: the one visible "Stop everything" control. Purely
 * presentational -- all the actual cancelling/denying/speech-stopping/
 * listening-stopping happens in onActivate (see App.tsx's
 * handleKillSwitch), which this just triggers and shows a brief
 * confirmation for.
 */
export const KillSwitchButton: React.FC<KillSwitchButtonProps> = ({ onActivate }) => {
  const [status, setStatus] = useState<'idle' | 'stopping' | 'stopped'>('idle');

  const handleClick = async () => {
    setStatus('stopping');
    try {
      await onActivate();
    } finally {
      setStatus('stopped');
      setTimeout(() => setStatus('idle'), 2000);
    }
  };

  return (
    <button
      type="button"
      className="kill-switch-btn"
      onClick={handleClick}
      disabled={status === 'stopping'}
      title="Cancel the running task, drop pending approvals, and stop speech and listening."
    >
      {status === 'stopped' ? 'Stopped.' : status === 'stopping' ? 'Stopping...' : '⏹ Stop everything'}
    </button>
  );
};
