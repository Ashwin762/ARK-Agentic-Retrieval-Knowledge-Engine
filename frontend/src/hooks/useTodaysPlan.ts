import { useCallback, useEffect, useState } from 'react';

export interface PlanItem {
  id: string;
  text: string;
  done: boolean;
}

const STORAGE_KEY = 'ark_todays_plan_v1';

function loadFromStorage(): PlanItem[] {
  try {
    const raw = localStorage.getItem(STORAGE_KEY);
    if (!raw) return [];
    const parsed = JSON.parse(raw);
    return Array.isArray(parsed) ? parsed : [];
  } catch {
    return [];
  }
}

function saveToStorage(items: PlanItem[]) {
  try {
    localStorage.setItem(STORAGE_KEY, JSON.stringify(items));
  } catch {
    // Private browsing / storage full / blocked -- the checklist still
    // works for the rest of this session, it just won't persist.
  }
}

/** Real, user-entered-only checklist, persisted to localStorage. No
 * fabricated items are ever added -- an empty list is just empty. */
export function useTodaysPlan() {
  const [items, setItems] = useState<PlanItem[]>(() => loadFromStorage());

  useEffect(() => {
    saveToStorage(items);
  }, [items]);

  const addItem = useCallback((text: string) => {
    const trimmed = text.trim();
    if (!trimmed) return;
    setItems((prev) => [...prev, { id: `plan_${Date.now()}_${Math.random().toString(36).slice(2, 7)}`, text: trimmed, done: false }]);
  }, []);

  const toggleItem = useCallback((id: string) => {
    setItems((prev) => prev.map((it) => (it.id === id ? { ...it, done: !it.done } : it)));
  }, []);

  const deleteItem = useCallback((id: string) => {
    setItems((prev) => prev.filter((it) => it.id !== id));
  }, []);

  return { items, addItem, toggleItem, deleteItem };
}
