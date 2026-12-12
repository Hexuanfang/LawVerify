// shadcn/ui 的 Radix 组件组合，外观使用已固定原型的 CSS 令牌。
import { AlertDialog, Dialog, Tabs, Slot } from 'radix-ui';

export function Button({ asChild = false, kind = 'ghost', small = false, className = '', ...props }) {
  const Component = asChild ? Slot.Root : 'button';
  return <Component data-slot="button" className={`btn btn-${{ primary: 'pri', ghost: 'gh', text: 'txt' }[kind]}${small ? ' btn-sm' : ''} ${className}`} {...props} />;
}

export function LoadingSpinner() {
  return <span className="ui-loading-spinner" aria-hidden="true" />;
}

export function Modal({ open, close, title, className = '', children }) {
  return <Dialog.Root open={open} onOpenChange={next => { if (!next) close(); }}>
    <Dialog.Portal>
      <Dialog.Overlay className="ui-overlay" />
      <Dialog.Content className={`ui-dialog ${className}`} aria-describedby={undefined} onCloseAutoFocus={event => restoreFocus(event)}>
        <Dialog.Title className="sr-only">{title}</Dialog.Title>
        {children}
      </Dialog.Content>
    </Dialog.Portal>
  </Dialog.Root>;
}

export function Sheet({ title, close, children, className = '' }) {
  return <Dialog.Root open onOpenChange={open => { if (!open) close(); }}>
    <Dialog.Portal>
      <Dialog.Overlay className="ui-overlay ui-sheet-overlay" />
      <Dialog.Content className={`ui-sheet ${className}`} aria-describedby={undefined} onCloseAutoFocus={event => restoreFocus(event)}>
        <Dialog.Title className="sr-only">{title}</Dialog.Title>
        {children}
      </Dialog.Content>
    </Dialog.Portal>
  </Dialog.Root>;
}

function restoreFocus(event) {
  if (document.activeElement === document.body) {
    document.querySelector('[data-surface-focus]')?.focus();
  }
}

export function UnsavedAlert({ cancel, discard, save }) {
  return <AlertDialog.Root open>
    <AlertDialog.Portal>
      <AlertDialog.Overlay className="ui-overlay" />
      <AlertDialog.Content className="ui-dialog fm-box material-unsaved">
        <AlertDialog.Title>原位文本尚未保存</AlertDialog.Title>
        <AlertDialog.Description>请选择如何处理编辑中的原位文本。</AlertDialog.Description>
        <div className="fm-ft">
          <Button asChild><AlertDialog.Cancel onClick={cancel}>继续编辑</AlertDialog.Cancel></Button>
          <Button asChild><AlertDialog.Action onClick={discard}>不保存，继续</AlertDialog.Action></Button>
          <Button kind="primary" asChild><AlertDialog.Action onClick={save}>保存并继续</AlertDialog.Action></Button>
        </div>
      </AlertDialog.Content>
    </AlertDialog.Portal>
  </AlertDialog.Root>;
}
export { Tabs };
