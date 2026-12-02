import PublicationEngagement from './PublicationEngagement';
import OpenSourceLinks from './OpenSourceLinks';
import { useEffect, useState } from 'react';
import { BrandMark, productName } from './Brand';
import { chapterSlug } from './bookModel';
import LiveBookApp from './LiveBookApp';
import type { LiveBook } from './liveBookModel';
import type { RepositorySummary } from './repositoryRouting';
import { fetchLiveBook } from './useLiveBook';

type AuthorStatus = 'queued' | 'running' | 'retrying' | 'ready' | 'failed';
type PendingStatus = AuthorStatus | 'loading' | 'empty' | 'unavailable';
type BookState = {status: PendingStatus; interrupted?: boolean} | {status: 'book'; book: LiveBook};

const authorStatuses = new Set<string>(['queued', 'running', 'retrying', 'ready', 'failed']);
const pendingCopy: Record<PendingStatus, {label: string; detail: string; style: string}> = {
  loading: {label: 'Checking book status', detail: '', style: 'running'},
  queued: {label: 'Book queued', detail: 'Writing will start automatically. The book will appear here as chapters become available.', style: 'running'},
  running: {label: 'Writing the book', detail: 'The first draft will appear here as soon as it is available.', style: 'running'},
  retrying: {label: 'Book waiting to resume', detail: 'Writing will retry automatically.', style: 'paused'},
  ready: {label: 'Opening the book', detail: 'This page will update when the published book is available.', style: 'running'},
  failed: {label: 'Book stopped', detail: 'The writing job could not finish. You can explore the repository’s architecture.', style: 'failed'},
  empty: {label: 'No book yet', detail: 'The repository’s architecture is available to explore.', style: 'paused'},
  unavailable: {label: 'Book status unavailable', detail: 'We’ll check again shortly.', style: 'paused'},
};

async function fetchAuthorStatus(repository: RepositorySummary, signal: AbortSignal): Promise<AuthorStatus | 'empty'> {
  const path = '/api/crawl/book-status/' + encodeURIComponent(repository.key);
  const response = await fetch(path, {cache: 'no-store', credentials: 'omit', signal});
  if (response.status === 204 || response.status === 404) return 'empty';
  if (!response.ok) throw Error('Book status could not be reached.');
  // An older route can serve the app document for this previously unknown URL.
  if (response.headers.get('content-type')?.startsWith('text/html')) return 'empty';
  const value: unknown = await response.json();
  if (!value || typeof value !== 'object') throw Error('Invalid book status.');
  const status = value as {status?: unknown; sourceCommit?: unknown; snapshotSha256?: unknown};
  if (typeof status.sourceCommit !== 'string' || typeof status.snapshotSha256 !== 'string' ||
      typeof status.status !== 'string' || !authorStatuses.has(status.status)) throw Error('Invalid book status.');
  if (status.sourceCommit !== repository.sourceCommit || status.snapshotSha256 !== repository.snapshotSha256) return 'empty';
  return status.status as AuthorStatus;
}

export default function RepositoryBookRoute({repository, requestedChapter}: {repository: RepositorySummary; requestedChapter: string}) {
  const [state, setState] = useState<BookState>({status: 'loading'});
  useEffect(() => {
    let request: AbortController | undefined;
    let timer: number | undefined;
    let stopped = false;
    let openedBook = false;

    async function refresh() {
      if (request || stopped || openedBook || document.hidden) return;
      window.clearTimeout(timer);
      const controller = new AbortController();
      request = controller;
      const timeout = window.setTimeout(() => controller.abort(), 15000);
      let delay = 10000;
      try {
        const book = await fetchLiveBook(repository, controller.signal);
        if (stopped) return;
        if (book) {
          if (requestedChapter) {
            const chapter = book.chapters.find(candidate => chapterSlug(candidate.id) === requestedChapter);
            const fragment = chapter ? '#chapter-' + encodeURIComponent(chapter.id) : '#contents';
            history.replaceState(history.state, '', repository.canonicalBasePath + fragment);
          }
          openedBook = true;
          setState({status: 'book', book});
          return;
        }
        const status = await fetchAuthorStatus(repository, controller.signal);
        if (stopped) return;
        setState({status});
        delay = status === 'queued' || status === 'running' || status === 'ready' ? 4000 :
          status === 'retrying' ? 10000 : 25000;
      } catch {
        if (!stopped) setState(previous => previous.status === 'loading' || previous.status === 'unavailable'
          ? {status: 'unavailable'}
          : previous.status === 'book' ? previous : {...previous, interrupted: true});
      } finally {
        window.clearTimeout(timeout);
        request = undefined;
        if (!stopped && !openedBook) timer = window.setTimeout(refresh, delay);
      }
    }

    function refreshWhenVisible() {if (!document.hidden) void refresh();}
    document.addEventListener('visibilitychange', refreshWhenVisible);
    void refresh();
    return () => {
      stopped = true;
      request?.abort();
      window.clearTimeout(timer);
      document.removeEventListener('visibilitychange', refreshWhenVisible);
    };
  }, [repository, requestedChapter]);

  if (state.status === 'book') return <LiveBookApp repository={repository} initialBook={state.book}/>;
  const copy = pendingCopy[state.status];
  return <div className="lb-app" data-testid="book-pending">
    <header className="lb-header">
      <a href="/" className="lb-brand"><BrandMark/><span>{productName}<small>Repository books</small></span></a>
      <nav className="lb-header-links" aria-label="Repository navigation">
        <a href={repository.canonicalBasePath + '/explore'}>Explore architecture <span aria-hidden="true">↗</span></a>
      </nav>
    </header>
    <main className="lb-main">
      <section className="lb-intro lb-pending-intro" aria-labelledby="book-pending-title">
        <span className="bk-label">{repository.repository}</span>
        <h1 id="book-pending-title">{repository.displayName || repository.repository}</h1>
        <div className="lb-progress" role="status" aria-atomic="true">
          <div className="lb-progress-work">
            <strong className={'lb-indicator is-' + copy.style} data-testid="book-pending-status">
              <span aria-hidden="true"/>{copy.label}
            </strong>
            {copy.detail && <p>{copy.detail}</p>}
            {state.interrupted && <p>We couldn’t refresh this status. We’ll check again shortly.</p>}
          </div>
        </div>
      </section>
      <PublicationEngagement repository={repository} title={repository.displayName || repository.repository}/>
      <footer className="lb-footer"><OpenSourceLinks/></footer>
    </main>
  </div>;
}
