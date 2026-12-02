import { lazy, Suspense } from 'react';
import { createRoot } from 'react-dom/client';
import RepositoryBookRoute from './RepositoryBookRoute';
import RepositoryHome from './RepositoryHome';
import { productName } from './Brand';
import type { RepositoryIndex, RepositorySummary, RepositoryRoutes } from './repositoryRouting';
import { configureRepositoryRoutes, repositoryHref } from './repositoryRouting';
import { readBookRoute } from './bookNavigation';
import { pyramidUrl, readPyramidLocation } from './pyramidNavigation';
import { linkState } from './appNavigation';
import './book.css';
import './readingTheme.css';

const Atlas = lazy(() => import('./PyramidApp'));
const root = createRoot(document.getElementById('root')!);
root.render(<main className="bk-loading"><h1>Opening {productName}</h1><p>Loading the repository library.</p></main>);
async function start() {
  const response = await fetch('/api/repositories');
  if (!response.ok) throw Error('The repository library is unavailable.');
  const index = await response.json() as RepositoryIndex;
  if (index.schema !== 'code-crawl-repositories-v1' || !Array.isArray(index.repositories)) throw Error('The repository library has invalid publication metadata.');
  const bases = new Set<string>(), keys = new Set<string>();
  for (const entry of index.repositories) {
    if (!entry.key || keys.has(entry.key) || !Array.isArray(entry.aliases)) throw Error('The repository library contains ambiguous identities.');
    keys.add(entry.key);
    for (const base of [entry.canonicalBasePath, ...entry.aliases]) {
      if (!base || base === '/' || bases.has(base)) throw Error('The repository library contains ambiguous paths.');
      bases.add(base);
    }
  }
  const legacyKeys = ['view', 'chapter', 'route', 'scope', 'selected', 'lens', 'flow', 'observation', 'source', 'file', 'relation', 'evidence', 'tab', 'q', 'edition'];
  const legacy = (location.pathname === '/' || location.pathname === '/index.html') && legacyKeys.some(key => new URLSearchParams(location.search).has(key));
  if ((location.pathname === '/' || location.pathname === '/index.html') && !legacy) {
    document.title = `${productName} | Repository library`;
    if (location.pathname !== '/') history.replaceState(history.state, '', '/');
    root.render(<RepositoryHome index={index}/>); return;
  }
  const entry = legacy ? index.repositories.find(item => item.key === index.defaultRepositoryKey) : index.repositories.find(item => [item.canonicalBasePath, ...item.aliases].some(base => location.pathname === base || location.pathname.startsWith(base + '/')));
  if (!entry) throw Error('This repository is not published in the library.');
  await openRepository(entry);
  document.title = `${entry.displayName || entry.repository} | ${productName}`;
  const route = readBookRoute();
  if (route.view !== 'explore') {
    const fragment = route.view === 'reference' ? '#contents'
      : route.chapter ? '#chapter-' + encodeURIComponent(route.chapter)
      : location.hash === '#live-book-contents' ? '#contents' : location.hash;
    history.replaceState(history.state, '', repositoryHref() + fragment);
    root.render(<RepositoryBookRoute repository={entry} requestedChapter={route.chapter}/>);
    return;
  }
  const href = pyramidUrl(readPyramidLocation());
  // Canonical migration replaces the entry so Back preserves the route the reader came from.
  history.replaceState({...history.state, ...linkState(href)}, '', href);
  root.render(<Suspense fallback={<main className="bk-loading"><h1>Opening repository architecture</h1></main>}><Atlas/></Suspense>);
}
async function openRepository(entry: RepositorySummary) {
  if (!/^\/api\/repositories\/(?:[0-9a-f]{2})+$/.test(entry.apiBasePath)) throw Error('The repository API path is invalid.');
  const response = await fetch(entry.apiBasePath + '/routes');
  if (!response.ok) throw Error('This repository has no published routes.');
  const routes = await response.json() as RepositoryRoutes;
  if (routes.repository !== entry.repository || routes.sourceCommit !== entry.sourceCommit || routes.snapshotSha256 !== entry.snapshotSha256 || routes.defaultEdition !== entry.defaultEdition ||
      routes.rootScopeKey !== entry.rootScopeKey || routes.canonicalBasePath !== entry.canonicalBasePath || JSON.stringify(routes.aliases) !== JSON.stringify(entry.aliases)) throw Error('Repository routes and the library index belong to different publications.');
  configureRepositoryRoutes({...routes, apiBasePath: entry.apiBasePath});
}
start().catch(reason => root.render(<main className="bk-error" data-testid="repository-error"><h1>This repository could not be opened</h1><p>{reason.message}</p><button onClick={() => location.reload()}>Retry</button><a href="/">Return to the repository library</a></main>));
