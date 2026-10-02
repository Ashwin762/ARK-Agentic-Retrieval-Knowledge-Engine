/**
 * Pure-function test for mapAgentResultToEvidence -- no test framework
 * is configured in this project (package.json has no jest/vitest), so
 * this is a plain, dependency-free assertion script: run it directly
 * with `npx tsx src/utils/mapAgentResultToEvidence.test.ts` from
 * frontend/. Exits non-zero on any failed assertion.
 *
 * Cases are built from the REAL output shapes read directly from the
 * Python source (see mapAgentResultToEvidence.ts's own docstring for
 * exactly which functions each shape came from) -- not invented.
 */
import { mapAgentResultToEvidence } from './mapAgentResultToEvidence';

let failures = 0;

function assertEqual(actual: unknown, expected: unknown, label: string) {
  const a = JSON.stringify(actual);
  const e = JSON.stringify(expected);
  if (a !== e) {
    failures++;
    console.error(`FAIL: ${label}\n  expected: ${e}\n  actual:   ${a}`);
  } else {
    console.log(`PASS: ${label}`);
  }
}

// 1. search_web's real shape: sources with real URLs -> source_type 'web', url preserved.
assertEqual(
  mapAgentResultToEvidence({
    answer: 'Today\u2019s top headline is X.',
    confidence: 0.82,
    sources: [
      { title: 'Fox News', url: 'https://foxnews.com/story', snippet: 'A farmer spotted...' },
      { title: 'NBC News', url: 'https://nbcnews.com/story2', snippet: 'Marines injured...' },
    ],
  }),
  {
    confidence: 0.82,
    evidence: [
      { source_type: 'web', title: 'Fox News', url: 'https://foxnews.com/story', snippet: 'A farmer spotted...' },
      { source_type: 'web', title: 'NBC News', url: 'https://nbcnews.com/story2', snippet: 'Marines injured...' },
    ],
  },
  'search_web shape: real URLs preserved, source_type=web'
);

// 2. ask_document / discover_and_answer's real shape: plain chunk-text strings, no URL at all.
assertEqual(
  mapAgentResultToEvidence({
    answer: 'ARK is an agentic retrieval engine.',
    sources: ['[ark_overview.pdf] ARK combines lexical, semantic...', '[ark_overview.pdf] The four pillars are...'],
    confidence: 0.91,
  }),
  {
    confidence: 0.91,
    evidence: [
      { source_type: 'document', title: null, url: null, snippet: '[ark_overview.pdf] ARK combines lexical, semantic...' },
      { source_type: 'document', title: null, url: null, snippet: '[ark_overview.pdf] The four pillars are...' },
    ],
  },
  'ask_document/discover_and_answer shape: string sources, no fake URL invented'
);

// 3. transcribe_and_answer_audio / discover_and_answer_audio's real shape: no sources, no confidence key at all.
assertEqual(
  mapAgentResultToEvidence({
    transcript: 'Welcome to the ARK demonstration...',
    duration: 14.1,
    language: 'English',
    answer: 'The demo claims ARK can transcribe real spoken audio.',
  }),
  { confidence: null, evidence: [] },
  'audio tool shape: no confidence/sources fields -> null/empty, nothing invented'
);

// 4. launch_application's real shape: plain result fields only.
assertEqual(
  mapAgentResultToEvidence({
    success: true,
    app_id: 'notepad',
    label: 'Notepad',
    path: 'C:\\Windows\\System32\\notepad.exe',
    pid: 13984,
    still_running_immediately_after_launch: true,
    message: 'Opened Notepad.',
  }),
  { confidence: null, evidence: [] },
  'launch_application shape: no confidence/sources -> null/empty'
);

// 5. Never invents a confidence value even when other numeric fields are present.
assertEqual(
  mapAgentResultToEvidence({ answer: 'x', pid: 123, duration: 4.5 }),
  { confidence: null, evidence: [] },
  'unrelated numeric fields (pid, duration) are never mistaken for confidence'
);

// 6. Malformed/partial source entries are skipped, not crashed on or faked.
assertEqual(
  mapAgentResultToEvidence({
    confidence: 0.5,
    sources: ['a real string source', 42, null, { title: 'no url here' }, { url: '' }],
  }),
  {
    confidence: 0.5,
    evidence: [
      { source_type: 'document', title: null, url: null, snippet: 'a real string source' },
      { source_type: 'document', title: 'no url here', url: null, snippet: null },
      { source_type: 'document', title: null, url: null, snippet: null },
    ],
  },
  'malformed source entries (number, null) skipped; blank url treated as absent, never a fake link'
);

// 7. Non-object / null output.
assertEqual(mapAgentResultToEvidence(null), { confidence: null, evidence: [] }, 'null output');
assertEqual(mapAgentResultToEvidence('a plain string'), { confidence: null, evidence: [] }, 'string output');
assertEqual(mapAgentResultToEvidence({ sources: 'not an array' }), { confidence: null, evidence: [] }, 'non-array sources field');

console.log(`\n${failures === 0 ? 'ALL PASSED' : `${failures} FAILURE(S)`}`);
process.exit(failures === 0 ? 0 : 1);
