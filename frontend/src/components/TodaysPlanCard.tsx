import React, { useState } from 'react';
import { PlanItem } from '../hooks/useTodaysPlan';

interface TodaysPlanCardProps {
  items: PlanItem[];
  onAdd: (text: string) => void;
  onToggle: (id: string) => void;
  onDelete: (id: string) => void;
}

export const TodaysPlanCard: React.FC<TodaysPlanCardProps> = ({ items, onAdd, onToggle, onDelete }) => {
  const [draft, setDraft] = useState('');

  const submit = () => {
    if (!draft.trim()) return;
    onAdd(draft);
    setDraft('');
  };

  return (
    <div className="home-card">
      <div className="home-card-title">📋 Today's plan</div>
      <div className="home-card-body">
        {items.length === 0 ? (
          <p className="home-card-empty">Nothing planned yet -- add your first item below.</p>
        ) : (
          <ul className="plan-list">
            {items.map((item) => (
              <li key={item.id} className={item.done ? 'plan-item plan-item--done' : 'plan-item'}>
                <label>
                  <input type="checkbox" checked={item.done} onChange={() => onToggle(item.id)} />
                  <span>{item.text}</span>
                </label>
                <button type="button" className="plan-delete-btn" onClick={() => onDelete(item.id)} title="Remove">×</button>
              </li>
            ))}
          </ul>
        )}
        <div className="plan-add-row">
          <input
            type="text"
            value={draft}
            onChange={(e) => setDraft(e.target.value)}
            onKeyDown={(e) => e.key === 'Enter' && submit()}
            placeholder="Add a plan item..."
            className="plan-add-input"
          />
          <button type="button" className="plan-add-btn" onClick={submit} disabled={!draft.trim()}>+</button>
        </div>
      </div>
    </div>
  );
};
