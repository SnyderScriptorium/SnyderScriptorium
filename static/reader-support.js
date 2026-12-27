(function () {
  var STORAGE_KEY = 'snyder-support-notice-dismissed-until';
  var DISMISS_DAYS = 30;

  function dismissed() {
    try {
      return Number(window.localStorage.getItem(STORAGE_KEY) || 0) > Date.now();
    } catch (error) {
      return false;
    }
  }

  function rememberDismissal() {
    try {
      window.localStorage.setItem(
        STORAGE_KEY,
        String(Date.now() + DISMISS_DAYS * 24 * 60 * 60 * 1000)
      );
    } catch (error) {
      /* The notice can still be closed for this page view. */
    }
  }

  function hasVisibleAd() {
    return Array.prototype.some.call(
      document.querySelectorAll('.literal-banner-footer iframe'),
      function (frame) {
        var rect = frame.getBoundingClientRect();
        var style = window.getComputedStyle(frame);
        return rect.width > 0 && rect.height > 0 &&
          style.display !== 'none' && style.visibility !== 'hidden';
      }
    );
  }

  function blockerLikely() {
    var bait = document.createElement('div');
    bait.className = 'adsbox ad-banner advertisement pub_300x250';
    bait.setAttribute('aria-hidden', 'true');
    bait.style.cssText = 'position:absolute;left:-9999px;top:-9999px;width:1px;height:1px;';
    document.body.appendChild(bait);
    var style = window.getComputedStyle(bait);
    var blocked = style.display === 'none' || style.visibility === 'hidden' ||
      bait.offsetHeight === 0;
    bait.remove();
    return blocked;
  }

  function showNotice() {
    if (dismissed() || hasVisibleAd() || !blockerLikely()) return;
    var slot = document.querySelector('.literal-banner-footer');
    if (!slot || document.querySelector('.reader-support-note')) return;

    var note = document.createElement('aside');
    note.className = 'reader-support-note';
    note.setAttribute('aria-label', 'Support Snyder Scriptorium');
    note.innerHTML =
      '<p><strong>Ads help keep this reporting free.</strong> ' +
      'Snyder Scriptorium does not run invasive or malware ads. ' +
      'If you use an ad blocker, please consider allowing this site.</p>' +
      '<button type="button" aria-label="Dismiss support notice">Dismiss</button>';
    note.querySelector('button').addEventListener('click', function () {
      rememberDismissal();
      note.remove();
    });
    slot.parentNode.insertBefore(note, slot);
  }

  function schedule() {
    window.setTimeout(showNotice, 2500);
  }

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', schedule);
  } else {
    schedule();
  }
})();
