import React, { useEffect, useRef, useState } from 'react';

// A small snowman in the bottom-left corner of the home screen, shown with the
// snow. Press it and it melts into a puddle; press again and the melt plays
// backwards ("rewind") until it is whole. Looks only, no sound.
//
// Each part animates transform and opacity with its own delay. Melting uses
// --melt-delay; rewinding uses --rewind-delay, the same timeline in reverse.
export const MELT_MS = 1350;   // the last part's delay plus one 700 ms transition

type State = 'whole' | 'melted' | 'rewinding';

const LABEL: Record<State, string> = {
  whole: 'Snowman. Press to melt it.',
  melted: 'Melted snowman. Press to rewind it.',
  rewinding: 'Snowman rewinding. Press to melt it again.',
};

export const Snowman: React.FC = () => {
  const [state, setState] = useState<State>('whole');
  const [status, setStatus] = useState('');
  const timer = useRef<number | undefined>(undefined);

  useEffect(() => () => window.clearTimeout(timer.current), []);

  const press = () => {
    window.clearTimeout(timer.current);
    if (state === 'melted') {
      setState('rewinding');
      setStatus('Rewinding the snowman.');
      timer.current = window.setTimeout(() => {
        setState('whole');
        setStatus('The snowman is whole again.');
      }, MELT_MS);
    } else {
      setState('melted');
      setStatus('The snowman melted.');
    }
  };

  return (
    <>
    <button
      type="button"
      className={`snowman${state === 'melted' ? ' snowman--melted' : ''}`}
      data-state={state}
      aria-label={LABEL[state]}
      title={state === 'melted' ? 'Rewind the snowman' : 'Melt the snowman'}
      onClick={press}
    >
      <svg viewBox="0 0 64 88" width="56" height="77" aria-hidden="true" focusable="false">
        <ellipse className="sm-part sm-puddle" cx="32" cy="83" rx="26" ry="4" />
        <g className="sm-part sm-bottom">
          <circle className="sm-snow" cx="32" cy="66" r="16" />
          <path className="sm-shade" d="M20 72 Q32 82 44 72" />
        </g>
        <g className="sm-part sm-arms">
          <path className="sm-stick" d="M21 39 L7 30 M11 32.5 L9 27.5 M43 39 L57 30 M53 32.5 L55 27.5" />
        </g>
        <g className="sm-part sm-middle">
          <circle className="sm-snow" cx="32" cy="41" r="12" />
          <circle className="sm-detail" cx="32" cy="38" r="1.4" />
          <circle className="sm-detail" cx="32" cy="44" r="1.4" />
        </g>
        <g className="sm-part sm-scarf">
          <rect className="sm-wrap" x="23" y="27.5" width="18" height="4" rx="2" />
          <rect className="sm-wrap" x="35" y="29" width="4" height="9" rx="1.5" />
        </g>
        <g className="sm-part sm-head">
          <circle className="sm-snow" cx="32" cy="20" r="9" />
          <circle className="sm-detail" cx="28.8" cy="18" r="1.3" />
          <circle className="sm-detail" cx="35.2" cy="18" r="1.3" />
          <path className="sm-nose" d="M32 20.5 L38.5 22 L32 23.2 Z" />
        </g>
        <g className="sm-part sm-hat">
          <rect className="sm-detail" x="22" y="9.5" width="20" height="2.6" rx="1.2" />
          <rect className="sm-detail" x="25.5" y="1" width="13" height="9.5" rx="1.5" />
        </g>
      </svg>
    </button>
    {/* Outside the button, so screen readers announce it without renaming the button. */}
    <span className="snowman-status" role="status" aria-live="polite">{status}</span>
    </>
  );
};
