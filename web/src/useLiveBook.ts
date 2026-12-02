import { useEffect, useState } from 'react';
import { isLiveBook } from './liveBookModel';
import type { LiveBook } from './liveBookModel';
import type { RepositorySummary } from './repositoryRouting';

type Connection = 'connected' | 'unavailable' | 'interrupted';

export async function fetchLiveBook(repository: RepositorySummary, signal: AbortSignal): Promise<LiveBook | null> {
  const response = await fetch(repository.apiBasePath + '/live-book', {cache: 'no-store', signal});
  if (response.status === 204) return null;
  if (!response.ok) throw Error('The current book could not be reached.');
  const next: unknown = await response.json();
  if (!isLiveBook(next) ||
      (next.sourceRepository !== undefined &&
        (typeof next.sourceRepository !== 'string' || next.sourceRepository.toLowerCase() !== repository.repository.toLowerCase())) ||
      (next.sourceCommit !== undefined && next.sourceCommit !== repository.sourceCommit) ||
      (next.snapshotSha256 !== undefined && next.snapshotSha256 !== repository.snapshotSha256)) {
    throw Error('The current book has invalid publication metadata.');
  }
  return next;
}

export function useLiveBook(repository: RepositorySummary, initialBook: LiveBook) {
  const [book, setBook] = useState(initialBook);
  const [connection, setConnection] = useState<Connection>('connected');
  const [attempt, setAttempt] = useState(0);

  useEffect(() => {
    let request: AbortController | undefined;
    let nextPoll: number | undefined;
    let stopped = false;

    async function refresh() {
      if (request || stopped || document.hidden) return;
      window.clearTimeout(nextPoll);
      const controller = new AbortController();
      request = controller;
      const timeout = window.setTimeout(() => controller.abort(), 15000);
      let delay = 5000;
      try {
        const next = await fetchLiveBook(repository, controller.signal);
        if (stopped) return;
        if (!next) {
          setConnection('unavailable');
          delay = 25000;
          return;
        }
        setConnection('connected');
        setBook(previous => {
          if (next.runId === previous.runId) return next.revision > previous.revision ? next : previous;
          const difference = Date.parse(next.updatedAt) - Date.parse(previous.updatedAt);
          return difference > 0 || (difference === 0 && next.revision > previous.revision) ? next : previous;
        });
        delay = next.status === 'running' ? 4000 : 25000;
      } catch {
        if (!stopped) setConnection('interrupted');
      } finally {
        window.clearTimeout(timeout);
        request = undefined;
        if (!stopped) nextPoll = window.setTimeout(refresh, delay);
      }
    }

    function refreshWhenVisible() {if (!document.hidden) void refresh();}
    document.addEventListener('visibilitychange', refreshWhenVisible);
    if (attempt) void refresh();
    else nextPoll = window.setTimeout(refresh, initialBook.status === 'running' ? 4000 : 25000);
    return () => {
      stopped = true;
      request?.abort();
      window.clearTimeout(nextPoll);
      document.removeEventListener('visibilitychange', refreshWhenVisible);
    };
  }, [repository, initialBook.status, attempt]);

  return {book, connection, retry: () => setAttempt(value => value + 1)};
}
