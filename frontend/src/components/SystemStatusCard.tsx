import React, { useEffect, useState } from 'react';
import { getAgentStatus } from '../services/api';

interface SystemStatusCardProps {
  voiceOn: boolean;
}

/** Real status only, from GET /api/v1/agent/status -- no invented
 * fields. A failed fetch shows "Unreachable", never a fabricated OK. */
export const SystemStatusCard: React.FC<SystemStatusCardProps> = ({ voiceOn }) => {
  const [info, setInfo] = useState<{ is_running: boolean; model_provider: string; permission_mode: string; sandbox_dir: string } | null>(null);

  useEffect(() => {
    let cancelled = false;
    getAgentStatus().then((data) => {
      if (!cancelled) setInfo(data);
    });
    return () => { cancelled = true; };
  }, []);

  return (
    <div className="home-card">
      <div className="home-card-title">🩺 System status</div>
      <div className="home-card-body status-grid">
        <div className="status-row">
          <span className="status-row-label">Backend</span>
          <span className={info?.is_running ? 'status-row-value status-row-value--ok' : 'status-row-value status-row-value--bad'}>
            {info === null ? '…' : info.is_running ? 'OK' : 'Unreachable'}
          </span>
        </div>
        <div className="status-row">
          <span className="status-row-label">Model provider</span>
          <span className="status-row-value">{info?.model_provider ?? '…'}</span>
        </div>
        <div className="status-row">
          <span className="status-row-label">Voice</span>
          <span className="status-row-value">{voiceOn ? 'On' : 'Off'}</span>
        </div>
        <div className="status-row">
          <span className="status-row-label">Permission mode</span>
          <span className="status-row-value">{info?.permission_mode ?? '…'}</span>
        </div>
        <div className="status-row">
          <span className="status-row-label">Sandbox</span>
          <span className="status-row-value status-row-value--path" title={info?.sandbox_dir}>
            {info?.sandbox_dir ? info.sandbox_dir.split(/[\\/]/).filter(Boolean).slice(-1)[0] : '…'}
          </span>
        </div>
      </div>
    </div>
  );
};
