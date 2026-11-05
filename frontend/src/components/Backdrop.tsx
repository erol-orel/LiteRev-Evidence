import type React from "react";

/** The dimmed layer behind a dialog or a drawer: a click on it, outside the dialog, closes
 *  the dialog. It is a mouse shortcut only. The keyboard closes the dialog with Escape
 *  (`useEscape`) or with its close button, so the layer takes neither the focus nor a key,
 *  and the dialog inside it carries role="dialog". */
export function Backdrop({ onClose, className, children }: {
  onClose: () => void; className: string; children: React.ReactNode;
}) {
  return (
    // eslint-disable-next-line jsx-a11y/click-events-have-key-events, jsx-a11y/no-static-element-interactions -- a mouse shortcut; Escape and the close button are the keyboard's way out
    <div className={className} onClick={(e) => { if (e.target === e.currentTarget) onClose(); }}>
      {children}
    </div>
  );
}
