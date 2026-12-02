import OpenSourceLinks from './OpenSourceLinks';
import { useEffect, useState } from 'react';
import { Diagram, RichText } from './BookComponents';
import { chapterSlug } from './bookModel';
import { BrandMark, productName } from './Brand';
import type { LiveBook, LiveBookBlock, LiveBookSource, LiveChapter, LiveImage, ReaderReviewStatus } from './liveBookModel';
import type { RepositorySummary } from './repositoryRouting';
import { useLiveBook } from './useLiveBook';
import PublicationEngagement from './PublicationEngagement';
import './liveBook.css';

const bookStatus: Record<LiveBook['status'], string> = {running: 'Live draft', paused: 'Draft paused', complete: 'Complete', failed: 'Interrupted'};
const chapterStatus: Record<LiveChapter['status'], string> = {planned: 'Planned', writing: 'Writing', available: 'Ready', revising: 'Revising'};
const reviewLabels: Record<ReaderReviewStatus, string> = {checking: 'Reader check in progress', checked: 'Reader check passed', needs_review: 'Needs review'};

function chapterReview(chapter: LiveChapter, openEditorialReview: boolean): ReaderReviewStatus | undefined {
  if (chapter.readerReview?.status === 'checking') return 'checking';
  return openEditorialReview ? 'needs_review' : chapter.readerReview?.status;
}

function displayTime(iso: string) {
  const date = new Date(iso);
  return Number.isFinite(date.getTime()) ? date.toLocaleString(undefined, {month: 'short', day: 'numeric', hour: 'numeric', minute: '2-digit'}) : '';
}

function chapterAnchor(id: string) {return 'chapter-' + id;}
function readable(chapter: LiveChapter) {return !!chapter.sections?.some(section => section.blocks.length > 0);}

export default function LiveBookApp({repository, initialBook, requestedChapter = ''}: {
  repository: RepositorySummary; initialBook: LiveBook; requestedChapter?: string;
}) {
  const {book, connection, retry} = useLiveBook(repository, initialBook);
  const base = repository.canonicalBasePath;
  const ready = book.chapters.filter(readable).length;
  const draft = book.status !== 'complete';
  const editorialIssues = new Set(book.editorialReview?.remainingIssues?.filter(issue => issue.count > 0).map(issue => issue.chapterId));
  const openReviews = book.chapters.filter(chapter => chapterReview(chapter, editorialIssues.has(chapter.id)) === 'needs_review').length;
  const reviewOpen = book.status === 'complete' && openReviews > 0;
  const [restoredAnchor, setRestoredAnchor] = useState(false);
  useEffect(() => {
    if (restoredAnchor) return;
    if (requestedChapter) {
      const chapter = book.chapters.find(candidate => chapterSlug(candidate.id) === requestedChapter);
      if (!chapter && book.status !== 'complete') return;
      const fragment = chapter ? '#' + encodeURIComponent(chapterAnchor(chapter.id)) : '#contents';
      if (location.pathname !== base || location.hash !== fragment) history.replaceState(history.state, '', base + fragment);
    }
    if (!location.hash) return;
    let id: string;
    try {id = decodeURIComponent(location.hash.slice(1));} catch {return;}
    const target = document.getElementById(id);
    if (target) {
      target.scrollIntoView({block: 'start'});
      setRestoredAnchor(true);
    }
  }, [base, book, requestedChapter, restoredAnchor]);

  return <div className="lb-app" data-testid="live-book">
    <header className="lb-header">
      <a href="/" className="lb-brand"><BrandMark/><span>{productName}<small>Repository books</small></span></a>
      <nav className="lb-header-links" aria-label="Repository navigation">
        <a href={base + '/explore'}>Explore architecture <span aria-hidden="true">↗</span></a>
      </nav>
    </header>
    <main className="lb-main">
        <section className="lb-progress" aria-label="Book progress" data-testid="live-book-progress">
          <div className="lb-progress-work" aria-live="polite" aria-atomic="true">
            <span className={'lb-indicator is-' + (reviewOpen ? 'review-open' : book.status)}><span aria-hidden="true"/>{reviewOpen ? 'Review open' : bookStatus[book.status]}</span>
            <div>
              <strong>{reviewOpen ? 'Book available to read' : book.activity.label}</strong>
              {reviewOpen ? <p>{openReviews} {openReviews === 1 ? 'chapter needs' : 'chapters need'} further review.</p> :
                book.activity.detail && <p>{book.activity.detail}</p>}
            </div>
          </div>
          <div className="lb-progress-meta">
            {book.chapters.length > 0 && <a href="#contents">{ready} of {book.chapters.length} chapters available{draft && ' to preview'}</a>}
            <time dateTime={book.updatedAt} title={book.updatedAt}>Updated {displayTime(book.updatedAt)}</time>
          </div>
        </section>
        {connection !== 'connected' && <div className="lb-connection" role="status"><span>Showing the last available revision. Reconnecting…</span><button type="button" onClick={retry}>Retry now</button></div>}
        <section className="lb-intro" aria-labelledby="live-book-title">
          <span className="bk-label">{repository.repository}</span>
          <h1 id="live-book-title"><RichText text={book.title}/></h1>
          {book.subtitle && <p className="lb-subtitle"><RichText text={book.subtitle}/></p>}
          <PublicationEngagement repository={repository} title={book.title}/>
          {book.introduction?.map((text, index) => <p key={index}><RichText text={text}/></p>)}
          {book.cover && <Illustration image={book.cover} apiBasePath={repository.apiBasePath} revision={book.revision} cover/>}
        </section>
        <div className="lb-reading-layout">
          <aside className="lb-sidebar">
            <Contents chapters={book.chapters} editorialIssues={editorialIssues} draft={draft}/>
            {!!book.history?.length && <details className="lb-history">
              <summary>Recent activity</summary>
              <ol>{book.history.slice(0, 6).map((event, index) => <li key={event.at + ':' + index}>
                <strong>{event.label}</strong>{event.detail && <p>{event.detail}</p>}
                {event.at && <time dateTime={event.at}>{displayTime(event.at)}</time>}
              </li>)}</ol>
            </details>}
          </aside>
          <div className="lb-reading" data-testid="live-book-revision" data-revision={book.revision}>
            {ready > 0 ? book.chapters.map((chapter, index) => readable(chapter) &&
              <Chapter chapter={chapter} review={chapterReview(chapter, editorialIssues.has(chapter.id))} number={index + 1} repo={repository} commit={book.sourceCommit ?? repository.sourceCommit} revision={book.revision} draft={draft} key={chapter.id}/>) :
              <section className="lb-empty"><h2>Chapters will appear here</h2><p>Watch the contents to see what’s planned. You can read each chapter as soon as its draft is ready.</p></section>}
          </div>
        </div>
        <footer className="lb-footer"><OpenSourceLinks/>
          <span>Book revision {book.revision}</span>
          {book.sourceCommit && <span>Source <code title={book.sourceCommit}>{book.sourceCommit.slice(0, 7)}</code></span>}
        </footer>
    </main>
  </div>;
}

function Contents({chapters, editorialIssues, draft}: {chapters: LiveChapter[]; editorialIssues: Set<string>; draft: boolean}) {
  return <nav className="lb-contents" id="contents" aria-label="Book contents" data-testid="live-book-contents">
    <h2>Contents</h2>
    {chapters.length > 0 ? <ol>{chapters.map((chapter, index) => {
      const review = chapterReview(chapter, editorialIssues.has(chapter.id));
      return <li className="lb-contents-item" key={chapter.id}>
        <span className="lb-index" aria-hidden="true">{String(index + 1).padStart(2, '0')}</span>
        <div>{readable(chapter) ? <a href={'#' + encodeURIComponent(chapterAnchor(chapter.id))}><RichText text={chapter.title}/></a> : <span><RichText text={chapter.title}/></span>}
          <small className={'lb-chapter-state is-' + (review ?? chapter.status)}>{review ? reviewLabels[review] : draft && chapter.status === 'available' ? 'Draft' : chapterStatus[chapter.status]}</small>
        </div>
      </li>;
    })}</ol> : <p>The outline is taking shape.</p>}
  </nav>;
}

function Chapter({chapter, review, number, repo, commit, revision, draft}: {chapter: LiveChapter; review?: ReaderReviewStatus; number: number;
  repo: RepositorySummary; commit: string; revision: number; draft: boolean}) {
  const reviewIssues = chapter.readerReview?.issues;
  const status = chapter.status === 'available' ? (draft ? 'Draft' : '') : chapterStatus[chapter.status];
  return <article className="lb-chapter bk-app" id={chapterAnchor(chapter.id)}>
    <header>
      <span className="bk-label">Chapter {number}{status && ` · ${status}`}{(chapter.revision ?? 0) > 1 && ` · Revision ${chapter.revision}`}</span>
      {review && <span className={'lb-chapter-review is-' + review} data-testid="live-book-chapter-review">{reviewLabels[review]}</span>}
      <h2><RichText text={chapter.title}/></h2>
      {chapter.opener && <p><RichText text={chapter.opener}/></p>}
      {chapter.question && <p className="lb-question"><RichText text={chapter.question}/></p>}
    </header>
    {review === 'needs_review' && !!reviewIssues?.length && <details className="lb-review-notes">
      <summary>Review notes</summary>
      <ul>{reviewIssues.map((issue, index) => <li key={index}><RichText text={issue}/></li>)}</ul>
    </details>}
    {chapter.sections?.map(section => <section className="lb-section" key={section.id}>
      {section.title && <h3><RichText text={section.title}/></h3>}
      {section.blocks.map((block, index) => <Block block={block} repo={repo} commit={commit} revision={revision} key={index}/>)}
      <EvidenceNotes sources={chapter.evidence?.filter(source => section.blocks.some(block => block.evidenceIds?.includes(source.id))) ?? []} repository={repo.repository} commit={commit}/>
    </section>)}
    {chapter.illustration && chapter.illustration.status !== 'available' &&
      <Illustration image={chapter.illustration} apiBasePath={repo.apiBasePath} revision={revision}/>}
    {chapter.recap && <aside className="lb-recap"><h3>Takeaway</h3><p><RichText text={chapter.recap}/></p></aside>}
  </article>;
}

function Block({block, repo, commit, revision}: {block: LiveBookBlock; repo: RepositorySummary; commit: string; revision: number}) {
  switch (block.type) {
    case 'paragraph': return <p><RichText text={block.text}/></p>;
    case 'list': {
      const List = block.ordered ? 'ol' : 'ul';
      return <List>{block.items.map((item, index) => <li key={index}><RichText text={item}/></li>)}</List>;
    }
    case 'image': return <Illustration image={block} apiBasePath={repo.apiBasePath} revision={revision}/>;
    case 'diagram': return <Diagram orderedFlow diagram={{title: block.title, caption: block.caption ?? '',
      nodes: block.nodes.map(node => ({...node, description: node.description ?? ''})),
      edges: block.edges.map(edge => ({...edge, label: edge.label ?? ''}))}}/>;
    case 'source': return <figure className="bk-source-excerpt" data-testid="live-book-source"><figcaption><h4><RichText text={block.title}/></h4>
        {block.explanation && <p><RichText text={block.explanation}/></p>}
        <p className="bk-source-name">{sourceLocation(block)}</p>
      </figcaption><pre><code>{block.excerpt}</code></pre>
      <LiveSourceLink source={block} repository={repo.repository} commit={commit}/></figure>;
    case 'walkthrough': return <Walkthrough block={block} repository={repo.repository} commit={commit}/>;
    case 'checkpoint': return <details className="bk-checkpoint"><summary><RichText text={block.question}/></summary><p><RichText text={block.answer}/></p></details>;
  }
}

function sourceLocation(source: LiveBookSource) {
  return `${source.path}:${source.startLine}` + (source.endLine && source.endLine !== source.startLine ? '–' + source.endLine : '');
}

function LiveSourceLink({source, repository, commit}: {source: LiveBookSource; repository: string; commit: string}) {
  if (!/^[A-Za-z0-9_.-]+\/[A-Za-z0-9_.-]+$/.test(repository) || !/^[0-9a-f]{40}$/.test(commit) || !source.path) return null;
  const line = '#L' + source.startLine + (source.endLine && source.endLine !== source.startLine ? '-L' + source.endLine : '');
  const url = `https://github.com/${repository}/blob/${commit}/${source.path.split('/').map(encodeURIComponent).join('/')}${line}`;
  return <a href={url} className="lb-source-link">View pinned source <span aria-hidden="true">↗</span></a>;
}

function EvidenceNotes({sources, repository, commit}: {sources: LiveBookSource[]; repository: string; commit: string}) {
  if (!sources.length) return null;
  return <details className="lb-evidence"><summary>Sources for this section ({sources.length})</summary>
    {sources.map(source => <figure key={source.id} className="bk-source-excerpt">
      <figcaption className="bk-source-name">{sourceLocation(source)}</figcaption><pre><code>{source.excerpt}</code></pre>
      <LiveSourceLink source={source} repository={repository} commit={commit}/>
    </figure>)}
  </details>;
}

function Walkthrough({block, repository, commit}: {block: Extract<LiveBookBlock, {type: 'walkthrough'}>; repository: string; commit: string}) {
  const [selected, setSelected] = useState(0);
  const step = Math.min(selected, block.steps.length - 1);
  const active = block.steps[step];
  if (!active) return null;
  return <figure className="bk-walkthrough" data-testid="live-walkthrough">
    <figcaption><h4><RichText text={block.title}/></h4>{block.introduction && <p><RichText text={block.introduction}/></p>}</figcaption>
    <div className="bk-walkthrough-controls">
      <button type="button" disabled={step === 0} onClick={() => setSelected(step - 1)}>Previous</button>
      <span>Step {step + 1} of {block.steps.length}</span>
      <button type="button" disabled={step === block.steps.length - 1} onClick={() => setSelected(step + 1)}>Next</button>
    </div>
    <div className="bk-walkthrough-step" aria-live="polite"><h4><RichText text={active.title}/></h4><p><RichText text={active.explanation}/></p>
      {active.source && <p className="bk-source-name">{sourceLocation(active.source)}</p>}
      {active.code && <pre className="lb-walkthrough-code"><code>{active.code}</code></pre>}
      {active.source && <LiveSourceLink source={active.source} repository={repository} commit={commit}/>}
    </div>
    {step === block.steps.length - 1 && block.outcome && <p><RichText text={block.outcome}/></p>}
  </figure>;
}

function Illustration({image, apiBasePath, revision, cover = false}: {image: LiveImage; apiBasePath: string; revision: number; cover?: boolean}) {
  const [failed, setFailed] = useState<{url: string; revision: number}>();
  const prefix = apiBasePath + '/live-book/assets/';
  const src = image.src;
  if (image.status === 'generating') return <p className="lb-illustration-status">Creating this illustration…</p>;
  if (image.status === 'failed') return <p className="lb-illustration-status">The illustration is currently unavailable.</p>;
  if (!src || !src.startsWith(prefix) || !/^[\w.-]+\.(png|jpe?g|webp)$/i.test(src.slice(prefix.length)) || (failed?.url === src && failed.revision === revision)) return null;
  return <figure className={'lb-illustration' + (cover ? ' is-cover' : '')} data-testid="live-book-illustration">
    <img src={src} alt={image.alt} loading={cover ? 'eager' : 'lazy'} onError={() => setFailed({url: src, revision})}/>
    {image.caption && <figcaption><RichText text={image.caption}/></figcaption>}
  </figure>;
}
