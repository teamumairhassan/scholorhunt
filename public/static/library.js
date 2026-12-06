// Image library: uploads the chosen pictures one after another (Vercel allows only ~4.5 MB per request),
// shrinking big photos in the browser first so every request stays small.
(function () {
  var form = document.getElementById('uploadForm');
  if (!form) return;
  var input = document.getElementById('files'), kind = document.getElementById('kind'), go = document.getElementById('go');
  var box = document.getElementById('progress'), fill = document.getElementById('barfill');
  var status = document.getElementById('status'), log = document.getElementById('log');
  var MAX = 1600;

  function shrink(file) {
    // returns a Blob no bigger than ~1600 px; falls back to the original file if the browser cannot decode it
    return new Promise(function (resolve) {
      if (file.type === 'image/gif' || file.size < 600 * 1024) return resolve(file);
      var url = URL.createObjectURL(file), img = new Image();
      img.onload = function () {
        var s = Math.min(1, MAX / Math.max(img.width, img.height)), c = document.createElement('canvas');
        c.width = Math.round(img.width * s); c.height = Math.round(img.height * s);
        var x = c.getContext('2d'); x.fillStyle = '#fff'; x.fillRect(0, 0, c.width, c.height); x.drawImage(img, 0, 0, c.width, c.height);
        URL.revokeObjectURL(url);
        c.toBlob(function (b) { resolve(b || file); }, 'image/jpeg', 0.88);
      };
      img.onerror = function () { URL.revokeObjectURL(url); resolve(file); };
      img.src = url;
    });
  }

  function line(text, cls) {
    var li = document.createElement('li'); li.textContent = text; if (cls) li.className = cls; log.appendChild(li);
  }

  form.addEventListener('submit', async function (e) {
    e.preventDefault();
    var files = Array.prototype.slice.call(input.files).sort(function (a, b) {
      return a.name.localeCompare(b.name, undefined, {numeric: true, sensitivity: 'base'});
    });
    if (!files.length) { alert('Choose your pictures first.'); return; }
    go.disabled = true; box.hidden = false; log.innerHTML = ''; fill.style.width = '0';
    var ok = 0, skipped = 0, failed = 0;
    for (var i = 0; i < files.length; i++) {
      var f = files[i];
      status.textContent = 'Uploading ' + (i + 1) + ' of ' + files.length + ': ' + f.name;
      try {
        var blob = await shrink(f), fd = new FormData();
        fd.append('file', blob, f.name); fd.append('filename', f.name); fd.append('kind', kind.value);
        var r = await fetch(form.dataset.url, {method: 'POST', body: fd, headers: {'X-CSRF': form.dataset.csrf}, credentials: 'same-origin'});
        var d = {};
        try { d = await r.json(); } catch (_) { d = {error: r.status === 413 ? 'Picture too large.' : 'Server answered ' + r.status + '. Log in again and retry.'}; }
        if (d.ok) { ok++; line('✓ ' + f.name + ' → ' + d.label + ' (' + d.kind_name + (d.guessed ? ', guessed from the shape' : '') + ')'); }
        else if (d.skipped) { skipped++; line('• ' + f.name + ': ' + d.error); }
        else { failed++; line('✗ ' + f.name + ': ' + (d.error || 'failed'), 'bad'); }
      } catch (err) { failed++; line('✗ ' + f.name + ': network problem', 'bad'); }
      fill.style.width = Math.round((i + 1) * 100 / files.length) + '%';
    }
    status.textContent = 'Done: ' + ok + ' uploaded' + (skipped ? ', ' + skipped + ' already there' : '') + (failed ? ', ' + failed + ' failed' : '') + '.';
    input.value = ''; go.disabled = false;
    if (ok) setTimeout(function () { location.reload(); }, failed ? 4000 : 1200);
  });

  document.addEventListener('click', function (e) {
    var b = e.target.closest && e.target.closest('.copy'); if (!b) return;
    var done = function () { var t = b.textContent; b.textContent = 'Copied'; setTimeout(function () { b.textContent = t; }, 1200); };
    if (navigator.clipboard) navigator.clipboard.writeText(b.dataset.url).then(done); else { prompt('Copy this link:', b.dataset.url); }
  });
})();
