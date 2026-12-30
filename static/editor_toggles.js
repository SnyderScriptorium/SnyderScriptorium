/* Bold / Italic / Underline: one tap on, one tap off.
 * With no words highlighted, the on/off choice is written into the page at the
 * cursor (not left as a hidden browser setting that a phone keyboard can drop).
 * Toolbar taps also no longer pull the cursor out of the writing box. */
(function () {
  'use strict';
  const TOGGLES = { B: 'bold', I: 'italic', U: 'underline' };
  const TAGS = { bold: 'b', italic: 'i', underline: 'u' };
  const ZW = '\u200b';
  const BLOCK = /^(P|DIV|LI|UL|OL|H[1-6]|BLOCKQUOTE|PRE|TD|FIGURE|FIGCAPTION)$/;

  const editorOf = bar => { const n = bar && bar.nextElementSibling; return n && n.classList.contains('editor') ? n : null; };
  function inside(ed) {
    const s = window.getSelection();
    return !!(ed && s.rangeCount && ed.contains(s.anchorNode) && ed.contains(s.focusNode));
  }
  const last = new WeakMap();
  function setCaret(node, offset) {
    const s = window.getSelection(), r = document.createRange();
    r.setStart(node, offset); r.collapse(true); s.removeAllRanges(); s.addRange(r);
  }
  const hollow = el => !el.textContent.replace(/\u200b/g, '') && !el.querySelector('br,img,video,iframe,hr');

  function toggleAtCaret(ed, command) {
    const want = {};
    Object.values(TOGGLES).forEach(c => { want[c] = document.queryCommandState(c); });
    want[command] = !want[command];
    const s = window.getSelection();
    let range = s.getRangeAt(0).cloneRange();
    // Drop an unused placeholder from an earlier tap.
    const at = range.startContainer;
    if (at.nodeType === 3 && at.data && !at.data.replace(/\u200b/g, '')) {
      let parent = at.parentNode;
      range.setStartBefore(at); range.collapse(true); at.remove();
      while (parent !== ed && !BLOCK.test(parent.tagName) && !parent.childNodes.length) {
        const up = parent.parentNode; range.setStartBefore(parent); range.collapse(true); parent.remove(); parent = up;
      }
    }
    // Inline wrappers around the cursor, outermost first.
    const chain = [];
    let n = range.startContainer.nodeType === 3 ? range.startContainer.parentNode : range.startContainer;
    while (n && n !== ed && !BLOCK.test(n.tagName)) { chain.unshift(n); n = n.parentNode; }
    const block = n || ed;
    const holder = document.createTextNode(ZW);
    let node = holder;
    const wrap = el => { el.appendChild(node); node = el; };
    Object.keys(TAGS).reverse().forEach(c => { if (want[c]) wrap(document.createElement(TAGS[c])); });
    const base = getComputedStyle(block);
    const fix = document.createElement('span');
    if (!want.bold && +base.fontWeight >= 600) fix.style.fontWeight = 'normal';
    if (!want.italic && base.fontStyle === 'italic') fix.style.fontStyle = 'normal';
    if (fix.getAttribute('style')) wrap(fix);
    // Keep font, size and colour; leave out the three switches.
    chain.slice().reverse().forEach(el => {
      if (!/^(SPAN|FONT|A)$/.test(el.tagName)) return;
      const copy = el.cloneNode(false);
      copy.removeAttribute('id');
      ['font-weight', 'font-style', 'text-decoration', 'text-decoration-line'].forEach(p => copy.style.removeProperty(p));
      if (copy.tagName !== 'SPAN' || copy.getAttribute('style')) wrap(copy);
    });
    if (chain.length) {
      const outer = chain[0], tail = document.createRange();
      tail.setStart(range.startContainer, range.startOffset); tail.setEndAfter(outer);
      const rest = tail.extractContents();
      outer.after(node, rest);
      const after = node.nextSibling;
      if (after && (after.nodeType === 1 ? hollow(after) : !after.data)) after.remove();
      if (hollow(outer)) outer.remove();
    } else {
      range.insertNode(node);
    }
    setCaret(holder, 1);
  }

  function paint() {
    document.querySelectorAll('.toolbar').forEach(bar => {
      const ed = editorOf(bar);
      if (!ed) return;
      const here = inside(ed);
      bar.querySelectorAll('button').forEach(b => {
        const c = TOGGLES[b.textContent.trim()];
        if (!c) return;
        const on = here && document.queryCommandState(c);
        b.setAttribute('aria-pressed', String(on));
        b.style.boxShadow = on ? 'inset 0 0 0 3px #E8D9B5' : '';
        b.style.filter = on ? 'brightness(.7)' : '';
      });
    });
  }

  // Tapping a toolbar button must not take the cursor away.
  ['pointerdown', 'mousedown'].forEach(type => document.addEventListener(type, e => {
    if (e.target.closest && e.target.closest('.toolbar button')) e.preventDefault();
  }, true));

  document.addEventListener('click', e => {
    const button = e.target.closest && e.target.closest('.toolbar button');
    if (!button) return;
    const command = TOGGLES[button.textContent.trim()], ed = editorOf(button.closest('.toolbar'));
    if (!command || !ed) return;
    e.preventDefault(); e.stopImmediatePropagation();
    if (!inside(ed)) {
      ed.focus();
      const r = last.get(ed), s = window.getSelection();
      if (r && ed.contains(r.commonAncestorContainer)) { s.removeAllRanges(); s.addRange(r); }
      else { const end = document.createRange(); end.selectNodeContents(ed); end.collapse(false); s.removeAllRanges(); s.addRange(end); }
    }
    if (typeof window.edSaveState === 'function' && ed.id) window.edSaveState(ed.id);
    if (window.getSelection().isCollapsed) toggleAtCaret(ed, command);
    else document.execCommand(command, false, null);
    ed.dispatchEvent(new Event('input', { bubbles: true }));
    paint();
  }, true);

  // Other buttons: only put a saved cursor back if the cursor has left the box.
  const restore = window.restoreSel;
  if (typeof restore === 'function') {
    window.restoreSel = function () {
      const ed = document.activeElement;
      if (ed && ed.classList && ed.classList.contains('editor') && inside(ed)) return true;
      return restore.apply(this, arguments);
    };
  }

  document.addEventListener('selectionchange', () => {
    document.querySelectorAll('.editor').forEach(ed => { if (inside(ed)) last.set(ed, window.getSelection().getRangeAt(0).cloneRange()); });
    paint();
  });
})();
