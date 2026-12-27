import React from 'react';

interface OnboardingModalProps {
  onDismiss: () => void;
}

/**
 * Phase 5 item 6: shown once (App.tsx gates this on a localStorage
 * flag -- a per-browser convenience only, never read back by ARK or
 * used for anything security-relevant).
 */
export const OnboardingModal: React.FC<OnboardingModalProps> = ({ onDismiss }) => {
  return (
    <div className="full-panel-overlay">
      <div className="full-panel onboarding-panel">
        <h2>Welcome to ARK</h2>

        <section className="settings-section">
          <h3>What ARK can do</h3>
          <p>
            ARK can answer questions, search documents and the web, manage reminders and your plan
            for the day, and -- only once you turn each one on -- read your clipboard, read your
            screen, control desktop apps, automate a browser, read files beyond your usual
            documents, and read (never send or change) your Google Calendar and Gmail.
          </p>
        </section>

        <section className="settings-section">
          <h3>Off by default</h3>
          <p>
            Every one of those extra capabilities starts turned off. Turning one on is a deliberate,
            local action in Settings, with a confirmation dialog, and takes effect only after a
            restart. Nothing an agent plans, and nothing said aloud, can turn one on.
          </p>
        </section>

        <section className="settings-section">
          <h3>How approvals work</h3>
          <p>
            Before ARK does anything with real-world effect or that touches private content (like
            reading an email, writing a file, or clicking something), it shows you an approval card
            naming exactly what it wants to do. Nothing happens until you approve it -- and you can
            deny it, or hit "Stop everything" at any time.
          </p>
        </section>

        <section className="settings-section">
          <h3>What leaves this machine</h3>
          <p>
            Your messages are sent to the configured LLM provider (Groq) to generate a reply. A web
            search or "look this up" request is sent to the configured search provider (Serper).
            When semantic document search is configured to use a hosted embedding provider (Jina)
            rather than a local model, the text being searched is sent there to generate embeddings.
            Everything else -- your files, clipboard, screen, notes, reminders, and Google data --
            stays on this machine and is only ever read, never sent anywhere else by ARK.
          </p>
        </section>

        <button type="button" className="home-btn settings-save-btn" onClick={onDismiss}>
          Got it
        </button>
      </div>
    </div>
  );
};
