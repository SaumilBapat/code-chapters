import { Fragment, useEffect, useId, useLayoutEffect, useRef, useState } from 'react';
import type { ReactNode } from 'react';
import type { ArchitectureCatalog, CatalogEvidence, SourceRef } from './hierarchyModel';
import { sourcePath } from './hierarchyModel';
import type { BookBlock, BookChapter, BookDiagram, BookIndex, BookWalkthrough, WalkthroughStep, WalkthroughValue } from './bookModel';
import { readableStatus } from './bookModel';
import { followAppLink } from './appNavigation';
import type { BookRoute } from './bookNavigation';

export interface BookEnvironment {
  book: BookIndex;
  catalog: ArchitectureCatalog;
  evidence: Map<string, CatalogEvidence>;
  chapter: BookChapter | null;
  route: BookRoute;
  navigate: (patch: Partial<BookRoute>, options?: {replace?: boolean; keepScroll?: boolean}) => void;
  sourceHref: (source: SourceRef, section: string) => string;
  exploreHref: (scopeKey: string | undefined, section: string, lens?: string, flowId?: string) => string;
  conceptHref: (id: string, section?: string) => string;
  returnHref: (section?: string) => string;
  remember: () => void;
}

export function RichText({text}: {text: string}) {
  return <>{text.split(/(`[^`]+`|\*\*[^*]+\*\*)/g).map((part, i) =>
    part.startsWith('`') ? <code key={i}>{part.slice(1, -1)}</code> :
    part.startsWith('**') ? <strong key={i}>{part.slice(2, -2)}</strong> : <Fragment key={i}>{part}</Fragment>
  )}</>;
}

export function OutboundLink({getHref, env, children, className = '', testId, source, scopeId}: {
  getHref: () => string; env: BookEnvironment; children: ReactNode; className?: string; testId?: string;
  source?: SourceRef; scopeId?: string;
}) {
  return <a href={getHref()} className={className} data-testid={testId}
    data-path={source && sourcePath(source)} data-line={source?.line} data-scope-id={scopeId}
    onPointerDown={event => {event.currentTarget.href = getHref();}}
    onContextMenu={event => {event.currentTarget.href = getHref();}}
    onClick={event => {env.remember(); const href = getHref(); event.currentTarget.href = href; followAppLink(event, href);}}>{children}</a>;
}

export function SourceLink({source, env, section, label = 'Inspect full source'}: {
  source?: SourceRef; env: BookEnvironment; section: string; label?: string;
}) {
  if (!source?.fileKey) return null;
  return <OutboundLink env={env} source={source} testId="book-source-link" className="bk-action"
    getHref={() => env.sourceHref(source, section)}>{label}</OutboundLink>;
}

export function EvidenceNotes({ids = [], env, section, detailId}: {
  ids?: string[]; env: BookEnvironment; section: string; detailId: string;
}) {
  const records = [...new Set(ids)].map(id => env.evidence.get(id)).filter((v): v is CatalogEvidence => !!v);
  if (!records.length) return null;
  return <details className="bk-evidence" data-book-detail={detailId}>
    <summary>{records.length === 1 ? 'Source and evidence' : `Sources and evidence (${records.length})`}</summary>
    <div>{records.map(record => <article key={record.id}>
      <span className="bk-status">{readableStatus(record.kind)} · {readableStatus(record.status)}</span>
      {record.claim && <p>{record.claim}</p>}
      {record.fileKey && <p className="bk-source-name">{sourcePath(record)}:{record.line ?? 1}{record.endLine && record.endLine !== record.line ? `–${record.endLine}` : ''}</p>}
      <SourceLink source={record} env={env} section={section}/>
      {record.receipt != null && <details data-book-detail={`${detailId}-${record.id}-receipt`}><summary>{record.kind === 'experiment' ? 'Experiment receipt' : 'Supporting record'}</summary><pre className="bk-json">{JSON.stringify(record.receipt, null, 2)}</pre></details>}
    </article>)}</div>
  </details>;
}

export function Diagram({diagram, env, section = '', compact = false, orderedFlow = false}: {
  diagram: BookDiagram; env?: BookEnvironment; section?: string; compact?: boolean; orderedFlow?: boolean;
}) {
  const nodesById = new Map(diagram.nodes.map(node => [node.id, node]));
  // The board only has safe arrow lanes for adjacent cards in display order.
  const useRelationships = orderedFlow && !(diagram.nodes.length > 1 &&
    nodesById.size === diagram.nodes.length && diagram.edges.length === diagram.nodes.length - 1 &&
    diagram.nodes.slice(1).every((node, index) =>
      diagram.edges.some(edge => edge.from === diagram.nodes[index].id && edge.to === node.id)));
  const connectedNodes = new Set(diagram.edges.flatMap(edge => [edge.from, edge.to]));
  const holder = useRef<HTMLDivElement>(null);
  const [geometry, setGeometry] = useState<{width: number; height: number; paths: {id: string; d: string}[]}>({width: 1, height: 1, paths: []});
  const markerId = 'book-arrow-' + useId().replace(/[^a-zA-Z0-9]/g, '');
  useEffect(() => {
    const element = holder.current;
    if (!element) return;
    const update = () => {
      const bounds = element.getBoundingClientRect();
      const rects = new Map([...element.querySelectorAll<HTMLElement>('[data-diagram-node]')].map(node => {
        const rect = node.getBoundingClientRect();
        return [node.dataset.diagramNode!, {x: rect.left - bounds.left, y: rect.top - bounds.top, w: rect.width, h: rect.height}];
      }));
      const paths = diagram.edges.flatMap((edge, i) => {
        const from = rects.get(edge.from), to = rects.get(edge.to);
        if (!from || !to) return [];
        if (Math.abs(from.y - to.y) < 20) {
          const forward = to.x > from.x, x1 = from.x + (forward ? from.w : 0), x2 = to.x + (forward ? 0 : to.w);
          const y1 = from.y + from.h / 2, y2 = to.y + to.h / 2, mid = (x1 + x2) / 2;
          return [{id: String(i), d: `M${x1},${y1} C${mid},${y1} ${mid},${y2} ${x2},${y2}`}];
        }
        const x1 = from.x + from.w / 2, x2 = to.x + to.w / 2, forward = to.y > from.y;
        const y1 = from.y + (forward ? from.h : 0), y2 = to.y + (forward ? 0 : to.h), mid = (y1 + y2) / 2;
        return [{id: String(i), d: `M${x1},${y1} C${x1},${mid} ${x2},${mid} ${x2},${y2}`}];
      });
      setGeometry({width: bounds.width, height: bounds.height, paths});
    };
    const observer = new ResizeObserver(update);
    observer.observe(element);
    element.querySelectorAll('[data-diagram-node]').forEach(node => observer.observe(node));
    update();
    return () => observer.disconnect();
  }, [diagram, useRelationships]);
  const layout = orderedFlow ? useRelationships ? 'is-relationships' : 'is-ordered-chain' : '';
  return <figure className={`bk-diagram ${compact ? 'is-compact' : ''} ${layout}`} data-testid={compact ? 'book-orientation' : 'book-diagram'}>
    <figcaption><strong>{diagram.title}</strong>{!compact && (!useRelationships || diagram.caption) && <p>{diagram.caption}</p>}</figcaption>
    {!useRelationships && <div className="bk-diagram-board" ref={holder}>
      <svg aria-hidden="true" className="bk-diagram-lines" viewBox={`0 0 ${geometry.width} ${geometry.height}`}>
        <defs><marker id={markerId} viewBox="0 0 10 10" refX="9" refY="5" markerWidth="5" markerHeight="5" orient="auto-start-reverse"><path d="M0 0 L10 5 L0 10 z" fill="currentColor"/></marker></defs>
        {geometry.paths.map(path => <path key={path.id} d={path.d} markerEnd={`url(#${markerId})`}/>)}
      </svg>
      <div className={`bk-diagram-nodes ${diagram.nodes.length <= 3 ? 'has-three' : ''}`}>
        {diagram.nodes.map(node => env && node.scopeKey ? <OutboundLink key={node.id} env={env} scopeId={node.scopeId}
          testId="book-explore-link" className="bk-diagram-node" getHref={() => env.exploreHref(node.scopeKey, section)}>
          <span data-diagram-node={node.id}><strong>{node.label}</strong>{!compact && <small>{node.description}</small>}</span>
        </OutboundLink> : <div key={node.id} className="bk-diagram-node"><span data-diagram-node={node.id}><strong>{node.label}</strong>{!compact && <small>{node.description}</small>}</span></div>)}
      </div>
    </div>}
    {(!compact || useRelationships) && <ul className="bk-connections" role={orderedFlow ? 'list' : undefined}>
      {diagram.edges.map((edge, i) => <li key={i}>
        <span>{nodesById.get(edge.from)?.label}</span><span aria-hidden="true"> → </span>
        {orderedFlow && <span className="bk-relationship-direction"> to </span>}
        <span>{nodesById.get(edge.to)?.label}</span>{(!useRelationships || edge.label) && <small>{edge.label}</small>}
      </li>)}
      {useRelationships && diagram.nodes.filter(node => !connectedNodes.has(node.id) || node.description)
        .map(node => <li key={node.id}><span>{node.label}</span>{node.description && <small>{node.description}</small>}</li>)}
    </ul>}
    {compact && <p className="bk-diagram-caption">{diagram.caption}</p>}
  </figure>;
}

export function ConceptCard({id, env, section = ''}: {id: string; env: BookEnvironment; section?: string}) {
  const concept = env.book.concepts.find(c => c.id === id);
  if (!concept) return null;
  return <article className="bk-concept" data-testid={`book-term-${concept.id}`} id={`term-${concept.id.replace(/[^a-zA-Z0-9-]/g, '-')}`}>
    <h3>{concept.term}</h3><p><RichText text={concept.definition}/></p>
    {concept.prerequisiteConceptIds.length > 0 && <p className="bk-concept-related">Builds on {concept.prerequisiteConceptIds.map((key, i) => <Fragment key={key}>{i > 0 && ', '}<OutboundLink env={env} getHref={() => env.conceptHref(key, section)}>{env.book.concepts.find(c => c.id === key)?.term ?? key}</OutboundLink></Fragment>)}</p>}
    <EvidenceNotes ids={concept.evidenceIds} env={env} section={section} detailId={`${env.chapter?.id ?? 'reference'}-${section}-${concept.id}-sources`}/>
  </article>;
}

function FlowLesson({id, title, introduction, env, section}: {
  id: string; title?: string; introduction?: string; env: BookEnvironment; section: string;
}) {
  const flow = env.catalog.flows.find(f => f.id === id);
  if (!flow) return <p className="bk-notice">This flow is unavailable in this edition.</p>;
  const selected = flow.steps.find(s => env.route.flow === flow.id && s.id === env.route.step) ?? flow.steps[0];
  const choose = (step: string) => env.navigate({flow: flow.id, step}, {replace: true, keepScroll: true});
  return <figure className="bk-flow" data-testid={`book-flow-${flow.id}`}>
    <figcaption><span className="bk-status">Source-inferred flow</span><h3>{title ?? flow.label}</h3><p>{introduction ?? flow.summary}</p></figcaption>
    <div className="bk-flow-layout"><nav className="bk-flow-steps" aria-label={`${flow.label} steps`}>{flow.steps.map((step, i) =>
      <button key={step.id} aria-pressed={step.id === selected.id} onClick={() => choose(step.id)}><span>{i + 1}</span>{step.label}</button>
    )}</nav><div className="bk-flow-detail" aria-live="polite">
      <span className="bk-label">{readableStatus(selected.kind ?? 'operation')}</span><h4>{selected.label}</h4><p>{selected.description}</p>
      <SourceLink source={selected.source} env={env} section={section}/>
      <div className="bk-flow-branches">{flow.edges.filter(edge => edge.from === selected.id).map((edge, i) => <button key={i} onClick={() => choose(edge.to)}>
        <span className={edge.kind === 'failure' ? 'is-failure' : ''}>{edge.label || readableStatus(edge.kind ?? 'continue')}</span>
        <strong>{flow.steps.find(s => s.id === edge.to)?.label}</strong>
      </button>)}</div>
      <EvidenceNotes ids={selected.evidenceIds} env={env} section={section} detailId={`${section}-${id}-${selected.id}-evidence`}/>
    </div></div>
    <OutboundLink env={env} scopeId={flow.entryScopeId} testId="book-explore-link" className="bk-action"
      getHref={() => env.exploreHref(flow.entryScopeKey, section, 'behavior', flow.id)}>Explore the full flow</OutboundLink>
  </figure>;
}

const walkthroughProvenance = {
  'source-inferred': 'Inferred from source',
  illustrative: 'Illustrative example',
  observed: 'Observed run',
};

function WalkthroughValues({title, values, previous = []}: {
  title: string; values: WalkthroughValue[]; previous?: WalkthroughValue[];
}) {
  if (!values.length) return null;
  return <div className="bk-walkthrough-values">
    <h5>{title}</h5>
    <dl>{values.map(({label, value}) => {
      const before = previous.find(item => item.label === label)?.value;
      const changed = before !== undefined && before !== value;
      return <div key={label}>
        <dt>{label}</dt>
        <dd className={changed ? 'is-changed' : undefined}>
          {changed && <><span className="bk-screen-reader">Previous value </span><del>{before}</del><span aria-hidden="true"> → </span><span className="bk-screen-reader">, current value </span></>}
          {/\x60[^\x60]+\x60/.test(value) ? <RichText text={value}/> : <code>{value}</code>}
        </dd>
      </div>;
    })}</dl>
  </div>;
}

function WalkthroughSource({step, env, section}: {
  step: WalkthroughStep; env: BookEnvironment; section: string;
}) {
  const evidence = step.sourceEvidenceId && env.evidence.get(step.sourceEvidenceId);
  const excerpt = useRef<HTMLPreElement>(null);
  useLayoutEffect(() => {
    const viewport = excerpt.current;
    const target = viewport?.querySelector('.is-focused');
    if (viewport && target) {
      viewport.scrollTop = Math.max(0, target.getBoundingClientRect().top - viewport.getBoundingClientRect().top - 16);
    }
  }, [step, evidence]);
  if (!evidence) return null;
  const firstLine = evidence.line ?? 1;
  const focus = new Set(step.focusLines ?? []);
  return <div className="bk-walkthrough-source">
    <h5>Source for this step</h5>
    {sourcePath(evidence) && <p className="bk-source-name">{sourcePath(evidence)}:{firstLine}</p>}
    {evidence.excerpt && <pre ref={excerpt} tabIndex={0} aria-label="Source excerpt"><code>{evidence.excerpt.split('\n').map((line, index) =>
      <span key={index} className={focus.has(firstLine + index) ? 'is-focused' : undefined}>
        <span aria-hidden="true" className="bk-walkthrough-line-number">{firstLine + index}</span>
        <span>{line}{'\n'}</span>
      </span>)}</code></pre>}
    <SourceLink source={{...evidence, line: step.focusLines?.[0] ?? firstLine}} env={env} section={section}/>
  </div>;
}

function Walkthrough({lesson, id, env, section}: {
  lesson: BookWalkthrough; id: string; env: BookEnvironment; section: string;
}) {
  const nameId = useId();
  const [answers, setAnswers] = useState<Record<string, string>>({});
  const stepKey = (caseId: string, stepId: string) => `${encodeURIComponent(caseId)}:${encodeURIComponent(stepId)}`;
  const selectedCase = (env.route.flow === id && lesson.cases.find(example =>
    example.steps.some(step => stepKey(example.id, step.id) === env.route.step))) || lesson.cases[0];
  if (!selectedCase?.steps.length) return <p className="bk-notice">The walkthrough is unavailable in this edition.</p>;
  const steps = selectedCase.steps;
  const stepIndex = env.route.flow === id ? Math.max(0, steps.findIndex(step => stepKey(selectedCase.id, step.id) === env.route.step)) : 0;
  const step = steps[stepIndex];
  const choose = (caseId: string, stepId: string) => env.navigate({flow: id, step: stepKey(caseId, stepId)}, {keepScroll: true});
  const advance = (offset: number) => {
    const target = steps[stepIndex + offset];
    if (target) choose(selectedCase.id, target.id);
  };
  const prediction = selectedCase.prediction;
  const selectedAnswer = prediction?.choices.find(choice => choice.id === answers[selectedCase.id]);
  return <figure className="bk-walkthrough" aria-labelledby={nameId} data-testid="book-walkthrough">
    <figcaption><h3 id={nameId}>{lesson.title}</h3><p><RichText text={lesson.introduction}/></p></figcaption>
    <div className="bk-walkthrough-case">
      {lesson.cases.length > 1 && <label>Scenario <select value={selectedCase.id} onChange={event => {
        const example = lesson.cases.find(item => item.id === event.target.value);
        if (example?.steps[0]) choose(example.id, example.steps[0].id);
      }}>{lesson.cases.map(example => <option key={example.id} value={example.id}>{example.label}</option>)}</select></label>}
      {lesson.cases.length === 1 && selectedCase.label !== lesson.title && <strong>{selectedCase.label}</strong>}
      <span className="bk-status">{walkthroughProvenance[selectedCase.provenance]}</span>
    </div>
    {selectedCase.input && <WalkthroughValues title="Inputs" values={selectedCase.input}/>}
    {prediction && <fieldset className="bk-walkthrough-prediction">
      <legend><RichText text={prediction.question}/></legend>
      <div className="bk-walkthrough-choices">
        {prediction.choices.map(choice => <button key={choice.id} type="button" aria-pressed={selectedAnswer?.id === choice.id}
          onClick={() => setAnswers(old => ({...old, [selectedCase.id]: choice.id}))}>{choice.label}</button>)}
      </div>
      <div aria-live="polite">{selectedAnswer && <p>
        <strong>{selectedAnswer.id === prediction.answerId ? 'Correct. ' : 'Try another answer. '}</strong>
        <RichText text={selectedAnswer.feedback}/>
      </p>}</div>
    </fieldset>}
    <div className="bk-walkthrough-controls" role="group" aria-label="Walkthrough steps">
      <button type="button" aria-disabled={stepIndex === 0} onClick={() => advance(-1)}>Previous step</button>
      <span aria-hidden="true">{stepIndex + 1} of {steps.length}</span>
      <button type="button" aria-disabled={stepIndex === steps.length - 1} onClick={() => advance(1)}>Next step</button>
    </div>
    <div className="bk-walkthrough-step" key={stepKey(selectedCase.id, step.id)}>
      <h4>{step.title}</h4>
      <p><RichText text={step.explanation}/></p>
      {step.state && <WalkthroughValues title="State at this step" values={step.state} previous={steps[stepIndex - 1]?.state}/>}
      <WalkthroughSource step={step} env={env} section={section}/>
      {stepIndex === steps.length - 1 && <div className="bk-walkthrough-outcome">
        <h5>Outcome</h5><p><RichText text={selectedCase.outcome}/></p>
      </div>}
    </div>
    <span className="bk-screen-reader" role="status">Step {stepIndex + 1} of {steps.length}. {step.title}</span>
    {steps.length > 2 && <label className="bk-walkthrough-jump">Jump to step <select value={step.id} onChange={event => choose(selectedCase.id, event.target.value)}>
      {steps.map((item, index) => <option key={item.id} value={item.id}>{index + 1}. {item.title}</option>)}
    </select></label>}
    <EvidenceNotes ids={selectedCase.evidenceIds} env={env} section={section} detailId={`${id}-${selectedCase.id}-evidence`}/>
  </figure>;
}

function findingType(id: string, classification: string) {
  if (id === 'obs-map-contract-gap') return 'Specification gap';
  if (id === 'obs-admission-not-search') return 'Architectural mechanism';
  if (id === 'obs-guarantee-scope') return 'Assurance boundary';
  if (id === 'obs-reactor-capacity') return 'Operating constraint';
  if (id === 'obs-interpretation-boundary') return 'Analysis method';
  return readableStatus(classification);
}

export function ChapterBlock({block, env, section, blockId}: {block: BookBlock; env: BookEnvironment; section: string; blockId: string}) {
  let content: ReactNode;
  switch (block.type) {
    case 'paragraph': content = <p><RichText text={block.text}/></p>; break;
    case 'list': content = <div className="bk-list-block">{block.title && <h3>{block.title}</h3>}{block.ordered ? <ol>{block.items.map((item, i) => <li key={i}><RichText text={item}/></li>)}</ol> : <ul>{block.items.map((item, i) => <li key={i}><RichText text={item}/></li>)}</ul>}</div>; break;
    case 'concepts': content = <div className="bk-concepts">{block.conceptIds.map(id => <ConceptCard id={id} env={env} section={section} key={id}/>)}</div>; break;
    case 'diagram': content = <Diagram diagram={block} env={env} section={section}/>; break;
    case 'flow': content = <FlowLesson id={block.flowId} title={block.title} introduction={block.introduction} env={env} section={section}/>; break;
    case 'walkthrough': content = <Walkthrough lesson={block} id={blockId} env={env} section={section}/>; break;
    case 'source': {
      const evidence = env.evidence.get(block.evidenceId);
      content = evidence ? <figure className="bk-source-excerpt"><figcaption><span className="bk-status">{readableStatus(evidence.kind)} · {readableStatus(evidence.status)}</span><h3>{block.title ?? sourcePath(evidence).split('/').pop() ?? 'Source evidence'}</h3><p>{block.annotation}</p></figcaption>
        {evidence.excerpt && <pre><code>{evidence.excerpt}</code></pre>}
        {evidence.fileKey && <p className="bk-source-name">{sourcePath(evidence)}:{evidence.line ?? 1}{evidence.endLine && evidence.endLine !== evidence.line ? `–${evidence.endLine}` : ''}</p>}
        <SourceLink source={evidence} env={env} section={section}/>
        {evidence.receipt != null && <details data-book-detail={`${blockId}-receipt`}><summary>{evidence.kind === 'experiment' ? 'Read the experiment receipt' : 'Read the supporting record'}</summary><pre className="bk-json">{JSON.stringify(evidence.receipt, null, 2)}</pre></details>}
      </figure> : <p className="bk-notice">This source reference is unavailable in the edition.</p>;
      break;
    }
    case 'finding': {
      const observation = env.catalog.observations.find(o => o.id === block.observationId);
      content = observation ? <article className="bk-finding"><span className="bk-status">{findingType(observation.id, observation.classification)} · {observation.status}</span>
        <h3>{block.title ?? observation.title}</h3><p>{block.context}</p><p>{observation.summary}</p>
        {observation.whyItMatters && <p><strong>Why it matters. </strong>{observation.whyItMatters}</p>}
        {observation.next && <p><strong>A useful next change. </strong>{observation.next}</p>}
        <OutboundLink env={env} scopeId={observation.entryScopeId} testId="book-explore-link" className="bk-action" getHref={() => env.exploreHref(observation.entryScopeKey, section)}>Inspect this part of the architecture</OutboundLink>
        <EvidenceNotes ids={observation.evidenceIds} env={env} section={section} detailId={`${blockId}-finding-evidence`}/>
      </article> : null; break;
    }
    case 'guarantee': {
      const guarantee = env.catalog.guarantees.find(g => g.id === block.guaranteeId);
      content = guarantee ? <article className="bk-guarantee"><span className="bk-status">{guarantee.status}</span><h3>{guarantee.label}</h3><p>{guarantee.property}</p>
        <p className="bk-scope-label">Scope: {guarantee.scope.replace(/^(?:component|area):/, '').replaceAll('/', ' / ')}</p>
        <details data-book-detail={`${blockId}-premises`}><summary>Premises and limits</summary><ul>{guarantee.premises.map(p => <li key={p}>{p}</li>)}</ul>{guarantee.unsupportedOrUnknown?.map(p => <p key={p}>{p}</p>)}</details>
        <EvidenceNotes ids={guarantee.evidenceIds} env={env} section={section} detailId={`${blockId}-guarantee-evidence`}/>
      </article> : null; break;
    }
    case 'change': {
      const change = env.book.changes.find(c => c.id === block.changeId);
      content = change ? <article className="bk-change"><span className="bk-status">Proposed change{change.priority ? ` · ${change.priority} priority` : ''}</span><h3>{change.title}</h3><p>{change.summary}</p>
        <details data-book-detail={`${blockId}-change`}><summary>Change plan and acceptance checks</summary><h4>Implementation plan</h4><ol>{change.steps.map((step, i) => <li key={i}>{step}</li>)}</ol><h4>Acceptance checks</h4><ul>{change.checks.map((check, i) => <li key={i}>{check}</li>)}</ul></details>
        <OutboundLink env={env} scopeId={change.scopeId} testId="book-explore-link" className="bk-action" getHref={() => env.exploreHref(change.scopeKey, section, 'impact')}>Explore potential impact</OutboundLink>
        <EvidenceNotes ids={change.evidenceIds} env={env} section={section} detailId={`${blockId}-change-evidence`}/>
      </article> : null; break;
    }
    case 'checkpoint': content = <details className="bk-checkpoint" data-book-detail={`${blockId}-answer`}><summary><span>Think it through</span>{block.question}</summary><p>{block.answer}</p></details>; break;
    case 'note': content = <aside className="bk-note">{block.status && <span className="bk-status">{readableStatus(block.status)}</span>}<h3>{block.title}</h3><p>{block.text}</p></aside>; break;
    case 'explore': content = <aside className="bk-excursion"><h3>{block.title}</h3><p>{block.description}</p><OutboundLink env={env} scopeId={block.scopeId} testId="book-explore-link" className="bk-action" getHref={() => env.exploreHref(block.scopeKey, section, block.lens, block.flowId)}>Explore this part of the system</OutboundLink></aside>; break;
    case 'deep-dive': content = <details data-testid="book-deep-dive" className="bk-deep-dive" data-book-detail={`${blockId}-deep`}><summary><span>Optional deep dive</span>{block.title}<small>{block.summary}</small></summary>
      {block.paragraphs.map((paragraph, i) => <p key={i}><RichText text={paragraph}/></p>)}
      <OutboundLink env={env} scopeId={block.scopeId} testId="book-explore-link" className="bk-action" getHref={() => env.exploreHref(block.scopeKey, section)}>Explore this subsystem</OutboundLink>
    </details>; break;
  }
  return <div className="bk-block" data-block-type={block.type}>
    {content}
    {block.claimIds && <div className="bk-claim-status">{[...new Set(block.claimIds.map(id => env.book.claims.find(c => c.id === id)?.classification).filter(Boolean))].map(label => <span key={label}>{readableStatus(label!)}</span>)}</div>}
    {block.type !== 'concepts' && block.conceptIds?.length ? <div className="bk-term-links">Terms in this passage: {block.conceptIds.map(id => <OutboundLink key={id} env={env} getHref={() => env.conceptHref(id, section)}>{env.book.concepts.find(c => c.id === id)?.term ?? id}</OutboundLink>)}</div> : null}
    <EvidenceNotes ids={block.evidenceIds} env={env} section={section} detailId={`${blockId}-evidence`}/>
  </div>;
}
