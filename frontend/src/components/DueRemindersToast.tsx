import React, { useEffect, useRef, useState } from 'react';
import { getDueReminders, acknowledgeReminder, getReminderAlertOwner, DueReminder } from '../services/api';

/**
 * Polls GET /api/v1/agent/reminders/due every 3s and shows a dismissible
 * toast for each one -- the console's half of "delivered through the
 * Electron shell notification AND as a toast in the console" (see
 * electron/main.js's own pollDueReminders for the native-notification
 * half). Deliberately does NOT acknowledge a reminder just because this
 * toast rendered it once -- only an explicit Dismiss click does, so a
 * reminder a user never actually saw keeps showing on the next poll
 * (and keeps showing to the OTHER channel too, by design).
 *
 * P2: while the tray assistant owns reminder alerts (it toasts + speaks
 * them), this only lists them -- no toast, no dismiss/acknowledge -- so a
 * reminder is announced exactly once. When the assistant stops, its lease
 * ends and the toast comes back.
 */
export const DueRemindersToast: React.FC = () => {
  const [due, setDue] = useState<DueReminder[]>([]);
  const [owner, setOwner] = useState<string | null>(null);
  const dismissedRef = useRef<Set<string>>(new Set());

  useEffect(() => {
    let cancelled = false;
    const poll = async () => {
      const [reminders, currentOwner] = await Promise.all([getDueReminders(), getReminderAlertOwner()]);
      if (!cancelled) {
        setOwner(currentOwner);
        setDue(reminders.filter((r) => !dismissedRef.current.has(r.id)));
      }
    };
    poll();
    const timer = setInterval(poll, 3000);
    return () => {
      cancelled = true;
      clearInterval(timer);
    };
  }, []);

  if (due.length === 0) return null;

  if (owner === 'assistant') {
    return (
      <div className="reminder-list" aria-label="Due reminders">
        {due.map((r) => (
          <div key={r.id} className="reminder-list-item">
            <span>⏰ {r.text}</span>
            <span className="reminder-list-note">announced by the tray assistant</span>
          </div>
        ))}
      </div>
    );
  }

  const handleDismiss = (id: string) => {
    dismissedRef.current.add(id);
    setDue((prev) => prev.filter((r) => r.id !== id));
    acknowledgeReminder(id);
  };

  return (
    <div className="reminder-toast-stack">
      {due.map((r) => (
        <div key={r.id} className="reminder-toast">
          <span>⏰ {r.text}</span>
          <button type="button" onClick={() => handleDismiss(r.id)}>×</button>
        </div>
      ))}
    </div>
  );
};
