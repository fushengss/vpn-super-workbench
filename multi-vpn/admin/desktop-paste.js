import UI from './ui.js';
import KeyTable from '../core/input/keysym.js';

function desktopHasFocus() {
  const target = document.activeElement;
  return UI.connected && !UI.rfb.viewOnly && target?.matches('#noVNC_container canvas');
}

window.addEventListener('keydown', (event) => {
  if (event.metaKey && !event.ctrlKey && !event.altKey && !event.shiftKey &&
      event.key.toLowerCase() === 'v' && desktopHasFocus()) {
    // Let the browser produce a native paste event before noVNC handles the shortcut.
    event.stopImmediatePropagation();
  }
}, true);

window.addEventListener('paste', (event) => {
  if (!event.isTrusted || !desktopHasFocus()) return;
  const text = event.clipboardData?.getData('text/plain');
  if (!text) return;
  event.preventDefault();
  const rfb = UI.rfb;
  rfb.clipboardPasteFrom(text);
  // noVNC maps the Mac Command keys to Alt and Super, which may still be down.
  rfb.sendKey(KeyTable.XK_Alt_L, 'MetaLeft', false);
  rfb.sendKey(KeyTable.XK_Super_L, 'MetaRight', false);
  rfb.sendKey(KeyTable.XK_Control_L, 'ControlLeft', true);
  rfb.sendKey(KeyTable.XK_v, 'KeyV');
  rfb.sendKey(KeyTable.XK_Control_L, 'ControlLeft', false);
}, true);
