import { useId, useLayoutEffect, useRef, useState } from 'react';
import type { KeyboardEvent } from 'react';
import { createPortal } from 'react-dom';
import { Ellipsis, Pencil, Pin, PinOff, Trash2 } from 'lucide-react';

interface ChatRowActionsProps {
  pinned: boolean;
  onTogglePin: () => void;
  onRename: () => void;
  onDelete: () => void;
}

export function ChatRowActions({ pinned, onTogglePin, onRename, onDelete }: ChatRowActionsProps) {
  const menuId = useId();
  const [open, setOpen] = useState(false);
  const trigger = useRef<HTMLButtonElement>(null);
  const menu = useRef<HTMLDivElement>(null);

  useLayoutEffect(() => {
    if (!open || !trigger.current || !menu.current) return;
    const button = trigger.current;
    const panel = menu.current;
    const history = button.closest('.sidebar-history-area');
    const position = () => {
      const anchor = button.getBoundingClientRect();
      const scrollArea = history?.getBoundingClientRect();
      if (scrollArea && (anchor.bottom <= scrollArea.top || anchor.top >= scrollArea.bottom)) {
        setOpen(false);
        return;
      }
      const gap = 6;
      const margin = 8;
      const below = anchor.bottom + gap;
      const above = anchor.top - gap - panel.offsetHeight;
      const top = below + panel.offsetHeight <= window.innerHeight - margin ? below : above;
      panel.style.top = `${Math.max(margin, top)}px`;
      panel.style.left = `${Math.max(margin, Math.min(anchor.right - panel.offsetWidth, window.innerWidth - panel.offsetWidth - margin))}px`;
    };
    const dismissOnOutsidePress = (event: PointerEvent) => {
      const target = event.target as Node;
      if (!button.contains(target) && !panel.contains(target)) setOpen(false);
    };
    position();
    panel.querySelector<HTMLButtonElement>('button')?.focus({ preventScroll: true });
    document.addEventListener('pointerdown', dismissOnOutsidePress);
    window.addEventListener('resize', position);
    history?.addEventListener('scroll', position);
    return () => {
      document.removeEventListener('pointerdown', dismissOnOutsidePress);
      window.removeEventListener('resize', position);
      history?.removeEventListener('scroll', position);
    };
  }, [open]);

  const closeAndFocusTrigger = () => {
    setOpen(false);
    trigger.current?.focus({ preventScroll: true });
  };

  const run = (action: () => void) => {
    closeAndFocusTrigger();
    action();
  };

  const handleMenuKeys = (event: KeyboardEvent<HTMLDivElement>) => {
    if (event.key === 'Escape' || event.key === 'Tab') {
      if (event.key === 'Escape') {
        event.preventDefault();
        event.stopPropagation();
      }
      closeAndFocusTrigger();
      return;
    }
    if (!['ArrowDown', 'ArrowUp', 'Home', 'End'].includes(event.key)) return;
    const items = [...event.currentTarget.querySelectorAll<HTMLButtonElement>('button')];
    const index = items.findIndex(item => item === document.activeElement);
    const step = event.key === 'ArrowUp' ? -1 : 1;
    const next = event.key === 'Home' ? 0 : event.key === 'End' ? items.length - 1 : (index + step + items.length) % items.length;
    event.preventDefault();
    items[next]?.focus({ preventScroll: true });
  };

  return (
    <div className="chat-item-actions chat-row-actions">
      <button
        className="item-action-btn"
        type="button"
        aria-label={pinned ? 'Unpin chat' : 'Pin chat'}
        title={pinned ? 'Unpin chat' : 'Pin chat'}
        onClick={onTogglePin}
      >
        {pinned ? <PinOff size={13} /> : <Pin size={13} />}
      </button>
      <button
        ref={trigger}
        className="item-action-btn"
        type="button"
        aria-label="More chat actions"
        title="More chat actions"
        aria-haspopup="menu"
        aria-expanded={open}
        aria-controls={open ? menuId : undefined}
        onClick={() => setOpen(!open)}
        onKeyDown={event => {
          if (event.key === 'ArrowDown') {
            event.preventDefault();
            setOpen(true);
          }
        }}
      >
        <Ellipsis size={17} />
      </button>
      {open && createPortal(
        <div ref={menu} id={menuId} className="chat-row-menu" role="menu" aria-label="Chat actions" onKeyDown={handleMenuKeys}>
          {pinned && (
            <button type="button" role="menuitem" tabIndex={-1} onClick={() => run(onTogglePin)}>
              <PinOff size={15} /> Unpin chat
            </button>
          )}
          <button type="button" role="menuitem" tabIndex={-1} onClick={() => run(onRename)}>
            <Pencil size={15} /> Rename chat
          </button>
          <button type="button" role="menuitem" tabIndex={-1} className="chat-row-menu-danger" onClick={() => run(onDelete)}>
            <Trash2 size={15} /> Delete chat
          </button>
        </div>,
        document.body,
      )}
    </div>
  );
}
