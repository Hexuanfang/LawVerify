import { useEffect, useRef, useState } from 'react';

const cardHeight = 68;
const cardGap = 8;
const inset = 8;
const connectorGap = 18;
const noteDate = new Intl.DateTimeFormat('zh-CN', { month:'numeric', day:'numeric', hour:'2-digit', minute:'2-digit', hourCycle:'h23' });

function PageNotes({ page, notes, activeId, onPick }) {
  const rail = useRef(null);
  const [scrollTop, setScrollTop] = useState(0);
  const height = Math.max(page.height, 2 * inset + notes.size * (cardHeight + cardGap) - cardGap);
  let nextTop = inset;
  const cards = [...notes.values()].sort((a, b) => a.top - b.top || a.right - b.right).map(anchor => {
    const center = Math.max(0, Math.min(page.height, (anchor.top + anchor.bottom) / 2 - page.top));
    const top = Math.max(nextTop, center - cardHeight / 2);
    nextTop = top + cardHeight + cardGap;
    return { ...anchor, center, cardTop:top };
  });
  let lastTop = height - inset - cardHeight;
  for (let index = cards.length - 1; index >= 0; index--) {
    cards[index].cardTop = Math.min(lastTop, cards[index].cardTop);
    lastTop = cards[index].cardTop - cardHeight - cardGap;
  }
  const activeTop = cards.find(({ issue }) => issue.id === activeId)?.cardTop;
  useEffect(() => {
    const list = rail.current;
    if (activeTop === undefined || height <= page.height) return;
    if (activeTop < list.scrollTop) list.scrollTop = activeTop - inset;
    else if (activeTop + cardHeight > list.scrollTop + list.clientHeight) list.scrollTop = activeTop + cardHeight + inset - list.clientHeight;
  }, [activeTop, height, page.height]);

  const offset = Math.min(scrollTop, height - page.height);
  return <aside className="document-margin-notes" aria-label="页边批注" style={page}>
    <svg className="document-margin-connectors" aria-hidden="true" width={page.width + connectorGap} height={page.height}>
      {cards.map(({ issue, right, center, cardTop }) => {
        const y = cardTop + cardHeight / 2 - offset;
        if (y < 0 || y > page.height) return null;
        const x = Math.max(0, Math.min(page.width, right - page.left));
        return <path key={issue.id} data-active={issue.id === activeId || undefined}
          d={`M ${x} ${center} H ${Math.max(x, page.width - 10)} L ${page.width + connectorGap} ${y}`} />;
      })}
    </svg>
    <div className="document-margin-scroll" ref={rail} onScroll={event => setScrollTop(event.currentTarget.scrollTop)}>
      <ul className="document-margin-stack" style={{ height }}>
        {cards.map(card => {
          const { issue, cardTop } = card;
          const timestamp = Date.parse(issue.noteUpdatedAt);
          const date = Number.isFinite(timestamp) ? noteDate.format(timestamp) : null;
          return <li key={issue.id} className="document-margin-card" style={{ top:cardTop }}>
            <button type="button" data-review-note-id={issue.id} aria-pressed={issue.id === activeId} title={issue.note} onClick={() => onPick(card)}>
              <span className="document-margin-heading"><strong>{issue.noteAuthor || issue.author || '审阅者'}</strong>{date && <span title={date}>{date}</span>}</span>
              <span className="document-margin-body">{issue.note}</span>
            </button>
          </li>;
        })}
      </ul>
    </div>
  </aside>;
}

export function DocumentMarginNotes({ pages, marks, notes, activeId, onPick }) {
  const grouped = new Map();
  for (const mark of marks) {
    const issue = notes.get(mark.id);
    if (!issue || !pages[mark.page]) continue;
    if (!grouped.has(mark.page)) grouped.set(mark.page, new Map());
    const entries = grouped.get(mark.page);
    const right = mark.left + mark.width;
    const bottom = mark.top + mark.height;
    const previous = entries.get(mark.id);
    if (previous) {
      previous.top = Math.min(previous.top, mark.top);
      previous.bottom = Math.max(previous.bottom, bottom);
      previous.right = Math.max(previous.right, right);
    } else entries.set(mark.id, { issue, top:mark.top, bottom, right });
  }
  return [...grouped].map(([index, entries]) => <PageNotes key={index} page={pages[index]} notes={entries} activeId={activeId} onPick={onPick} />);
}
