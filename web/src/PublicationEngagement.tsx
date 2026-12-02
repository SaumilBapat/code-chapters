import { useEffect, useRef, useState } from 'react';
import type { RepositorySummary } from './repositoryRouting';
import './publicationEngagement.css';

export type PublicationStats = {views: number; likes: number; stars: number; shares: number; comments: number; liked: boolean; starred: boolean};
type Comment = {id: number; name: string; body: string; createdAt: number; isOwn: boolean};
type Response = {schema: string; csrfToken: string; publication: PublicationStats; items?: Comment[]; hasMore?: boolean};
export const emptyStats: PublicationStats = {views: 0, likes: 0, stars: 0, shares: 0, comments: 0, liked: false, starred: false};
export const engagementUrl = '/api/crawl/engagement';

export function validStats(value: unknown): value is PublicationStats {
  if (!value || typeof value !== 'object') return false;
  const row = value as PublicationStats;
  return ['views', 'likes', 'stars', 'shares', 'comments'].every(key => Number.isSafeInteger(row[key as keyof PublicationStats]) && Number(row[key as keyof PublicationStats]) >= 0)
    && typeof row.liked === 'boolean' && typeof row.starred === 'boolean';
}

export function EngagementIcon({kind}: {kind: 'view' | 'like' | 'star' | 'comment' | 'share'}) {
  return <svg viewBox="0 0 24 24" aria-hidden="true" fill="none" stroke="currentColor" strokeWidth="1.6" strokeLinecap="round" strokeLinejoin="round">
    {kind === 'view' && <><path d="M2 12s3.5-7 10-7 10 7 10 7-3.5 7-10 7S2 12 2 12Z"/><circle cx="12" cy="12" r="3"/></>}
    {kind === 'like' && <path d="M20.8 4.7a5.5 5.5 0 0 0-7.8 0L12 5.8l-1.1-1.1a5.5 5.5 0 0 0-7.8 7.8L12 21l8.8-8.5a5.5 5.5 0 0 0 0-7.8Z"/>}
    {kind === 'star' && <path d="m12 2.5 3 6.1 6.7 1-4.9 4.7 1.2 6.7-6-3.2L6 21l1.2-6.7L2.3 9.6l6.7-1L12 2.5Z"/>}
    {kind === 'comment' && <path d="M21 11.5a8.5 8.5 0 0 1-8.5 8.5 10 10 0 0 1-4-.8L3 21l1.8-5.5a10 10 0 0 1-.8-4A8.5 8.5 0 0 1 12.5 3 8.5 8.5 0 0 1 21 11.5Z"/>}
    {kind === 'share' && <><path d="M12 16V3m-4 4 4-4 4 4"/><path d="M7 10H5a2 2 0 0 0-2 2v7a2 2 0 0 0 2 2h14a2 2 0 0 0 2-2v-7a2 2 0 0 0-2-2h-2"/></>}
  </svg>;
}

async function readResponse(response: globalThis.Response): Promise<Response> {
  const data = await response.json().catch(() => null);
  if (!response.ok) throw Error(data?.error?.message || 'Reader activity is unavailable. Please try again.');
  if (data?.schema !== 'code-chapters-engagement-v1' || typeof data.csrfToken !== 'string' || !validStats(data.publication)) {
    throw Error('Reader activity could not be loaded.');
  }
  return data;
}

export function PublicationCounts({stats}: {stats: PublicationStats}) {
  return <div className="pe-counts" aria-label="Reader activity">
    <span><EngagementIcon kind="view"/>{stats.views.toLocaleString()} {stats.views === 1 ? 'view' : 'views'}</span>
    <span><EngagementIcon kind="like"/>{stats.likes.toLocaleString()} {stats.likes === 1 ? 'like' : 'likes'}</span>
    <span><EngagementIcon kind="comment"/>{stats.comments.toLocaleString()} {stats.comments === 1 ? 'comment' : 'comments'}</span>
  </div>;
}

export default function PublicationEngagement({repository, title}: {repository: RepositorySummary; title: string}) {
  const path = engagementUrl + '/' + repository.key;
  const [data, setData] = useState<Response | null>(null);
  const [error, setError] = useState('');
  const [notice, setNotice] = useState('');
  const [busy, setBusy] = useState('');
  const [discussion, setDiscussion] = useState(false);
  const [manualLink, setManualLink] = useState('');
  const current = useRef<Response | null>(null);
  const commentOpener = useRef<HTMLButtonElement>(null);
  const live = useRef(true);
  const setResponse = (next: Response) => {if (live.current) {current.current = next; setData(next);}};
  async function refresh() {
    const next = await readResponse(await fetch(path, {credentials: 'same-origin', cache: 'no-store'}));
    setResponse(next);
    return next;
  }
  useEffect(() => {
    live.current = true;
    let timer: number | undefined;
    let viewed = false;
    async function recordView() {
      if (viewed || document.hidden || !current.current) return;
      viewed = true;
      try {await post('view', {});} catch { /* Views must never interrupt reading. */ }
    }
    function watchVisibility() {
      window.clearTimeout(timer);
      if (!viewed && !document.hidden) timer = window.setTimeout(recordView, 2000);
    }
    void refresh().then(() => {setError(''); watchVisibility();}).catch(cause => {if (live.current) setError(cause.message);});
    document.addEventListener('visibilitychange', watchVisibility);
    return () => {live.current = false; window.clearTimeout(timer); document.removeEventListener('visibilitychange', watchVisibility);};
  }, [path]);

  async function post(action: string, body: unknown): Promise<Response> {
    if (!current.current) throw Error('Reader activity is still loading.');
    const next = await readResponse(await fetch(path + '/' + action, {method: 'POST', credentials: 'same-origin', cache: 'no-store',
      headers: {'Content-Type': 'application/json', 'X-Reader-CSRF': current.current.csrfToken}, body: JSON.stringify(body)}));
    // Reactions and view receipts do not replace an already-open comment list.
    const merged = {...current.current, ...next};
    setResponse(merged);
    return merged;
  }
  async function react(kind: 'like' | 'star') {
    if (!data || busy) return;
    const active = !(kind === 'like' ? data.publication.liked : data.publication.starred);
    setBusy(kind); setError(''); setNotice('');
    try {await post('reaction', {kind, active}); setNotice(kind === 'star' ? active ? 'Saved to your starred guides in this browser.' : 'Removed from your starred guides.' : '');}
    catch (cause) {setError((cause as Error).message);}
    finally {setBusy('');}
  }
  async function share() {
    if (busy) return;
    setBusy('share'); setError(''); setNotice('');
    const url = new URL(repository.canonicalBasePath, location.origin);
    if (location.hash.startsWith('#chapter-')) url.hash = location.hash;
    let shared = false;
    try {
      if (navigator.share) {await navigator.share({title, url: url.href}); setNotice('Shared.');}
      else {await navigator.clipboard.writeText(url.href); setNotice('Link copied.');}
      shared = true;
      if (current.current) await post('share', {});
    } catch (cause) {
      if ((cause as Error).name !== 'AbortError') {
        if (shared) setError('Your link was shared, but its count could not be updated.');
        else {setManualLink(url.href); setNotice('Copy this link to share the guide.');}
      }
    } finally {setBusy('');}
  }
  async function openDiscussion() {
    setDiscussion(true); setError('');
    try {await refresh();} catch (cause) {setError((cause as Error).message);}
  }
  function closeDiscussion() {
    setDiscussion(false);
    requestAnimationFrame(() => commentOpener.current?.focus({preventScroll: true}));
  }
  return <div className="pe-publication" data-testid="publication-engagement">
    <div className="pe-toolbar" aria-label="Engage with this guide">
      <span className="pe-views" title="Reading sessions, counted since this feature launched"><EngagementIcon kind="view"/><span>{data ? data.publication.views.toLocaleString() : '—'} {data?.publication.views === 1 ? 'view' : 'views'}</span></span>
      <div className="pe-actions">
        <button type="button" aria-label={data?.publication.liked ? 'Unlike this guide' : 'Like this guide'} aria-pressed={data?.publication.liked ?? false} disabled={!data || !!busy} onClick={() => {void react('like');}}>
          <EngagementIcon kind="like"/><span>{data?.publication.liked ? 'Liked' : 'Like'}</span><span className="pe-total">{data?.publication.likes ?? '—'}</span>
        </button>
        <button type="button" aria-label={data?.publication.starred ? 'Unstar this guide' : 'Star this guide'} aria-pressed={data?.publication.starred ?? false} disabled={!data || !!busy} onClick={() => {void react('star');}}>
          <EngagementIcon kind="star"/><span>{data?.publication.starred ? 'Starred' : 'Star'}</span><span className="pe-total">{data?.publication.stars ?? '—'}</span>
        </button>
        <button type="button" ref={commentOpener} onClick={() => {void openDiscussion();}} aria-label="Open comments"><EngagementIcon kind="comment"/><span>Comments</span><span className="pe-total">{data?.publication.comments ?? '—'}</span></button>
        <button type="button" onClick={() => {void share();}} disabled={!!busy} aria-label="Share this guide"><EngagementIcon kind="share"/><span>Share</span>{data && <span className="pe-total">{data.publication.shares}</span>}</button>
      </div>
    </div>
    <div className="pe-feedback" aria-live="polite">{notice && <p>{notice}</p>}{error && <p className="pe-error" role="alert">{error} {!data && <button type="button" onClick={() => {void refresh().then(() => setError('')).catch(cause => setError(cause.message));}}>Retry</button>}</p>}</div>
    {manualLink && <label className="pe-manual-link">Guide link<input readOnly value={manualLink} onFocus={event => event.target.select()}/></label>}
    {discussion && <Discussion title={title} data={data} error={error} onClose={closeDiscussion}
      onPost={post} onRefresh={refresh} path={path}/>}
  </div>;
}

function savedName() {try {return localStorage.getItem('code-chapters-comment-name') || '';} catch {return '';}}

function Discussion({title, data, error, onClose, onPost, onRefresh, path}: {title: string; data: Response | null; error: string;
  onClose: () => void; onPost: (action: string, body: unknown) => Promise<Response>; onRefresh: () => Promise<Response>; path: string}) {
  const dialog = useRef<HTMLDialogElement>(null);
  const [name, setName] = useState(savedName);
  const [body, setBody] = useState('');
  const [posting, setPosting] = useState(false);
  const [failure, setFailure] = useState('');
  const [success, setSuccess] = useState('');
  const [earlier, setEarlier] = useState<Comment[]>([]);
  const [more, setMore] = useState<boolean | null>(null);
  const [loadingEarlier, setLoadingEarlier] = useState(false);
  const [website, setWebsite] = useState('');
  const pending = useRef<{name: string; body: string; requestId: string} | null>(null);
  const textarea = useRef<HTMLTextAreaElement>(null);
  useEffect(() => {dialog.current?.showModal();}, []);
  const comments = [...earlier, ...(data?.items || [])].filter((comment, index, list) => list.findIndex(other => other.id === comment.id) === index);
  async function submit(event: React.FormEvent) {
    event.preventDefault();
    if (posting || !data) return;
    setPosting(true); setFailure(''); setSuccess('');
    if (pending.current?.name !== name || pending.current?.body !== body) pending.current = {name, body, requestId: crypto.randomUUID()};
    try {
      await onPost('comments', {...pending.current, website});
      try {localStorage.setItem('code-chapters-comment-name', name.trim());} catch { /* Comments work without browser storage. */ }
      pending.current = null; setBody(''); setEarlier([]); setMore(null); setSuccess('Your comment is published.'); textarea.current?.focus();
    } catch (cause) {setFailure((cause as Error).message);}
    finally {setPosting(false);}
  }
  async function remove(id: number) {
    if (posting) return;
    setPosting(true); setFailure('');
    try {await onPost('comments/' + id, {}); setEarlier(previous => previous.filter(comment => comment.id !== id)); setSuccess('Comment removed.');}
    catch (cause) {setFailure((cause as Error).message);}
    finally {setPosting(false);}
  }
  async function loadEarlier() {
    if (!comments.length || loadingEarlier) return;
    setLoadingEarlier(true); setFailure('');
    try {
      const next = await readResponse(await fetch(path + '/comments?before=' + comments[0].id, {credentials: 'same-origin', cache: 'no-store'}));
      setEarlier(previous => [...(next.items || []), ...previous]); setMore(next.hasMore ?? false);
    } catch (cause) {setFailure((cause as Error).message);}
    finally {setLoadingEarlier(false);}
  }
  return <dialog className="pe-dialog" ref={dialog} onClose={onClose} onClick={event => {if (event.target === event.currentTarget) dialog.current?.close();}} aria-labelledby="pe-discussion-title">
    <div className="pe-dialog-inner">
      <header><div><span className="pe-eyebrow">Reader discussion</span><h2 id="pe-discussion-title">Comments <span>{data?.publication.comments ?? ''}</span></h2><p>{title}</p></div>
        <button type="button" className="pe-close" aria-label="Close comments" onClick={() => dialog.current?.close()}>×</button></header>
      <div className="pe-comment-list" aria-label="Reader comments" aria-live="polite">
        {!data && <p>{error || 'Loading comments…'} <button type="button" onClick={() => {void onRefresh().catch(cause => setFailure(cause.message));}}>Retry</button></p>}
        {data && !comments.length && <div className="pe-empty"><EngagementIcon kind="comment"/><h3>Start the conversation</h3><p>Ask a question, share an observation, or suggest a correction.</p></div>}
        {(more ?? data?.hasMore) && <button type="button" className="pe-earlier" disabled={loadingEarlier} onClick={() => {void loadEarlier();}}>{loadingEarlier ? 'Loading…' : 'Load earlier comments'}</button>}
        {comments.map(comment => <article className="pe-comment" key={comment.id} data-testid="reader-comment">
          <div className="pe-comment-meta"><strong>{comment.name}</strong><span className="pe-guest">Guest</span><time dateTime={new Date(comment.createdAt * 1000).toISOString()}>{new Date(comment.createdAt * 1000).toLocaleDateString(undefined, {month: 'short', day: 'numeric'})}</time></div>
          <p>{comment.body}</p>{comment.isOwn && <button type="button" className="pe-remove" disabled={posting} onClick={() => {void remove(comment.id);}}>Remove your comment</button>}
        </article>)}
      </div>
      <form onSubmit={event => {void submit(event);}} className="pe-comment-form">
        <h3>Join the discussion</h3><p>Comment as a guest. Your name and comment will be public.</p>
        <label htmlFor="pe-comment-name">Your name<input id="pe-comment-name" autoComplete="nickname" maxLength={60} required value={name} disabled={posting} onChange={event => setName(event.target.value)}/></label>
        <label htmlFor="pe-comment-body">Your comment<textarea id="pe-comment-body" ref={textarea} rows={4} maxLength={1000} required value={body} disabled={posting} placeholder="What would you add to this guide?" onChange={event => setBody(event.target.value)}/></label>
        <label className="pe-honeypot" aria-hidden="true">Website<input tabIndex={-1} autoComplete="off" value={website} onChange={event => setWebsite(event.target.value)}/></label>
        <div className="pe-form-footer"><span>{body.length}/1,000</span><button type="submit" disabled={!data || posting || !body.trim() || !name.trim()}>{posting ? 'Publishing…' : 'Post comment'}</button></div>
        {failure && <p className="pe-error" role="alert">{failure}</p>}{success && <p role="status">{success}</p>}
      </form>
    </div>
  </dialog>;
}
