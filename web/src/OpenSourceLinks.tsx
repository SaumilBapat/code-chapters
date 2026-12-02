import './openSourceLinks.css';
export const sourceRepository = 'https://github.com/SaumilBapat/code-chapters';

export default function OpenSourceLinks() {
  return <div className="os-links" data-testid="open-source-links">
    <p>Open source under Apache 2.0. See how it works, suggest a change, or run your own instance.</p>
    <nav aria-label="Open source project">
      <a href={sourceRepository}>Source code <span aria-hidden="true">↗</span></a>
      <a href={sourceRepository + '/blob/main/docs/architecture.md'}>How it works <span aria-hidden="true">↗</span></a>
      <a href={sourceRepository + '/blob/main/docs/self-hosting.md'}>Run locally <span aria-hidden="true">↗</span></a>
    </nav>
  </div>;
}
