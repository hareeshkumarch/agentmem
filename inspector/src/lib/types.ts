export type EntityRef = { id: string; name: string; type: string | null };

export type DisplayStatus = "active" | "superseded" | "expired" | "ended" | "contested" | "retracted";

export type Fact = {
  id: string;
  lineage_id: string;
  scope_id: string;
  subject: EntityRef;
  predicate: string;
  cardinality: "one" | "many";
  object: { value_type: string; entity: EntityRef | null; value: string | number | boolean | null; display: string };
  statement: string;
  confidence: number;
  trust: number;
  status: "asserted" | "contested" | "retracted";
  end_reason: "superseded" | "expired" | "negated" | null;
  display_status: DisplayStatus;
  valid_from: string | null;
  valid_to: string | null;
  valid_from_precision: string;
  recorded_at: string;
  superseded_at: string | null;
  superseded_by: string | null;
  last_confirmed_at: string;
  reinforcement_count: number;
};

export type Operation = {
  id: string;
  seq: number;
  scope_id: string | null;
  kind: string;
  actor: string;
  run_id: string | null;
  step: number | null;
  rule: string;
  fact_ids: string[];
  payload: Record<string, unknown>;
  at: string;
};

export type Source = {
  episode_id: string;
  kind: string;
  author: string | null;
  run_id: string | null;
  step: number | null;
  occurred_at: string;
  span_start: number | null;
  span_end: number | null;
  excerpt: string | null;
  extractor_version: string;
  redacted: boolean;
};

export type Episode = {
  id: string;
  scope_id: string;
  kind: string;
  author: string | null;
  run_id: string | null;
  step: number | null;
  content: string;
  metadata: Record<string, unknown>;
  occurred_at: string;
  recorded_at: string;
  redacted_at: string | null;
};

export type Tombstone = {
  id: string;
  erasure_id: string;
  target_kind: string;
  target_id: string;
  lineage_id: string | null;
  subject_id: string | null;
  predicate: string | null;
  erased_at: string;
};

export type Entity = {
  id: string;
  scope_id: string;
  name: string;
  type: string | null;
  aliases: string[];
  created_at: string;
};

export type EntityTimeline = { entity: EntityRef; facts: Fact[]; tombstones: Tombstone[] };

export type FactProvenance = { fact: Fact; sources: Source[]; episodes: Episode[]; operations: Operation[] };

export type FactHistory = {
  lineage_id: string;
  versions: Fact[];
  operations: Operation[];
  sources: Source[];
  tombstones: Tombstone[];
};

export type RunSummary = {
  run_id: string;
  first_at: string;
  last_at: string;
  max_step: number | null;
  reads: number;
  operations: number;
};

export type ReadRecord = {
  id: string;
  query: string;
  as_of: string | null;
  known_at: string | null;
  at: string;
  facts: Fact[];
  missing_fact_ids: string[];
};

export type StepView = {
  run_id: string;
  step: number;
  steps: number[];
  at: string;
  known: Fact[];
  reads: ReadRecord[];
  operations: Operation[];
  added: Fact[];
  removed: Fact[];
};

export type ScopeView = { id: string; kind: string; name: string; parent_id: string | null; path: string[] };

export type ErasePreview = {
  target: string;
  facts: { id: string; lineage_id: string; statement: string; predicate: string; valid_from: string | null; valid_to: string | null }[];
  entities: { id: string; name: string; orphaned: boolean }[];
  episodes: { id: string; kind: string; action: string; excerpt: string }[];
  scopes: string[];
  reads_to_redact: number;
  probe_count: number;
  limitations: string[];
};

export type EraseReport = {
  erasure_id: string;
  target: string;
  verified: boolean;
  deleted: Record<string, number>;
  redacted: Record<string, number>;
  leftover_rows: Record<string, number>;
  probes: { probe_hash: string; source: string; severity: string; hits: Record<string, number>; vector_hits: number }[];
  advisory_hits: number;
  scanned_scopes: number;
  limitations: string[];
  erased_at: string;
};

export type Scope = { user?: string; agent?: string; session?: string };
