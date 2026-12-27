import React, { useEffect, useState } from 'react';
import { getAgentStatus } from '../services/api';

interface StatusChipsProps {
  voiceOn: boolean;
}

/** Small header chips: model provider, whether voice is on, permission
 * mode. Informational only -- a failed status fetch shows "unknown"
 * rather than breaking anything else on the page. */
export const StatusChips: React.FC<StatusChipsProps> = ({ voiceOn }) => {
  const [provider, setProvider] = useState('…');
  const [permissionMode, setPermissionMode] = useState('…');

  useEffect(() => {
    let cancelled = false;
    getAgentStatus().then((info) => {
      if (cancelled) return;
      setProvider(info.model_provider);
      setPermissionMode(info.permission_mode);
    });
    return () => { cancelled = true; };
  }, []);

  return (
    <div className="status-chips">
      <span className="status-chip" title="Active LLM provider">⚙️ {provider}</span>
      <span className={`status-chip ${voiceOn ? 'status-chip--on' : 'status-chip--off'}`} title="Jarvis voice mode">
        {voiceOn ? '🎙️ Voice on' : '🎙️ Voice off'}
      </span>
      <span className="status-chip" title="Permission mode">🔒 {permissionMode}</span>
    </div>
  );
};
