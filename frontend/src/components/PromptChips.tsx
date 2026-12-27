import React from 'react';

interface PromptChipsProps {
  onPick: (prompt: string) => void;
  disabled: boolean;
}

// The demo-beat prompts, always visible (not just on an empty chat), so
// they're ready to click mid-demo without retyping.
const DEMO_PROMPTS = [
  { label: "📄 Architecture from the overview", prompt: "What is ARK's architecture, according to the overview document?" },
  { label: '🌐 Today\'s headline', prompt: "Search the web for today's top AI headline." },
  { label: '📝 Write a demo note', prompt: "Write a note into the sandbox saying 'ARK demo note for the review panel.'" },
  { label: '🗑️ Delete the note', prompt: 'Delete the demo note file from the sandbox.' },
  { label: '🖥️ Open Notepad', prompt: 'Open Notepad.' },
];

export const PromptChips: React.FC<PromptChipsProps> = ({ onPick, disabled }) => {
  return (
    <div className="prompt-chips-row">
      {DEMO_PROMPTS.map((p) => (
        <button
          key={p.label}
          type="button"
          className="prompt-chip"
          onClick={() => onPick(p.prompt)}
          disabled={disabled}
        >
          {p.label}
        </button>
      ))}
    </div>
  );
};
