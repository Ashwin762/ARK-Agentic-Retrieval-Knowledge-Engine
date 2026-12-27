import React, { useEffect, useState } from 'react';
import { PlanItem } from '../hooks/useTodaysPlan';
import { getGoogleStatus } from '../services/api';

interface BriefMeCardProps {
  planItems: PlanItem[];
  onBriefMe: (message: string) => void;
  disabled: boolean;
}

/**
 * Sends a normal agent request through the exact same handleSendMessage
 * path a typed message uses -- no new backend capability, no new
 * endpoint. The briefing's content (today's headline, and -- once
 * Google is connected -- today's calendar events and unread mail) comes
 * from whatever the agent's real tools return; nothing here invents it.
 * Each of those tool calls still needs its own real approval click --
 * this card only ever changes the WORDING of the request, same as
 * before Phase 4 existed.
 */
export const BriefMeCard: React.FC<BriefMeCardProps> = ({ planItems, onBriefMe, disabled }) => {
  const [googleConnected, setGoogleConnected] = useState(false);

  useEffect(() => {
    getGoogleStatus().then((s) => setGoogleConnected(s.allowed && s.connected));
  }, []);

  const handleClick = () => {
    const openItems = planItems.filter((i) => !i.done).map((i) => i.text);
    const planClause = openItems.length > 0 ? openItems.join(', ') : 'none right now';
    const googleClause = googleConnected
      ? ' Also summarize today\'s calendar events and my unread email.'
      : '';
    onBriefMe(`Give me a short briefing: today's top headline, plus my open plan items: ${planClause}.${googleClause}`);
  };

  return (
    <div className="home-card home-card--brief">
      <div className="home-card-title">📰 Brief me</div>
      <div className="home-card-body">
        <p className="home-card-empty">
          A short spoken briefing: today's top headline, your open plan items
          {googleConnected ? ', today\'s calendar, and unread mail' : ''} -- spoken only when you ask.
        </p>
        <button type="button" className="brief-me-btn" onClick={handleClick} disabled={disabled}>
          🔊 Brief me
        </button>
      </div>
    </div>
  );
};
