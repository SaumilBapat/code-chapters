import type { CatalogEvidence } from './hierarchyModel';

export interface BookConcept {
  id: string;
  term: string;
  definition: string;
  prerequisiteConceptIds: string[];
  evidenceIds: string[];
  chapterId: string;
}
export interface ChapterSummary {
  id: string;
  key: string;
  number: number;
  title: string;
  question: string;
  summary: string;
  objectives: string[];
  prerequisiteConceptIds: string[];
  introducesConceptIds: string[];
}
export interface BookDiagram {
  title: string;
  caption: string;
  nodes: {id: string; label: string; description: string; scopeId?: string; scopeKey?: string; evidenceIds?: string[]}[];
  edges: {from: string; to: string; label: string; kind?: string}[];
}
export interface BookChange {
  id: string;
  title: string;
  summary: string;
  classification: string;
  priority?: string;
  steps: string[];
  checks: string[];
  evidenceIds: string[];
  scopeId: string;
  scopeKey: string;
}
export interface WalkthroughValue {
  label: string;
  value: string;
}
export interface WalkthroughStep {
  id: string;
  title: string;
  explanation: string;
  state?: WalkthroughValue[];
  sourceEvidenceId?: string;
  focusLines?: number[];
}
export interface WalkthroughCase {
  id: string;
  label: string;
  provenance: 'source-inferred' | 'illustrative' | 'observed';
  input?: WalkthroughValue[];
  steps: WalkthroughStep[];
  outcome: string;
  evidenceIds?: string[];
  prediction?: {
    question: string;
    choices: {id: string; label: string; feedback: string}[];
    answerId: string;
  };
}
export interface BookWalkthrough {
  title: string;
  introduction: string;
  cases: WalkthroughCase[];
}
export interface BookIndex {
  schema: 'code-crawl-book-v1';
  edition: string;
  sourceRepository: string;
  sourceCommit: string;
  snapshotSha256: string;
  catalogSha256: string;
  title: string;
  subtitle: string;
  introduction: string[];
  orientation: BookDiagram;
  chapters: ChapterSummary[];
  previousChapterSlugs?: string[];
  concepts: BookConcept[];
  routes: {id: string; label: string; description: string; chapterIds: string[]}[];
  claims: {id: string; text: string; classification: string; evidenceIds: string[]; scopeIds: string[]; premises?: string[]}[];
  changes: BookChange[];
  evidence?: CatalogEvidence[];
  review: Record<string, unknown> & {status: string};
  coverage: Record<string, unknown>;
  reference: Record<string, unknown>;
}
interface BlockMeta {evidenceIds?: string[]; claimIds?: string[]; conceptIds?: string[]}
export type BookBlock = BlockMeta & (
  | {type: 'paragraph'; text: string}
  | {type: 'list'; title?: string; items: string[]; ordered?: boolean}
  | {type: 'concepts'; conceptIds: string[]}
  | ({type: 'diagram'} & BookDiagram)
  | {type: 'flow'; flowId: string; title?: string; introduction?: string}
  | ({type: 'walkthrough'} & BookWalkthrough)
  | {type: 'source'; evidenceId: string; title?: string; annotation: string}
  | {type: 'finding'; observationId: string; title?: string; context: string}
  | {type: 'guarantee'; guaranteeId: string}
  | {type: 'change'; changeId: string}
  | {type: 'checkpoint'; question: string; answer: string}
  | {type: 'note'; title: string; text: string; status?: string}
  | {type: 'explore'; title: string; description: string; scopeId: string; scopeKey: string; lens?: string; flowId?: string}
  | {type: 'deep-dive'; title: string; summary: string; paragraphs: string[]; scopeId: string; scopeKey: string}
);
export interface BookChapter extends ChapterSummary {
  schema: 'code-crawl-chapter-v1';
  edition: string;
  sourceCommit: string;
  snapshotSha256: string;
  sections: {id: string; title: string; blocks: BookBlock[]}[];
  recap: string[];
  nextQuestion: string;
  nextChapterId: string | null;
  previousChapterId: string | null;
  sourceDependencies: unknown[];
  review: Record<string, unknown> & {status: string};
}
export const chapterSlug = (id: string) => id.replace(/^chapter:/, '');
export const chapterId = (slug: string) => slug.startsWith('chapter:') ? slug : `chapter:${slug}`;
export const readableStatus = (value: string) => value.replace(/[-_]/g, ' ');
