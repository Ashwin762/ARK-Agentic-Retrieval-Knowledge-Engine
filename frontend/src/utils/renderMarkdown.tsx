import React from 'react';

/**
 * Minimal, dependency-free markdown renderer -- fixes the real bug where
 * replies (confirmed on image-analysis answers) showed literal "**" and
 * "#" characters instead of formatted text. Deliberately NOT a full
 * CommonMark implementation and does NOT use dangerouslySetInnerHTML --
 * everything below becomes real React elements built from plain strings,
 * so there is no new XSS surface from rendering LLM-generated text.
 *
 * Handles exactly what ARK's own prompts actually produce: headers (#/##/###),
 * bold (**text**), italic (*text*), inline code (`text`), bullet lists
 * (-/*), numbered lists, and paragraph breaks. Anything else is shown as
 * plain text, unchanged from today's behavior.
 */

function renderInline(text: string): React.ReactNode[] {
  // Split on **bold**, *italic*, and `code` without a full tokenizer --
  // one combined regex pass, alternating plain/matched segments.
  const pattern = /(\*\*[^*]+\*\*|\*[^*]+\*|`[^`]+`)/g;
  const parts = text.split(pattern);
  return parts.map((part, i) => {
    if (!part) return null;
    if (part.startsWith('**') && part.endsWith('**') && part.length > 4) {
      return <strong key={i}>{part.slice(2, -2)}</strong>;
    }
    if (part.startsWith('`') && part.endsWith('`') && part.length > 2) {
      return <code key={i} className="inline-code">{part.slice(1, -1)}</code>;
    }
    if (part.startsWith('*') && part.endsWith('*') && part.length > 2 && !part.startsWith('**')) {
      return <em key={i}>{part.slice(1, -1)}</em>;
    }
    return <React.Fragment key={i}>{part}</React.Fragment>;
  });
}

// Display only: the model's bracketed source markers ("【Chunk 1, Page 2】") as "(page 2)".
export function tidyCitations(text: string): string {
  return text
    .replace(/\s*【[^】]*?Pages?\s*([\d,\s\-–]+?)\s*】/g, (_m, p) => ` (page ${String(p).trim()})`)
    .replace(/\s*【[^】]*】/g, '');
}

export function renderMarkdown(text: string): React.ReactNode {
  if (!text) return null;
  text = tidyCitations(text);

  const lines = text.split('\n');
  const blocks: React.ReactNode[] = [];
  let listItems: string[] = [];
  let listKey = 0;

  const flushList = () => {
    if (listItems.length === 0) return;
    blocks.push(
      <ul key={`list_${listKey++}`} className="md-list">
        {listItems.map((item, i) => (
          <li key={i}>{renderInline(item)}</li>
        ))}
      </ul>
    );
    listItems = [];
  };

  lines.forEach((rawLine, idx) => {
    const line = rawLine.trimEnd();
    const headerMatch = line.match(/^(#{1,3})\s+(.*)$/);
    const bulletMatch = line.match(/^\s*[-*]\s+(.*)$/);
    const numberedMatch = line.match(/^\s*\d+\.\s+(.*)$/);

    if (headerMatch) {
      flushList();
      const level = headerMatch[1].length;
      const content = renderInline(headerMatch[2]);
      if (level === 1) blocks.push(<h3 key={idx} className="md-h1">{content}</h3>);
      else if (level === 2) blocks.push(<h4 key={idx} className="md-h2">{content}</h4>);
      else blocks.push(<h5 key={idx} className="md-h3">{content}</h5>);
      return;
    }

    if (bulletMatch) {
      listItems.push(bulletMatch[1]);
      return;
    }

    if (numberedMatch) {
      listItems.push(numberedMatch[1]);
      return;
    }

    flushList();
    if (line.trim() === '') {
      blocks.push(<div key={idx} className="md-spacer" />);
    } else {
      blocks.push(<p key={idx} className="md-p">{renderInline(line)}</p>);
    }
  });

  flushList();
  return <>{blocks}</>;
}
