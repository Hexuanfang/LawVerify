import { Fragment, useEffect, useRef, useState } from 'react';
import { SuperDoc } from 'superdoc';
import { Button } from '../../components/ui/primitives.jsx';

function Inlines({ nodes }) {
  return nodes.map((node, index) => {
    if (node.kind === 'lineBreak') return <br key={index} />;
    if (node.kind === 'tab') return '\t';
    if (node.kind === 'hyperlink') {
      const { href, inlines } = node.hyperlink;
      const label = <Inlines nodes={inlines} />;
      return /^(https?:\/\/|mailto:)/i.test(href || '')
        ? <a key={index} href={href} target="_blank" rel="noreferrer">{label}</a>
        : <Fragment key={index}>{label}</Fragment>;
    }
    if (node.kind !== 'run') return null;
    const { text, props = {} } = node.run;
    let content = text;
    if (props.bold) content = <strong>{content}</strong>;
    if (props.italic) content = <em>{content}</em>;
    if (props.strike) content = <s>{content}</s>;
    if (props.underline) content = <u>{content}</u>;
    return <Fragment key={index}>{content}</Fragment>;
  });
}

function Blocks({ nodes }) {
  return nodes.map((node, index) => <Block key={index} node={node} />);
}

function ReadingList({ items, levels, level }) {
  const definition = levels?.find(row => row.level === level);
  const List = definition?.kind === 'ordered' ? 'ol' : 'ul';
  const rows = [];
  for (let index = 0; index < items.length && items[index].level >= level;) {
    const item = items[index];
    let next = index + 1;
    while (next < items.length && items[next].level > item.level) next++;
    rows.push(<li key={index}><Blocks nodes={item.content} />
      {next > index + 1 && <ReadingList items={items.slice(index + 1, next)} levels={levels} level={items[index + 1].level} />}
    </li>);
    index = next;
  }
  return <List start={List === 'ol' ? definition.start : undefined}>{rows}</List>;
}

function Block({ node }) {
  switch (node.kind) {
    case 'paragraph':
      return <p><Inlines nodes={node.paragraph.inlines} /></p>;
    case 'heading': {
      const Heading = `h${Math.max(1, Math.min(6, node.heading.level))}`;
      return <Heading><Inlines nodes={node.heading.inlines} /></Heading>;
    }
    case 'list': {
      const { items, levels } = node.list;
      return items.length > 0 && <ReadingList items={items} levels={levels} level={items[0].level} />;
    }
    case 'table': {
      const { rows } = node.table;
      return <div className="material-reading-table"><table><tbody>{rows.map((row, index) =>
        <tr key={index}>{row.cells.map((cell, column) => {
          const Cell = cell.header ? 'th' : 'td';
          return <Cell key={column} scope={cell.header ? 'col' : undefined} colSpan={cell.colSpan} rowSpan={cell.rowSpan}>
            <Blocks nodes={cell.content} />
          </Cell>;
        })}</tr>
      )}</tbody></table></div>;
    }
    case 'horizontalRule':
      return <hr />;
    default:
      return null;
  }
}

export function MarkdownReading({ source, original, anchor, onLocate }) {
  const parser = useRef(null);
  const article = useRef(null);
  const [parsed, setParsed] = useState(null);
  useEffect(() => {
    if (!source.trim()) return;
    let active = true;
    const fail = () => { if (active) setParsed({ source, error: true }); };
    async function convert({ superdoc }) {
      if (!active) return;
      try {
        const { fragment, diagnostics } = await superdoc.activeEditor.doc.markdownToFragment({ markdown: source });
        if (diagnostics.some(item => item.severity === 'error')) { fail(); return; }
        const nodes = Array.isArray(fragment) ? fragment : [fragment];
        if (active) setParsed({ source, nodes: nodes.filter(Boolean) });
      } catch { fail(); }
    }
    let viewer;
    try {
      viewer = new SuperDoc({
        selector: parser.current,
        document: null,
        documentMode: 'viewing',
        role: 'viewer',
        user: { name: 'LawVerify', email: 'review@example.invalid' },
        ui: { toolbar: false, ruler: false, comments: false, loading: false },
        onReady: convert,
        onContentError: fail,
        onException: fail,
      });
    } catch { fail(); }
    return () => { active = false; viewer?.destroy(); };
  }, [source]);

  const result = parsed?.source === source ? parsed : null;
  useEffect(() => {
    if (original && anchor?.kind === 'markdown' && result?.nodes) {
      article.current?.children[anchor.index]?.scrollIntoView({ block: 'nearest', inline: 'nearest' });
    }
  }, [original, anchor, result]);

  return <>
    <div ref={parser} className="material-markdown-parser" inert aria-hidden="true" />
    {!source.trim() ? <p className="material-original-unavailable">文件没有可预览的内容。</p>
      : !result ? <p className="material-original-unavailable" role="status">正在生成 Markdown 阅读视图…</p>
        : result.error ? <p className="material-original-unavailable" role="alert">无法渲染此 Markdown。</p>
          : <article ref={article} className={`material-reading${original ? ' material-reading-original' : ''}`}>
            {result.nodes.map((node, index) => <div key={index} className="material-reading-block"
              data-selected={original && anchor?.kind === 'markdown' && anchor.index === index}
              onClick={onLocate ? event => {
                if (!event.target.closest('button, a') && !window.getSelection()?.toString()) onLocate({ kind: 'markdown', index });
              } : undefined}>
              {onLocate && <Button small className="material-locate" onClick={() => onLocate({ kind: 'markdown', index })}>定位原件</Button>}
              <Block node={node} />
            </div>)}
          </article>}
  </>;
}
