// Demo review: the "Done." line after a task ran, built only from the task's
// real step results (observations) -- nothing here is invented. A run that
// changed something gets a "Rewind this" button; it sends the ordinary rewind
// request for that task, which shows the normal rewind card (always a click).

export interface RunDone {
  taskId: string;
  text: string;
  rewind: boolean;      // offer "Rewind this"
  isRewind: boolean;    // this run was itself a rewind
}

const VERBS: Record<string, [string, string]> = {
  move_file: ['moved', 'file'],
  rename_file: ['renamed', 'file'],
  copy_file: ['copied', 'file'],
  create_folder: ['made', 'folder'],
  recycle_file: ['put', 'item in the Recycle Bin'],
  write_file: ['wrote', 'file'],
  set_volume: ['set', 'volume'],
  set_brightness: ['set', 'brightness'],
  move_window: ['arranged', 'window'],
  snap_window: ['arranged', 'window'],
  set_window_layout: ['arranged', 'window'],
  launch_known_application: ['opened', 'app'],
};

// Level changes are named with the level the tool reported back.
const LEVELS: Record<string, string> = { set_system_volume: 'volume', set_screen_brightness: 'brightness' };

// Steps that only read or ask, never change anything.
const NOT_CHANGES = new Set(['approve_plan_click', 'plan_rewind', 'choose_branch', 'read_file', 'read_text_file',
  'list_directory', 'undo_action']);

// Quick commands: their own message is the useful part ("Opened GitHub.", "press play"),
// and nothing they do can be put back (a browser tab, a draft, a media key).
const SAYS = new Set(['open_link', 'compose_email', 'media_control']);

// A step that stopped to ask for approval is not a failed step: it ran again after the yes.
function waitedForApproval(o: any): boolean {
  if (o.success) return false;
  if (o.metadata && o.metadata.requires_user_approval) return true;
  const msg = o.error && typeof o.error.message === 'string' ? o.error.message : '';
  return msg.includes('requires user approval');
}

function plural(n: number, noun: string): string {
  if (n === 1) return `${n} ${noun}`;
  const [head, ...rest] = noun.split(' ');
  return `${n} ${head}s${rest.length ? ' ' + rest.join(' ') : ''}`;
}

export function summariseRun(taskId: string, observations: any[]): RunDone | null {
  const obs = (observations || []).filter((o) => o && o.tool_name);
  const rewind = obs.find((o) => o.tool_name === 'run_rewind' && o.success);
  if (rewind) {
    const msg = rewind.output && typeof rewind.output.message === 'string' ? rewind.output.message : 'Put back.';
    return { taskId, text: `Done. ${msg}`, rewind: false, isRewind: true };
  }
  const changes = obs.filter((o) => !NOT_CHANGES.has(o.tool_name) && !waitedForApproval(o));
  const ok = changes.filter((o) => o.success);
  const failed = changes.length - ok.length;
  const said = ok.filter((o) => SAYS.has(o.tool_name) && o.output && typeof o.output.message === 'string')
    .map((o) => o.output.message.trim()).filter(Boolean);
  const quickOnly = ok.length > 0 && ok.every((o) => SAYS.has(o.tool_name) || o.tool_name === 'launch_known_application');
  if (ok.length === 0 || (!said.length && changes.length < 2 && !VERBS[changes[0]?.tool_name] && !LEVELS[changes[0]?.tool_name])) return null;
  const counts: Record<string, number> = {};
  let other = 0;
  const levels: string[] = [];
  for (const o of ok) {
    const what = LEVELS[o.tool_name];
    const value = what && o.output ? o.output[what] : undefined;
    if (what && typeof value === 'number') levels.push(`set the ${what} to ${value}%`);
    else if (SAYS.has(o.tool_name)) continue;
    else if (VERBS[o.tool_name]) counts[o.tool_name] = (counts[o.tool_name] || 0) + 1;
    else other += 1;
  }
  const parts = Object.entries(counts).map(([tool, n]) => {
    const [verb, noun] = VERBS[tool];
    return `${verb} ${plural(n, noun)}`;
  });
  parts.push(...levels);
  if (other) parts.push(other === 1 ? 'ran 1 other step' : `ran ${other} other steps`);
  let text = parts.join(', ');
  text = text ? `Done. ${text.charAt(0).toUpperCase()}${text.slice(1)}.` : 'Done.';
  if (said.length) text += ' ' + said.join(' ');
  if (failed) text += ` ${plural(failed, 'step')} didn't work.`;
  return { taskId, text, rewind: !quickOnly, isRewind: false };
}

export function rewindRequest(taskId: string): string {
  return `undo what you did in request ${taskId}`;
}
