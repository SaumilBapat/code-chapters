import { useEffect, useRef, useState } from 'react';
import { productName } from './Brand';
import './crawlPanel.css';

type BookStatus = 'queued' | 'running' | 'retrying' | 'ready' | 'failed';
type Job = {id: string; repository: string; status: 'queued' | 'running' | 'publishing' | 'ready' | 'failed'; phase: string;
  resultUrl: string | null; error: {code: string; message: string} | null; bookStatus?: BookStatus | null};
type CrawlResponse = {job?: unknown; existing?: unknown; repository?: unknown; resultUrl?: unknown;
  error?: {code?: unknown; message?: unknown}};

const JOBS_URL = '/api/crawl/jobs';
const DRAFT = 'code-crawl-repository-draft-v1';
const TRACKED_JOBS = 'code-crawl-tracked-jobs-v1';
const RECENT_JOBS_LIMIT = 20;
const phases: Record<string, string> = {queued: 'Waiting for the crawler', fetching: 'Fetching public GitHub source', scanning: 'Scanning source files',
  projecting: 'Mapping the architecture', explaining: 'Building the repository guide', validating: 'Checking the snapshot',
  publishing: 'Publishing the snapshot', ready: 'Ready to explore', failed: 'Crawl stopped'};
const bookPhases: Record<BookStatus, string> = {queued: 'Book queued', running: 'Writing the book',
  retrying: 'Book waiting to resume', ready: 'Book ready', failed: 'Book stopped'};
const active = (job: Job) => ['queued', 'running', 'publishing'].includes(job.status);
const bookActive = (job: Job) => job.status === 'ready' &&
  (job.bookStatus === 'queued' || job.bookStatus === 'running' || job.bookStatus === 'retrying');
const isJobId = (value: unknown): value is string => typeof value === 'string' && /^j_[0-9a-f]{32}$/.test(value);
const safeResult = (value: unknown): value is string => typeof value === 'string' && value.startsWith('/') && !value.startsWith('//') && !/[\\\u0000-\u001f\u007f]/.test(value);
const safeDraft = (value: string) => /^(?:https:\/\/github\.com\/)?[a-z0-9][a-z0-9-]{0,38}\/[a-z0-9_][a-z0-9._-]{0,99}\/?$/i.test(value);

function readDraft() {
  try {
    const value = sessionStorage.getItem(DRAFT) ?? '';
    if (safeDraft(value)) return value;
    sessionStorage.removeItem(DRAFT);
  } catch { /* The form also works without browser storage. */ }
  return '';
}

function saveDraft(value: string) {
  try {
    if (safeDraft(value)) sessionStorage.setItem(DRAFT, value);
    else sessionStorage.removeItem(DRAFT);
  } catch { /* The form also works without browser storage. */ }
}

function readTrackedJobs(): string[] {
  try {
    const value: unknown = JSON.parse(localStorage.getItem(TRACKED_JOBS) ?? '[]');
    if (Array.isArray(value)) return [...new Set(value.filter(isJobId))].slice(0, RECENT_JOBS_LIMIT);
  } catch { /* The form also works without browser storage. */ }
  return [];
}

function saveTrackedJobs(ids: string[]) {
  try {localStorage.setItem(TRACKED_JOBS, JSON.stringify(ids));}
  catch { /* Progress can still be followed while the page is open. */ }
}

function isJob(value: unknown): value is Job {
  if (!value || typeof value !== 'object') return false;
  const job = value as Job;
  return isJobId(job.id) && typeof job.repository === 'string' && typeof job.phase === 'string' &&
    ['queued', 'running', 'publishing', 'ready', 'failed'].includes(job.status) &&
    (job.bookStatus == null || Object.hasOwn(bookPhases, job.bookStatus)) &&
    (job.error === null || typeof job.error?.message === 'string');
}

async function fetchJob(id: string, signal: AbortSignal): Promise<Job> {
  const response = await fetch(JOBS_URL + '/' + id, {credentials: 'omit', cache: 'no-store', signal});
  if (!response.ok) throw new Error('Crawl status is unavailable.');
  const value: CrawlResponse | null = await response.json();
  if (!isJob(value?.job) || value.job.id !== id) throw new Error('Crawl status could not be read.');
  return value.job;
}

export default function CrawlPanel({onPublished}: {onPublished: () => void}) {
  const [repository, setRepository] = useState(readDraft);
  const [trackedIds, setTrackedIds] = useState(readTrackedJobs);
  const [jobsById, setJobsById] = useState<Record<string, Job>>({});
  const [progressError, setProgressError] = useState(false);
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState('');
  const [existing, setExisting] = useState<{repository: string; href: string} | null>(null);
  const [newJob, setNewJob] = useState('');
  const pending = useRef<{repository: string; key: string} | null>(null);
  const input = useRef<HTMLInputElement>(null);
  const feedback = useRef<HTMLDivElement>(null);
  const reported = useRef(new Set<string>());

  const pollIds = trackedIds.filter(id => !jobsById[id] || active(jobsById[id]) || bookActive(jobsById[id])).join(',');
  const pollDelay = trackedIds.some(id => !jobsById[id] || active(jobsById[id])) ? 4000 : 10000;
  useEffect(() => {
    if (!pollIds || submitting) return;
    const ids = pollIds.split(',');
    let current: AbortController | null = null;
    let disposed = false;
    async function refresh() {
      if (current || document.visibilityState === 'hidden') return;
      const controller = new AbortController();
      current = controller;
      const timeout = window.setTimeout(() => controller.abort(), 12000);
      try {
        const results = await Promise.allSettled(ids.map(id => fetchJob(id, controller.signal)));
        if (disposed) return;
        const updates = results.flatMap(result => result.status === 'fulfilled' ? [[result.value.id, result.value]] : []);
        if (updates.length) setJobsById(previous => ({...previous, ...Object.fromEntries(updates)}));
        setProgressError(results.some(result => result.status === 'rejected'));
      } finally {
        clearTimeout(timeout);
        current = null;
      }
    }
    const timer = window.setInterval(refresh, pollDelay);
    document.addEventListener('visibilitychange', refresh);
    window.addEventListener('focus', refresh);
    void refresh();
    return () => {
      disposed = true;
      current?.abort();
      clearInterval(timer);
      document.removeEventListener('visibilitychange', refresh);
      window.removeEventListener('focus', refresh);
    };
  }, [pollIds, pollDelay, submitting]);

  useEffect(() => {
    const published = trackedIds.filter(id => jobsById[id]?.status === 'ready' && !reported.current.has(id));
    if (published.length) {
      published.forEach(id => reported.current.add(id));
      onPublished();
    }
  }, [trackedIds, jobsById, onPublished]);

  useEffect(() => {
    const target = error || existing ? feedback.current : newJob ? document.getElementById('crawl-job-' + newJob) : null;
    if (target) {
      target.focus({preventScroll: true});
      target.scrollIntoView({block: 'center', behavior: 'instant'});
    }
  }, [error, existing, newJob]);

  async function submit(event: React.FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (submitting) return;
    const value = repository.trim();
    setError(''); setExisting(null); setNewJob(''); saveDraft(value);
    if (!value) {input.current?.focus(); return;}
    if (pending.current?.repository !== value) pending.current = {repository: value, key: crypto.randomUUID()};
    setSubmitting(true);
    const controller = new AbortController(), timer = window.setTimeout(() => controller.abort(), 35000);
    try {
      const response = await fetch(JOBS_URL, {method: 'POST', credentials: 'omit', cache: 'no-store', signal: controller.signal,
        headers: {'Content-Type': 'application/json'},
        body: JSON.stringify({repository: pending.current.repository, idempotencyKey: pending.current.key})});
      const result: CrawlResponse | null = await response.json().catch(() => null);
      if (response.status === 429 && result?.error?.code === 'queue_full') {
        throw new Error('All 10 crawl slots are in use. Try again once a crawl finishes.');
      }
      if (!response.ok) {
        throw new Error(typeof result?.error?.message === 'string' ? result.error.message : 'The crawl could not be started. Please try again.');
      }
      if (result?.existing === true && typeof result.repository === 'string' && safeResult(result.resultUrl)) {
        setExisting({repository: result.repository, href: result.resultUrl});
        onPublished();
      } else if (isJob(result?.job)) {
        const job = result.job;
        const ids = [...new Set([job.id, ...trackedIds, ...readTrackedJobs()])].slice(0, RECENT_JOBS_LIMIT);
        saveTrackedJobs(ids);
        setTrackedIds(ids);
        setJobsById(previous => ({...previous, [job.id]: job}));
        setNewJob(job.id);
      } else {
        throw new Error('The crawl response could not be confirmed. Please try again to check the same request.');
      }
      pending.current = null;
    } catch (cause) {
      setError(cause instanceof Error && cause.name !== 'AbortError' ? cause.message : 'The request could not be confirmed. Try again to check the same request.');
    } finally {
      clearTimeout(timer);
      setSubmitting(false);
    }
  }

  const jobs = trackedIds.map(id => jobsById[id]).filter(Boolean);
  return <section className="cc-panel" id="crawl" aria-labelledby="crawl-title" data-testid="crawl-panel">
    <span className="rh-eyebrow">Bring a codebase</span>
    <h2 id="crawl-title">Crawl a public GitHub repository</h2>
    <p className="cc-description">Get a source-linked architecture atlas. When enabled by the operator, AI book generation adds an illustrated guide. Published results are public.</p>
    {error && <div className="cc-error" role="alert" tabIndex={-1} ref={feedback}><p>{error}</p></div>}
    <form onSubmit={submit} className="cc-form">
      <label htmlFor="crawl-repository">Public GitHub repository</label>
      <div className="cc-input-row"><input id="crawl-repository" ref={input} type="text" inputMode="url" autoCapitalize="none" autoCorrect="off" spellCheck={false}
        maxLength={300} required value={repository} placeholder="https://github.com/owner/repository" disabled={submitting}
        aria-describedby="crawl-help" onChange={event => {setRepository(event.target.value); setError(''); setExisting(null); pending.current = null;}}/>
        <button className="cc-submit" type="submit" disabled={submitting}>{submitting ? 'Starting crawl…' : 'Start crawl'}</button>
      </div>
      <p id="crawl-help" className="cc-help">Use an owner/repository name or its HTTPS GitHub URL. {productName} reads the source files without running the repository’s code.</p>
    </form>
    {existing && <div className="cc-existing" role="status" tabIndex={-1} ref={feedback}><p><strong>{existing.repository}</strong> is already published.</p><a href={existing.href}>Explore repository <span aria-hidden="true">↗</span></a></div>}
    {trackedIds.length > 0 && <div className="cc-jobs" data-testid="crawl-jobs">
      <h3>Your recent crawls</h3>
      {progressError && <p className="cc-progress" role="status">Crawl progress is temporarily unavailable. We’ll check again shortly.</p>}
      {!progressError && jobs.length === 0 && <p className="cc-progress" role="status">Loading crawl progress…</p>}
      {jobs.length > 0 && <ul>{jobs.map(job => {
        const bookStatus = job.status === 'ready' ? job.bookStatus : null;
        const statusLabel = bookStatus ? bookPhases[bookStatus] : phases[job.phase] ?? 'Crawl in progress';
        const resultLabel = bookStatus === 'ready' ? 'Read the book' : bookActive(job) ? 'Follow book progress' : 'Explore repository';
        return <li key={job.id} id={'crawl-job-' + job.id} tabIndex={-1} data-testid="crawl-job" data-job-id={job.id}>
          <div className="cc-job-heading"><strong>{job.repository}</strong><span className={'cc-job-status cc-status-' + (bookStatus ?? job.status)} role="status">{statusLabel}</span></div>
          {active(job) && <p>Return on this browser to check progress.</p>}
          {job.status === 'failed' && <p className="cc-job-error">{job.error?.message || 'This crawl could not be published. Try starting it again.'}</p>}
          {bookStatus === 'queued' && <p>The atlas is ready. The book will start automatically.</p>}
          {bookStatus === 'running' && <p>Chapters appear as they’re written.</p>}
          {bookStatus === 'retrying' && <p>The book will retry automatically. The atlas is available now.</p>}
          {bookStatus === 'failed' && <p className="cc-job-error">The book could not be finished. The atlas is available.</p>}
          {job.status === 'ready' && safeResult(job.resultUrl) && <a className="cc-result" href={job.resultUrl + (job.bookStatus || job.resultUrl.endsWith('/explore') ? '' : '/explore')}>{resultLabel} <span aria-hidden="true">↗</span></a>}
        </li>;
      })}</ul>}
    </div>}
  </section>;
}
