// Rich text editor for Admin > Email: bullets, fonts, sizes, colours, links, a live preview and a message check.
(function () {
  document.execCommand('defaultParagraphSeparator', false, 'p');
  let saved = null;  // the selection, kept because toolbar controls take the focus away

  document.addEventListener('selectionchange', function () {
    const s = getSelection();
    if (s.rangeCount && s.anchorNode && s.anchorNode.parentElement && s.anchorNode.parentElement.closest('.mail-editor .editor'))
      saved = s.getRangeAt(0).cloneRange();
  });

  function setSize(ed, size) {
    // execCommand only knows sizes 1-7: mark with 7, then swap in the real pixel size.
    document.execCommand('styleWithCSS', false, false);
    document.execCommand('fontSize', false, '7');
    const made = [];
    ed.querySelectorAll('font[size="7"]').forEach(function (f) {
      const span = document.createElement('span');
      span.style.fontSize = size;
      if (f.color) span.style.color = f.color;
      span.append(...f.childNodes);
      span.querySelectorAll('[style]').forEach(function (n) { n.style.fontSize = ''; });
      f.replaceWith(span); made.push(span);
    });
    if (made.length) {
      const r = document.createRange();
      r.setStartBefore(made[0]); r.setEndAfter(made[made.length - 1]);
      const s = getSelection(); s.removeAllRanges(); s.addRange(r);
    }
  }

  const esc = function (s) { return s.replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;'); };
  function fromText(text) {
    let out = '', list = false;
    text.replace(/\r/g, '').split('\n').forEach(function (line) {
      const m = line.match(/^\s*[•\-*]\s+(.*)/);
      if (m) { if (!list) { out += '<ul>'; list = true; } out += '<li>' + esc(m[1]) + '</li>'; return; }
      if (list) { out += '</ul>'; list = false; }
      if (line.trim()) out += '<p>' + esc(line.trim()) + '</p>';
    });
    return out + (list ? '</ul>' : '');
  }

  document.querySelectorAll('.mail-editor').forEach(function (box) {
    const ed = box.querySelector('.editor'), bar = box.querySelector('.toolbar'), hidden = box.querySelector('input[name=body_html]');
    const form = box.closest('form'), csrf = box.dataset.csrf;
    const restore = function () {
      ed.focus();
      if (saved && ed.contains(saved.commonAncestorContainer)) { const s = getSelection(); s.removeAllRanges(); s.addRange(saved); }
    };
    const run = function (cmd, value, css) {
      restore();
      document.execCommand('styleWithCSS', false, !!css);
      document.execCommand(cmd, false, value);
    };
    bar.addEventListener('mousedown', function (e) { if (e.target.closest('button')) e.preventDefault(); });
    bar.querySelectorAll('button[data-cmd]').forEach(function (b) {
      b.onclick = function () { run(b.dataset.cmd, undefined, b.dataset.cmd.indexOf('justify') === 0); };
    });
    bar.querySelector('[data-block]').onchange = function (e) { if (e.target.value) run('formatBlock', e.target.value); e.target.value = ''; };
    bar.querySelector('[data-font]').onchange = function (e) { if (e.target.value) run('fontName', e.target.value, true); e.target.value = ''; };
    bar.querySelector('[data-size]').onchange = function (e) { if (e.target.value) { restore(); setSize(ed, e.target.value); } e.target.value = ''; };
    bar.querySelectorAll('[data-color]').forEach(function (i) { i.onchange = function () { run(i.dataset.color, i.value, true); }; });
    bar.querySelector('[data-link]').onclick = function () {
      const url = prompt('Link address', 'https://');
      if (url) run('createLink', url);
    };
    bar.querySelector('[data-name]').onclick = function () { run('insertText', '{first_name}'); };

    ed.addEventListener('paste', function (e) {
      e.preventDefault();
      let html = e.clipboardData.getData('text/html');
      const text = e.clipboardData.getData('text/plain');
      if (html) {
        const doc = new DOMParser().parseFromString(html, 'text/html');
        doc.querySelectorAll('script,style,meta,button,svg,img').forEach(function (n) { n.remove(); });
        doc.querySelectorAll('*').forEach(function (n) { n.removeAttribute('style'); n.removeAttribute('class'); });
        html = doc.body.innerHTML.replace(/<!--[\s\S]*?-->/g, '');
      } else html = fromText(text);
      document.execCommand('insertHTML', false, html);
    });

    const payload = function () {
      const body = new FormData();
      body.set('body_html', ed.innerHTML);
      body.set('campaign', box.dataset.campaign);
      const subject = form && form.querySelector('[name=subject]');
      if (subject) body.set('subject', subject.value);
      return body;
    };
    const post = function (url) { return fetch(url, {method: 'POST', headers: {'X-CSRF': csrf}, body: payload()}); };

    const preview = box.querySelector('.me-preview'), frame = preview.querySelector('iframe');
    const showPreview = function () {
      post(box.dataset.preview).then(function (r) { return r.text(); }).then(function (h) { frame.srcdoc = h; });
    };
    box.querySelector('[data-preview-btn]').onclick = function () {
      preview.hidden = !preview.hidden;
      if (!preview.hidden) showPreview();
    };
    preview.querySelectorAll('[data-width]').forEach(function (b) {
      b.onclick = function () {
        preview.querySelectorAll('[data-width]').forEach(function (x) { x.classList.toggle('on', x === b); });
        frame.style.width = b.dataset.width + 'px';
      };
    });

    const out = box.querySelector('.me-check');
    box.querySelector('[data-check-btn]').onclick = function () {
      post(box.dataset.check).then(function (r) { return r.json(); }).then(function (d) {
        const label = {good: 'Looks good', careful: 'Be careful', risky: 'Likely to land in spam'}[d.level];
        out.className = 'me-check ' + d.level;
        out.innerHTML = '';
        const h = document.createElement('b'); h.textContent = label; out.appendChild(h);
        const ul = document.createElement('ul');
        d.tips.forEach(function (t) { const li = document.createElement('li'); li.className = t[0]; li.textContent = t[1]; ul.appendChild(li); });
        out.appendChild(ul);
        out.hidden = false;
      });
    };

    if (form) form.addEventListener('submit', function () { hidden.value = ed.innerHTML; });
  });
})();
