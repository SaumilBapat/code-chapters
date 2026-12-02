import type { MouseEvent } from 'react';
import { flushReaderSnapshot } from './bookHistory';
import { parseRepositoryPath } from './repositoryRouting';

export interface LinkState {readerY?: number; readerOpen?: string[]; readerReturn?: {href: string; label: string; state: LinkState}}
const contexts = new Map<string, LinkState>();

export function shouldResolveBookRoute(pathname: string) {
  return ['read', 'reference'].includes(parseRepositoryPath(pathname).surface);
}

export function linkState(href: string): LinkState {
  const stored = contexts.get(href);
  if (stored) return stored;
  const returning = history.state?.readerReturn;
  return returning?.href === href ? returning.state ?? {} : {};
}
export function contextualHref(href: string, state: LinkState): string {
  contexts.delete(href); contexts.set(href, state);
  while (contexts.size > 512) contexts.delete(contexts.keys().next().value!);
  return href;
}
export function returningHref(href: string) {
  const returning = history.state?.readerReturn;
  return contextualHref(href, {...(returning?.href === href ? returning.state : linkState(href))});
}
export function navigateByHref(href: string) {
  const target = new URL(href, location.origin);
  if (target.origin !== location.origin || ['legacy', 'unknown'].includes(parseRepositoryPath(target.pathname).surface)) {
    location.assign(href); return;
  }
  flushReaderSnapshot();
  const state = {...linkState(href), readerNavigation: crypto.randomUUID()};
  history.pushState(state, '', href);
  if (shouldResolveBookRoute(target.pathname)) location.reload();
  else dispatchEvent(new PopStateEvent('popstate', {state}));
}
export function followAppLink(event: MouseEvent<HTMLAnchorElement>, href: string) {
  if (event.button || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey || event.currentTarget.target === '_blank') return;
  const url = new URL(href, location.origin);
  if (url.origin !== location.origin) return;
  if (['legacy', 'unknown'].includes(parseRepositoryPath(url.pathname).surface)) return;
  event.preventDefault();
  navigateByHref(href);
}
