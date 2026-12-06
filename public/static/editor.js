const form = document.getElementById('postform');
const csrf = form.csrf.value;
let range = null;
document.execCommand('defaultParagraphSeparator', false, 'p');

// Remember the selection so toolbar controls (which take focus) can still act on it.
document.addEventListener('selectionchange', () => {
  const s = getSelection();
  if (s.rangeCount && s.anchorNode && s.anchorNode.parentElement && s.anchorNode.parentElement.closest('.editor'))
    range = s.getRangeAt(0).cloneRange();
});
function restore(field) {
  const ed = field.querySelector('.editor');
  ed.focus();
  if (range && ed.contains(range.commonAncestorContainer)) {
    const s = getSelection(); s.removeAllRanges(); s.addRange(range);
  }
  return ed;
}
function setSize(ed, size) {
  // execCommand only knows sizes 1-7, so mark with 7 and swap in a real pixel size.
  document.execCommand('styleWithCSS', false, false);
  document.execCommand('fontSize', false, '7');
  const made = [];
  ed.querySelectorAll('font[size="7"]').forEach(f => {
    const span = document.createElement('span');
    span.style.fontSize = size;
    if (f.color) span.style.color = f.color;
    span.append(...f.childNodes);
    span.querySelectorAll('[style]').forEach(n => n.style.fontSize = '');
    f.replaceWith(span); made.push(span);
  });
  if (made.length) {
    const r = document.createRange();
    r.setStartBefore(made[0]); r.setEndAfter(made[made.length - 1]);
    const s = getSelection(); s.removeAllRanges(); s.addRange(r);
  }
}
document.querySelectorAll('.field').forEach(field => {
  const bar = field.querySelector('.toolbar');
  const run = (cmd, value, css) => {
    restore(field);
    document.execCommand('styleWithCSS', false, !!css);
    document.execCommand(cmd, false, value);
    changed();
  };
  bar.addEventListener('mousedown', e => { if (e.target.closest('button')) e.preventDefault(); });
  bar.querySelectorAll('button[data-cmd]').forEach(b => b.onclick = () => run(b.dataset.cmd));
  bar.querySelector('select[data-cmd]').onchange = e => { run('formatBlock', e.target.value); e.target.value = ''; };
  bar.querySelectorAll('[data-color]').forEach(i => i.onchange = () => run(i.dataset.color, i.value, true));
  bar.querySelector('[data-size]').onchange = e => { const ed = restore(field); setSize(ed, e.target.value); e.target.value = ''; changed(); };
  bar.querySelectorAll('[data-step]').forEach(b => b.onclick = () => {
    const ed = restore(field);
    let node = getSelection().anchorNode;
    if (!node) return;
    if (node.nodeType === 1 && node.childNodes[getSelection().anchorOffset]) node = node.childNodes[getSelection().anchorOffset];
    while (node.firstChild) node = node.firstChild;
    const now = parseFloat(getComputedStyle(node.nodeType === 1 ? node : node.parentElement).fontSize);
    setSize(ed, Math.max(10, Math.min(60, Math.round(now) + +b.dataset.step)) + 'px');
    changed();
  });
  bar.querySelector('[data-link]').onclick = () => {
    const url = prompt('Link address', 'https://');
    if (url) run('createLink', url);
  };
});

// Pasting: ChatGPT puts HTML on the clipboard. If only Markdown text is there, convert it.
const esc = s => s.replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/"/g, '&quot;');
const inline = s => esc(s)
  .replace(/\[([^\]]+)\]\((https?:[^)\s]+)\)/g, '<a href="$2">$1</a>')
  .replace(/\*\*(.+?)\*\*/g, '<strong>$1</strong>')
  .replace(/(^|[^*])\*([^*\s][^*]*)\*/g, '$1<em>$2</em>');
function fromText(text) {
  let html = '', list = '';
  const close = () => { if (list) { html += `</${list}>`; list = ''; } };
  for (const line of text.replace(/\r/g, '').split('\n')) {
    let m;
    if ((m = line.match(/^\s*(#{1,6})\s+(.*)/))) { close(); const h = m[1].length < 3 ? 'h2' : 'h3'; html += `<${h}>${inline(m[2])}</${h}>`; }
    else if ((m = line.match(/^\s*(?:[-*•]|(\d+)[.)])\s+(.*)/))) {
      const type = m[1] ? 'ol' : 'ul';
      if (list !== type) { close(); html += m[1] && m[1] !== '1' ? `<ol start="${m[1]}">` : `<${type}>`; list = type; }
      html += `<li>${inline(m[2])}</li>`;
    }
    else if (!line.trim()) close();
    else { close(); html += `<p>${inline(line)}</p>`; }
  }
  close();
  return html;
}
document.querySelectorAll('.editor').forEach(ed => {
  ed.addEventListener('paste', e => {
    e.preventDefault();
    let html = e.clipboardData.getData('text/html');
    const text = e.clipboardData.getData('text/plain');
    if (html) {
      const doc = new DOMParser().parseFromString(html, 'text/html');
      doc.querySelectorAll('script,style,meta,button,svg').forEach(n => n.remove());
      // Drop the source page's fonts and colours (e.g. ChatGPT dark mode); keep structure.
      doc.querySelectorAll('*').forEach(n => { n.removeAttribute('style'); n.removeAttribute('class'); });
      html = doc.body.innerHTML.replace(/<!--[\s\S]*?-->/g, '');
    } else html = fromText(text);
    document.execCommand('insertHTML', false, html);
    changed();
  });
  ed.addEventListener('input', changed);
});

let timer;
function changed() {
  clearTimeout(timer);
  timer = setTimeout(async () => {
    const body = new FormData();
    body.set('csrf', csrf);
    body.set('social_html', document.getElementById('ed_social').innerHTML);
    if (form.fancy.checked) body.set('fancy', '1');
    const r = await fetch('/admin/preview', {method: 'POST', body});
    if (!r.ok) return;
    const data = await r.json();
    document.getElementById('preview').textContent = data.text;
    document.getElementById('count').textContent = data.length + ' characters. Longer text is shortened only for networks with small limits (X 280, Bluesky 300, Threads 500).';
  }, 300);
}
form.fancy.addEventListener('change', changed);
['thumb', 'social_image'].forEach(name => form[name].addEventListener('change', () => {
  const f = form[name].files[0], img = document.getElementById('p_' + name);
  if (f) { img.src = URL.createObjectURL(f); img.hidden = false; }
}));

// The host rejects uploads over about 4.5 MB, so shrink photos here before sending.
async function shrink(file) {
  try {
    const bmp = await createImageBitmap(file, {imageOrientation: 'from-image'});
    const scale = Math.min(1, 1600 / Math.max(bmp.width, bmp.height));
    const c = document.createElement('canvas');
    c.width = Math.round(bmp.width * scale);
    c.height = Math.round(bmp.height * scale);
    const ctx = c.getContext('2d');
    ctx.fillStyle = '#fff';
    ctx.fillRect(0, 0, c.width, c.height);
    ctx.drawImage(bmp, 0, 0, c.width, c.height);
    const blob = await new Promise(r => c.toBlob(r, 'image/jpeg', 0.85));
    return blob && blob.size < file.size ? blob : file;
  } catch (err) { return file; }
}

form.addEventListener('submit', async e => {
  e.preventDefault();
  const action = e.submitter ? e.submitter.value : 'save';
  form.content_html.value = document.getElementById('ed_content').innerHTML;
  form.social_html.value = document.getElementById('ed_social').innerHTML;
  const buttons = form.querySelectorAll('.submit button');
  const error = document.getElementById('error');
  buttons.forEach(b => b.disabled = true);
  error.hidden = true;
  try {
    const body = new FormData(form);
    body.set('action', action);
    let total = 0;
    for (const name of ['thumb', 'social_image']) {
      const f = form[name].files[0];
      if (f) { const small = await shrink(f); total += small.size; body.set(name, small, 'image.jpg'); }
    }
    if (total > 4 * 1024 * 1024) throw new Error('Images are too large. Use smaller pictures.');
    const r = await fetch(location.pathname, {method: 'POST', body});
    const data = await r.json().catch(() => ({error: 'Could not save (error ' + r.status + '). Reload the page and try again.'}));
    if (data.redirect) return location.assign(data.redirect);
    error.textContent = data.error;
  } catch (err) {
    error.textContent = err.message.startsWith('Images') ? err.message : 'Connection lost. Check "Queue & posts" before trying again.';
  }
  error.hidden = false;
  buttons.forEach(b => b.disabled = false);
});
changed();
