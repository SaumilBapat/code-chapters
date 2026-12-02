// Keep live reading state per browser-history entry. Scroll updates go to session
// storage rather than replaceState, whose frequency Safari limits.
export interface ReaderSnapshot {y: number; open: string[]}
const prefix = 'code-crawl-reader-state-v1:';
const recentKey = prefix + 'entries';
const snapshots = new Map<string, ReaderSnapshot>();
let captureOutgoing: (() => void) | undefined;
const validEntry = (value: unknown): value is string => typeof value === 'string' && value.length > 0 && value.length < 160;

export function observeReaderDeparture(capture: () => void) {
  captureOutgoing = capture;
  return () => {if (captureOutgoing === capture) captureOutgoing = undefined;};
}

export function flushReaderSnapshot() {captureOutgoing?.();}

export function readerEntry() {
  if (validEntry(history.state?.readerNavigation)) return history.state.readerNavigation as string;
  const entry = crypto.randomUUID();
  history.replaceState({...history.state, readerNavigation: entry}, '', location.href);
  return entry;
}

export function currentReaderSnapshot(): ReaderSnapshot {
  return {y: window.scrollY, open: [...document.querySelectorAll<HTMLDetailsElement>('details[data-book-detail][open]')]
    .map(detail => detail.dataset.bookDetail!).slice(0, 100)};
}

export function saveReaderSnapshot(entry: string, snapshot: ReaderSnapshot) {
  snapshots.set(entry, snapshot);
  if (snapshots.size > 128) snapshots.delete(snapshots.keys().next().value!);
  try {
    // Maintain the bounded index only when visiting a new history entry.
    if (sessionStorage.getItem(prefix + entry) === null) {
      const previous = JSON.parse(sessionStorage.getItem(recentKey) ?? '[]');
      const recent: string[] = Array.isArray(previous) ? previous.filter(validEntry).filter(id => id !== entry) : [];
      recent.push(entry);
      while (recent.length > 128) sessionStorage.removeItem(prefix + recent.shift());
      sessionStorage.setItem(recentKey, JSON.stringify(recent));
    }
    sessionStorage.setItem(prefix + entry, JSON.stringify(snapshot));
  } catch { /* In-memory state still works when session storage is unavailable. */ }
}

export function storedReaderSnapshot(entry: string): ReaderSnapshot | undefined {
  const memory = snapshots.get(entry);
  if (memory) return memory;
  try {
    const value = JSON.parse(sessionStorage.getItem(prefix + entry) ?? 'null');
    if (value && Number.isFinite(value.y) && value.y >= 0 && Array.isArray(value.open) && value.open.length <= 100 &&
        value.open.every((id: unknown) => typeof id === 'string' && id.length < 512)) return value;
  } catch { /* URL and history state retain the explicit navigation fallback. */ }
}

export function rememberPage() {
  const entry = readerEntry();
  const snapshot = currentReaderSnapshot();
  saveReaderSnapshot(entry, snapshot);
  history.replaceState({...history.state, readerY: snapshot.y, readerOpen: snapshot.open}, '', location.href);
}
