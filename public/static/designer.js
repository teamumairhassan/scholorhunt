// Admin > Designer: edit the words and the look, see the design live (drawn by the server), download or save it.
(function () {
  var D = JSON.parse(document.getElementById('dzdata').textContent);
  var csrf = document.getElementById('csrf').value;
  var S = {spec: D.spec, themes: D.themes, tpl: D.tpl, templates: D.templates, defaults: D.defaults, layout: 'thumb', svg: {}, extraBlob: null, extraUrl: ''};
  var $ = function (id) { return document.getElementById(id); };
  var LAYOUTS = ['thumb', 'social'];

  function api(url, body, form) {
    var opt = {method: 'POST', headers: {'X-CSRF': csrf}, credentials: 'same-origin'};
    if (form) opt.body = form; else { opt.headers['Content-Type'] = 'application/json'; opt.body = JSON.stringify(body || {}); }
    return fetch(url, opt);
  }
  function say(text, bad) { var m = $('msg'); m.textContent = text || ''; m.className = 'dz-msg' + (bad ? ' bad' : ''); }
  function json(r) { return r.json().catch(function () { return {error: 'The server did not answer. Try again.'}; }); }

  // ---- words
  var text = {title: 'f_title', intro: 'f_intro', deadline: 'f_deadline', url: 'f_url', company: 'f_company', location: 'f_location',
              salary: 'f_salary', job_type: 'f_job_type', country: 'f_country'};
  Object.keys(text).forEach(function (k) {
    $(text[k]).value = S.spec[k] || '';
    $(text[k]).addEventListener('input', function () { S.spec[k] = this.value; changed(); });
  });
  function kindUi() { $('jobFields').style.display = S.spec.kind === 'job' ? '' : 'none'; }
  $('f_kind').value = S.spec.kind === 'job' ? 'job' : '';
  $('f_kind').addEventListener('change', function () {
    S.spec.kind = this.value;
    if (this.value === 'job' && !S.spec.company && !S.spec.location) {  // first time: show an example to replace
      var ex = {company: 'Example Company', location: 'Riyadh, Saudi Arabia', salary: 'SAR 10,000 - 18,000 / month', job_type: 'Full-time', country: 'Saudi Arabia'};
      Object.keys(ex).forEach(function (k) { S.spec[k] = ex[k]; $(text[k]).value = ex[k]; });
    }
    kindUi(); changed();
  });
  kindUi();
  ['benefits', 'fields'].forEach(function (k) {
    $('f_' + k).value = (S.spec[k] || []).join('\n');
    $('f_' + k).addEventListener('input', function () { S.spec[k] = this.value.split('\n'); changed(); });
  });

  function rows(kind) {
    var box = $('rows_' + kind); box.innerHTML = '';
    (S.spec[kind] || []).forEach(function (item, i) {
      var row = document.createElement('div'); row.className = 'dz-row';
      [['label', 'Label'], ['value', 'Text']].forEach(function (f) {
        var inp = document.createElement('input'); inp.type = 'text'; inp.placeholder = f[1]; inp.maxLength = f[0] === 'label' ? 60 : 160;
        inp.value = item[f[0]] || ''; inp.addEventListener('input', function () { item[f[0]] = this.value; changed(); });
        row.appendChild(inp);
      });
      var del = document.createElement('button'); del.type = 'button'; del.className = 'mini'; del.textContent = '×'; del.title = 'Remove row';
      del.addEventListener('click', function () { S.spec[kind].splice(i, 1); rows(kind); changed(); });
      row.appendChild(del); box.appendChild(row);
    });
  }
  document.querySelectorAll('[data-add]').forEach(function (b) {
    b.addEventListener('click', function () { var k = b.dataset.add; (S.spec[k] = S.spec[k] || []).push({label: '', value: ''}); rows(k); changed(); });
  });
  rows('facts'); rows('key_details');

  // ---- picture
  function pic() {
    var box = $('picPreview'); box.hidden = !S.spec.image;
    if (S.spec.image) box.querySelector('img').src = '/media/' + S.spec.image;
  }
  function setPic(r) { if (r.error) return say(r.error, true); S.spec.image = r.image; S.spec.image_ar = r.image_ar; pic(); say(''); changed(); }
  $('flagBtn').addEventListener('click', function () {
    var c = $('flagCountry').value.trim(); if (!c) return say('Type a country name or its two-letter code.', true);
    say('Getting the flag…'); api('/admin/designer/flag', {country: c}).then(json).then(setPic);
  });
  $('picFile').addEventListener('change', function () {
    if (!this.files[0]) return; var f = new FormData(); f.append('file', this.files[0]);
    say('Uploading…'); api('/admin/designer/upload', null, f).then(json).then(setPic); this.value = '';
  });
  $('picClear').addEventListener('click', function () { S.spec.image = ''; pic(); changed(); });
  pic();

  // ---- look
  function look(layout) {
    var box = $('look_' + layout); box.innerHTML = '';
    D.fields[layout].forEach(function (f) {
      var key = f[0], kind = f[2], lab = document.createElement('label'), inp = document.createElement('input');
      if (kind === 'color') { inp.type = 'color'; inp.value = S.themes[layout][key]; lab.textContent = f[1]; lab.appendChild(inp); }
      else if (kind === 'range') {
        lab.className = 'dz-range'; inp.type = 'range'; inp.min = 0.6; inp.max = 1.4; inp.step = 0.05; inp.value = S.themes[layout][key];
        lab.textContent = f[1]; lab.appendChild(inp); lab.style.gridColumn = '1 / -1';
      } else { inp.type = 'checkbox'; inp.checked = !!S.themes[layout][key]; lab.className = 'check'; lab.style.gridColumn = '1 / -1'; lab.appendChild(inp); lab.appendChild(document.createTextNode(' ' + f[1])); }
      inp.addEventListener('input', function () {
        S.themes[layout][key] = kind === 'check' ? this.checked : kind === 'range' ? parseFloat(this.value) : this.value.toUpperCase(); changed();
      });
      box.appendChild(lab);
    });
  }
  function options(layout) {
    var sel = $('tpl_' + layout); sel.innerHTML = '';
    var o = new Option('Built-in look', 0); sel.appendChild(o);
    S.templates.filter(function (t) { return t.layout === layout; }).forEach(function (t) {
      sel.appendChild(new Option(t.name + (S.defaults[layout] === t.id ? '  (default)' : ''), t.id));
    });
    sel.value = String(S.tpl[layout] || 0); if (sel.value !== String(S.tpl[layout] || 0)) sel.value = 0;
  }
  LAYOUTS.forEach(function (l) {
    look(l); options(l);
    $('tpl_' + l).addEventListener('change', function () {
      var id = parseInt(this.value, 10) || 0, t = S.templates.filter(function (x) { return x.id === id; })[0];
      S.themes[l] = JSON.parse(JSON.stringify(t ? t.theme : D.builtin[l])); S.tpl[l] = id; look(l); changed();
    });
  });
  document.querySelectorAll('[data-save]').forEach(function (b) {
    b.addEventListener('click', function () {
      var l = b.dataset.save, name = prompt('Name for this look (an existing name is replaced):'); if (!name) return;
      api('/admin/designer/template', {layout: l, name: name, theme: S.themes[l]}).then(json).then(function (r) {
        if (r.error) return say(r.error, true);
        S.templates = r.templates; S.tpl[l] = r.id; options(l); say('Template saved.');
      });
    });
  });
  document.querySelectorAll('[data-default]').forEach(function (b) {
    b.addEventListener('click', function () {
      var l = b.dataset.default, id = S.tpl[l] || 0;
      api('/admin/designer/default', {layout: l, id: id}).then(json).then(function (r) {
        if (r.error) return say(r.error, true); S.defaults[l] = id; options(l);
        say(id ? 'This template is now used for every new post made by Gemini.' : 'The built-in look is now the default.');
      });
    });
  });
  document.querySelectorAll('[data-delete]').forEach(function (b) {
    b.addEventListener('click', function () {
      var l = b.dataset.delete, id = S.tpl[l] || 0; if (!id) return say('Choose a saved template first.', true);
      if (!confirm('Delete this template? Posts that already use the look keep it.')) return;
      api('/admin/designer/template/' + id + '/delete', {}).then(json).then(function (r) {
        if (r.error) return say(r.error, true);
        S.templates = S.templates.filter(function (t) { return t.id !== id; }); S.tpl[l] = 0; if (S.defaults[l] === id) S.defaults[l] = 0; options(l); say('Template deleted.');
      });
    });
  });

  // ---- live preview
  var timer = null, ticket = 0;
  function payload() {
    var spec = JSON.parse(JSON.stringify(S.spec));
    ['facts', 'key_details'].forEach(function (k) { spec[k] = (spec[k] || []).filter(function (r) { return r.label || r.value; }); });
    return {spec: spec, themes: S.themes};
  }
  function show() {
    var stage = $('stage');
    stage.dataset.layout = S.layout;
    if (S.layout === 'extra') {
      $('previewHint').innerHTML = '<b>Extra Accounts Design:</b> the approved v10 flyer for the extra Facebook and Instagram accounts. It uses the words on the left and does not change the website thumbnail or main social design.';
      stage.innerHTML = S.extraUrl ? '<img class="dz-extra" alt="Extra Accounts Design preview">' : '<p class="hint">Loading preview…</p>';
      if (S.extraUrl) stage.querySelector('img').src = S.extraUrl;
      return;
    }
    $('previewHint').innerHTML = '<b>Drag and drop:</b> click and drag any part of the preview (logo, flag, title, rows, deadline, headings) to move it. The move is saved with the look, so a saved template keeps your positions.';
    stage.innerHTML = S.svg[S.layout] || ''; drag();
  }
  // drag any part of the preview (logo, title, rows, flag ...) to move it; the move is kept in the look
  function drag() {
    var svg = $('stage').querySelector('svg'); if (!svg) return;
    svg.style.touchAction = 'none';
    svg.querySelectorAll('[data-g]').forEach(function (n) { n.style.cursor = 'move'; });
    svg.addEventListener('pointerdown', function (e) {
      var part = e.target.getAttribute && e.target.getAttribute('data-g'); if (!part) return;
      e.preventDefault(); svg.setPointerCapture(e.pointerId);
      var k = svg.viewBox.baseVal.width / svg.getBoundingClientRect().width, x0 = e.clientX, y0 = e.clientY, dx = 0, dy = 0;
      var nodes = svg.querySelectorAll('[data-g="' + part + '"]'), layout = S.layout;
      function move(ev) {
        dx = (ev.clientX - x0) * k; dy = (ev.clientY - y0) * k;
        nodes.forEach(function (n) { n.setAttribute('transform', 'translate(' + dx + ' ' + dy + ')'); });
      }
      function up() {
        svg.removeEventListener('pointermove', move); svg.removeEventListener('pointerup', up); svg.removeEventListener('pointercancel', up);
        if (!dx && !dy) return;
        var m = S.themes[layout].moves = S.themes[layout].moves || {}, old = m[part] || [0, 0];
        m[part] = [Math.round((old[0] + dx) * 10) / 10, Math.round((old[1] + dy) * 10) / 10]; changed();
      }
      svg.addEventListener('pointermove', move); svg.addEventListener('pointerup', up); svg.addEventListener('pointercancel', up);
    });
  }
  document.querySelectorAll('[data-reset]').forEach(function (b) {
    b.addEventListener('click', function () { S.themes[b.dataset.reset].moves = {}; changed(); say('Positions reset.'); });
  });
  function refresh() {
    var mine = ++ticket;
    if (S.layout === 'extra') {
      var body = payload(); if (D.post) body.post = D.post.id;
      api('/admin/designer/extra-preview', body).then(function (r) {
        if (!r.ok) return json(r).then(function (e) { if (mine === ticket) say(e.error || 'Could not make the Extra Accounts Design preview.', true); });
        return r.blob().then(function (blob) {
          if (mine !== ticket) return;
          if (S.extraUrl) URL.revokeObjectURL(S.extraUrl);
          S.extraBlob = blob; S.extraUrl = URL.createObjectURL(blob); say(''); show();
        });
      });
      return;
    }
    api('/admin/designer/preview', payload()).then(json).then(function (r) {
      if (mine !== ticket) return; if (r.error) return say(r.error, true);
      S.svg = r; show();
    });
  }
  function changed() { clearTimeout(timer); timer = setTimeout(refresh, 220); }
  document.querySelectorAll('[data-tab]').forEach(function (b) {
    b.addEventListener('click', function () {
      S.layout = b.dataset.tab; document.querySelectorAll('[data-tab]').forEach(function (x) { x.classList.toggle('on', x === b); }); show(); if (S.layout === 'extra') refresh();
    });
  });

  // ---- download / save to post
  $('dlBtn').addEventListener('click', function () {
    if (S.layout === 'extra') {
      if (!S.extraBlob) return say('Wait for the Extra Accounts Design preview first.', true);
      var extraName = ((S.spec.title || 'extra-accounts-design').toLowerCase().replace(/[^a-z0-9]+/g, '-').replace(/^-|-$/g, '').slice(0, 50) || 'extra-accounts-design') + '-extra.png';
      var extraLink = document.createElement('a'); extraLink.href = S.extraUrl; extraLink.download = extraName;
      document.body.appendChild(extraLink); extraLink.click(); extraLink.remove(); say('Downloaded ' + extraName); return;
    }
    var body = payload(); body.layout = S.layout; body.scale = $('hires').checked ? 2 : 1; say('Making the picture…');
    api('/admin/designer/render', body).then(function (r) {
      if (!r.ok) return json(r).then(function (e) { say(e.error || 'Could not make the picture.', true); });
      var name = (/filename="([^"]+)"/.exec(r.headers.get('Content-Disposition') || '') || [])[1] || 'design.png';
      return r.blob().then(function (blob) {
        var a = document.createElement('a'); a.href = URL.createObjectURL(blob); a.download = name; document.body.appendChild(a); a.click(); a.remove(); say('Downloaded ' + name);
      });
    });
  });
  var apply = $('applyBtn');
  if (apply) apply.addEventListener('click', function () {
    var body = payload(); body.post = D.post.id; body.tpl = S.tpl; say('Saving…');
    api('/admin/designer/apply', body).then(json).then(function (r) { say(r.error || r.message, !!r.error); });
  });
  refresh();
})();
