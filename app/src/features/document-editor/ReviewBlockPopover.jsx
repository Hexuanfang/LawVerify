import { useEffect, useLayoutEffect, useRef } from 'react';
import { createPortal } from 'react-dom';
import { Button } from '../../components/ui/primitives.jsx';

export function ReviewBlockPopover({ value, numbers, busy, error, close, create, remove, edit }) {
  const panel = useRef(null);
  const { x, y } = value;
  const showActions = Boolean(value.block || value.editOnly);
  useLayoutEffect(() => {
    if (!showActions) return;
    const menu = panel.current;
    function position() {
      const { width, height } = menu.getBoundingClientRect();
      const left = Math.max(8, Math.min(x, window.innerWidth - width - 8));
      const top = y + height + 16 <= window.innerHeight ? y + 8
        : Math.max(8, Math.min(y - height - 8, window.innerHeight - height - 8));
      menu.style.setProperty('--review-menu-left', `${left}px`);
      menu.style.setProperty('--review-menu-top', `${top}px`);
    }
    position();
    const resize = new ResizeObserver(position);
    resize.observe(menu);
    window.addEventListener('resize', position);
    return () => {
      resize.disconnect();
      window.removeEventListener('resize', position);
    };
  }, [showActions, x, y]);
  useEffect(() => {
    function outside(event) { if (!panel.current?.contains(event.target)) close(); }
    function escape(event) { if (event.key === 'Escape') close(); }
    window.addEventListener('pointerdown', outside);
    window.addEventListener('keydown', escape);
    return () => {
      window.removeEventListener('pointerdown', outside);
      window.removeEventListener('keydown', escape);
    };
  }, [close]);
  let style;
  if (!showActions) {
    const width = Math.min(310, window.innerWidth - 16);
    const left = Math.max(8, Math.min(x, window.innerWidth - width - 8));
    const height = value.conflicts.length ? 208 : 158;
    style = y + height + 16 <= window.innerHeight ? { left, top:y + 8, width }
      : { left, bottom:Math.min(Math.max(8, window.innerHeight - height - 8), Math.max(8, window.innerHeight - y + 8)), width };
  }
  const title = value.block ? '核验块 ' + numbers[value.block.id] : value.editOnly ? '正文操作' : '新增核验块';
  return createPortal(<section ref={panel} className="document-review-popover" data-action-menu={showActions || undefined}
    role="dialog" aria-label={title} style={style}>
    <header><strong>{title}</strong><Button small kind="text" onClick={close} disabled={busy}>关闭</Button></header>
    {showActions ? <footer>
      <Button small onClick={edit} disabled={busy}>编辑原文</Button>
      {value.block && <Button small onClick={remove} disabled={busy}>删除核验块</Button>}
    </footer> : <form onSubmit={event => {
      event.preventDefault();
      void create(String(new FormData(event.currentTarget).get('note') ?? '').trim());
    }}>
      {value.conflicts.length > 0 && <p role="status">与核验块 {value.conflicts.map(id => numbers[id]).join('、')} 重叠。{value.groups.length
        ? `已在重叠边界截断，将保存 ${value.groups.length} 个未重叠范围。` : '该选区已被覆盖。'}</p>}
      <label>批注<textarea name="note" rows={2} disabled={busy || !value.groups.length} /></label>
      <footer><Button small kind="primary" disabled={busy || !value.groups.length}>{busy ? '正在保存…' : '保存'}</Button></footer>
    </form>}
    {error && <p role="alert">{error}</p>}
  </section>, window.document.body);
}
