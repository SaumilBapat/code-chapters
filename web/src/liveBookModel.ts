export type LiveBookStatus = 'running' | 'paused' | 'complete' | 'failed';
export type LiveChapterStatus = 'planned' | 'writing' | 'available' | 'revising';
export type ReaderReviewStatus = 'checking' | 'checked' | 'needs_review';

export interface LiveImage {
  type?: 'image';
  src?: string;
  alt: string;
  caption?: string;
  status?: 'planned' | 'generating' | 'available' | 'failed';
}

export interface LiveBookSource {id?: string; path: string; startLine: number; endLine?: number; excerpt: string; url?: string}

export type LiveBookBlock = {evidenceIds?: string[]} & (
  | {type: 'paragraph'; text: string}
  | {type: 'list'; items: string[]; ordered?: boolean}
  | {type: 'image'} & LiveImage
  | {type: 'diagram'; title: string; caption?: string; nodes: {id: string; label: string; description?: string}[]; edges: {from: string; to: string; label?: string}[]}
  | {type: 'source'; title: string; explanation?: string} & LiveBookSource
  | {type: 'walkthrough'; title: string; introduction?: string; steps: {title: string; explanation: string; code?: string; source?: LiveBookSource}[]; outcome?: string}
  | {type: 'checkpoint'; question: string; answer: string}
);

export interface LiveChapter {
  id: string;
  title: string;
  status: LiveChapterStatus;
  summary?: string;
  revision?: number;
  question?: string;
  opener?: string;
  recap?: string;
  readerReview?: {status: ReaderReviewStatus; issues?: string[]};
  evidence?: (LiveBookSource & {id: string})[];
  illustration?: LiveImage;
  sections?: {id: string; title: string; blocks: LiveBookBlock[]}[];
}

export interface LiveBookActivity {label: string; detail?: string; at?: string}

export interface LiveBook {
  runId?: string;
  revision: number;
  status: LiveBookStatus;
  sourceRepository?: string;
  sourceCommit?: string;
  snapshotSha256?: string;
  updatedAt: string;
  activity: LiveBookActivity;
  history?: LiveBookActivity[];
  title: string;
  subtitle?: string;
  introduction?: string[];
  chapters: LiveChapter[];
  editorialReview?: {remainingIssues?: {chapterId: string; count: number}[]};
  cover?: LiveImage;
}

export function isLiveBook(value: unknown): value is LiveBook {
  if (!value || typeof value !== 'object') return false;
  const book = value as LiveBook;
  return Number.isSafeInteger(book.revision) && book.revision >= 0 &&
    ['running', 'paused', 'complete', 'failed'].includes(book.status) &&
    typeof book.updatedAt === 'string' && Number.isFinite(Date.parse(book.updatedAt)) &&
    typeof book.title === 'string' && typeof book.activity?.label === 'string' &&
    (book.editorialReview?.remainingIssues === undefined ||
      (Array.isArray(book.editorialReview.remainingIssues) && book.editorialReview.remainingIssues.every(
        issue => issue && typeof issue.chapterId === 'string' && Number.isSafeInteger(issue.count) && issue.count >= 0))) &&
    Array.isArray(book.chapters) && book.chapters.every(chapter => chapter && typeof chapter.id === 'string' &&
      typeof chapter.title === 'string' && ['planned', 'writing', 'available', 'revising'].includes(chapter.status) &&
      (chapter.readerReview === undefined || (
        chapter.readerReview && ['checking', 'checked', 'needs_review'].includes(chapter.readerReview.status) &&
        (chapter.readerReview.issues === undefined ||
          (Array.isArray(chapter.readerReview.issues) && chapter.readerReview.issues.every(issue => typeof issue === 'string')))
      )) && (chapter.sections === undefined || Array.isArray(chapter.sections)));
}
