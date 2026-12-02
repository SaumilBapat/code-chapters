export interface FileRecord {
  kind: 'file'; id: string; path: string; sha256: string; size: number;
  language: string; analysis: string; reason: string | null; lines: number;
}
export interface SymbolRecord {
  kind: 'symbol'; id: string; file: string; name: string; symbolKind: string;
  line: number; column: number; start: number; end: number; evidence: string; method: string;
}
export interface PackageRecord {
  kind: 'package'; id: string; name: string; file: string; line: number; start: number; end: number;
}
export interface EdgeRecord {
  kind: 'edge'; id: string; from: string; to: string; relation: string;
  file: string; line: number; method: string; resolved: boolean; alias?: string;
}
export interface Summary {
  kind: 'summary'; files: number; analyzed: number; unsupported: number; excluded: number;
  symbols: number; edges: number; bytes: number; complete: boolean;
}
export interface Snapshot {
  header: Record<string, unknown>; files: FileRecord[]; symbols: SymbolRecord[];
  packages: PackageRecord[]; edges: EdgeRecord[]; summary: Summary;
}
export interface Meta {
  repo: string; name: string; commit: string; createdAt: string; engine?: string;
  sourceUrl?: string; buildCommit?: string;
}
export interface Citation { file: string; line?: number; label?: string }
export interface ArchitectureSection {
  name: string; description: string; files?: string[]; evidence?: Citation[];
}
export interface Analysis {
  status: string; summary?: string; architecture?: string;
  subsystems?: ArchitectureSection[]; useCases?: ArchitectureSection[];
  observations?: ArchitectureSection[]; generatedAt?: string; provider?: string;
  modules?: { file: string; summary: string; responsibilities?: string[]; evidence?: Citation[] }[];
  error?: string;
}

/** Decode native records for display. Analysis and relationships are supplied by Truss. */
export function decodeSnapshot(text: string): Snapshot {
  const records = text.split('\n').filter(line => line.trim()).map(line => JSON.parse(line));
  const header = records[0];
  const summary = records.at(-1) as Summary;
  if (header?.kind !== 'header' || header.schema !== 'code-crawl-truss-ndjson-v1' ||
      summary?.kind !== 'summary' || summary.complete !== true) {
    throw new Error('The crawl did not publish a complete evidence snapshot.');
  }
  const files = records.filter((r): r is FileRecord => r.kind === 'file');
  const symbols = records.filter((r): r is SymbolRecord => r.kind === 'symbol');
  const packages = records.filter((r): r is PackageRecord => r.kind === 'package');
  const edges = records.filter((r): r is EdgeRecord => r.kind === 'edge');
  if (files.length !== summary.files || symbols.length !== summary.symbols || edges.length !== summary.edges ||
      new Set(files.map(f => f.id)).size !== files.length) {
    throw new Error('The evidence inventory does not match its terminal summary.');
  }
  return { header, files, symbols, packages, edges, summary };
}

export const folderOf = (path: string) => path.includes('/') ? path.split('/')[0] : 'Repository root';
export const baseName = (path: string) => path.split('/').at(-1) ?? path;
export const parentName = (path: string) => path.split('/').slice(0, -1).join('/') || 'Repository root';
export const pretty = (n: number) => n.toLocaleString();

/** Present a native semantic checkpoint without changing its coverage or claims. */
export function decodeAnalysis(raw: any): Analysis | null {
  if (!raw || typeof raw !== 'object') return null;
  if (!raw.analysis) return raw as Analysis;
  const a = raw.analysis;
  const evidence: Citation[] = (Array.isArray(a.evidence) ? a.evidence : [])
    .filter((e: any) => typeof e?.path === 'string')
    .map((e: any) => ({ file: e.path, line: e.line, label: e.reason || undefined }));
  return {
    status: raw.status,
    summary: typeof a.summary === 'string' ? a.summary : undefined,
    provider: raw.provider ?? 'External inference provider',
    subsystems: (Array.isArray(a.components) ? a.components : []).map((c: any) => ({
      name: String(c.name ?? ''), description: String(c.purpose ?? ''),
      evidence: evidence.filter(e => c.evidencePaths?.includes(e.file)),
      files: Array.isArray(c.evidencePaths) ? c.evidencePaths : [],
    })).map((c: ArchitectureSection) => ({ ...c, evidence: c.evidence?.length ? c.evidence : c.files?.map(file => ({ file })) })),
    useCases: (Array.isArray(a.useCases) ? a.useCases : []).map((u: any) => ({
      name: String(u.name ?? ''), description: Array.isArray(u.steps) ? u.steps.join(' ') : '',
    })),
    observations: (Array.isArray(a.risks) ? a.risks : []).map((risk: unknown, i: number) => ({
      name: `Observation ${i + 1}`, description: String(risk),
    })),
  };
}
