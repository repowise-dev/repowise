/**
 * The page's keyboard shortcuts as data: `/` and Ctrl/Cmd+K search, Escape
 * backs out, as on the Architecture graph (`useGraphKeyboardShortcuts`). Keys
 * typed into a field (Ctrl/Cmd+K aside), pressed inside a dialog, or with Alt
 * or a modifier other than Ctrl/Cmd+K, are not shortcuts. Pure, no React.
 */

export type MapShortcut = "search" | "back";

/** The key event fields the page reads; a DOM `KeyboardEvent` fits. */
export interface ShortcutKey {
  key: string;
  ctrlKey?: boolean;
  metaKey?: boolean;
  altKey?: boolean;
  /** The element the key was pressed in. */
  target?: EventTarget | null;
  defaultPrevented?: boolean;
}

const PLAIN: Readonly<Record<string, MapShortcut>> = {
  "/": "search",
  Escape: "back",
};

function typing(target: EventTarget | null | undefined): boolean {
  const el = target as HTMLElement | null | undefined;
  if (!el || typeof el.tagName !== "string") return false;
  return el.tagName === "INPUT" || el.tagName === "TEXTAREA" || el.tagName === "SELECT" || el.isContentEditable === true;
}

/** A key pressed inside a dialog (a sheet, a menu) belongs to that dialog, even when it does not mark it handled. */
function inDialog(target: EventTarget | null | undefined): boolean {
  const el = target as HTMLElement | null | undefined;
  return typeof el?.closest === "function" && el.closest('[role="dialog"],[role="alertdialog"]') !== null;
}

/**
 * The shortcut a key press asks for, or null. A press something else already
 * handled (a dialog, a menu) is left alone.
 */
export function shortcutFor(e: ShortcutKey): MapShortcut | null {
  if (e.defaultPrevented || e.altKey || inDialog(e.target)) return null;
  // Ctrl/Cmd+K works from any field: the page holds the shortcut while it is on screen.
  if (e.ctrlKey || e.metaKey) return e.key === "k" || e.key === "K" ? "search" : null;
  return typing(e.target) ? null : (PLAIN[e.key] ?? null);
}
