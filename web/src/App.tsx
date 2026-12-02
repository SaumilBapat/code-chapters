import { useEffect, useMemo, useRef, useState } from 'react';
import { baseName, decodeAnalysis, decodeSnapshot, folderOf, parentName, pretty } from './model';
import type { Analysis, ArchitectureSection, Citation, EdgeRecord, FileRecord, Meta, Snapshot, SymbolRecord } from './model';

type Tab = 'overview' | 'map' | 'source' | 'evidence';
type Navigation = { tab: Tab; file: string; folder: string; line: number; zoom: number; query: string };
const tabs: { id: Tab; label: string; icon: string }[] = [
  { id: 'overview', label: 'Overview', icon: 'overview' },
  { id: 'map', label: 'Dependencies', icon: 'map' },
  { id: 'source', label: 'Source', icon: 'source' },
  { id: 'evidence', label: 'Crawl evidence', icon: 'check' },
];
function readNavigation(): Navigation {
  const p = new URLSearchParams(location.search);
  const rawTab = p.get('tab');
  const rawZoom = Number(p.get('zoom') ?? '1');
  return { tab: tabs.some(t => t.id === rawTab) ? rawTab as Tab : 'overview',
    file: p.get('file') ?? '', folder: p.get('folder') ?? '',
    line: Math.max(0, Number(p.get('line')) || 0),
    zoom: Number.isFinite(rawZoom) ? Math.max(.75, Math.min(1.75, rawZoom)) : 1,
    query: p.get('q') ?? '' };
}
function Icon({ kind, size = 18 }: { kind: string; size?: number }) {
  const paths: Record<string, string> = {
    map: 'M5 5h4v4H5zM15 15h4v4h-4zM15 5h4v4h-4zM9 7h6M7 9v8h8',
    source: 'm8 5-6 7 6 7m8-14 6 7-6 7m-3-16-2 18',
    overview: 'M3 3h7v7H3zM14 3h7v7h-7zM3 14h7v7H3zM14 14h7v7h-7z',
    search: 'M16 16l5 5M18 10a8 8 0 1 1-16 0 8 8 0 0 1 16 0',
    file: 'M6 2h8l4 4v16H6zM14 2v5h4M9 12h6M9 16h6',
    close: 'm5 5 14 14M5 19 19 5', menu: 'M3 6h18M3 12h18M3 18h18',
    check: 'm4 12 5 5L20 6', download: 'M12 3v12m-5-5 5 5 5-5M4 16v5h16v-5',
  };
  return <svg width={size} height={size} viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.6" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true"><path d={paths[kind] ?? paths.file}/></svg>;
}

export default function App() {
  const [snapshot, setSnapshot] = useState<Snapshot | null>(null);
  const [meta, setMeta] = useState<Meta | null>(null);
  const [analysis, setAnalysis] = useState<Analysis | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState('');
  const [nav, setNav] = useState(readNavigation);
  const query = nav.query;
  const [explorer, setExplorer] = useState(false);
  const [source, setSource] = useState('');
  const [sourcePath, setSourcePath] = useState('');
  const [sourceState, setSourceState] = useState<'idle' | 'loading' | 'verified' | 'unverified' | 'error'>('idle');
  const [sourceError, setSourceError] = useState('');
  const [copied, setCopied] = useState(false);
  const zoom = nav.zoom;
  const [showAll, setShowAll] = useState(false);
  const sourcePanel = useRef<HTMLDivElement>(null);
  const mapPanel = useRef<HTMLDivElement>(null);

  function load() {
    setLoading(true); setError('');
    Promise.all([
      fetch('/api/snapshot').then(r => { if (!r.ok) throw new Error('The native crawl snapshot is unavailable.'); return r.text(); }).then(decodeSnapshot),
      fetch('/api/meta').then(r => { if (!r.ok) throw new Error('Snapshot metadata is unavailable.'); return r.json() as Promise<Meta>; }),
    ]).then(([s, m]) => { setSnapshot(s); setMeta(m); })
      .catch(e => setError(e.message)).finally(() => setLoading(false));
    fetch('/api/analysis').then(r => r.ok ? r.json() : null).then(decodeAnalysis).then(setAnalysis).catch(() => setAnalysis(null));
  }
  useEffect(load, []);
  useEffect(() => {
    const restore = () => { setNav(readNavigation()); setShowAll(false); };
    addEventListener('popstate', restore); return () => removeEventListener('popstate', restore);
  }, []);
  function navigate(next: Partial<Navigation>, options: { replace?: boolean; keepExplorer?: boolean } = {}) {
    const value = { ...nav, ...next };
    if (next.file !== undefined && next.line === undefined) value.line = 0;
    if (next.file !== undefined && next.file !== nav.file && next.zoom === undefined) value.zoom = 1;
    const p = new URLSearchParams();
    if (value.tab !== 'overview') p.set('tab', value.tab);
    if (value.file) p.set('file', value.file);
    if (value.folder) p.set('folder', value.folder);
    if (value.line) p.set('line', String(value.line));
    if (value.zoom !== 1) p.set('zoom', String(value.zoom));
    if (value.query) p.set('q', value.query);
    const url = p.size ? `/?${p}` : '/';
    const preservedFraming = (next.file === undefined || next.file === nav.file) && next.zoom === undefined ? history.state?.mapScroll : undefined;
    if (`${location.pathname}${location.search}` !== url) {
      if (options.replace) history.replaceState({ ...history.state, mapScroll: preservedFraming }, '', url);
      else history.pushState({ mapScroll: preservedFraming }, '', url);
    }
    setNav(value); if (!options.keepExplorer) setExplorer(false); setShowAll(false);
    if (value.tab !== nav.tab || value.file !== nav.file || value.folder !== nav.folder) window.scrollTo({ top: 0, left: 0 });
  }
  const files = snapshot?.files ?? [];
  const fileByPath = useMemo(() => new Map(files.map(f => [f.path, f])), [files]);
  const selected = fileByPath.get(nav.file);
  const activeSource = sourcePath === selected?.path ? source : '';
  const activeSourceState = sourcePath === selected?.path ? sourceState : 'loading';
  const missing = !!nav.file && !selected;
  const symbolsByFile = useMemo(() => {
    const result = new Map<string, SymbolRecord[]>();
    for (const s of snapshot?.symbols ?? []) result.set(s.file, [...(result.get(s.file) ?? []), s]);
    return result;
  }, [snapshot]);
  const symbols = selected ? symbolsByFile.get(selected.path) ?? [] : [];
  const groups = useMemo(() => {
    const result = new Map<string, FileRecord[]>();
    for (const f of files) result.set(folderOf(f.path), [...(result.get(folderOf(f.path)) ?? []), f]);
    return [...result].sort((a, b) => b[1].length - a[1].length);
  }, [files]);
  const filtered = useMemo(() => files.filter(f => (!nav.folder || folderOf(f.path) === nav.folder) &&
    (f.path.toLowerCase().includes(query.toLowerCase()) || (symbolsByFile.get(f.path) ?? []).some(s => s.name.toLowerCase().includes(query.toLowerCase()))))
    .sort((a, b) => a.path.localeCompare(b.path)), [files, nav.folder, query, symbolsByFile]);
  const explorerFiles = useMemo(() => {
    const visible = filtered.slice(0, showAll ? 400 : 80);
    if (selected && filtered.some(f => f.id === selected.id) && !visible.some(f => f.id === selected.id)) {
      visible.unshift(selected);
    }
    return visible;
  }, [filtered, selected, showAll]);
  const contracts = snapshot?.symbols.filter(s => s.symbolKind === 'contract') ?? [];
  const providers = snapshot?.symbols.filter(s => ['implementation', 'provider'].includes(s.symbolKind)) ?? [];
  const references = useMemo(() => snapshot?.edges.filter(e => !['contains', 'declares', 'declares-package'].includes(e.relation)) ?? [], [snapshot]);
  const selectedRefs = selected ? references.filter(e => e.file === selected.path || e.from === selected.id) : [];
  const packageNames = selected ? new Set(snapshot?.packages.filter(p => p.file === selected.path).map(p => p.id)) : new Set<string>();
  const incoming = selected ? references.filter(e => e.to === selected.id || packageNames.has(e.to)) : [];
  const moduleAnalysis = analysis?.modules?.find(m => m.file === selected?.path);
  const summary = snapshot?.summary;
  const choose = (path: string, tab: Tab = 'map', line = 0) => {
    const matchesSearch = path.toLowerCase().includes(query.toLowerCase()) ||
      (symbolsByFile.get(path) ?? []).some(s => s.name.toLowerCase().includes(query.toLowerCase()));
    navigate({ file: path, tab, line, folder: nav.folder ? folderOf(path) : '', query: matchesSearch ? query : '' });
  };

  useEffect(() => {
    if (nav.tab !== 'source' || !selected) return;
    const controller = new AbortController();
    setSourcePath(selected.path);
    setSource(''); setSourceError(''); setSourceState('loading');
    fetch(`/api/source?path=${encodeURIComponent(selected.path)}`, { signal: controller.signal })
      .then(async r => {
        if (!r.ok) throw new Error(r.status === 403 ? 'This file is outside the approved source evidence.' : 'Source evidence could not be loaded.');
        const bytes = await r.arrayBuffer();
        if (controller.signal.aborted) return;
        if (selected.sha256 && crypto.subtle) {
          const digest = await crypto.subtle.digest('SHA-256', bytes);
          if (controller.signal.aborted) return;
          const actual = [...new Uint8Array(digest)].map(b => b.toString(16).padStart(2, '0')).join('');
          if (actual !== selected.sha256) throw new Error('Source bytes do not match the SHA-256 in the pinned crawl.');
          setSourceState('verified');
        } else setSourceState('unverified');
        setSource(new TextDecoder('utf-8', { fatal: true }).decode(bytes));
      }).catch(e => { if (!controller.signal.aborted && e.name !== 'AbortError') { setSourceError(e.message); setSourceState('error'); } });
    return () => controller.abort();
  }, [nav.tab, selected]);
  useEffect(() => {
    if (sourcePath === selected?.path && sourceState === 'verified' && nav.line) {
      const panel = sourcePanel.current;
      const line = panel?.querySelector(`[data-line="${nav.line}"]`);
      if (panel && line) panel.scrollTo({ top: Math.max(0, panel.scrollTop + line.getBoundingClientRect().top - panel.getBoundingClientRect().top - panel.clientHeight / 2) });
    }
  }, [sourceState, sourcePath, selected?.path, nav.line]);
  useEffect(() => {
    if (nav.tab !== 'map') return;
    const frame = requestAnimationFrame(() => {
      const point = history.state?.mapScroll;
      if (Array.isArray(point) && point.length === 2 && point.every(Number.isFinite)) {
        mapPanel.current?.scrollTo({ left: point[0], top: point[1] });
      } else if (mapPanel.current) {
        mapPanel.current.scrollTo({ left: Math.max(0, (mapPanel.current.scrollWidth - mapPanel.current.clientWidth) / 2), top: 0 });
      }
    });
    return () => cancelAnimationFrame(frame);
  }, [nav.tab, nav.file, nav.zoom, selected?.id]);

  function citations(items: Citation[] = []) {
    return <div className="citation-list">{items.filter(c => fileByPath.has(c.file)).map((c, i) =>
      <button className="citation" key={`${c.file}:${c.line}:${i}`} onClick={() => choose(c.file, 'source', c.line ?? 0)}>
        <Icon kind="source" size={13}/>{c.label ?? c.file}{c.line ? `:${c.line}` : ''}
      </button>)}</div>;
  }
  function architectureCards(items: ArchitectureSection[] = []) {
    return <div className="architecture-grid">{items.map((section, i) => <article className="panel architecture-card" key={`${section.name}-${i}`}>
      <h3>{section.name}</h3><p>{section.description}</p>
      {citations(section.evidence ?? section.files?.map(file => ({ file })))}
    </article>)}</div>;
  }
  function fileRows(list: FileRecord[], limit = 12) {
    return list.slice(0, limit).map(f => <button className="file-row" key={f.id} onClick={() => choose(f.path)}>
      <span className={`file-dot ${f.language.toLowerCase()}`}/><span className="file-row-label"><strong>{baseName(f.path)}</strong><small>{f.path}</small></span>
      <span className="row-number">{symbolsByFile.get(f.path)?.length ?? 0}</span><Icon kind="file" size={15}/>
    </button>);
  }
  function edgeTargets(edge: EdgeRecord) {
    const direct = files.filter(f => f.id === edge.to);
    const pkg = snapshot?.packages.filter(p => p.id === edge.to) ?? [];
    const symbol = snapshot?.symbols.find(s => s.id === edge.to);
    return [...new Set([...direct.map(f => f.path), ...pkg.map(p => p.file), ...(symbol ? [symbol.file] : [])])];
  }
  function edgeCard(edge: EdgeRecord, isIncoming = false) {
    const candidates = isIncoming ? [edge.file] : edgeTargets(edge);
    return <div className="reference-card" key={edge.id}>
      <div><span className="relation-kind">{edge.relation}</span><span className="quiet">{edge.resolved ? 'Declared relationship' : 'Unresolved candidate'}</span></div>
      <strong>{isIncoming ? edge.file : edge.to.replace(/^(package|contract|symbol|file):/, '')}</strong>
      {edge.alias && <small>Imported as {edge.alias}</small>}
      {candidates.length ? <div className="reference-targets">{candidates.slice(0, showAll ? 100 : 4).map(path =>
        <button key={path} onClick={() => choose(path)}><Icon kind="file" size={13}/>{path}</button>)}
        {candidates.length > (showAll ? 100 : 4) && <small>{candidates.length} declarations; show all relationships below to expand.</small>}
      </div> : <small>No source declaration linked in this snapshot.</small>}
      <button className="text-button" onClick={() => choose(edge.file, 'source', edge.line)}>Evidence at {baseName(edge.file)}:{edge.line}</button>
    </div>;
  }
  async function copySource() {
    try { await navigator.clipboard.writeText(activeSource); setCopied(true); setTimeout(() => setCopied(false), 2000); }
    catch { setSourceError('Clipboard access is unavailable. Select the source text to copy it.'); }
  }
  const repoLabel = meta?.name || 'Truss';
  const lines = activeSource.split('\n');
  const semanticReady = analysis?.status === 'complete' || analysis?.status === 'completed';
  return <div className="koa-app">
    <header className="app-header">
      <a className="brand" href="/" onClick={e => { e.preventDefault(); navigate({ tab: 'overview', file: '', folder: '', line: 0, query: '' }); }}>
        <span className="brand-symbol"><Icon kind="map" size={21}/></span><span>code<span className="brand-muted">crawl</span><small>REPOSITORY ATLAS</small></span>
      </a>
      <div className="header-repo"><span className="separator">/</span><strong>{repoLabel}</strong><span className="private-badge">Public source</span></div>
      <div className="header-status">Truss native runtime</div>
      <button className="mobile-explorer icon-button" aria-label={explorer ? 'Close file explorer' : 'Open file explorer'} onClick={() => setExplorer(!explorer)}><Icon kind={explorer ? 'close' : 'menu'}/></button>
    </header>
    <div className="app-layout">
      <aside className={`explorer ${explorer ? 'is-open' : ''}`} aria-label="File explorer">
        <div className="explorer-heading"><span>WORKSPACE</span><span className="quiet">TRUSS</span></div>
        <button className={`repo-root ${!nav.folder && !nav.file ? 'active' : ''}`} onClick={() => navigate({ tab: 'overview', folder: '', file: '', query: '' })}>
          <span className="koa-mark">T</span><span>{repoLabel}<small>{pretty(files.length)} tracked files</small></span>
        </button>
        <label className="search"><Icon kind="search" size={16}/><input aria-label="Search files and declarations" placeholder="Find a file or declaration" value={query} onChange={e => navigate({ query: e.target.value }, { replace: true, keepExplorer: true })}/>
          {query && <button aria-label="Clear search" onClick={() => navigate({ query: '' }, { replace: true, keepExplorer: true })}><Icon kind="close" size={13}/></button>}
        </label>
        <div className="folder-label">DIRECTORIES <button disabled={!nav.folder} onClick={() => navigate({ folder: '', file: '', query: '' })}>Reset</button></div>
        <div className="folder-list">{groups.map(([folder, group]) => <button className={nav.folder === folder ? 'active' : ''} key={folder} onClick={() => navigate({ folder: nav.folder === folder ? '' : folder, file: '', tab: 'overview', query: '' })}>
          <Icon kind="file" size={14}/><span>{folder}</span><small>{pretty(group.length)}</small>
        </button>)}</div>
        <div className="explorer-files"><div className="folder-label">{query ? 'SEARCH RESULTS' : 'FILES'} <span>{pretty(filtered.length)}</span></div>
          {explorerFiles.map(f => <button key={f.id} title={f.path} className={`explorer-file ${nav.file === f.path ? 'active' : ''}`} onClick={() => choose(f.path, nav.tab === 'source' ? 'source' : 'map')}>
            <Icon kind="file" size={14}/><span><strong>{baseName(f.path)}</strong><small>{parentName(f.path)}</small></span>
          </button>)}
          {!filtered.length && <p className="quiet empty-inline">No files match this search.</p>}
          {filtered.length > (showAll ? 400 : 80) && <button className="text-button more-files" onClick={() => setShowAll(true)}>{showAll ? 'Search to narrow the remaining files' : 'Show more files'}</button>}
        </div>
        <div className="explorer-footer">Pinned source snapshot<small>{meta?.commit?.slice(0, 12) ?? 'Loading revision'}</small></div>
      </aside>
      <main className="main-content">
        <div className="workspace-bar"><nav aria-label="Workspace views">{tabs.map(t => <button key={t.id} aria-current={nav.tab === t.id ? 'page' : undefined} className={nav.tab === t.id ? 'active' : ''} onClick={() => navigate({ tab: t.id })}><Icon kind={t.icon} size={16}/><span className="tab-long">{t.label}</span><span className="tab-short">{t.id === 'map' ? 'Map' : t.id === 'evidence' ? 'Evidence' : t.label}</span></button>)}</nav>
          <span className="snapshot-label">REVISION <code>{meta?.commit?.slice(0, 8) ?? '…'}</code></span>
        </div>
        {loading ? <div className="state-page"><span className="loading-ring"/><h1>Opening {repoLabel}</h1><p>Loading the native crawl and its evidence inventory.</p></div>
          : error ? <div className="state-page"><h1>Snapshot unavailable</h1><p role="alert">{error}</p><button className="primary-button" onClick={load}>Try again</button></div>
          : missing ? <div className="state-page"><h1>File not in this snapshot</h1><p>This link refers to a file outside the pinned revision.</p><button className="primary-button" onClick={() => navigate({ file: '', folder: '', tab: 'overview' })}>Return to overview</button></div>
          : <>
            {nav.tab === 'overview' && <div className="overview page-content">
              <div className="eyebrow">SOURCE AND ARCHITECTURE</div>
              <div className="overview-title"><div><h1>{nav.folder || `Inside ${repoLabel}`}</h1><p>{nav.folder ? 'Files and declarations in this repository directory.' : 'A language for agent-written software, explored by a crawler written in Truss.'}</p></div>
                <a className="secondary-button" href={meta?.sourceUrl ?? 'https://github.com/finiteloop/truss'} target="_blank" rel="noreferrer">View repository</a>
              </div>
              <div className="metrics"><div><span>Tracked files</span><strong>{pretty(files.length)}</strong><small>Every Git entry accounted for</small></div>
                <div><span>Declarations</span><strong>{pretty(snapshot?.symbols.length ?? 0)}</strong><small>Source locations included</small></div>
                <div><span>Contracts and providers</span><strong>{pretty(contracts.length + providers.length)}</strong><small>{pretty(contracts.length)} contracts · {pretty(providers.length)} providers</small></div>
              </div>
              {nav.folder || query ? <><div className="section-heading"><h2>Files in focus</h2><span>{pretty(filtered.length)} files</span></div><div className="panel file-results">{fileRows(filtered, showAll ? 400 : 60)}{filtered.length > 60 && !showAll && <button className="text-button more-files" onClick={() => setShowAll(true)}>Show more</button>}</div></>
                : <>
                  <section className="panel architecture-intro"><div className="section-heading"><h2>How the repository fits together</h2><span className="analysis-label">{semanticReady ? 'AI interpretation · source cited' : 'Semantic analysis pending'}</span></div>
                    <p>{analysis?.summary ?? 'The deterministic inventory is available. Architecture interpretation will appear after the semantic provider completes its separate analysis.'}</p>
                    {analysis?.architecture && <p>{analysis.architecture}</p>}
                  </section>
                  {!!analysis?.subsystems?.length && <><div className="section-heading"><h2>Architecture</h2><span>{analysis.subsystems.length} subsystems</span></div>{architectureCards(analysis.subsystems)}</>}
                  <div className="section-heading"><h2>Repository structure</h2><span>{groups.length} directories</span></div>
                  <div className="directory-grid">{groups.map(([folder, group]) => <button className="directory-card" key={folder} onClick={() => navigate({ folder, file: '' })}>
                    <span className="directory-card-top"><Icon kind="file" size={21}/><span className="quiet">{pretty(group.length)} files</span></span><h3>{folder}</h3>
                    <p>{pretty(group.reduce((sum, f) => sum + f.lines, 0))} lines</p><span className="directory-card-bottom">Browse directory</span>
                  </button>)}</div>
                  {!!analysis?.useCases?.length && <><div className="section-heading"><h2>What the code supports</h2></div>{architectureCards(analysis.useCases)}</>}
                  <div className="overview-bottom"><section className="panel"><div className="section-heading"><h2>Contract definitions</h2><span>TRUSS SOURCE</span></div>
                    {contracts.slice(0, 8).map(s => <button className="file-row" key={s.id} onClick={() => choose(s.file, 'source', s.line)}><Icon kind="source" size={17}/><span className="file-row-label"><strong>{s.name}</strong><small>{s.file}:{s.line}</small></span></button>)}
                  </section><section className="evidence-note"><Icon kind="check" size={26}/><h2>Evidence you can inspect.</h2><p>The native crawler records file hashes, source declarations, and declared relationships from one immutable Git revision.</p><p className="note-small">Lexical relationships do not establish runtime calls or prove program correctness. AI architecture interpretation has its own status.</p><button className="text-button" onClick={() => navigate({ tab: 'evidence' })}>Inspect crawl evidence</button></section></div>
                </>}
            </div>}
            {nav.tab === 'map' && <div className="map-page page-content">
              <div className="eyebrow">DECLARED RELATIONSHIPS</div>
              {!selected ? <><h1>Choose a file to trace its structure</h1><p className="quiet">Start with a package manifest to follow its contract and provider dependencies.</p><div className="panel">{fileRows(files.filter(f => baseName(f.path) === 'package.truss'), 20)}</div></>
                : <><div className="section-heading map-heading"><div><h1>{baseName(selected.path)}</h1><p className="file-breadcrumb">{selected.path}</p></div><button className="secondary-button" onClick={() => navigate({ tab: 'source' })}><Icon kind="source" size={16}/>View source</button></div>
                  {moduleAnalysis && <section className="panel module-summary"><p>{moduleAnalysis.summary}</p>{citations(moduleAnalysis.evidence)}</section>}
                  <div className="map-surface"><div className="map-toolbar"><span>Package and source relationships</span><div><button aria-label="Zoom out" disabled={zoom <= 0.75} onClick={() => navigate({ zoom: Math.max(0.75, zoom - 0.25) })}>−</button><button aria-label="Reset map zoom" onClick={() => navigate({ zoom: 1 })}>{Math.round(zoom * 100)}%</button><button aria-label="Zoom in" disabled={zoom >= 1.75} onClick={() => navigate({ zoom: Math.min(1.75, zoom + 0.25) })}>+</button></div></div>
                    <div className="map-view-controls"><button onClick={() => mapPanel.current?.scrollTo({ left: 0, top: 0 })}>Referenced by</button><button onClick={() => mapPanel.current?.scrollTo({ left: ((mapPanel.current?.scrollWidth ?? 0) - (mapPanel.current?.clientWidth ?? 0)) / 2, top: 0 })}>Selected file</button><button onClick={() => mapPanel.current?.scrollTo({ left: mapPanel.current.scrollWidth, top: 0 })}>Depends on</button></div>
                    <div className="map-scroll" tabIndex={0} aria-label="Scrollable dependency map" ref={mapPanel} onScroll={e => history.replaceState({ ...history.state, mapScroll: [e.currentTarget.scrollLeft, e.currentTarget.scrollTop] }, '')}><div className="relationship-map" style={{ width: `${960 * zoom}px`, fontSize: `${zoom}rem` }}>
                      <section><h3>Referenced by · {incoming.length}</h3>{incoming.slice(0, showAll ? 100 : 8).map(e => edgeCard(e, true))}{!incoming.length && <p className="quiet">No incoming declared package references.</p>}</section>
                      <section className="selected-file-card"><Icon kind="file" size={28}/><strong>{baseName(selected.path)}</strong><small>{selected.path}</small><span>{pretty(selected.lines)} lines</span><span>{symbols.length} declarations</span><span>{selected.language}</span></section>
                      <section><h3>Depends on · {selectedRefs.length}</h3>{selectedRefs.slice(0, showAll ? 100 : 8).map(e => edgeCard(e))}{!selectedRefs.length && <p className="quiet">No package references were extracted from this file.</p>}</section>
                    </div></div><div className="map-caption"><span>Declared relationships with source locations. Provider variants can have several source definitions.</span></div>
                  </div>
                  {(incoming.length > 8 || selectedRefs.length > 8) && <button className="secondary-button" onClick={() => setShowAll(!showAll)}>{showAll ? 'Show fewer relationships' : 'Show all relationships'}</button>}
                  <div className="section-heading"><h2>Declarations in this file</h2><span>{symbols.length}</span></div><div className="panel declaration-list">{symbols.map(s => <button key={s.id} className="declaration-row" onClick={() => choose(s.file, 'source', s.line)}><span className="relation-kind">{s.symbolKind}</span><strong>{s.name}</strong><small>Line {s.line}</small></button>)}{!symbols.length && <p className="quiet empty-inline">No supported declarations were extracted. The file remains in the source inventory.</p>}</div>
                </>}
            </div>}
            {nav.tab === 'source' && <div className="source-page page-content">
              <div className="eyebrow">SOURCE EVIDENCE</div>{!selected ? <><h1>Select a file to inspect its source</h1><p className="quiet">Choose a file in the explorer or open a source citation.</p></> : <>
                <div className="section-heading map-heading"><div><h1>{baseName(selected.path)}</h1><p className="file-breadcrumb">{selected.path}</p></div><button className="secondary-button" onClick={() => navigate({ tab: 'map' })}><Icon kind="map" size={16}/>View relationships</button></div>
                <div className="source-facts"><span>{pretty(selected.lines)} lines</span><span>{selected.language}</span><span>{pretty(selected.size)} bytes</span><span>{activeSourceState === 'verified' ? 'SHA-256 verified' : activeSourceState === 'loading' ? 'Verifying source' : selected.analysis}</span></div>
                <div className="source-panel"><div className="source-toolbar"><span><Icon kind="file" size={15}/>{baseName(selected.path)}</span><button className="text-button" disabled={!activeSource} onClick={copySource}>{copied ? 'Copied' : 'Copy source'}</button></div>
                  {activeSourceState === 'loading' ? <p className="empty-inline quiet">Loading and verifying source bytes…</p> : activeSourceState === 'error' ? <p className="empty-inline source-error" role="alert">{sourceError}</p> : <div className="source-scroll" ref={sourcePanel} tabIndex={0} aria-label="Source code"><pre><code>{lines.map((line, i) => <span data-line={i + 1} className={`code-line ${nav.line === i + 1 ? 'highlighted-line' : ''}`} key={i}><span className="line-number" aria-hidden="true">{i + 1}</span><span>{line || ' '}</span></span>)}</code></pre></div>}
                </div>{sourceError && activeSourceState !== 'error' && sourcePath === selected.path && <p role="alert">{sourceError}</p>}<p className="source-provenance">Pinned revision {meta?.commit}. {activeSourceState === 'verified' ? 'The loaded bytes match the native crawl hash.' : ''}</p><code className="source-digest">SHA-256 {selected.sha256 || 'Not applicable to this inventory entry'}</code>
              </>}
            </div>}
            {nav.tab === 'evidence' && <div className="page-content evidence-page">
              <div className="eyebrow">CRAWL EVIDENCE</div><div className="overview-title"><div><h1>What this crawl establishes</h1><p>Coverage, source extraction, and architecture interpretation have separate guarantees.</p></div><a className="secondary-button" href="/api/snapshot" download="truss-snapshot.ndjson"><Icon kind="download" size={16}/>Download evidence</a></div>
              <div className="metrics"><div><span>Inventory</span><strong>{summary?.complete ? 'Complete' : 'Incomplete'}</strong><small>{pretty(files.length)} Git entries accounted for</small></div><div><span>Source analysis</span><strong>{pretty(summary?.analyzed ?? 0)}</strong><small>{pretty(summary?.unsupported ?? 0)} unsupported · {pretty(summary?.excluded ?? 0)} excluded</small></div><div><span>Interpretation</span><strong>{semanticReady ? 'Available' : 'Pending'}</strong><small>{analysis?.provider ?? 'External inference provider'}</small></div></div>
              <section className="panel evidence-details"><h2>Snapshot identity</h2><dl><dt>Repository</dt><dd>{meta?.repo}</dd><dt>Commit</dt><dd><code>{meta?.commit}</code></dd><dt>Created</dt><dd>{meta?.createdAt}</dd><dt>Crawler</dt><dd>Native Truss executable</dd><dt>Analysis version</dt><dd>{String(snapshot?.header.analysisVersion ?? 'lexical-v1')}</dd><dt>Scope</dt><dd>{String(snapshot?.header.scope ?? 'git-tree')}</dd><dt>Relationships</dt><dd>{pretty(snapshot?.edges.length ?? 0)} including declaration containment</dd><dt>Browser</dt><dd>React presentation client</dd></dl></section>
              <div className="architecture-grid"><section className="panel architecture-card"><h2>Deterministic source evidence</h2><p>Tracked regular files are hashed by the native crawler. Declarations and package references retain source locations. Every inventory entry receives a classification.</p><p>Lexical extraction is not a compiler-resolved call graph, and a complete inventory does not mean every file has a semantic interpretation.</p></section><section className="panel architecture-card"><h2>Proof scope</h2><p>The application uses Truss ownership and effect checks and explicit contracts for selected helpers. Those checks do not prove the crawler's entire parser, the target repository, or its architecture descriptions correct.</p><p>Host filesystem and network behavior, the compiler's uncovered lowering, and the inference provider remain explicit premises.</p></section></div>
              {!!analysis?.observations?.length && <><div className="section-heading"><h2>Architecture observations</h2></div>{architectureCards(analysis.observations)}</>}
              <div className="section-heading"><h2>Files outside supported source analysis</h2><span>{files.filter(f => f.analysis !== 'analyzed').length}</span></div><div className="panel exclusion-list">{files.filter(f => f.analysis !== 'analyzed').slice(0, showAll ? 400 : 30).map(f => <div key={f.id}><button className="text-button" onClick={() => choose(f.path, 'source')}>{f.path}</button><span>{f.analysis}</span><small>{f.reason ?? 'No supported declaration extractor'}</small></div>)}</div>
              {files.filter(f => f.analysis !== 'analyzed').length > 30 && !showAll && <button className="text-button more-files" onClick={() => setShowAll(true)}>Show more inventory entries</button>}
            </div>}
          </>}
      </main>
    </div>
  </div>;
}
