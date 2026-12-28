import React, { useEffect, useState } from 'react';
import { VoiceOrb } from './VoiceOrb';
import { VoiceState } from '../hooks/useJarvisVoice';
import { storedUserName } from './IntroSequence';
import { PlanItem } from '../hooks/useTodaysPlan';
import { TodaysPlanCard } from './TodaysPlanCard';
import { BriefMeCard } from './BriefMeCard';
import { ResearchCard } from './ResearchCard';
import { SystemStatusCard } from './SystemStatusCard';
import { RecentActivityCard, ActivityEntry } from './RecentActivityCard';
import { PromptChips } from './PromptChips';
import { GoogleCard } from './GoogleCard';

interface HomePanelProps {
  voiceState: VoiceState;
  voiceOn: boolean;
  planItems: PlanItem[];
  onAddPlanItem: (text: string) => void;
  onTogglePlanItem: (id: string) => void;
  onDeletePlanItem: (id: string) => void;
  onBriefMe: (message: string) => void;
  onPromptPick: (prompt: string) => void;
  onGoogleAsk: (message: string) => void;
  onResearch: (message: string) => void;
  recentActivity: ActivityEntry[];
  disabled: boolean;
}

function getGreeting(hour: number): string {
  if (hour < 12) return 'Good morning';
  if (hour < 18) return 'Good afternoon';
  return 'Good evening';
}

export const HomePanel: React.FC<HomePanelProps> = ({
  voiceState,
  voiceOn,
  planItems,
  onAddPlanItem,
  onTogglePlanItem,
  onDeletePlanItem,
  onBriefMe,
  onPromptPick,
  onGoogleAsk,
  onResearch,
  recentActivity,
  disabled,
}) => {
  const [now, setNow] = useState(() => new Date());

  useEffect(() => {
    const interval = setInterval(() => setNow(new Date()), 1000);
    return () => clearInterval(interval);
  }, []);

  const greeting = getGreeting(now.getHours());
  const dateStr = now.toLocaleDateString(undefined, { weekday: 'long', year: 'numeric', month: 'long', day: 'numeric' });
  const timeStr = now.toLocaleTimeString(undefined, { hour: '2-digit', minute: '2-digit', second: '2-digit' });

  return (
    <div className="home-panel">
      <div className="home-hero">
        <VoiceOrb state={voiceState} />
        <h2 className="home-greeting">{storedUserName() ? `${greeting}, ${storedUserName()}` : greeting}</h2>
        <div className="home-datetime">
          <span>{dateStr}</span>
          <span className="home-clock">{timeStr}</span>
        </div>
        <p className="home-subtitle">How can I help today?</p>
      </div>

      <div className="home-cards-grid">
        <TodaysPlanCard
          items={planItems}
          onAdd={onAddPlanItem}
          onToggle={onTogglePlanItem}
          onDelete={onDeletePlanItem}
        />
        <ResearchCard onResearch={onResearch} disabled={disabled} />
        <BriefMeCard planItems={planItems} onBriefMe={onBriefMe} disabled={disabled} />
        <SystemStatusCard voiceOn={voiceOn} />
        <GoogleCard onAsk={onGoogleAsk} disabled={disabled} />
        <RecentActivityCard entries={recentActivity} />
        <div className="home-card home-card--quick-actions">
          <div className="home-card-title">⚡ Quick actions</div>
          <div className="home-card-body">
            <PromptChips onPick={onPromptPick} disabled={disabled} />
          </div>
        </div>
      </div>
    </div>
  );
};
