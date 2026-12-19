/* Snyder Scriptorium — blog editor photo/video insert + drag-to-resize.
 * - insertBlogPhoto(): toolbar button → phone file picker → upload → insert at cursor.
 * - insertBlogVideo(): same for MP4/WebM/MOV (max 250 MB), inserts a
 *   <video controls playsinline preload="metadata"> at the cursor.
 * - Tap any image in #postEditor to get corner resize dots (touch + mouse).
 * - Width is stored as inline style so it survives save/publish via innerHTML.
 */
(function () {
  'use strict';

  var EDITOR_ID = 'postEditor';
  var UPLOAD_URL = '/api/blog/upload-image';
  var VIDEO_UPLOAD_URL = '/api/blog/upload-video';
  var VIDEO_PRELOAD_LIMIT = 50 * 1024 * 1024;
  var VIDEO_LIMIT_MB = 250;
  var MAX_VIDEO_BYTES = VIDEO_LIMIT_MB * 1024 * 1024;
  var VIDEO_CHUNK_BYTES = 2 * 1024 * 1024;

  function $(id) { return document.getElementById(id); }
  function editor() { return $(EDITOR_ID); }

  /* ---------- photo insert ---------- */

  var fileInput = null;
  function getFileInput() {
    if (fileInput) return fileInput;
    fileInput = document.createElement('input');
    fileInput.type = 'file';
    fileInput.accept = 'image/*';
    // Let the phone offer camera or gallery.
    fileInput.style.display = 'none';
    document.body.appendChild(fileInput);
    fileInput.addEventListener('change', onFileChosen);
    return fileInput;
  }

  window.insertBlogPhoto = function () {
    getFileInput().click();
  };

  function onFileChosen() {
    var files = fileInput.files;
    if (!files || !files.length) return;
    var file = files[0];
    // Reset so the same file can be picked twice in a row.
    fileInput.value = '';
    uploadAndInsert(file);
  }

  function status(msg, isError) {
    if (typeof window.showStatus === 'function') window.showStatus(msg, !!isError);
  }

  function uploadAndInsert(file) {
    var ed = editor();
    if (!ed) { status('Editor not found.', true); return; }
    status('Uploading photo…');
    var form = new FormData();
    form.append('photo', file, file.name || 'photo.jpg');
    fetch(UPLOAD_URL, { method: 'POST', body: form, credentials: 'same-origin' })
      .then(function (r) {
        return r.json().then(function (data) {
          if (!r.ok) throw new Error(data.error || 'Upload failed.');
          return data;
        });
      })
      .then(function (data) {
        insertImageAtCursor(ed, data.url);
        status('Photo inserted — tap it to resize.');
      })
      .catch(function (err) {
        status('Photo upload failed: ' + (err.message || err), true);
      });
  }

  function insertImageAtCursor(ed, url) {
    ed.focus();
    if (typeof window.restoreSel === 'function') { try { window.restoreSel(); } catch (e) {} }
    var img = document.createElement('img');
    img.src = url;
    img.alt = '';
    img.setAttribute('draggable', 'false');
    img.style.cssText = 'max-width:100%;height:auto;display:block;margin:8px auto;';
    var sel = window.getSelection();
    if (sel && sel.rangeCount) {
      var range = sel.getRangeAt(0);
      // Only insert inside the editor.
      if (ed.contains(range.commonAncestorContainer)) {
        range.deleteContents();
        range.insertNode(img);
        // Put the cursor after the image.
        range.setStartAfter(img);
        range.collapse(true);
        sel.removeAllRanges();
        sel.addRange(range);
        if (typeof window.saveSel === 'function') { try { window.saveSel(); } catch (e) {} }
        return;
      }
    }
    // Fallback: append at the end.
    ed.appendChild(img);
  }

  /* ---------- video insert ---------- */

  var videoInput = null;
  var videoMessage = null;
  var videoBusy = false;

  function videoStatus(ed, msg, isError) {
    if (!videoMessage) {
      videoMessage = document.createElement('p');
      videoMessage.setAttribute('role', 'status');
      videoMessage.setAttribute('aria-live', 'polite');
      ed.parentNode.insertBefore(videoMessage, ed);
    }
    videoMessage.className = 'status' + (isError ? ' error' : '');
    videoMessage.textContent = msg;
  }

  function getVideoInput() {
    if (videoInput) return videoInput;
    videoInput = document.createElement('input');
    videoInput.type = 'file';
    // Android photo providers don't always advertise the specific video MIME type.
    videoInput.accept = 'video/*,.mp4,.m4v,.webm,.mov';
    videoInput.style.display = 'none';
    document.body.appendChild(videoInput);
    videoInput.addEventListener('change', onVideoChosen);
    return videoInput;
  }

  window.insertBlogVideo = function () {
    if (videoBusy) return;
    var input = getVideoInput();
    // Clear the previous selection here, not while its provider file is in use.
    input.value = '';
    input.click();
  };

  function onVideoChosen() {
    var file = videoInput.files && videoInput.files[0];
    var ed = editor();
    if (!file || !ed || videoBusy) return;
    if (!file.size) {
      videoStatus(ed, 'This video is empty or could not be read. Download it to your phone and select it again.', true);
      return;
    }
    if (file.size > MAX_VIDEO_BYTES) {
      videoStatus(ed, 'That video is over ' + VIDEO_LIMIT_MB + ' MB. Trim it or lower the recording quality and try again.', true);
      return;
    }
    uploadVideoAndInsert(ed, file);
  }

  function uploadFilename(file, header) {
    // A phone photo provider can supply just a display name or a generic
    // extension. Derive the upload extension from the container in that case.
    // The endpoint still validates the actual bytes and size itself.
    var name = (file.name || '').trim();
    if (/\.(mp4|m4v|mov|webm)$/i.test(name)) return name;
    var bytes = new Uint8Array(header);
    if (bytes.length >= 12 && bytes[4] === 102 && bytes[5] === 116 && bytes[6] === 121 && bytes[7] === 112) {
      if (bytes[8] === 113 && bytes[9] === 116 && bytes[10] === 32 && bytes[11] === 32) return 'video.mov';
      // Do not label every ISO base media file (HEIC, AVIF, audio, etc.) as MP4.
      var brand = String.fromCharCode(bytes[8], bytes[9], bytes[10], bytes[11]);
      if (/^(isom|iso[2-9]|mp4[12]|avc1|dash|MSNV|M4V )$/.test(brand)) return 'video.mp4';
    }
    if (bytes[0] === 0x1a && bytes[1] === 0x45 && bytes[2] === 0xdf && bytes[3] === 0xa3 &&
        /\x42\x82\x84webm/.test(String.fromCharCode.apply(null, bytes))) return 'video.webm';
    throw new Error('Choose an MP4, WebM, or MOV video. MP4 with H.264 is best for playback.');
  }

  function uploadVideoAndInsert(ed, file) {
    var studio = $('write');
    var controls = studio ? studio.querySelectorAll('.actions button, button[onclick="insertBlogVideo()"]') : [];
    var enabled = [];
    var xhr = null;
    var reader = new FileReader();
    var large = file.size > VIDEO_PRELOAD_LIMIT;
    var uploadId = '';
    var retryTimer;
    var observer = studio ? new MutationObserver(function () {
      if (!studio.classList.contains('hidden') || finished) return;
      finish('Video upload canceled when you left the editor.', true);
    }) : null;
    var finished = false;
    var timer = setTimeout(function () {
      finish('Video upload timed out. Check your connection and try again.', true);
    }, 60 * 60 * 1000);
    videoBusy = true;
    for (var i = 0; i < controls.length; i++) {
      if (!controls[i].disabled) {
        controls[i].disabled = true;
        enabled.push(controls[i]);
      }
    }
    if (observer) observer.observe(studio, { attributes: true, attributeFilter: ['class'] });
    videoStatus(ed, 'Reading video from your phone…');

    function finish(message, isError) {
      if (finished) return;
      finished = true;
      clearTimeout(timer);
      clearTimeout(retryTimer);
      if (reader.readyState === FileReader.LOADING) reader.abort();
      if (xhr && xhr.readyState !== XMLHttpRequest.DONE) xhr.abort();
      if (isError && uploadId) {
        fetch(VIDEO_UPLOAD_URL + '/chunks', {
          method: 'DELETE', credentials: 'same-origin', headers: {'X-Video-Upload': uploadId}
        }).catch(function () {}); // Abandoned partial uploads are also cleaned up server-side.
      }
      if (observer) observer.disconnect();
      videoBusy = false;
      videoInput.value = '';
      for (var j = 0; j < enabled.length; j++) enabled[j].disabled = false;
      videoStatus(ed, message, isError);
    }

    function attach(url) {
      try {
        insertVideoAtCursor(ed, url, large);
        finish('Video attached. You can now save or publish the post.');
      } catch (e) {
        finish('The video uploaded but could not be inserted. Try adding it again.', true);
      }
    }

    function sendPart(pos, retries) {
      if (finished) return;
      var end = Math.min(file.size, pos + VIDEO_CHUNK_BYTES);
      xhr = new XMLHttpRequest();
      xhr.open('POST', VIDEO_UPLOAD_URL + '/chunks', true);
      xhr.timeout = 120000;
      xhr.setRequestHeader('Content-Type', 'application/octet-stream');
      xhr.setRequestHeader('X-Video-Upload', uploadId);
      xhr.setRequestHeader('X-Video-Size', String(file.size));
      xhr.setRequestHeader('X-Video-Offset', String(pos));
      xhr.upload.onprogress = function (e) {
        if (!finished && e.lengthComputable && e.total > 0) {
          var uploaded = pos + (end - pos) * Math.min(e.loaded / e.total, 1);
          videoStatus(ed, 'Uploading video… ' + Math.min(99, Math.floor(uploaded / file.size * 100)) + '%. Keep this page open.');
        }
      };
      xhr.upload.onload = function () {
        if (!finished && end === file.size) videoStatus(ed, 'Saving the video to your post…');
      };
      function retry() {
        if (finished) return false;
        if (retries < 2) {
          videoStatus(ed, 'Connection interrupted. Retrying this part of the video…');
          retryTimer = setTimeout(function () { sendPart(pos, retries + 1); }, 1000 * (retries + 1));
          return true;
        }
        return false;
      }
      xhr.onload = function () {
        if (finished) return;
        var data = {};
        try { data = JSON.parse(xhr.responseText) || {}; } catch (e) {}
        if (xhr.status >= 200 && xhr.status < 300) {
          if (/^\/blog\/video\/\d+$/.test(data.url) && data.received === file.size) {
            attach(data.url);
            return;
          }
          if (data.received === end && end < file.size) {
            sendPart(end, 0);
            return;
          }
        }
        if ([500, 502, 503, 504].indexOf(xhr.status) !== -1 && retry()) return;
        var hint = xhr.status === 413 ? 'The server rejected this part as too large.' :
          xhr.status >= 500 ? 'The server could not save the video. Try again in a moment.' :
          'The server did not accept the video (status ' + xhr.status + ').';
        finish('Video upload failed: ' + (data.error || hint), true);
      };
      xhr.onerror = xhr.ontimeout = function () {
        if (finished || retry()) return;
        finish('Video upload failed. Check your connection. For a cloud-only video, download it to your phone first.', true);
      };
      xhr.onabort = function () { finish('The video upload was canceled.', true); };
      xhr.send(file.slice(pos, end));
    }

    reader.onerror = function () {
      finish('Could not read this video. Download it to your phone and select it again.', true);
    };
    reader.onload = function () {
      if (finished) return;
      try {
        uploadFilename(file, reader.result);
        uploadId = Array.from(crypto.getRandomValues(new Uint8Array(16)), function (n) {
          return n.toString(16).padStart(2, '0');
        }).join('');
        videoStatus(ed, 'Uploading video… 0%. Keep this page open.');
        sendPart(0, 0);
      } catch (e) {
        finish(e.message || 'Could not start the video upload.', true);
      }
    };
    try { reader.readAsArrayBuffer(file.slice(0, 256)); } catch (e) { reader.onerror(); }
  }

  function insertVideoAtCursor(ed, url, large) {
    ed.focus();
    if (typeof window.restoreSel === 'function') { try { window.restoreSel(); } catch (e) {} }
    var video = document.createElement('video');
    video.src = url;
    video.controls = true;
    video.setAttribute('playsinline', '');
    video.setAttribute('preload', large ? 'none' : 'metadata');
    video.style.cssText = 'max-width:100%;height:auto;display:block;margin:8px auto;';
    video.textContent = 'Your browser does not support embedded video.';
    video.addEventListener('error', function () {
      if (!videoBusy && ed.contains(video)) {
        videoStatus(ed, 'The video is attached, but this browser could not play it. MP4 with H.264 is best for readers.', true);
      }
    }, { once: true });
    insertNodeAtCursor(ed, video);
    ed.dispatchEvent(new Event('input', { bubbles: true }));
  }

  function insertNodeAtCursor(ed, node) {
    var sel = window.getSelection();
    if (sel && sel.rangeCount) {
      var range = sel.getRangeAt(0);
      if (ed.contains(range.commonAncestorContainer)) {
        range.deleteContents();
        range.insertNode(node);
        range.setStartAfter(node);
        range.collapse(true);
        sel.removeAllRanges();
        sel.addRange(range);
        if (typeof window.saveSel === 'function') { try { window.saveSel(); } catch (e) {} }
        return;
      }
    }
    ed.appendChild(node);
  }

  /* ---------- drag-to-resize ---------- */

  var overlay = null;
  var activeImg = null;
  var handles = [];

  function getOverlay() {
    if (overlay) return overlay;
    overlay = document.createElement('div');
    overlay.id = 'blogImgResizeOverlay';
    overlay.style.cssText = [
      'position:fixed', 'z-index:9999', 'pointer-events:none',
      'display:none', 'margin:0', 'padding:0'
    ].join(';');
    // Selection outline.
    var frame = document.createElement('div');
    frame.id = 'blogImgResizeFrame';
    frame.style.cssText = [
      'position:absolute', 'inset:0', 'pointer-events:none',
      'border:2px solid #A67B5B', 'border-radius:2px', 'box-sizing:border-box'
    ].join(';');
    overlay.appendChild(frame);
    // Four corner handles.
    var corners = ['nw', 'ne', 'sw', 'se'];
    corners.forEach(function (corner) {
      var h = document.createElement('div');
      h.dataset.corner = corner;
      h.style.cssText = [
        'position:absolute', 'width:26px', 'height:26px',
        'background:#A67B5B', 'border:2px solid #FFFDF8', 'border-radius:50%',
        'pointer-events:auto', 'cursor:nwse-resize', 'box-sizing:border-box',
        'box-shadow:0 1px 4px rgba(0,0,0,.35)', 'touch-action:none'
      ].join(';');
      // Offset so the dot centers on the corner.
      if (corner.indexOf('n') === 0) h.style.top = '-13px'; else h.style.bottom = '-13px';
      if (corner.indexOf('w') === 1) h.style.left = '-13px'; else h.style.right = '-13px';
      if (corner === 'ne' || corner === 'sw') h.style.cursor = 'nesw-resize';
      h.addEventListener('pointerdown', onHandleDown);
      overlay.appendChild(h);
      handles.push(h);
    });
    document.body.appendChild(overlay);
    return overlay;
  }

  function showOverlay(img) {
    activeImg = img;
    var ov = getOverlay();
    positionOverlay();
    ov.style.display = 'block';
  }

  function hideOverlay() {
    activeImg = null;
    if (overlay) overlay.style.display = 'none';
  }

  function positionOverlay() {
    if (!activeImg || !overlay) return;
    // If the image left the document, dismiss.
    if (!document.contains(activeImg)) { hideOverlay(); return; }
    var r = activeImg.getBoundingClientRect();
    overlay.style.left = r.left + 'px';
    overlay.style.top = r.top + 'px';
    overlay.style.width = r.width + 'px';
    overlay.style.height = r.height + 'px';
  }

  // Tap an image in the editor to select it; tap elsewhere to dismiss.
  function onEditorPointerDown(e) {
    var ed = editor();
    if (!ed) return;
    var target = e.target;
    if (target && target.tagName === 'IMG' && ed.contains(target)) {
      // Let the tap complete, then show handles.
      setTimeout(function () { showOverlay(target); }, 30);
    } else if (activeImg) {
      // Tapped outside the image — dismiss, but not when tapping a handle.
      if (!overlay || !overlay.contains(target)) hideOverlay();
    }
  }

  /* Resize drag state */
  var dragState = null;

  function onHandleDown(e) {
    if (!activeImg) return;
    e.preventDefault();
    e.stopPropagation();
    var corner = e.currentTarget.dataset.corner;
    var startX = e.clientX, startY = e.clientY;
    var rect = activeImg.getBoundingClientRect();
    var aspect = rect.height / Math.max(1, rect.width);
    dragState = { corner: corner, startX: startX, startY: startY,
                  startW: rect.width, aspect: aspect };
    var move = function (ev) { onHandleMove(ev); };
    var up = function () {
      dragState = null;
      document.removeEventListener('pointermove', move);
      document.removeEventListener('pointerup', up);
      document.removeEventListener('pointercancel', up);
      positionOverlay();
    };
    document.addEventListener('pointermove', move);
    document.addEventListener('pointerup', up);
    document.addEventListener('pointercancel', up);
  }

  function onHandleMove(e) {
    if (!dragState || !activeImg) return;
    var dx = e.clientX - dragState.startX;
    var dy = e.clientY - dragState.startY;
    var corner = dragState.corner;
    // Horizontal-dominant resize; vertical follows aspect ratio.
    var delta = dx;
    // East corners grow with +dx, west corners grow with -dx.
    if (corner.charAt(1) === 'w') delta = -dx;
    // Blend in vertical for a natural diagonal feel.
    var vDelta = dy;
    if (corner.charAt(0) === 'n') vDelta = -dy;
    delta = (delta + vDelta * dragState.aspect) / 2;
    var newW = Math.max(60, dragState.startW + delta);
    // Don't exceed the editor width.
    var ed = editor();
    if (ed) {
      var maxW = ed.getBoundingClientRect().width - 16;
      newW = Math.min(newW, maxW);
    }
    activeImg.style.width = Math.round(newW) + 'px';
    activeImg.style.maxWidth = '100%';
    activeImg.style.height = 'auto';
    positionOverlay();
  }

  function wireEditor() {
    var ed = editor();
    if (!ed || ed.dataset.blogImgWired === '1') return;
    ed.dataset.blogImgWired = '1';
    // Prevent native image dragging from fighting the handles.
    ed.addEventListener('dragstart', function (e) {
      if (e.target && e.target.tagName === 'IMG') e.preventDefault();
    });
    ed.addEventListener('pointerdown', onEditorPointerDown);
    // Keep the overlay tracking on scroll / resize / typing.
    window.addEventListener('scroll', function () { if (activeImg) positionOverlay(); }, true);
    window.addEventListener('resize', function () { if (activeImg) positionOverlay(); });
  }

  // Images inserted before this script loaded still get handles on tap.
  function init() {
    wireEditor();
    // Re-wire after tab switches re-render (admin SPA-ish tabs).
    setTimeout(wireEditor, 800);
    setTimeout(wireEditor, 2500);
  }

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', init);
  } else {
    init();
  }
})();
