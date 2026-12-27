import React, { useEffect, useState } from 'react';
import { getActivityLog, clearActivityLog, ActivityLogEntry } from '../services/api';

interface ActivityLogPanelProps {
  onClose: () => void;
}

function toCsv(entries: ActivityLogEntry[]): string {
  const headers = ['timestamp', 'tool_name', 'capability', 'risk_level', 'decision', 'human_decision', 'result_status', 'task_id'];
  const rows = entries.map((e) =>
    headers
      .map((h) => {
        const v = (e as any)[h];
        const str = h === 'timestamp' ? new Date(v * 1000).toISOString() : (v ?? '');
        return `"${String(str).replace(/"/g, '""')}"`;
      })
      .join(',')
  );
  return [headers.join(','), ...rows].join('\n');
}

function downloadCsv(csv: string) {
  const blob = new Blob([csv], { type: 'text/csv;charset=utf-8' });
  const url = URL.createObjectURL(blob);
  const a = document.createElement('a');
  a.href = url;
  a.download = `ark-activity-log-${new Date().toISOString().slice(0, 10)}.csv`;
  a.click();
  URL.revokeObjectURL(url);
}

/**
 * Phase 5 item 3: what ARK did. Never shows email bodies, clipboard
 * text, or screen contents -- the backend's app.activity_log never
 * stores them in the first place, so there is nothing here to redact.
 */
export const ActivityLogPanel: React.FC<ActivityLogPanelProps> = ({ onClose }) => {
  const [entries, setEntries] = useState<ActivityLogEntry[]>([]);
  const [loading, setLoading] = useState(true);
  const [decisionFilter, setDecisionFilter] = useState('');
  const [resultFilter, setResultFilter] = useState('');

  const load = () => {
    setLoading(true);
    getActivityLog({ decision: decisionFilter || undefined, resultStatus: resultFilter || undefined })
      .then(setEntries)
      .finally(() => setLoading(false));
  };

  useEffect(() => {
    load();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [decisionFilter, resultFilter]);

  const handleClear = async () => {
    const confirmed = window.confirm('Permanently delete every activity log entry? This cannot be undone.');
    if (!confirmed) return;
    await clearActivityLog();
    load();
  };

  return (
    <div className="full-panel-overlay">
      <div className="full-panel">
        <div className="full-panel-header">
          <h2>Activity log</h2>
          <button type="button" className="home-btn" onClick={onClose}>Close</button>
        </div>

        <div className="activity-log-toolbar">
          <select value={decisionFilter} onChange={(e) => setDecisionFilter(e.target.value)}>
            <option value="">All decisions</option>
            <option value="allow">Allow</option>
            <option value="ask">Ask</option>
            <option value="deny">Deny</option>
          </select>
          <select value={resultFilter} onChange={(e) => setResultFilter(e.target.value)}>
            <option value="">All results</option>
            <option value="executed">Executed</option>
            <option value="awaiting_approval">Awaiting approval</option>
            <option value="approved">Approved</option>
            <option value="denied">Denied</option>
            <option value="blocked">Blocked</option>
            <option value="failed">Failed</option>
          </select>
          <button type="button" className="home-btn" onClick={() => downloadCsv(toCsv(entries))} disabled={entries.length === 0}>
            Export CSV
          </button>
          <button type="button" className="clear-btn" onClick={handleClear} disabled={entries.length === 0}>
            Clear log
          </button>
        </div>

        {loading ? (
          <p className="home-card-empty">Loading...</p>
        ) : entries.length === 0 ? (
          <p className="home-card-empty">Nothing logged yet.</p>
        ) : (
          <table className="activity-log-table">
            <thead>
              <tr>
                <th>Time</th>
                <th>Tool</th>
                <th>Risk</th>
                <th>Decision</th>
                <th>Human</th>
                <th>Result</th>
              </tr>
            </thead>
            <tbody>
              {entries.map((e) => (
                <tr key={e.id}>
                  <td>{new Date(e.timestamp * 1000).toLocaleString()}</td>
                  <td>{e.tool_name}</td>
                  <td>{e.risk_level}</td>
                  <td>{e.decision}</td>
                  <td>{e.human_decision || '-'}</td>
                  <td>{e.result_status}</td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </div>
    </div>
  );
};
