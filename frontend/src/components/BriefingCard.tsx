import React from 'react';
import { ResearchResult, ResearchSource, sourceViewerUrl } from '../services/api';

/**
 * Research with ARK: the briefing in the main window. Short answer first,
 * then the explanation, key points, where sources disagree and what wasn't
 * found. Every claim carries numbered citations that point to Sources below
 * ("Your files" with the full path and the cited page / sheet / slide, and
 * "Web" with title, site, date and link). Opening a source uses ARK's own
 * read-only viewer window, never the user's browser or apps.
 */

function openSource(taskId: string, s: ResearchSource) {
  const url = sourceViewerUrl(taskId, s);
  if (!url) return;
  const bridge = (window as any).ark;
  const title = s.kind === 'file' ? `${s.name} (${s.where})` : `${s.title || s.site}`;
  if (bridge?.openSource) bridge.openSource({ url, title });
  else window.open(url, '_blank', 'noopener,noreferrer');
}

const Cited: React.FC<{ text: string; anchor: string }> = ({ text, anchor }) => {
  const parts = text.split(/(\[\d{1,2}\])/g);
  return (
    <>
      {parts.map((p, i) => {
        const m = p.match(/^\[(\d{1,2})\]$/);
        if (!m) return <React.Fragment key={i}>{p}</React.Fragment>;
        return (
          <a key={i} className="cite" href={`#${anchor}-${m[1]}`} aria-label={`Source ${m[1]}`}>
            {m[1]}
          </a>
        );
      })}
    </>
  );
};

const Cites: React.FC<{ cites: number[]; anchor: string }> = ({ cites, anchor }) => (
  <>
    {cites.map((c) => (
      <a key={c} className="cite" href={`#${anchor}-${c}`} aria-label={`Source ${c}`}>
        {c}
      </a>
    ))}
  </>
);

const EVIDENCE_TEXT: Record<string, string> = {
  strong: 'Strong evidence',
  moderate: 'Moderate evidence',
  weak: 'Weak evidence',
};

export const BriefingCard: React.FC<{ research: ResearchResult; messageId: string }> = ({ research, messageId }) => {
  const { briefing: b, sources, taskId } = research;
  const anchor = `src-${messageId}`;
  const files = sources.filter((s) => s.kind === 'file');
  const web = sources.filter((s) => s.kind === 'web');
  const nothing = !b.key_points.length && !b.explanation.length && !sources.length;

  return (
    <section className="briefing" aria-label="Research briefing">
      <header className="briefing-head">
        <div className="briefing-kicker">Research briefing</div>
        <h3 className="briefing-question">{b.question}</h3>
        <div className="briefing-meta">
          <span>{b.coverage}</span>
          <span>{b.web_note}</span>
          {typeof b.seconds === 'number' && <span>{b.seconds.toFixed(1)} s</span>}
        </div>
      </header>

      {b.evidence === 'weak' && !nothing && (
        <div className="briefing-warn" role="note">
          <span aria-hidden="true">⚠</span> Weak evidence: {b.evidence_note || 'few or indirect sources.'} Treat this as a
          lead, not a conclusion.
        </div>
      )}

      <div className="briefing-section">
        <h4>Short answer</h4>
        <p className="briefing-answer">
          {b.short_answer ? <Cited text={b.short_answer} anchor={anchor} /> : 'No answer that the sources support.'}
        </p>
        {b.evidence !== 'weak' && (
          <p className="briefing-evidence">
            {EVIDENCE_TEXT[b.evidence] || b.evidence}
            {b.evidence_note ? ` — ${b.evidence_note}` : ''}
          </p>
        )}
      </div>

      {b.explanation.length > 0 && (
        <div className="briefing-section">
          <h4>Detailed explanation</h4>
          {b.explanation.map((p, i) => (
            <p key={i}>
              <Cited text={p} anchor={anchor} />
            </p>
          ))}
        </div>
      )}

      {b.key_points.length > 0 && (
        <div className="briefing-section">
          <h4>Key points</h4>
          <ul>
            {b.key_points.map((k, i) => (
              <li key={i}>
                {k.text} <Cites cites={k.cites} anchor={anchor} />
              </li>
            ))}
          </ul>
        </div>
      )}

      {b.disagreements.length > 0 && (
        <div className="briefing-section briefing-disagree">
          <h4>Where sources disagree</h4>
          <ul>
            {b.disagreements.map((d, i) => (
              <li key={i}>
                {d.text} <Cites cites={d.cites} anchor={anchor} />
              </li>
            ))}
          </ul>
        </div>
      )}

      {b.not_found.length > 0 && (
        <div className="briefing-section">
          <h4>What wasn't found</h4>
          <ul>
            {b.not_found.map((n, i) => (
              <li key={i}>{n}</li>
            ))}
          </ul>
        </div>
      )}

      {(b.notes.length > 0 || (b.removed && Object.values(b.removed).some((v) => v > 0))) && (
        <div className="briefing-notes">
          {b.notes.map((n, i) => (
            <p key={i}>{n}</p>
          ))}
          {b.removed && Object.values(b.removed).some((v) => v > 0) && (
            <p>
              Removed before showing: {b.removed.uncited_sentences || 0} sentence(s) without a source,{' '}
              {b.removed.unverified_points || 0} point(s) the sources didn't support.
            </p>
          )}
        </div>
      )}

      {sources.length > 0 && (
        <div className="briefing-section briefing-sources">
          <h4>Sources</h4>
          {files.length > 0 && (
            <>
              <h5>Your files</h5>
              <ol className="source-list">
                {files.map((s) => (
                  <li key={s.n} id={`${anchor}-${s.n}`} value={s.n}>
                    <div className="source-row">
                      <div className="source-text">
                        <span className="source-name">{s.name}</span>
                        <span className="source-where">{s.where}</span>
                        <span className="source-path">{s.path}</span>
                      </div>
                      <button type="button" className="btn-secondary source-open" onClick={() => openSource(taskId, s)}>
                        Open
                      </button>
                    </div>
                  </li>
                ))}
              </ol>
            </>
          )}
          {web.length > 0 && (
            <>
              <h5>Web</h5>
              <ol className="source-list">
                {web.map((s) => (
                  <li key={s.n} id={`${anchor}-${s.n}`} value={s.n}>
                    <div className="source-row">
                      <div className="source-text">
                        <span className="source-name">{s.title || s.site}</span>
                        <span className="source-where">
                          {s.site}
                          {s.date ? ` · ${s.date}` : ''}
                        </span>
                        <span className="source-path">{s.url}</span>
                      </div>
                      <button type="button" className="btn-secondary source-open" onClick={() => openSource(taskId, s)}>
                        Open
                      </button>
                    </div>
                  </li>
                ))}
              </ol>
            </>
          )}
        </div>
      )}
    </section>
  );
};
