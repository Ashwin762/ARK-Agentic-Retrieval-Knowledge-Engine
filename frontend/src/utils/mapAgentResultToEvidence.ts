import { EvidenceItem } from '../types/chat';

/**
 * Maps a real agent tool observation's raw output into the SAME shape
 * the orchestrator chat path already uses (message.confidence /
 * message.evidence), so MessageBubble.tsx's existing VerificationPanel
 * and EvidencePanel components render it with zero new UI.
 *
 * Real tool output shapes this was built from (read directly from the
 * Python source, not assumed):
 *   - search_web (app.web_mode.ask_web): sources = [{title, url,
 *     snippet}, ...] -- REAL clickable URLs.
 *   - ask_document / discover_and_answer (single-file) / discover_and_
 *     answer (multi-file, via ask_across_documents): sources = [str,
 *     str, ...] -- plain truncated chunk-text strings, NO url field at
 *     all.
 *   - transcribe_and_answer_audio / discover_and_answer_audio (via
 *     app.audio_mode.ask_about_audio): no "sources" key, no
 *     "confidence" key at all -- these tools genuinely carry neither
 *     signal today.
 *   - launch_application / list_open_applications: no "sources", no
 *     "confidence" -- plain result fields only (pid, path, ...).
 *
 * Deliberately generic (keyed on the SHAPE of `sources`/`confidence`,
 * never on a tool name) so a future tool that adopts the same
 * `{sources, confidence}` convention is picked up with no code change
 * here, the same "live registry, not a hardcoded list" principle
 * app.intent_router already uses.
 *
 * NEVER invents or defaults a confidence value -- returns `null` when
 * the tool output has no real "confidence" field, exactly as absent as
 * it was in the raw output. A tool with no sources returns an empty
 * evidence array, which MessageBubble.tsx's existing `evidence.length >
 * 0` check already renders as nothing extra -- no new "no evidence"
 * UI needed.
 */
export function mapAgentResultToEvidence(output: unknown): {
  confidence: number | null;
  evidence: EvidenceItem[];
} {
  if (output == null || typeof output !== 'object') {
    return { confidence: null, evidence: [] };
  }

  const obj = output as Record<string, unknown>;

  const confidence = typeof obj.confidence === 'number' ? obj.confidence : null;

  const rawSources = Array.isArray(obj.sources) ? obj.sources : [];
  const evidence: EvidenceItem[] = [];

  for (const raw of rawSources) {
    if (raw && typeof raw === 'object') {
      // search_web-style: {title, url, snippet} -- real URL present.
      const s = raw as Record<string, unknown>;
      const url = typeof s.url === 'string' && s.url.trim() ? s.url : null;
      evidence.push({
        source_type: url ? 'web' : 'document',
        title: typeof s.title === 'string' ? s.title : null,
        url,
        snippet: typeof s.snippet === 'string' ? s.snippet : null,
      });
    } else if (typeof raw === 'string' && raw.trim()) {
      // ask_document / discover_and_answer-style: a plain chunk-text
      // string, no URL -- rendered as plain text, never a fake link.
      evidence.push({
        source_type: 'document',
        title: null,
        url: null,
        snippet: raw,
      });
    }
    // Any other shape (number, null, ...) is silently skipped -- not a
    // real source, nothing to invent in its place.
  }

  return { confidence, evidence };
}
