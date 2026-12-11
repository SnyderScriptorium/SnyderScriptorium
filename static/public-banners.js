/* One isolated frame per eligible placement, and no reloads on resize. */
(() => {
  'use strict';
  const units = {
    desktop: { name: 'desktop', width: 728, height: 90 },
    mobile: { name: 'mobile', width: 320, height: 50 },
    rectangle: { name: 'rectangle', width: 300, height: 250 },
  };

  function availableWidth(slot) {
    const parentWidth = slot.parentElement.clientWidth;
    if (slot.dataset.banner === 'rectangle') {
      const style = getComputedStyle(slot.parentElement);
      return parentWidth - parseFloat(style.paddingInlineStart) - parseFloat(style.paddingInlineEnd);
    }
    if (window.matchMedia('(max-width:343px)').matches) {
      return Math.min(parentWidth + 24, document.documentElement.clientWidth);
    }
    return parentWidth;
  }

  function select(slot, width) {
    if (slot.dataset.banner === 'rectangle') return width >= 300 ? units.rectangle : null;
    if (width >= 728) return units.desktop;
    return width >= 320 ? units.mobile : null;
  }

  for (const slot of document.querySelectorAll('[data-banner]')) {
    const label = document.createElement('p');
    label.className = 'public-banner__label';
    label.textContent = 'Advertisement';
    const frame = document.createElement('iframe');
    frame.className = 'public-banner__frame';
    frame.title = 'Advertisement from Adsterra';
    // No same-origin, top navigation, forms or downloads. User-clicked popup
    // tabs inherit sandbox restrictions; do not give vendor code page access.
    frame.setAttribute('sandbox', 'allow-scripts allow-popups');
    frame.referrerPolicy = 'no-referrer';
    slot.append(label, frame);
    let loaded = null;
    let candidate = null;
    function layout() {
      const width = availableWidth(slot);
      candidate = loaded || select(slot, width);
      slot.hidden = !candidate || width < candidate.width;
      if (!slot.hidden) {
        frame.width = candidate.width;
        frame.height = candidate.height;
      }
    }
    function loadOnce() {
      if (loaded || !candidate || slot.hidden) return;
      loaded = candidate;
      frame.src = '/api/banner-frame/' + loaded.name;
    }
    layout();
    const visible = new IntersectionObserver(entries => {
      if (entries.some(entry => entry.isIntersecting)) loadOnce();
      if (loaded) visible.disconnect();
    });
    visible.observe(slot);
    window.addEventListener('resize', layout, { passive: true });
  }
})();
