import { chapterSlug } from './bookModel';
import { contextualHref, linkState } from './appNavigation';
import { parseRepositoryPath, repositoryHref, repositoryRoutes, scopeHref } from './repositoryRouting';

export interface BookRoute {
  view: 'read' | 'explore' | 'reference'; chapter: string; section: string; route: string; reference: string;
  query: string; concept: string; evidence: string; position: number; returnTo: string; returnLabel: string;
  edition: string; flow: string; step: string; open: string;
}
export function safeReturn(value: string): string {
  if (!value.startsWith('/') || value.startsWith('//') || /[\\\u0000-\u001f\u007f]/.test(value)) return '';
  try {
    const url = new URL(value, location.origin);
    if (url.origin !== location.origin) return '';
    const path = parseRepositoryPath(url.pathname);
    if (path.surface === 'legacy') {
      if (!['read', 'reference'].includes(url.searchParams.get('view') ?? 'read')) return '';
    } else if (path.surface !== 'read' && path.surface !== 'reference') return '';
    return url.pathname + url.search + url.hash;
  } catch { return ''; }
}
export function readBookRoute(input = new URL(location.href), saved = history.state): BookRoute {
  const p = input.searchParams, path = parseRepositoryPath(input.pathname);
  const requested = p.get('view');
  const legacy = ['scope', 'selected', 'lens', 'flow', 'observation', 'source', 'file', 'relation', 'evidence', 'tab', 'q'].some(key => p.has(key));
  const view = path.surface === 'reference' ? 'reference' : ['explore', 'source'].includes(path.surface) ? 'explore' : path.surface === 'read' ? 'read' : requested === 'reference' ? 'reference' : requested === 'explore' || (!requested && legacy) ? 'explore' : 'read';
  const chapter = chapterSlug(path.surface === 'legacy' ? p.get('chapter') ?? '' : path.chapter ?? '');
  if (path.surface === 'unknown') throw Error('This repository page is not published.');
  if (path.surface !== 'legacy' && ((requested && requested !== view) || p.has('chapter') && chapterSlug(p.get('chapter')!) !== chapter ||
      p.has('ref') && path.surface === 'reference' && p.get('ref') !== (path.reference ?? 'glossary') ||
      view !== 'explore' && (p.has('scope') || p.has('file')))) throw Error('The URL path and repository page selectors disagree.');
  let section = p.get('section') ?? '';
  if (view === 'read' && input.hash) {try {section = decodeURIComponent(input.hash.slice(1));} catch {section = '';}}
  const returning = saved?.readerReturn;
  return {
    // Earlier links selected chapter subsets. Keep their chapter and passage,
    // while converging on the book's single complete reading sequence.
    view, chapter, section, route: 'learn', reference: path.reference ?? p.get('ref') ?? 'glossary',
    query: p.get('q') ?? '', concept: p.get('concept') ?? '', evidence: p.get('evidence') ?? '',
    position: Math.max(0, Math.min(1000000, Number(p.get('y')) || 0)),
    returnTo: safeReturn(p.get('return') ?? returning?.href ?? ''), returnLabel: (p.get('returnLabel') ?? returning?.label ?? '').slice(0, 200),
    edition: p.get('edition') ?? '', flow: p.get('flow') ?? '', step: p.get('step') ?? '', open: (p.get('open') ?? '').slice(0, 6000),
  };
}
function returnContext(href: string): ReturnType<typeof linkState> {
  // Generic contents links may share this address, but the active excursion's
  // history entry owns its saved parent passage, including nested returns.
  const returning = history.state?.readerReturn;
  return returning?.href === href ? returning.state ?? {} : linkState(href);
}
export function canonicalReturn(value: string, depth = 0, context = returnContext(value)): string {
  const safe = safeReturn(value);
  if (!safe || depth > 3) return '';
  const url = new URL(safe, location.origin);
  const path = parseRepositoryPath(url.pathname);
  // Private reading context belongs to the old address too. Transfer it when
  // stripping legacy selectors, including a source → reference → chapter return.
  const state = {...context};
  if (state.readerReturn) {
    const returning = state.readerReturn;
    const href = canonicalReturn(returning.href, depth + 1, returning.state);
    if (href) state.readerReturn = {...returning, href, state: {...linkState(href)}};
    else delete state.readerReturn;
  }
  if (path.surface !== 'legacy' && !['view', 'chapter', 'ref', 'route', 'y', 'open', 'return', 'section'].some(key => url.searchParams.has(key))) return contextualHref(safe, state);
  const route = readBookRoute(url, null);
  const href = bookUrl(route, depth + 1);
  const migrated = {...linkState(href), ...state};
  // Explicit legacy URL state retains precedence over private saved state.
  if (url.searchParams.has('y')) migrated.readerY = route.position;
  if (url.searchParams.has('open')) migrated.readerOpen = route.open.split(',').filter(Boolean);
  if (url.searchParams.has('return')) migrated.readerReturn = linkState(href).readerReturn;
  return contextualHref(href, migrated);
}
export function bookUrl(route: Partial<BookRoute>, depth = 0): string {
  const p = new URLSearchParams();
  const view = route.view ?? 'read';
  let path = view === 'reference' ? repositoryHref('reference' + (route.reference && route.reference !== 'glossary' ? '/' + encodeURIComponent(route.reference) : '')) : view === 'explore' ? repositoryHref('explore') : repositoryHref(route.chapter ? 'chapters/' + encodeURIComponent(chapterSlug(route.chapter)) : '');
  if (route.query) p.set('q', route.query);
  if (route.concept) p.set('concept', route.concept);
  if (route.evidence) p.set('evidence', route.evidence);
  if (route.edition && route.edition !== repositoryRoutes().defaultEdition) p.set('edition', route.edition);
  if (route.flow) p.set('flow', route.flow);
  if (route.step) p.set('step', route.step);
  if (p.size) path += '?' + p;
  if (route.section && view === 'read') path += '#' + encodeURIComponent(route.section);
  const state: ReturnType<typeof linkState> = {};
  if (route.position !== undefined) state.readerY = route.position;
  if (route.open !== undefined) state.readerOpen = route.open.split(',').filter(Boolean);
  const returning = canonicalReturn(route.returnTo ?? '', depth);
  if (returning) state.readerReturn = {href: returning, label: route.returnLabel ?? '', state: {...linkState(returning)}};
  return contextualHref(path, state);
}
export function exploreUrl(options: {scopeKey?: string; lens?: string; flowId?: string; source?: boolean; line?: number; returnTo: string; returnLabel: string}): string {
  const p = new URLSearchParams();
  if (options.lens && options.lens !== 'structure') p.set('lens', options.lens);
  if (options.flowId) p.set('flow', options.flowId);
  let href = scopeHref(options.scopeKey, options.source);
  if (p.size) href += '?' + p;
  if (options.line) href += '#L' + Math.max(1, Math.floor(options.line));
  const returning = canonicalReturn(options.returnTo);
  return contextualHref(href, returning ? {readerReturn: {href: returning, label: options.returnLabel, state: {...linkState(returning)}}} : {});
}
export function rememberReading(url: string, edition: string): void {
  try {sessionStorage.setItem(`code-crawl-reading:${edition}`, JSON.stringify({href: url, state: linkState(url)}));} catch { /* The current history entry remains usable without storage. */ }
}
export function lastReading(edition: string): string {
  try {
    const raw = sessionStorage.getItem(`code-crawl-reading:${edition}`) ?? '';
    if (raw.startsWith('/')) return canonicalReturn(raw); // Earlier reader bookmark format.
    const saved = JSON.parse(raw);
    return canonicalReturn(saved.href ?? '', 0, saved.state ?? {});
  } catch {return '';}
}
