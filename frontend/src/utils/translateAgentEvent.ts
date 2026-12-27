/**
 * Translates a raw Agent Runtime event (from GET /api/v1/agent/events/stream,
 * a HostEvent.to_dict() shape -- optionally wrapping an inner AgentRuntime
 * trace dict when event_type is "runtime_trace_event") into ONE short,
 * plain-English status line for display inline in the chat.
 *
 * Deliberately a small, boring lookup table -- not a classifier. Returns
 * null for events that don't warrant a new visible status line (the caller
 * keeps showing the last non-null line in that case).
 */

function humanizeToolCall(toolName: string | undefined, args: Record<string, any> | undefined): string {
  const filename = args?.filename;
  switch (toolName) {
    case 'list_sandbox_files':
      return 'Looking through the sandbox folder...';
    case 'write_sandbox_file':
      return filename ? `Writing to ${filename}...` : 'Writing a file in the sandbox...';
    case 'delete_sandbox_file':
      return filename ? `Trying to delete ${filename}...` : 'Trying to delete a file...';
    case 'run_sandbox_python':
      return 'Running a Python script in the sandbox...';
    case 'ask_document':
      return 'Reading the loaded document...';
    case 'discover_and_answer':
      return 'Searching the watched documents...';
    case 'create_note':
      return 'Adding a note...';
    case 'list_notes':
      return 'Checking your notes...';
    case 'complete_note':
      return 'Marking that note done...';
    case 'delete_note':
      return 'Deleting that note...';
    case 'create_reminder':
      return 'Setting a reminder...';
    case 'list_reminders':
      return 'Checking your reminders...';
    case 'cancel_reminder':
      return 'Cancelling that reminder...';
    case 'search_file_names':
    case 'search_file_contents':
      return 'Searching your files...';
    case 'open_url':
      return 'Opening that link...';
    case 'set_system_volume':
    case 'set_volume_mute':
      return 'Adjusting the volume...';
    case 'set_screen_brightness':
      return 'Adjusting the brightness...';
    case 'read_clipboard':
      return 'Reading the clipboard...';
    case 'write_clipboard':
      return 'Updating the clipboard...';
    case 'ask_about_screen':
      return 'Looking at your screen...';
    default:
      return toolName ? `Using ${toolName}...` : 'Working on it...';
  }
}

function translateRuntimeTraceEvent(inner: Record<string, any>): string | null {
  const innerType = inner.event_type;
  const state = inner.state;

  switch (innerType) {
    case 'state_transition':
      switch (state) {
        case 'understanding':
          return 'Thinking about what you need...';
        case 'planning':
          return 'Planning the steps...';
        case 'verifying':
          return 'Double-checking the result...';
        case 'waiting_for_approval':
          return 'This needs your permission -- see below.';
        case 'recovering':
        case 'replanning':
          return 'Something needs adjusting -- trying again...';
        default:
          return null;
      }
    case 'plan_created':
      return 'Got a plan -- starting now...';
    case 'tool_selected': {
      const toolName = inner.data?.tool_name;
      const args = inner.data?.arguments;
      return humanizeToolCall(toolName, args);
    }
    case 'approval_requested':
      return 'This needs your permission -- see below.';
    case 'verification_completed':
      return inner.data?.success ? 'Looks good -- wrapping up...' : 'Result needs a closer look...';
    default:
      return null;
  }
}

export function translateAgentEvent(hostEvent: Record<string, any>): string | null {
  switch (hostEvent.event_type) {
    case 'task_submitted':
      return 'Got it -- figuring out what to do...';
    case 'task_started':
      return 'Thinking about what you need...';
    case 'approval_requested':
      return 'This needs your permission -- see below.';
    case 'approval_approved':
      return 'Approved -- continuing...';
    case 'approval_denied':
      return 'Denied -- stopping here.';
    case 'task_completed':
      return 'Done.';
    case 'task_failed':
      return "That didn't work out -- see the details below.";
    case 'task_stopped':
      return 'Stopped.';
    case 'runtime_trace_event':
      return translateRuntimeTraceEvent(hostEvent.data || {});
    default:
      return null;
  }
}
