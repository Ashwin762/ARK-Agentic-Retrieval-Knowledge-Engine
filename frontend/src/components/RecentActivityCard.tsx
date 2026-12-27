import React from 'react';

export interface ActivityEntry {
  id: string;
  label: string;
  timestamp: string;
}

interface RecentActivityCardProps {
  entries: ActivityEntry[];
}

/** Last 5 real agent actions/approvals from this session's own message
 * state -- nothing fetched, nothing invented. Empty session -> "Nothing
 * yet", never a placeholder that looks like real history. */
export const RecentActivityCard: React.FC<RecentActivityCardProps> = ({ entries }) => {
  return (
    <div className="home-card">
      <div className="home-card-title">🕘 Recent activity</div>
      <div className="home-card-body">
        {entries.length === 0 ? (
          <p className="home-card-empty">Nothing yet.</p>
        ) : (
          <ul className="activity-list">
            {entries.map((e) => (
              <li key={e.id} className="activity-item">
                <span className="activity-label">{e.label}</span>
                <span className="activity-timestamp">{e.timestamp}</span>
              </li>
            ))}
          </ul>
        )}
      </div>
    </div>
  );
};
