import OpenSourceLinks from './OpenSourceLinks';
import { lazy, Suspense, useEffect, useMemo, useRef, useState } from 'react';
import type { MouseEvent } from 'react';
import type { ArchitectureCatalog, ArchitectureIndex, CatalogEvidence, SourceRef } from './hierarchyModel';
import { scopeKey, sourcePath } from './hierarchyModel';
import type { BookChapter, BookIndex } from './bookModel';
import { chapterId, chapterSlug, readableStatus } from './bookModel';
import { bookUrl, exploreUrl, lastReading, readBookRoute, rememberReading, safeReturn } from './bookNavigation';
import type { BookRoute } from './bookNavigation';
import { followAppLink, linkState, navigateByHref, returningHref, shouldResolveBookRoute } from './appNavigation';
import { assertRepositoryIdentity, repositoryApi, repositoryHref } from './repositoryRouting';
import { currentReaderSnapshot, flushReaderSnapshot, observeReaderDeparture, readerEntry, rememberPage, saveReaderSnapshot, storedReaderSnapshot } from './bookHistory';
import { ChapterBlock, ConceptCard, Diagram, EvidenceNotes, OutboundLink, RichText, SourceLink } from './BookComponents';
import { BrandMark, productName } from './Brand';
import type { BookEnvironment } from './BookComponents';
import './book.css';

const Atlas = lazy(() => import('./PyramidApp'));
type Navigate = (patch: Partial<BookRoute>, options?: {replace?: boolean; keepScroll?: boolean}) => void;
interface LoadedBook {book: BookIndex; catalog: ArchitectureCatalog; meta: Record<string, any>}
async function readResponse(url: string, signal: AbortSignal) {
  const response = await fetch(repositoryApi(url), {signal});
  if (!response.ok) throw new Error(response.status === 503 ? 'This book edition is not ready to read yet.' : 'The requested book material is unavailable.');
  return response;
}
async function hash(bytes: ArrayBuffer) {
  return [...new Uint8Array(await crypto.subtle.digest('SHA-256', bytes))].map(byte => byte.toString(16).padStart(2, '0')).join('');
}
function clearPagePosition() {return {position: 0, section: '', flow: '', step: '', open: '', concept: '', evidence: '', query: ''};}
function expandedDetails() {
  return currentReaderSnapshot().open;
}

export default function BookApp() {
  const [route, setRoute] = useState(readBookRoute);
  const [visit, setVisit] = useState(0);
  const navigationSequence = useRef(0);
  useEffect(() => {
    if ('scrollRestoration' in history) history.scrollRestoration = 'manual';
    const pop = () => {flushReaderSnapshot(); setRoute(readBookRoute()); setVisit(value => value + 1);};
    addEventListener('popstate', pop);
    return () => removeEventListener('popstate', pop);
  }, []);
  const navigate: Navigate = (patch, options = {}) => {
    rememberPage();
    const next = {...route, ...patch};
    const changedPage = next.chapter !== route.chapter || next.view !== route.view;
    if (changedPage) Object.assign(next, clearPagePosition(), patch);
    const y = options.keepScroll ? window.scrollY : next.position;
    const href = bookUrl(next);
    const state = {...linkState(href), readerY: y, readerOpen: changedPage ? next.open.split(',').filter(Boolean) : expandedDetails(), readerNavigation: `${Date.now()}:${++navigationSequence.current}`};
    if (options.replace || href === location.pathname + location.search + location.hash) history.replaceState(state, '', href);
    else history.pushState(state, '', href);
    if (shouldResolveBookRoute(location.pathname)) {location.reload(); return;}
    setRoute(next);
    setVisit(value => value + 1);
  };
  return route.view === 'explore' ? <Suspense fallback={<Loading/>}><Atlas/></Suspense> : <BookReader route={route} navigate={navigate} visit={visit}/>;
}

function Loading() {return <main className="bk-loading"><BrandMark/><h1>Opening the repository book</h1><p>Loading the edition and its source references.</p></main>;}

function BookReader({route, navigate, visit}: {route: BookRoute; navigate: Navigate; visit: number}) {
  const [loaded, setLoaded] = useState<LoadedBook | null>(null);
  const [error, setError] = useState('');
  const [chapter, setChapter] = useState<BookChapter | null>(null);
  const [chapterError, setChapterError] = useState('');
  const [contentsOpen, setContentsOpen] = useState(false);
  const chapterCache = useRef(new Map<string, BookChapter>());
  const restored = useRef('');
  useEffect(() => {
    const controller = new AbortController();
    (async () => {
      const [bookResponse, catalogResponse, metaResponse] = await Promise.all([
        readResponse('/api/book', controller.signal), readResponse('/api/catalog', controller.signal), readResponse('/api/meta', controller.signal),
      ]);
      const [book, catalogBytes, meta] = await Promise.all([bookResponse.json() as Promise<BookIndex>, catalogResponse.arrayBuffer(), metaResponse.json()]);
      assertRepositoryIdentity(meta);
      const catalog = JSON.parse(new TextDecoder().decode(catalogBytes)) as ArchitectureCatalog;
      if (book.schema !== 'code-crawl-book-v1' || book.sourceCommit !== meta.commit || book.sourceCommit !== catalog.sourceCommit ||
          book.snapshotSha256 !== meta.snapshotSha256 || await hash(catalogBytes) !== book.catalogSha256) {
        throw new Error('The book, source and architecture belong to different editions. This publication cannot be read safely.');
      }
      if (!['reviewed', 'generated'].includes(String(book.review.editorialStatus)) || book.review.sourceValidation !== 'passed') throw new Error('This book is awaiting source validation or publication.');
      if (!book.chapters.length || new Set(book.chapters.map(c => c.id)).size !== book.chapters.length) throw new Error('The book has an invalid chapter outline.');
      if (!controller.signal.aborted) setLoaded({book, catalog, meta});
    })().catch(reason => {if (reason.name !== 'AbortError') setError(reason.message);});
    return () => controller.abort();
  }, []);
  const summary = loaded?.book.chapters.find(c => c.id === chapterId(route.chapter));
  const current = chapter && summary && chapter.id === summary.id && chapter.edition === loaded?.book.edition ? chapter : null;
  useEffect(() => {
    setChapterError('');
    if (!loaded || !route.chapter || route.view !== 'read' || !summary) return;
    const cached = chapterCache.current.get(summary.id);
    if (cached) {setChapter(cached); return;}
    const controller = new AbortController();
    (async () => {
      const doc = await (await readResponse('/api/chapter?id=' + summary.key, controller.signal)).json() as BookChapter;
      if (doc.schema !== 'code-crawl-chapter-v1' || doc.edition !== loaded.book.edition || doc.sourceCommit !== loaded.book.sourceCommit ||
          doc.snapshotSha256 !== loaded.book.snapshotSha256 || doc.id !== summary.id || doc.key !== summary.key || doc.number !== summary.number || doc.title !== summary.title) {
        throw new Error('This chapter belongs to a different source or book edition.');
      }
      if (doc.review.editorialStatus !== loaded.book.review.editorialStatus || doc.review.sourceValidation !== 'passed') throw new Error('This chapter is awaiting source validation or publication.');
      if (!controller.signal.aborted) {chapterCache.current.set(summary.id, doc); setChapter(doc);}
    })().catch(reason => {if (reason.name !== 'AbortError') setChapterError(reason.message);});
    return () => controller.abort();
  }, [loaded, summary, route.chapter, route.view]);
  const ready = !!loaded && (route.view === 'reference' || !route.chapter || !!current || !!chapterError || !summary);
  useEffect(() => {
    if (!ready) {restored.current = ''; return;}
    const token = `${location.pathname}${location.search}${location.hash}:${history.state?.readerNavigation ?? ''}:${visit}`;
    if (restored.current === token) return;
    const entry = readerEntry();
    const entryUrl = location.href;
    const snapshot = storedReaderSnapshot(entry);
    let restoring = true;
    let second = 0;
    let third = 0;
    const capture = () => {
      if (!restoring && history.state?.readerNavigation === entry && location.href === entryUrl) saveReaderSnapshot(entry, currentReaderSnapshot());
    };
    // The app flushes this outgoing DOM before rendering a popstate destination.
    // This also catches Back immediately after a scroll or details toggle, before
    // the browser has dispatched those delayed events.
    const leaving = () => {if (!restoring) saveReaderSnapshot(entry, currentReaderSnapshot());};
    const stopObserving = observeReaderDeparture(leaving);
    addEventListener('scroll', capture, {passive: true});
    document.addEventListener('toggle', capture, true);
    addEventListener('pagehide', leaving);
    const first = requestAnimationFrame(() => {
      const expanded = new Set<string>(snapshot?.open ?? history.state?.readerOpen ?? route.open.split(',').filter(Boolean));
      document.querySelectorAll<HTMLDetailsElement>('details[data-book-detail]').forEach(detail => {detail.open = expanded.has(detail.dataset.bookDetail!);});
      second = requestAnimationFrame(() => {
        const y = snapshot?.y ?? history.state?.readerY ?? route.position;
        if (y > 0) window.scrollTo({top: y, behavior: 'instant'});
        else if (route.section) {
          const target = document.getElementById('section-' + route.section);
          const header = document.querySelector('.bk-header')?.getBoundingClientRect().height ?? 100;
          if (target) window.scrollTo({top: target.getBoundingClientRect().top + window.scrollY - header - 24, behavior: 'instant'});
          else window.scrollTo({top: 0, behavior: 'instant'});
        } else window.scrollTo({top: 0, behavior: 'instant'});
        restored.current = token;
        third = requestAnimationFrame(() => {restoring = false; capture();});
      });
    });
    return () => {
      cancelAnimationFrame(first); cancelAnimationFrame(second); cancelAnimationFrame(third);
      removeEventListener('scroll', capture);
      document.removeEventListener('toggle', capture, true);
      stopObserving();
      removeEventListener('pagehide', leaving);
    };
  }, [ready, current, route, visit]);
  const evidence = useMemo(() => new Map([...(loaded?.catalog.evidence ?? []), ...(loaded?.book.evidence ?? [])].map(record => [record.id, record])), [loaded]);
  if (error) return <main className="bk-error" data-testid="book-error"><h1>The book could not be opened</h1><p>{error}</p><button onClick={() => location.reload()}>Retry</button><a href={repositoryHref('explore')}>Open the architecture atlas</a></main>;
  if (!loaded) return <Loading/>;
  const {book, catalog, meta} = loaded;
  const captureReturn = (section = route.section) => {
    const open = expandedDetails().slice(0, 50).join(',');
    return bookUrl({...route, edition: book.edition, section, position: window.scrollY, open});
  };
  const remember = () => {
    rememberPage();
    if (route.view === 'read') rememberReading(captureReturn(), book.edition);
  };
  const env: BookEnvironment = {
    book, catalog, evidence, chapter: current, route, navigate,
    sourceHref: (source, section) => exploreUrl({scopeKey: source.fileKey ?? scopeKey('file:' + sourcePath(source)), source: true, line: source.line ?? 1,
      returnTo: captureReturn(section), returnLabel: current ? `Chapter ${current.number}: ${current.title}` : route.view === 'reference' ? 'Reference' : book.title}),
    exploreHref: (key, section, lens, flowId) => exploreUrl({scopeKey: key, lens, flowId, returnTo: captureReturn(section), returnLabel: current ? `Chapter ${current.number}: ${current.title}` : route.view === 'reference' ? 'Reference' : book.title}),
    conceptHref: (id, section) => bookUrl({view: 'reference', reference: 'glossary', concept: id, edition: book.edition,
      returnTo: route.view === 'reference' ? route.returnTo : captureReturn(section),
      returnLabel: route.view === 'reference' ? route.returnLabel : current?.title ?? 'the book'}),
    returnHref: captureReturn,
    remember,
  };
  const goChapter = (id: string) => {setContentsOpen(false); navigate({view: 'read', chapter: chapterSlug(id), edition: book.edition, returnTo: '', returnLabel: '', ...clearPagePosition()});};
  const home = () => {setContentsOpen(false); navigate({view: 'read', chapter: '', edition: book.edition, returnTo: '', returnLabel: '', ...clearPagePosition()});};
  const openReference = (event: MouseEvent<HTMLAnchorElement>, reference = 'glossary') => {
    if (event.button || event.metaKey || event.ctrlKey || event.shiftKey) return;
    event.preventDefault(); remember(); setContentsOpen(false);
    navigate({view: 'reference', reference, chapter: '', returnTo: route.view === 'reference' ? route.returnTo : captureReturn(),
      returnLabel: route.view === 'reference' ? route.returnLabel : current?.title ?? 'the book', edition: book.edition});
  };
  const previousChapter = route.view === 'read' && !summary && book.previousChapterSlugs?.includes(route.chapter);
  const sourceGuide = book.review.method === 'source-selection';
  const editionError = !!route.edition && route.edition !== book.edition;
  return <div className="bk-app">
    <header className="bk-header">
      <a href="/" className="bk-brand"><BrandMark/><span>{productName}<small>Repository books</small></span></a>
      <span className="bk-header-repo">{book.sourceRepository}</span>
      <nav aria-label="Repository views" className="bk-modes">
        <a href={repositoryHref()} aria-current={route.view === 'read' ? 'page' : undefined} onClick={event => {event.preventDefault(); if (route.view === 'read') return; const saved = lastReading(book.edition); if (saved) navigateByHref(saved); else home();}}>Read</a>
        <OutboundLink getHref={() => env.exploreHref(undefined, route.section)} env={env}>Explore</OutboundLink>
        <a href={bookUrl({view: 'reference', edition: book.edition})} aria-current={route.view === 'reference' ? 'page' : undefined} onClick={event => openReference(event)}>Reference</a>
      </nav>
      <button className="bk-contents-toggle" data-testid="book-contents-toggle" aria-expanded={contentsOpen} aria-controls="book-contents" onClick={() => setContentsOpen(!contentsOpen)}>Contents</button>
    </header>
    {contentsOpen && <button className="bk-scrim" aria-label="Close contents" onClick={() => setContentsOpen(false)}/>}
    <aside className={`bk-sidebar ${contentsOpen ? 'is-open' : ''}`} id="book-contents" data-testid="book-contents">
      <div className="bk-sidebar-title"><span className="bk-label">{sourceGuide ? 'Source guide' : 'The repository book'}</span><button onClick={home}>{book.title}</button></div>
      <p className="bk-contents-hint">Read in order, or choose a chapter.</p>
      <nav aria-label="Book contents">{book.chapters.map(item => <a href={bookUrl({view: 'read', chapter: item.id, edition: book.edition})}
        key={item.id} aria-current={route.view === 'read' && current?.id === item.id ? 'page' : undefined}
        onClick={event => {event.preventDefault(); goChapter(item.id);}}><span>{item.number}</span><span><RichText text={item.title}/></span></a>)}</nav>
      <div className="bk-sidebar-bottom"><OpenSourceLinks/><a href={bookUrl({view: 'reference', edition: book.edition})} onClick={event => openReference(event)}>Glossary and evidence</a><p>Source edition <a href={`https://github.com/${book.sourceRepository}/tree/${book.sourceCommit}`} target="_blank" rel="noreferrer">{book.sourceCommit.slice(0, 7)}</a></p><span>{book.review.editorialStatus === 'generated' ? 'Generated from this source snapshot.' : 'Reviewed interpretation, linked to source.'}</span></div>
    </aside>
    <main className="bk-main">
      {previousChapter ? <section className="bk-error" data-testid="book-previous-chapter"><h1>This chapter belongs to an earlier edition</h1><p>The current guide follows a new chapter sequence. Open the guide to find its contents.</p><button onClick={home}>Open the current guide</button></section> : editionError ? <section className="bk-error" data-testid="book-error"><h1>This edition is not available here</h1><p>Your link names a different book edition. You can open the currently published edition.</p><button onClick={() => navigate({edition: book.edition, chapter: '', ...clearPagePosition()})}>Open current edition</button></section> : route.view === 'reference' ? <Reference env={env} meta={meta}/> : !route.chapter ? <BookHome env={env} start={() => goChapter(book.chapters[0].id)} onContents={() => {
        if (matchMedia('(max-width: 900px)').matches) setContentsOpen(true);
        else document.querySelector('.bk-home-contents')?.scrollIntoView({block: 'start', behavior: 'instant'});
      }}/> : !summary || chapterError ?
        <section className="bk-error" data-testid="book-error"><span className="bk-label">Chapter unavailable</span><h1>Choose a chapter from the contents</h1><p>{chapterError || 'This chapter is not part of the published edition.'}</p><button onClick={home}>Return to the book opening</button></section> : !current ? <div className="bk-chapter-loading" aria-live="polite">Opening the chapter…</div> : <Chapter env={env} goChapter={goChapter}/>}
      <footer className="bk-page-footer"><span>{book.sourceRepository} · {book.sourceCommit.slice(0, 7)}</span><a href={bookUrl({view: 'reference', reference: 'edition', edition: book.edition})} onClick={event => openReference(event, 'edition')}>Edition, coverage and methods</a></footer>
    </main>
  </div>;
}

function BookHome({env, start, onContents}: {env: BookEnvironment; start: () => void; onContents: () => void}) {
  return <div className="bk-home" data-testid="book-home">
    <div className="bk-cover-intro">{env.book.review.method === 'source-selection' && <span className="bk-label">Source guide</span>}<h1 data-testid="book-title"><RichText text={env.book.title}/></h1><p className="bk-subtitle"><RichText text={env.book.subtitle}/></p><p className="bk-cover-description"><RichText text={env.book.introduction[0] ?? env.book.subtitle}/></p>
      <div className="bk-cover-actions"><button className="bk-primary" data-testid="book-start" onClick={start}>Start reading</button><button onClick={onContents}>View contents</button><OutboundLink env={env} getHref={() => env.exploreHref(undefined, '')}>Explore architecture</OutboundLink></div>
    </div>
    <Diagram diagram={env.book.orientation} env={env} section="" compact/>
    {env.book.introduction.length > 1 && <section className="bk-home-promise"><h2>About this guide</h2>{env.book.introduction.slice(1).map((text, i) => <p key={i}><RichText text={text}/></p>)}</section>}
    <section className="bk-home-contents"><h2>Inside the book</h2>{env.book.chapters.map(chapter => <a href={bookUrl({view: 'read', chapter: chapter.id, edition: env.book.edition})} key={chapter.id} onClick={event => {event.preventDefault(); env.navigate({view: 'read', chapter: chapterSlug(chapter.id), edition: env.book.edition, ...clearPagePosition()});}}><span className="bk-chapter-number">{chapter.number}</span><span><strong>{chapter.title}</strong><small>{chapter.question}</small></span></a>)}</section>
  </div>;
}

function Chapter({env, goChapter}: {env: BookEnvironment; goChapter: (id: string) => void}) {
  const chapter = env.chapter!;
  const chapterIndex = env.book.chapters.findIndex(c => c.id === chapter.id);
  const previous = env.book.chapters[chapterIndex - 1];
  const next = env.book.chapters[chapterIndex + 1];
  const generated = env.book.review.editorialStatus === 'generated';
  const objectives = <ul>{chapter.objectives.map(objective => <li key={objective}>{objective}</li>)}</ul>;
  return <article className="bk-reader" data-testid="book-chapter">
    <header className="bk-chapter-heading"><span className="bk-label">Chapter {chapter.number} of {env.book.chapters.length}</span><h1 data-testid="chapter-title"><RichText text={chapter.title}/></h1><p className="bk-chapter-question"><RichText text={chapter.question}/></p><p className="bk-chapter-summary"><RichText text={chapter.summary}/></p></header>
    {!generated && <div className="bk-objectives"><strong>By the end of this chapter</strong>{objectives}</div>}
    {chapter.prerequisiteConceptIds.length > 0 && <details className="bk-prerequisites" data-book-detail={`chapter-${chapter.number}-prerequisites`}><summary>Concepts used in this chapter</summary><div>{chapter.prerequisiteConceptIds.map(id => <ConceptCard key={id} id={id} env={env}/>)}</div></details>}
    {(!generated || chapter.sections.length > 1) && <nav className="bk-on-this-page" aria-label="Sections in this chapter"><strong>In this chapter</strong>{chapter.sections.map(section => <a href={bookUrl({...env.route, section: section.id, position: 0})} key={section.id} onClick={event => {event.preventDefault(); env.navigate({section: section.id, position: 0});}}><RichText text={section.title}/></a>)}</nav>}
    {chapter.sections.map(section => <section className="bk-section" id={'section-' + section.id} data-testid={`chapter-section-${section.id}`} key={section.id}><h2><RichText text={section.title}/></h2>{section.blocks.map((block, i) => <ChapterBlock block={block} env={env} section={section.id} blockId={`${section.id}-${i}`} key={`${section.id}-${i}`}/>)}</section>)}
    <section className="bk-recap"><span className="bk-label">Recap</span><ul>{chapter.recap.map(item => <li key={item}>{item}</li>)}</ul>{next && <p>{chapter.nextQuestion}</p>}</section>
    {generated && <details className="bk-prerequisites" data-book-detail={`chapter-${chapter.number}-objectives`}><summary>Chapter objectives</summary>{objectives}</details>}
    <nav className="bk-chapter-navigation" aria-label="Chapter navigation">{previous ? <a data-testid="chapter-prev" href={bookUrl({view: 'read', chapter: previous.id, edition: env.book.edition})} onClick={event => {event.preventDefault(); goChapter(previous.id);}}><span>Previous chapter</span><strong><RichText text={previous.title}/></strong></a> : <a href={repositoryHref()} onClick={event => {env.remember(); followAppLink(event, repositoryHref());}}><span>Back to</span><strong>The book opening</strong></a>}{next ? <a data-testid="chapter-next" href={bookUrl({view: 'read', chapter: next.id, edition: env.book.edition})} onClick={event => {event.preventDefault(); goChapter(next.id);}}><span>Next chapter</span><strong><RichText text={next.title}/></strong></a> : <OutboundLink env={env} testId="chapter-next" getHref={() => bookUrl({view: 'reference', edition: env.book.edition, returnTo: env.returnHref(), returnLabel: `Chapter ${chapter.number}: ${chapter.title}`})}><span>Continue to</span><strong>Glossary and reference</strong></OutboundLink>}</nav>
  </article>;
}

function Reference({env, meta}: {env: BookEnvironment; meta: Record<string, any>}) {
  const [path, setPath] = useState('');
  const [pathError, setPathError] = useState('');
  const openPath = (event: React.FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    const clean = path.trim().replace(/^\/(?!\/)/, '');
    if (!clean || /[\\\u0000-\u001f\u007f]/.test(clean) || clean.split('/').some(part => !part || part === '.' || part === '..')) {
      setPathError('Enter a repository-relative file path without empty, dot or parent segments.'); return;
    }
    setPathError(''); env.remember();
    navigateByHref(env.sourceHref({path: clean, fileKey: scopeKey('file:' + clean), line: 1}, ''));
  };
  const [atlas, setAtlas] = useState<ArchitectureIndex | null>(null);
  const tab = ['glossary', 'sources', 'evidence', 'edition'].includes(env.route.reference) ? env.route.reference : 'glossary';
  const query = env.route.query.toLowerCase();
  useEffect(() => {
    if (tab !== 'sources' || atlas) return;
    const controller = new AbortController();
    fetch(repositoryApi('/api/architecture'), {signal: controller.signal}).then(r => r.ok ? r.json() : null).then(index => {if (index?.snapshotSha256 === env.book.snapshotSha256) setAtlas(index);}).catch(() => {});
    return () => controller.abort();
  }, [tab, atlas, env.book.snapshotSha256]);
  const selectedConcept = env.book.concepts.find(concept => concept.id === env.route.concept);
  const records = [...env.evidence.values()].filter(record => (!query || `${record.claim} ${sourcePath(record)} ${record.kind} ${record.id}`.toLowerCase().includes(query)) && (tab !== 'sources' || record.fileKey) && (tab !== 'evidence' || !env.route.evidence || record.id === env.route.evidence));
  const concepts = env.book.concepts.filter(concept => (!query || `${concept.term} ${concept.definition}`.toLowerCase().includes(query)) && (!selectedConcept || selectedConcept.id === concept.id));
  return <article className="bk-reference">
    {env.route.returnTo && <a className="bk-return" data-testid="book-return" href={returningHref(env.route.returnTo)} onClick={event => followAppLink(event, returningHref(env.route.returnTo))}>Return to {env.route.returnLabel || 'reading'}</a>}
    <header className="bk-chapter-heading"><span className="bk-label">Keep it close while you read</span><h1>Reference</h1><p className="bk-chapter-question">Look up a concept, inspect a source, or check the scope of this edition.</p></header>
    <nav className="bk-reference-tabs" aria-label="Reference sections">{[['glossary', 'Glossary'], ['sources', 'Source index'], ['evidence', 'Evidence'], ['edition', 'Edition and coverage']].map(([value, label]) => <button key={value} aria-pressed={tab === value} onClick={() => env.navigate({reference: value, query: '', concept: '', evidence: ''}, {replace: true})}>{label}</button>)}</nav>
    {tab !== 'edition' && <label className="bk-reference-search">Search {tab === 'glossary' ? 'concepts' : tab === 'sources' ? 'book sources' : 'evidence'}<input data-testid="reference-search" aria-label="Search reference" placeholder={tab === 'glossary' ? 'Search terms…' : 'File, topic, or evidence type…'} value={env.route.query} onChange={event => env.navigate({query: event.target.value, concept: '', evidence: ''}, {replace: true, keepScroll: true})}/></label>}
    {tab === 'glossary' && <><p>Definitions are shared with the chapters. Each concept links back to the lesson that introduces it.</p>{selectedConcept && <button className="bk-action" onClick={() => env.navigate({concept: ''}, {replace: true})}>Show all concepts</button>}<div className="bk-reference-concepts">{concepts.map(concept => <div key={concept.id}><ConceptCard id={concept.id} env={env}/><OutboundLink env={env} className="bk-action" getHref={() => bookUrl({view: 'read', chapter: concept.chapterId, edition: env.book.edition})}>Read the introducing chapter</OutboundLink></div>)}</div>{!concepts.length && <p className="bk-empty">No concepts match this search.</p>}</>}
    {tab === 'sources' && <><p>These are sources cited by the book. The complete repository remains available through the architecture atlas.</p><form className="bk-open-path" onSubmit={openPath}>{pathError && <p className="bk-empty" role="alert" id="repository-path-error">{pathError}</p>}<label>Open a repository path<input value={path} aria-describedby={pathError ? 'repository-path-error' : undefined} aria-invalid={!!pathError} onChange={event => {setPath(event.target.value); setPathError('');}} placeholder="Enter a file path" aria-label="Repository source path"/></label><button className="bk-action" disabled={!path.trim()}>Open source</button></form>{atlas && query && <div className="bk-architecture-results"><h2>Matching architecture scopes</h2>{(atlas.lookup ?? []).filter(node => `${node.label} ${node.id}`.toLowerCase().includes(query)).slice(0, 12).map(node => <OutboundLink key={node.id} env={env} scopeId={node.id} testId="book-explore-link" getHref={() => env.exploreHref(node.key, '')}>{node.label}<small>{node.id}</small></OutboundLink>)}</div>}{records.map(record => <article className="bk-reference-source" key={record.id}><span className="bk-status">{readableStatus(record.kind)}</span><h2>{sourcePath(record)}</h2><p>{record.claim}</p><SourceLink source={record} env={env} section="" label={`Inspect source at line ${record.line ?? 1}`}/></article>)}{!records.length && <p className="bk-empty">No cited sources match this search. You can open a known repository path above.</p>}</>}
    {tab === 'evidence' && <><p>Documentation, source interpretation, experiments and specifically checked properties keep their own scope. Open an evidence record to inspect its support.</p>{records.map(record => <article className="bk-reference-source" key={record.id}><span className="bk-status">{readableStatus(record.kind)} · {readableStatus(record.status)}</span><h2>{record.claim ?? record.id}</h2>{record.fileKey && <p className="bk-source-name">{sourcePath(record)}:{record.line ?? 1}</p>}<SourceLink source={record} env={env} section=""/>{record.excerpt && <details data-book-detail={`reference-${record.id}-excerpt`}><summary>Read the pinned excerpt</summary><pre className="bk-json">{record.excerpt}</pre></details>}{record.receipt != null && <details data-book-detail={`reference-${record.id}-receipt`}><summary>{record.kind === 'experiment' ? 'Read the experiment receipt' : 'Read the supporting record'}</summary><pre className="bk-json">{JSON.stringify(record.receipt, null, 2)}</pre></details>}</article>)}{!records.length && <p className="bk-empty">No evidence records match this search.</p>}</>}
    {tab === 'edition' && <><section className="bk-section"><h2>One source edition</h2><dl className="bk-edition-facts"><div><dt>Repository</dt><dd>{env.book.sourceRepository}</dd></div><div><dt>Source commit</dt><dd><a href={`https://github.com/${env.book.sourceRepository}/tree/${env.book.sourceCommit}`} target="_blank" rel="noreferrer">{env.book.sourceCommit}</a></dd></div><div><dt>Book edition</dt><dd>{env.book.edition}</dd></div><div><dt>Review</dt><dd>{readableStatus(env.book.review.status)}</dd></div></dl></section>
      <section className="bk-section"><h2>Separate kinds of completion</h2><div className="bk-completion"><article><h3>Source inventory</h3><p>{meta.coverage?.complete ? 'Complete for the pinned Git tree.' : 'Partial inventory.'}</p><p>{meta.coverage?.files?.toLocaleString()} tracked files; {meta.coverage?.analyzed?.toLocaleString()} receive supported lexical analysis; {meta.coverage?.unsupported?.toLocaleString()} retain an explicit unsupported classification.</p></article><article><h3>Architecture</h3><p>The atlas records ownership and declared relationships. Evidence in the guide shows how individual explanations were derived.</p></article><article><h3>Book review</h3><p>{env.book.chapters.length} chapters and {env.book.concepts.length} shared concepts. {env.book.review.editorialStatus === 'generated' ? 'This guide was generated from the pinned repository and its source references were validated.' : 'Editorial review and source dependencies belong to this named edition.'}</p></article><article><h3>Publication</h3><p>The published book, chapters, catalog and source share the source commit and snapshot identity shown here.</p></article></div></section>
      <section className="bk-section"><h2>Coverage and open questions</h2>{Object.entries(env.book.coverage).map(([key, value]) => <div className="bk-coverage-item" key={key}><h3>{key.replace(/([A-Z])/g, ' $1').replaceAll('_', ' ')}</h3>{Array.isArray(value) ? <ul>{value.map((item, i) => <li key={i}>{typeof item === 'string' ? item : JSON.stringify(item)}</li>)}</ul> : <p>{typeof value === 'object' ? JSON.stringify(value) : String(value)}</p>}</div>)}</section>
      <details className="bk-edition-raw" data-book-detail="reference-edition-record"><summary>Exact publication identities and review record</summary><pre className="bk-json">{JSON.stringify({sourceCommit: env.book.sourceCommit, snapshotSha256: env.book.snapshotSha256, catalogSha256: env.book.catalogSha256, review: env.book.review, reference: env.book.reference}, null, 2)}</pre></details>
    </>}
  </article>;
}
