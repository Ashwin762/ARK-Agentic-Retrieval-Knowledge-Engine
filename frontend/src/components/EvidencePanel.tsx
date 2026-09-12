import React, { useState } from 'react';
import { EvidenceItem } from '../types/chat';

interface EvidencePanelProps {
  evidence: EvidenceItem[];
}

export const EvidencePanel: React.FC<EvidencePanelProps> = ({ evidence }) => {
  const [isOpen, setIsOpen] = useState(false);

  if (!evidence || evidence.length === 0) {
    return null;
  }

  const docCount = evidence.filter((e) => e.source_type === 'document').length;
  const webCount = evidence.filter((e) => e.source_type === 'web').length;

  const countSummary = () => {
    const parts = [];
    if (docCount > 0) parts.push(`${docCount} document chunk${docCount > 1 ? 's' : ''}`);
    if (webCount > 0) parts.push(`${webCount} web source${webCount > 1 ? 's' : ''}`);
    return parts.join(', ') || `${evidence.length} sources`;
  };

  return (
    <div className="evidence-panel">
      <button
        type="button"
        className="evidence-toggle-btn"
        onClick={() => setIsOpen(!isOpen)}
        aria-expanded={isOpen}
      >
        <span className="evidence-toggle-left">
          <span className="evidence-icon">📑</span>
          <span className="evidence-title">Grounded Evidence</span>
          <span className="evidence-badge">{countSummary()}</span>
        </span>
        <span className="toggle-chevron">{isOpen ? '▲ Hide' : '▼ View'}</span>
      </button>

      {isOpen && (
        <div className="evidence-list">
          {evidence.map((item, index) => {
            const isDoc = item.source_type === 'document';
            const isWeb = item.source_type === 'web';

            return (
              <div key={index} className={`evidence-card ${isDoc ? 'doc-card' : 'web-card'}`}>
                <div className="evidence-card-header">
                  <div className="evidence-card-identity">
                    <span className="source-type-tag">
                      {isDoc ? '📄 Document' : isWeb ? '🌐 Web Search' : '📎 Source'}
                    </span>
                    {item.chunk_index != null && (
                      <span className="chunk-tag">Chunk #{item.chunk_index}</span>
                    )}
                    <span className="evidence-card-title">
                      {item.url ? (
                        <a
                          href={item.url}
                          target="_blank"
                          rel="noopener noreferrer"
                          className="evidence-link"
                        >
                          {item.title || item.url}
                        </a>
                      ) : (
                        item.title || `Source #${index + 1}`
                      )}
                    </span>
                  </div>
                </div>

                {item.snippet && (
                  <div className="evidence-snippet">
                    <pre className="snippet-text">{item.snippet}</pre>
                  </div>
                )}
              </div>
            );
          })}
        </div>
      )}
    </div>
  );
};
