import OpenSourceLinks, { sourceRepository } from './OpenSourceLinks';
import { useCallback, useEffect, useRef, useState } from 'react';
import type { RepositoryIndex } from './repositoryRouting';
import CrawlPanel from './CrawlPanel';
import { BrandMark, productName } from './Brand';
import { emptyStats, engagementUrl, PublicationCounts, validStats, type PublicationStats } from './PublicationEngagement';
import './repositoryHome.css';

type Repository = RepositoryIndex['repositories'][number];

function publishedCount(value: unknown): string | null {
  return typeof value === 'number' && Number.isFinite(value) && value >= 0
    ? value.toLocaleString()
    : null;
}

function RepositoryCard({repository, stats, booksEnabled}: {repository: Repository; stats?: PublicationStats; booksEnabled: boolean}) {
  const primaryHref = repository.canonicalBasePath + (repository.bookAvailable || repository.liveBookAvailable || booksEnabled ? '' : '/explore');
  const files = publishedCount(repository.coverage?.files);
  const symbols = publishedCount(repository.coverage?.symbols);
  return <article className="rh-repository" data-testid={'repository-card-' + repository.key}>
    <div className="rh-card-heading">
      <span className="rh-published">Published snapshot</span>
    </div>
    <h2><a href={primaryHref}>{repository.displayName || repository.repository}</a></h2>
    <p className="rh-repository-identity">{repository.repository}</p>
    {stats && <div className="rh-activity"><PublicationCounts stats={stats}/></div>}
    {(files !== null || symbols !== null) && <dl className="rh-coverage" aria-label="Published source coverage">
      {files !== null && <div><dt>Files</dt><dd>{files}</dd></div>}
      {symbols !== null && <div><dt>Declarations</dt><dd>{symbols}</dd></div>}
    </dl>}
    <div className="rh-card-actions">
      <a className="rh-primary" data-testid="repository-open" href={primaryHref}>
        Explore repository
      </a>
    </div>
    <footer className="rh-card-footer">
      {repository.sourceCommit && <span>Source <code title={repository.sourceCommit}>{repository.sourceCommit.slice(0, 7)}</code></span>}
    </footer>
  </article>;
}

export default function RepositoryHome({index}: {index: RepositoryIndex}) {
  const [library, setLibrary] = useState(index);
  const [booksEnabled, setBooksEnabled] = useState(true);
  useEffect(() => {
    const controller = new AbortController();
    void fetch('/api/crawl/healthz', {cache: 'no-store', signal: controller.signal}).then(async response => {
      if (response.ok) {
        const value = await response.json();
        if (typeof value.bookGenerationEnabled === 'boolean') setBooksEnabled(value.bookGenerationEnabled);
      }
    }).catch(() => {});
    return () => controller.abort();
  }, []);
  const [refreshError, setRefreshError] = useState('');
  const [query, setQuery] = useState('');
  const [savedOnly, setSavedOnly] = useState(false);
  const [engagement, setEngagement] = useState<Record<string, PublicationStats> | null>(null);
  const [engagementError, setEngagementError] = useState(false);
  useEffect(() => {
    let disposed = false;
    const controller = new AbortController();
    void fetch(engagementUrl, {credentials: 'same-origin', cache: 'no-store', signal: controller.signal}).then(async response => {
      const value = await response.json();
      if (!response.ok || value.schema !== 'code-chapters-engagement-v1' || !value.publications || !Object.values(value.publications).every(validStats)) throw Error();
      if (!disposed) {setEngagement(value.publications); setEngagementError(false);}
    }).catch(() => {if (!disposed) setEngagementError(true);});
    return () => {disposed = true; controller.abort();};
  }, [library]);
  const search = useRef<HTMLInputElement>(null);
  const normalized = query.trim().toLocaleLowerCase();
  const repositories = library.repositories.filter(repository =>
    `${repository.displayName} ${repository.repository}`.toLocaleLowerCase().includes(normalized) && (!savedOnly || engagement?.[repository.key]?.starred));
  const count = library.repositories.length;
  const refreshLibrary = useCallback(async () => {
    try {
      const response = await fetch('/api/repositories', {cache: 'no-store'});
      if (!response.ok) throw new Error();
      const next = await response.json() as RepositoryIndex;
      if (next.schema !== 'code-crawl-repositories-v1' || !Array.isArray(next.repositories) || next.repositories.some(repository =>
        typeof repository.key !== 'string' || typeof repository.repository !== 'string' || !repository.canonicalBasePath?.startsWith('/') || repository.canonicalBasePath.startsWith('//'))) throw new Error();
      setLibrary(next); setRefreshError('');
    } catch {setRefreshError('Your crawl result is available through its link above. The library could not be refreshed.');}
  }, []);
  function clearSearch() {setQuery(''); search.current?.focus();}
  return <div className="rh-app" data-testid="repository-library">
    <header className="rh-header">
      <a href="/" className="rh-brand" aria-label={`${productName} repository library`}><BrandMark/><span>{productName}<small>Repository library</small></span></a>
      <a className="rh-hub-link" href={sourceRepository}>Source code <span aria-hidden="true">↗</span></a>
    </header>
    <main className="rh-main">
      <section className="rh-introduction" aria-labelledby="repository-library-title">
        <h1 id="repository-library-title">Understand a GitHub repo, from architecture to source</h1>
        <p>Explore a project’s architecture and follow it into verified source files. When AI generation is enabled, read an illustrated guide alongside the atlas.</p>
      </section>
      <CrawlPanel onPublished={refreshLibrary}/>
      <section className="rh-library" aria-label="Published repositories">
        {engagementError && <p role="status">Reader counts are temporarily unavailable.</p>}
        {refreshError && <div className="rh-refresh-error" role="alert"><p>{refreshError}</p><button type="button" onClick={() => {void refreshLibrary();}}>Refresh library</button></div>}
        {count > 0 && <div className="rh-library-toolbar">
          <div className="rh-library-summary" aria-live="polite">{normalized
            ? `${repositories.length} ${repositories.length === 1 ? 'match' : 'matches'} in ${count} published ${count === 1 ? 'repository' : 'repositories'}`
            : `${count} published ${count === 1 ? 'repository' : 'repositories'}`}</div>
          <label className="rh-search"><span>Find a repository</span><div>
            <svg aria-hidden="true" viewBox="0 0 24 24"><circle cx="10.5" cy="10.5" r="6.5"/><path d="m15.5 15.5 5 5"/></svg>
            <input ref={search} type="search" value={query} aria-label="Find a repository" placeholder="Search by name or owner" onChange={event => setQuery(event.target.value)}/>
          </div></label>
          <label className="rh-saved-filter"><input type="checkbox" checked={savedOnly} disabled={!engagement} onChange={event => setSavedOnly(event.target.checked)}/>Starred</label>
        </div>}
        {count === 0 ? <div className="rh-empty" data-testid="repository-empty">
          <h2>No published repositories yet</h2>
          <p>Repository books and architecture atlases will appear here when a crawl has been approved for publication.</p>
        </div> : repositories.length === 0 ? <div className="rh-empty" data-testid="repository-no-matches">
          <h2>{savedOnly ? 'No starred guides here yet' : `No repositories match “${query.trim()}”`}</h2>
          <p>{savedOnly ? 'Star a guide while reading to find it here again.' : 'Try a repository name or its owner.'}</p>
          <button onClick={() => {clearSearch(); setSavedOnly(false);}}>{savedOnly ? 'Show all guides' : 'Clear search'}</button>
        </div> : <div className="rh-repository-grid">{repositories.map(repository => <RepositoryCard repository={repository} booksEnabled={booksEnabled} stats={engagement ? engagement[repository.key] || emptyStats : undefined} key={repository.key}/>)}</div>}
      </section>
      <footer className="rh-page-footer"><p>Published snapshots keep explanations linked to their source. Choose a repository to explore its architecture and available guides.</p><OpenSourceLinks/></footer>
    </main>
  </div>;
}
