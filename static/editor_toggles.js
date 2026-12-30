/* Bold / Italic / Underline: one tap on, one tap off.
 * With no words highlighted, the on/off choice is written into the page at the
 * cursor (not left as a hidden browser setting that a phone keyboard can drop).
 * Toolbar taps also no longer pull the cursor out of the writing box. */
(function () {
  'use strict';
  const TOGGLES = { B: 'bold', I: 'italic', U: 'underline', S: 'strikeThrough', Highlight: 'highlight' };
  const TAGS = { bold: 'b', italic: 'i', underline: 'u', strikeThrough: 's', highlight: 'span' };
  const MARK = '#fff176';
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

  function highlighted(ed) {
    let n = window.getSelection().anchorNode;
    for (; n && n !== ed; n = n.parentNode) if (n.nodeType === 1 && n.style.backgroundColor && n.style.backgroundColor !== 'transparent') return true;
    return false;
  }
  const stateOf = (ed, c) => c === 'highlight' ? highlighted(ed) : document.queryCommandState(c);

  function toggleAtCaret(ed, command) {
    const want = {};
    Object.values(TOGGLES).forEach(c => { want[c] = stateOf(ed, c); });
    want[command] = !want[command];
    const s = window.getSelection();
    let range = s.getRangeAt(0).cloneRange();
    // Drop an unused placeholder from an earlier tap.
    const at = range.startContainer;
    if (at.nodeType === 3 && at.data && !at.data.replace(/\u200b/g, '')) {
      range.setStartBefore(at); range.collapse(true); at.remove();
    }
    // Inline wrappers around the cursor, outermost first.
    const chain = [];
    let n = range.startContainer.nodeType === 3 ? range.startContainer.parentNode : range.startContainer;
    while (n && n !== ed && !BLOCK.test(n.tagName)) { chain.unshift(n); n = n.parentNode; }
    const block = n || ed;
    const holder = document.createTextNode(ZW);
    let node = holder;
    const wrap = el => { el.appendChild(node); node = el; };
    Object.keys(TAGS).reverse().forEach(c => {
      if (!want[c]) return;
      const el = document.createElement(TAGS[c]);
      if (c === 'highlight') el.style.backgroundColor = MARK;
      wrap(el);
    });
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
      ['font-weight', 'font-style', 'text-decoration', 'text-decoration-line', 'background-color'].forEach(p => copy.style.removeProperty(p));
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
        const on = here && stateOf(ed, c);
        b.setAttribute('aria-pressed', String(on));
        b.style.boxShadow = on ? 'inset 0 0 0 3px #E8D9B5' : '';
        b.style.filter = on ? 'brightness(.7)' : '';
      });
    });
  }

  function comeBack(ed) {
    if (inside(ed)) return;
    ed.focus();
    const r = last.get(ed), s = window.getSelection();
    if (r && ed.contains(r.commonAncestorContainer)) { s.removeAllRanges(); s.addRange(r); }
    else { const end = document.createRange(); end.selectNodeContents(ed); end.collapse(false); s.removeAllRanges(); s.addRange(end); }
  }

  /* Fonts. Microsoft names use a free look-alike, shown in brackets, so they
     look right on phones that do not have the Microsoft font. */
  const FONTS = [
    ['Arial (Arimo)', "Arimo, Arial, sans-serif"],
    ['Calibri (Carlito)', "Carlito, Calibri, sans-serif"],
    ['Century Gothic (Questrial)', "Questrial, sans-serif"],
    ['Montserrat', "Montserrat, sans-serif"],
    ['Nunito (rounded)', "Nunito, sans-serif"],
    ['Oswald (narrow)', "Oswald, sans-serif"],
    ['Impact (Anton)', "Anton, sans-serif"],
    ['Comic Sans (Comic Neue)', "'Comic Neue', cursive"],
    ['Times New Roman (Tinos)', "Tinos, 'Times New Roman', serif"],
    ['Cambria (Caladea)', "Caladea, Cambria, serif"],
    ['Georgia (Gelasio)', "Gelasio, Georgia, serif"],
    ['Merriweather', "Merriweather, serif"],
    ['Garamond (EB Garamond)', "'EB Garamond', serif"],
    ['Cormorant Garamond', "'Cormorant Garamond', serif"],
    ['Baskerville', "'Libre Baskerville', serif"],
    ['Bodoni', "'Bodoni Moda', serif"],
    ['Playfair Display', "'Playfair Display', serif"],
    ['Courier New (Cousine)', "Cousine, 'Courier New', monospace"],
    ['Typewriter (Special Elite)', "'Special Elite', monospace"],
    ['Cinzel (Roman capitals)', "Cinzel, serif"],
    ['Old Print (IM Fell)', "'IM Fell English', serif"],
    ['Old English', "UnifrakturMaguntia, serif"],
    ['Great Vibes (script)', "'Great Vibes', cursive"],
    ['Dancing Script', "'Dancing Script', cursive"],
    ['Handwriting (Caveat)', "Caveat, cursive"],
    ['Pacifico (brush)', "Pacifico, cursive"],
    ['Lobster', "Lobster, cursive"]
  ];
  const STYLES = [['Normal text', 'div'], ['Heading 1', 'h1'], ['Heading 2', 'h2'], ['Heading 3', 'h3'], ['Quote', 'blockquote']];

  function changed(ed) { ed.dispatchEvent(new Event('input', { bubbles: true })); paint(); }
  function before(ed) { comeBack(ed); if (typeof window.edSaveState === 'function' && ed.id) window.edSaveState(ed.id); }

  function setFont(ed, family) {
    before(ed);
    const s = window.getSelection();
    if (s.isCollapsed) {
      const span = document.createElement('span');
      span.style.fontFamily = family;
      span.textContent = ZW;
      s.getRangeAt(0).insertNode(span);
      setCaret(span.firstChild, 1);
    } else {
      document.execCommand('styleWithCSS', false, true);
      document.execCommand('fontName', false, family);
      document.execCommand('styleWithCSS', false, false);
    }
    changed(ed);
  }

  function menu(label, items, pick) {
    const wrap = document.createElement('span'), button = document.createElement('button'), list = document.createElement('div');
    wrap.style.cssText = 'position:relative;display:inline-block';
    button.type = 'button'; button.textContent = label + ' \u25be';
    list.style.cssText = 'display:none;position:absolute;z-index:10001;top:100%;left:0;width:260px;max-width:80vw;max-height:320px;overflow:auto;overscroll-behavior:contain;background:#fffdf8;border:1px solid #c9b78f;border-radius:7px;box-shadow:0 6px 18px rgba(40,30,20,.25)';
    items.forEach(([name, value, css]) => {
      const item = document.createElement('button');
      item.type = 'button'; item.textContent = name;
      item.style.cssText = 'display:block;width:100%;text-align:left;background:none;color:#24333b;border:0;border-bottom:1px solid #eee3c8;border-radius:0;padding:9px 12px;font-size:1.1rem;' + css;
      item.addEventListener('click', e => { e.stopPropagation(); list.style.display = 'none'; pick(value); });
      list.appendChild(item);
    });
    button.addEventListener('click', e => {
      e.stopPropagation();
      const open = list.style.display === 'none';
      list.style.display = open ? 'block' : 'none';
      if (open) {
        list.style.left = '0';
        const over = list.getBoundingClientRect().right - window.innerWidth + 8;
        if (over > 0) list.style.left = -over + 'px';
      }
    });
    document.addEventListener('click', e => { if (!wrap.contains(e.target)) list.style.display = 'none'; });
    wrap.append(button, list);
    return wrap;
  }

  function extras() {
    document.querySelectorAll('.toolbar').forEach(bar => {
      const ed = editorOf(bar);
      if (!ed || bar.dataset.extras) return;
      const old = [...bar.querySelectorAll('select')].find(sel => sel.options[0] && sel.options[0].textContent.trim() === 'Font');
      if (!old) return;
      bar.dataset.extras = '1';
      old.style.display = 'none';
      old.before(menu('Font', FONTS.map(f => [f[0], f[1], 'font-family:' + f[1]]), family => setFont(ed, family)));
      old.before(menu('Style', STYLES.map(x => [x[0], x[1], x[1] === 'h1' ? 'font-size:1.6rem;font-weight:700' : x[1] === 'h2' ? 'font-size:1.35rem;font-weight:700' : x[1] === 'h3' ? 'font-weight:700' : x[1] === 'blockquote' ? 'font-style:italic' : '']), tag => {
        before(ed); document.execCommand('formatBlock', false, tag); changed(ed);
      }));
      const underline = [...bar.querySelectorAll('button')].find(b => b.textContent.trim() === 'U');
      if (!underline) return;
      const extra = ['S', 'Highlight'].map(text => {
        const b = document.createElement('button'); b.type = 'button'; b.textContent = text;
        if (text === 'S') { b.style.textDecoration = 'line-through'; b.title = 'Strikethrough'; }
        return b;
      });
      underline.after(...extra);
    });
  }
  // Run after the other editor scripts have set up their toolbars.
  setTimeout(extras, 700);
  setTimeout(extras, 2000);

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
    comeBack(ed);
    if (typeof window.edSaveState === 'function' && ed.id) window.edSaveState(ed.id);
    if (window.getSelection().isCollapsed) toggleAtCaret(ed, command);
    else if (command === 'highlight') {
      const on = highlighted(ed);
      document.execCommand('styleWithCSS', false, true);
      document.execCommand('hiliteColor', false, on ? 'transparent' : MARK);
      document.execCommand('styleWithCSS', false, false);
    } else document.execCommand(command, false, null);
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
