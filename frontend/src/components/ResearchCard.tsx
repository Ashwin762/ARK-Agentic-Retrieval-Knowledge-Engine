import React, { useEffect, useState } from 'react';
import { getResearchSettings } from '../services/settingsApi';

/**
 * Home: "Research with ARK". Sends a normal request through the same path a
 * typed message uses ("research <scope> <with|without> the web: <question>");
 * the backend turns it into one read-only research task that needs one
 * approval, bound to the scope, the web choice and the private list.
 * This card can't start anything by itself.
 */
export const ResearchCard: React.FC<{ onResearch: (message: string) => void; disabled: boolean }> = ({
  onResearch,
  disabled,
}) => {
  const [question, setQuestion] = useState('');
  const [scope, setScope] = useState<'laptop' | 'demo'>(() =>
    localStorage.getItem('ark_research_scope') === 'demo' ? 'demo' : 'laptop'
  );
  const [web, setWeb] = useState(false);
  const [available, setAvailable] = useState<{ full: boolean; reviewed: boolean } | null>(null);

  useEffect(() => {
    getResearchSettings()
      .then((r) => setAvailable({ full: r.full_disk, reviewed: r.reviewed }))
      .catch(() => setAvailable({ full: false, reviewed: false }));
  }, []);

  const pickScope = (s: 'laptop' | 'demo') => {
    setScope(s);
    localStorage.setItem('ark_research_scope', s);
  };
  const off = !available?.full;
  const needsReview = scope === 'laptop' && available?.full && !available.reviewed;

  const start = () => {
    const q = question.trim();
    if (!q) return;
    const where = scope === 'demo' ? 'the demo folder' : 'this laptop';
    onResearch(`research ${where} ${web ? 'with' : 'without'} the web: ${q}`);
    setQuestion('');
  };

  return (
    <div className="home-card home-card--research">
      <div className="home-card-title">🔎 Research with ARK</div>
      <div className="home-card-body">
        <p className="home-card-empty">
          Ask a question; ARK searches your documents, shows you what it reads, and writes a sourced briefing.
          Read-only, one approval.
        </p>
        <form
          className="research-form"
          onSubmit={(e) => {
            e.preventDefault();
            start();
          }}
        >
          <input
            className="research-input"
            aria-label="Research question"
            placeholder="What do my notes say about…"
            value={question}
            onChange={(e) => setQuestion(e.target.value)}
            disabled={disabled || off}
          />
          <div className="research-options" role="radiogroup" aria-label="Where to search">
            <label className={`theme-option${scope === 'laptop' ? ' theme-option--on' : ''}`}>
              <input type="radio" name="ark-research-scope" checked={scope === 'laptop'} onChange={() => pickScope('laptop')} />
              This laptop
            </label>
            <label className={`theme-option${scope === 'demo' ? ' theme-option--on' : ''}`}>
              <input type="radio" name="ark-research-scope" checked={scope === 'demo'} onChange={() => pickScope('demo')} />
              Demo folder
            </label>
            <label className="research-web">
              <input type="checkbox" checked={web} onChange={(e) => setWeb(e.target.checked)} /> Use the web
            </label>
          </div>
          <button type="submit" className="brief-me-btn" disabled={disabled || off || !question.trim() || !!needsReview}>
            Research
          </button>
        </form>
        {off && available && (
          <p className="ark-hint">Off: laptop research needs the full-disk opt-in (scripts/demo_start.py turns it on for the demo).</p>
        )}
        {needsReview && <p className="ark-hint">First review your folders in Settings › Research, or use the demo folder.</p>}
      </div>
    </div>
  );
};
