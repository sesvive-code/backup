export const groups = [
  { name: 'Workspace', links: [
    { key: 'dashboard', title: 'Overview', icon: '◫' },
    { key: 'agent', title: 'AI Agent Workspace', icon: '✧' },
  ]},
  { name: 'Rating intelligence', links: [
    { key: 'ratebooks', title: 'Ratebook Explorer', icon: '▤', kind: 'ratebook' },
    { key: 'tables', title: 'Rate Table Explorer', icon: '▦', kind: 'table' },
    { key: 'routines', title: 'Rate Routine Explorer', icon: '≋', kind: 'routine' },
    { key: 'code', title: 'Code Intelligence', icon: '‹›', kind: 'symbol' },
    { key: 'graph', title: 'Knowledge Graph', icon: '⌘', kind: 'symbol' },
    { key: 'hierarchy', title: 'Knowledge Hierarchy', icon: '≡' },
    { key: 'flow', title: 'Rating Flow', icon: '↳', kind: 'routine' },
    { key: 'impact', title: 'Impact Analysis', icon: '◎' },
    { key: 'comparison', title: 'Ratebook Comparison', icon: '◧', kind: 'ratebook' },
    { key: 'migration', title: 'Validate & Sync', icon: '◇', kind: 'ratebook' },
    { key: 'tests', title: 'AI Test Generator', icon: '⊞', kind: 'table' },
    { key: 'documents', title: 'Document Library', icon: '▱', kind: 'document' },
  ]},
  { name: 'Administration', links: [
    { key: 'ingestion', title: 'Ingestion & Indexes', icon: '⊕' },
    { key: 'history', title: 'Agent Execution History', icon: '◷' },
    { key: 'settings', title: 'AI & Retrieval Settings', icon: '⚙' },
    { key: 'evaluation', title: 'Evaluation & Quality', icon: '◈' },
  ]},
];

export const pages = groups.flatMap(group => group.links);

export const descriptions: Record<string, string> = {
  agent: 'Ask about rating behavior, code identifiers, or dependencies and review the underlying evidence.',
  ratebooks: 'Browse edition metadata, tables, routines, parameter sets, and coverage codes.',
  tables: 'Inspect factor rows and run exact lookups using exported match conditions.',
  routines: 'Review ordered calculation steps and operands in the selected export.',
  code: 'Find Gosu and Java declarations, source excerpts, and syntactic references.',
  graph: 'Explore dependencies and inspect the evidence behind each relationship.',
  hierarchy: 'Browse published RAPTOR summaries and expand them to their original sources.',
  flow: 'Inspect the exported operations for a selected routine.',
  impact: 'Trace reverse dependencies from an indexed artifact.',
  comparison: 'Compare structured records between two indexed ratebook exports.',
  migration: 'Validate an export, review the dry run, and approve a verified local snapshot.',
  tests: 'Generate exact lookup scenarios from exported table rows.',
  documents: 'Browse indexed document sections and original source locations.',
  ingestion: 'Scan read-only source folders, publish structured data, and manage retrieval indexes.',
  history: 'Review saved agent requests, progress, and source citations.',
  settings: 'Check service connectivity, installed models, and retrieval settings.',
  evaluation: 'Measure retrieval precision, recall, and latency against expected source IDs.',
};
