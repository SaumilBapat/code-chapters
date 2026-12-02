export interface RepositoryRoutes {
  schema: 'code-crawl-routes-v1'; repository: string; sourceCommit: string; snapshotSha256: string;
  defaultEdition: string | null; canonicalBasePath: string; aliases: string[];
  chapters: {id: string; slug: string}[]; referenceSections: string[]; exploreKinds: string[]; rootScopeKey?: string | null;
  apiBasePath: string;
}
export interface RepositorySummary {
  key: string; repository: string; displayName: string; apiBasePath: string; canonicalBasePath: string; aliases: string[];
  sourceCommit: string; snapshotSha256: string; rootScopeKey?: string | null; defaultEdition: string | null; bookAvailable: boolean; liveBookAvailable?: boolean;
  coverage: {files?: number; symbols?: number; analyzed?: number; unsupported?: number};
}
export interface RepositoryIndex {schema: 'code-crawl-repositories-v1'; defaultRepositoryKey: string; repositories: RepositorySummary[]}
export interface RepositoryPath {surface: 'legacy' | 'read' | 'explore' | 'reference' | 'source' | 'unknown'; chapter?: string; reference?: string; scopeId?: string; file?: string}
let routes: RepositoryRoutes;
const HISTORICAL_REFERENCE_SECTIONS = new Set(['glossary', 'sources', 'evidence', 'edition']);
export function configureRepositoryRoutes(value: RepositoryRoutes) {
  if (value.schema !== 'code-crawl-routes-v1' || typeof value.repository !== 'string' || !value.repository || value.repository.length > 512 || /[\u0000-\u001f\u007f]/.test(value.repository) ||
      !/^\/[a-z0-9][a-z0-9._/-]*$/.test(value.canonicalBasePath) || !Array.isArray(value.aliases) ||
      !Array.isArray(value.chapters) || !Array.isArray(value.referenceSections) || !Array.isArray(value.exploreKinds) ||
      !/^[0-9a-f]{40}$/.test(value.sourceCommit) || !/^[0-9a-f]{64}$/.test(value.snapshotSha256) ||
      !/^\/api\/repositories\/(?:[0-9a-f]{2})+$/.test(value.apiBasePath)) throw Error('Repository routing metadata is unavailable or invalid.');
  for (const base of [value.canonicalBasePath, ...value.aliases]) {
    if (!base.startsWith('/') || base.startsWith('//') || base.endsWith('/') || base.split('/').slice(1).some(part => !part || part === '.' || part === '..' || !/^[a-z0-9._-]+$/.test(part))) throw Error('Invalid published repository path.');
  }
  routes = value;
}
export function repositoryRoutes() {if (!routes) throw Error('Repository routes are not loaded.'); return routes;}
export function repositoryBase() {return repositoryRoutes().canonicalBasePath;}
export function repositoryApi(path: string) {
  if (!path.startsWith('/api/')) throw Error('Expected a repository API path.');
  return repositoryRoutes().apiBasePath + path.slice(4);
}
export function repositoryHref(suffix = '') {return repositoryBase() + (suffix ? '/' + suffix : '');}
export function encodedSegments(value: string) {return value.split('/').map(segment => encodeURIComponent(segment)).join('/');}
export function parseRepositoryPath(pathname: string): RepositoryPath {
  if (pathname === '/' || pathname === '/index.html') return {surface: 'legacy'};
  const bases = [repositoryBase(), ...repositoryRoutes().aliases].sort((a, b) => b.length - a.length);
  const base = bases.find(item => pathname === item || pathname.startsWith(item + '/'));
  if (!base) return {surface: 'unknown'};
  const tail = pathname.slice(base.length).replace(/^\//, '');
  if (!tail) return {surface: 'read'};
  let parts: string[];
  try {parts = tail.split('/').map(decodeURIComponent);} catch {return {surface: 'unknown'};}
  if (parts.some(part => !part || part === '.' || part === '..' || /[\\/\u0000-\u001f\u007f]/.test(part))) return {surface: 'unknown'};
  if (parts[0] === 'chapters' && parts.length === 2) return {surface: 'read', chapter: parts[1]};
  if (parts[0] === 'reference' && (parts.length === 1 || parts.length === 2 &&
      (HISTORICAL_REFERENCE_SECTIONS.has(parts[1]) || repositoryRoutes().referenceSections.includes(parts[1])))) {
    return {surface: 'reference', reference: parts[1] ?? 'glossary'};
  }
  if (parts[0] === 'explore') {
    if (parts.length === 1) return {surface: 'explore'};
    if (parts.length > 2 && repositoryRoutes().exploreKinds.includes(parts[1])) return {surface: 'explore', scopeId: parts[1] + ':' + parts.slice(2).join('/')};
  }
  if (parts[0] === 'source' && parts.length > 1) return {surface: 'source', file: parts.slice(1).join('/')};
  return {surface: 'unknown'};
}
export function scopeIdFromKey(key: string): string {
  if (!/^(?:[0-9a-f]{2}){1,1024}$/.test(key)) return '';
  try {return new TextDecoder('utf-8', {fatal: true}).decode(new Uint8Array(key.match(/../g)!.map(byte => parseInt(byte, 16))));} catch {return '';}
}
export function scopeHref(key = '', source = false): string {
  const id = scopeIdFromKey(key);
  if (!key || key === repositoryRoutes().rootScopeKey) return repositoryHref('explore');
  if (!id) throw Error('The architecture scope selector is invalid.');
  const split = id.indexOf(':');
  const kind = id.slice(0, split), tail = id.slice(split + 1);
  if (split < 1 || !tail || !repositoryRoutes().exploreKinds.includes(kind) ||
      tail.split('/').some(part => !part || part === '.' || part === '..' || /[\\\u0000-\u001f\u007f]/.test(part))) throw Error('The architecture scope identity is invalid.');
  if (source && kind === 'file') return repositoryHref('source/' + encodedSegments(tail));
  return repositoryHref('explore/' + encodeURIComponent(kind) + '/' + encodedSegments(tail));
}
export function assertRepositoryIdentity(meta: Record<string, any>) {
  const published = repositoryRoutes();
  if (published.repository !== (meta.repo ?? meta.repository) || published.sourceCommit !== meta.commit || published.snapshotSha256 !== meta.snapshotSha256) throw Error('Repository routes and source belong to different published editions.');
}
