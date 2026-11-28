'use strict';

/* ==================================================================
   SIMRS medis-cloud - Frontend (vanilla JS, tanpa dependensi eksternal)
   Semua request lewat origin yang sama: /api/<layanan>/...
   ================================================================== */

/* ------------------------------------------------------------ helpers */
const $ = (sel, el = document) => el.querySelector(sel);
const esc = (s) => String(s ?? '').replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
const rp = (n) => 'Rp ' + Number(n || 0).toLocaleString('id-ID');
const todayStr = () => new Date(Date.now() - new Date().getTimezoneOffset() * 60000).toISOString().slice(0, 10);
const HARI = ['Minggu', 'Senin', 'Selasa', 'Rabu', 'Kamis', 'Jumat', 'Sabtu'];
const ROLE_LABELS = {
  resepsionis: 'Resepsionis',
  dokter: 'Dokter',
  apotek: 'Petugas Apotek',
  rawat_inap: 'Petugas Rawat Inap',
  kasir: 'Kasir',
};
let authMode = null;
let session = null;
const pendingWrites = new Map();

function nextDateForHari(hari) {
  const target = HARI.indexOf(hari);
  const d = new Date();
  for (let i = 0; i < 7; i++) {
    if (d.getDay() === target) break;
    d.setDate(d.getDate() + 1);
  }
  return new Date(d.getTime() - d.getTimezoneOffset() * 60000).toISOString().slice(0, 10);
}

const BADGE = {
  green: ['Tersedia', 'Lunas', 'On-Duty', 'Selesai', 'Diserahkan', 'Pulang', 'BPJS'],
  amber: ['Menunggu', 'Belum Lunas', 'Dibersihkan', 'Dirawat'],
  red: ['Terisi', 'Off-Duty', 'Dibatalkan'],
  dark: ['Diperiksa', 'Klaim BPJS', 'Umum'],
};
function badge(text) {
  let cls = 'b-dark';
  for (const [color, list] of Object.entries(BADGE)) {
    if (list.includes(text)) cls = { green: 'b-green', amber: 'b-amber', red: 'b-red', dark: 'b-dark' }[color];
  }
  return `<span class="badge ${cls}">${esc(text)}</span>`;
}

let toastTimer = null;
function toast(msg, type = 'ok') {
  const t = $('#toast');
  t.textContent = msg;
  t.className = 'toast show' + (type === 'error' ? ' error' : '');
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => { t.className = 'toast'; }, 3500);
}

/* ------------------------------------------------- badge Container ID */
const seenContainers = new Set();
const requestLog = [];

function updateApiBadge(id, url) {
  if (!id) return;
  seenContainers.add(id);
  requestLog.unshift({ time: new Date().toLocaleTimeString('id-ID'), url, id });
  if (requestLog.length > 15) requestLog.pop();
  const b = $('#badge-api');
  b.textContent = 'API: ' + id + (seenContainers.size > 1 ? '  (' + seenContainers.size + ' container)' : '');
  b.title = 'Container backend yang pernah melayani: ' + [...seenContainers].join(', ');
  b.classList.remove('pulse');
  void b.offsetWidth;
  b.classList.add('pulse');
}

async function loadFrontendBadge() {
  try {
    const res = await fetch('/', { method: 'HEAD', cache: 'no-store' });
    $('#badge-fe').textContent = 'Frontend: ' + (res.headers.get('X-Served-By') || 'tidak terbaca');
  } catch (e) {
    $('#badge-fe').textContent = 'Frontend: offline';
  }
}

/* ---------------------------------------------------------------- API */
async function api(method, url, body) {
  const opt = { method, headers: {}, cache: 'no-store', credentials: 'same-origin' };
  if (body !== undefined) {
    opt.headers['Content-Type'] = 'application/json';
    opt.body = JSON.stringify(body);
  }
  const activeSession = session;
  let signature;
  if (activeSession && !['GET', 'HEAD', 'OPTIONS'].includes(method) && url !== '/api/auth/login') {
    opt.headers['X-CSRF-Token'] = activeSession.csrf_token;
    if (!url.startsWith('/api/auth/')) {
      signature = method + ' ' + url + '\n' + (opt.body || '');
      if (!pendingWrites.has(signature)) {
        if (pendingWrites.size >= 20) pendingWrites.delete(pendingWrites.keys().next().value);
        pendingWrites.set(signature, crypto.randomUUID());
      }
      opt.headers['Idempotency-Key'] = pendingWrites.get(signature);
    }
  }
  const res = await fetch(url, opt);
  if (signature && res.status < 500) pendingWrites.delete(signature);
  if (res.status === 401 && activeSession && session === activeSession) {
    showLogin('Sesi berakhir. Masuk kembali untuk melanjutkan.');
  }
  updateApiBadge(res.headers.get('X-Served-By'), url);
  let data = null;
  try { data = await res.json(); } catch (e) { /* respons bukan JSON */ }
  if (res.ok && url === '/api/auth/me' && data === null && !res.headers.get('Content-Type')?.includes('text/html')) {
    throw new Error('Informasi sesi tidak valid');
  }
  if (!res.ok) {
    const err = new Error((data && data.error) || res.statusText || 'Permintaan gagal');
    err.status = res.status;
    err.data = data;
    throw err;
  }
  return data;
}

/* ------------------------------------------------------------- modal */
function closeModal() { $('#modal-root').innerHTML = ''; }

function openInfo(title, html, wide) {
  $('#modal-root').innerHTML = `
    <div class="modal-bg"><div class="modal ${wide ? 'wide' : ''}">
      <div class="modal-head"><h3>${esc(title)}</h3><button class="modal-x" data-close>&times;</button></div>
      <div class="modal-body">${html}</div>
      <div class="modal-foot"><button class="btn btn-outline" data-close>Tutup</button></div>
    </div></div>`;
  $('#modal-root').querySelectorAll('[data-close]').forEach((b) => b.addEventListener('click', closeModal));
}

async function resolveOptions(opts) {
  const list = typeof opts === 'function' ? await opts() : opts;
  return list.map((o) => (typeof o === 'object' ? o : { value: o, label: o }));
}

/* Form modal generik. fields: {k,label,type,required,options,numeric,default,fill,onChange,run,placeholder} */
async function openForm({ title, fields, values = {}, submitLabel = 'Simpan', onSubmit }) {
  const version = routeVersion;
  const optMap = {};
  for (const f of fields) {
    if (f.options) {
      try { optMap[f.k] = await resolveOptions(f.options); } catch (e) { optMap[f.k] = []; }
    }
  }
  if (version !== routeVersion) return;

  const itemRowHtml = (f) => `
    <div class="item-row">
      <select class="form-control" data-i="obat">${(optMap[f.k] || []).map((o) => `<option value="${esc(o.value)}">${esc(o.label)}</option>`).join('')}</select>
      <input class="form-control" data-i="jumlah" type="number" min="1" value="1">
      <input class="form-control" data-i="aturan" type="text" value="3x1 sesudah makan" placeholder="Aturan minum">
      <button type="button" class="btn btn-danger btn-sm" data-rm>&times;</button>
    </div>`;

  const fieldHtml = (f) => {
    const val = values[f.k] !== undefined ? values[f.k] : (typeof f.default === 'function' ? f.default() : (f.default ?? ''));
    const req = f.required ? ' required' : '';
    const ro = f.readonly ? ' readonly' : '';
    const id = 'field-' + f.k;
    const label = `<label${f.type === 'items' ? '' : ` for="${id}"`}>${esc(f.label)}${f.required ? ' <span class="req">*</span>' : ''}</label>`;
    let input = '';
    switch (f.type) {
      case 'select':
        input = `<select class="form-control" id="${id}" name="${f.k}"${req}><option value="">-- pilih --</option>` +
          (optMap[f.k] || []).map((o) => `<option value="${esc(o.value)}"${String(o.value) === String(val) ? ' selected' : ''}>${esc(o.label)}</option>`).join('') + '</select>';
        break;
      case 'textarea':
        input = `<textarea class="form-control" id="${id}" name="${f.k}"${req}${ro}>${esc(val)}</textarea>`;
        break;
      case 'note':
        return `<div class="field"><div class="note note-warn" id="note-${f.k}" style="display:none"></div></div>`;
      case 'button':
        return `<div class="field"><button type="button" class="btn btn-outline" data-run="${f.k}">${esc(f.label)}</button></div>`;
      case 'items':
        return `<div class="field">${label}<div data-items="${f.k}">${itemRowHtml(f)}</div>
          <button type="button" class="btn btn-outline btn-sm" data-add="${f.k}">+ Tambah obat</button></div>`;
      default:
        input = `<input class="form-control" id="${id}" name="${f.k}" type="${f.type || 'text'}" value="${esc(val)}" placeholder="${esc(f.placeholder || '')}"${req}${ro}${f.type === 'number' ? ' min="0"' : ''}>`;
    }
    return `<div class="field">${label}${input}</div>`;
  };

  $('#modal-root').innerHTML = `
    <div class="modal-bg"><form class="modal ${fields.some((f) => f.type === 'items') ? 'wide' : ''}" id="form-modal" novalidate>
      <div class="modal-head"><h3>${esc(title)}</h3><button type="button" class="modal-x" data-close>&times;</button></div>
      <div class="modal-body"><div class="form-error" id="form-error"></div>${fields.map(fieldHtml).join('')}</div>
      <div class="modal-foot">
        <button type="button" class="btn btn-outline" data-close>Batal</button>
        <button type="submit" class="btn" id="form-submit">${esc(submitLabel)}</button>
      </div>
    </form></div>`;

  const form = $('#form-modal');
  form.querySelectorAll('[data-close]').forEach((b) => b.addEventListener('click', closeModal));

  const showError = (msg) => { const e = $('#form-error', form); e.textContent = msg; e.style.display = msg ? 'block' : 'none'; };

  const patient = form.elements.pasien_id;
  const encounter = form.elements.encounter_id;
  if (patient && encounter) {
    const patientByEncounter = new Map(optMap.encounter_id.map((entry) => [String(entry.value), String(entry.row.pasien_id)]));
    function updateEncounters() {
      for (const option of encounter.options) {
        option.disabled = !!option.value && patientByEncounter.get(option.value) !== patient.value;
        option.hidden = option.disabled;
      }
      if (encounter.selectedOptions[0]?.disabled) encounter.value = '';
      encounter.disabled = !patient.value;
    }
    patient.addEventListener('change', updateEncounters);
    updateEncounters();
  }

  // select -> onChange
  for (const f of fields) {
    if (f.type === 'select' && f.onChange) {
      const el = form.elements[f.k];
      el.addEventListener('change', () => {
        const opt = (optMap[f.k] || []).find((o) => String(o.value) === String(el.value));
        f.onChange(opt ? opt.row : null, form);
      });
      if (el.value) {
        const opt = (optMap[f.k] || []).find((o) => String(o.value) === String(el.value));
        f.onChange(opt ? opt.row : null, form);
      }
    }
    if (f.type === 'button') {
      $(`[data-run="${f.k}"]`, form).addEventListener('click', async (ev) => {
        ev.target.disabled = true;
        try { await f.run(form); } catch (e) { showError(e.message); } finally { ev.target.disabled = false; }
      });
    }
    if (f.type === 'items') {
      const box = $(`[data-items="${f.k}"]`, form);
      $(`[data-add="${f.k}"]`, form).addEventListener('click', () => box.insertAdjacentHTML('beforeend', itemRowHtml(f)));
      box.addEventListener('click', (ev) => {
        if (ev.target.matches('[data-rm]') && box.children.length > 1) ev.target.closest('.item-row').remove();
      });
    }
  }

  form.addEventListener('submit', async (ev) => {
    ev.preventDefault();
    showError('');
    const data = {};
    for (const f of fields) {
      if (f.type === 'note' || f.type === 'button') continue;
      if (f.type === 'items') {
        data[f.k] = [...form.querySelectorAll(`[data-items="${f.k}"] .item-row`)].map((r) => ({
          obat_id: Number($('[data-i="obat"]', r).value),
          jumlah: Number($('[data-i="jumlah"]', r).value),
          aturan_minum: $('[data-i="aturan"]', r).value.trim(),
        }));
        continue;
      }
      let v = form.elements[f.k].value;
      if (f.required && String(v).trim() === '') { showError('Kolom "' + f.label + '" wajib diisi'); return; }
      if (f.type === 'number' || f.numeric) v = v === '' ? '' : Number(v);
      data[f.k] = v;
      if (f.fill && f.type === 'select') {
        const opt = (optMap[f.k] || []).find((o) => String(o.value) === String(v));
        for (const [key, fn] of Object.entries(f.fill)) data[key] = opt ? fn(opt.row) : '';
      }
    }
    const btn = $('#form-submit', form);
    btn.disabled = true;
    try {
      await onSubmit(data);
      closeModal();
    } catch (e) {
      if (e.message !== '__cancel__') showError(e.message);
      btn.disabled = false;
    }
  });
}

/* ------------------------------------------------------- sumber opsi */
const optPasien = async () => (await api('GET', '/api/pasien')).map((p) => ({ value: p.id, label: `${p.nama} (${p.nik})`, row: p }));
const optDokterId = async () => (await api('GET', '/api/dokter')).map((d) => ({ value: d.id, label: `${d.nama} - ${d.spesialisasi} (${d.status})`, row: d }));
const optDokterNama = async () => (await api('GET', '/api/dokter')).map((d) => ({ value: d.nama, label: d.nama, row: d }));
const optJadwal = async () => (await api('GET', '/api/jadwal')).map((j) => ({ value: j.id, label: `${j.hari} ${j.jam_mulai}-${j.jam_selesai} | ${j.dokter_nama} (${j.poliklinik})`, row: j }));
const optEncounter = async () => (await api('GET', '/api/jadwal/booking'))
  .filter((booking) => booking.status !== 'Dibatalkan')
  .map((booking) => ({ value: booking.id, label: `#${booking.id} · ${booking.tanggal} · ${booking.dokter_nama}`, row: booking }));
const optObat = async () => (await api('GET', '/api/apotek/obat')).map((o) => ({ value: o.id, label: `${o.nama} - ${o.bentuk} (stok ${o.stok})`, row: o }));
const optKamarKosong = async () => (await api('GET', '/api/rawat-inap/kamar?status=Tersedia')).map((k) => ({ value: k.id, label: `${k.kode} - ${k.kelas} (${rp(k.tarif_malam)}/malam)`, row: k }));
const encounterField = { k: 'encounter_id', label: 'Episode pelayanan', type: 'select', options: optEncounter, required: true, noEdit: true, uasOnly: true };

/* ----------------------------------------------------- CRUD generik */
function crudView(cfg) {
  const el = document.createElement('div');
  el.className = 'panel';
  let rows = [];
  let timer = null;
  let search = '';
  const filterState = {};
  (cfg.filters || []).forEach((f) => { filterState[f.param] = typeof f.default === 'function' ? f.default() : (f.default ?? ''); });

  const filterHtml = (cfg.filters || []).map((f) => {
    if (f.type === 'date') return `<input class="form-control" type="date" data-filter="${f.param}" value="${esc(filterState[f.param])}" title="${esc(f.label)}">`;
    return `<select class="form-control" data-filter="${f.param}" title="${esc(f.label)}">` +
      f.options.map((o) => `<option value="${esc(o)}"${o === filterState[f.param] ? ' selected' : ''}>${esc(o || f.label + ': semua')}</option>`).join('') + '</select>';
  }).join('');

  el.innerHTML = `
    <div class="panel-head">
      <h2>${esc(cfg.title)}</h2>
      <div class="toolbar">
        ${cfg.search ? '<input class="form-control" data-search type="search" placeholder="Cari...">' : ''}
        ${filterHtml}
        <button class="btn btn-outline" data-reload>Muat ulang</button>
        ${cfg.create ? `<button class="btn" data-create>+ ${esc(cfg.createLabel || 'Tambah ' + cfg.single)}</button>` : ''}
      </div>
    </div>
    <div class="table-wrap" data-table><p class="empty">Memuat data...</p></div>`;

  const tableBox = $('[data-table]', el);

  function renderTable() {
    const colSpan = cfg.columns.length + 1;
    const head = cfg.columns.map((c) => `<th>${esc(c.label)}</th>`).join('') + '<th>Aksi</th>';
    const body = rows.length ? rows.map((r, idx) => {
      const tds = cfg.columns.map((c) => `<td>${c.render ? c.render(r) : esc(r[c.k])}</td>`).join('');
      const acts = [];
      (cfg.actions || []).forEach((a, ai) => { if (!a.show || a.show(r)) acts.push(`<button class="btn btn-outline btn-sm" data-act="${ai}" data-idx="${idx}">${esc(typeof a.label === 'function' ? a.label(r) : a.label)}</button>`); });
      if (cfg.update) acts.push(`<button class="btn btn-outline btn-sm" data-edit data-idx="${idx}">Edit</button>`);
      if (cfg.remove) acts.push(`<button class="btn btn-danger btn-sm" data-del data-idx="${idx}">Hapus</button>`);
      return `<tr>${tds}<td class="actions">${acts.join('')}</td></tr>`;
    }).join('') : `<tr><td class="empty" colspan="${colSpan}">Belum ada data</td></tr>`;
    tableBox.innerHTML = `<table><thead><tr>${head}</tr></thead><tbody>${body}</tbody></table>`;
  }

  async function load() {
    const params = new URLSearchParams();
    if (search) params.set('q', search);
    Object.entries(filterState).forEach(([k, v]) => { if (v) params.set(k, v); });
    const qs = params.toString();
    try {
      rows = await api('GET', cfg.endpoint + (qs ? '?' + qs : ''));
      if (cfg.rowsOf) rows = cfg.rowsOf(rows);
      renderTable();
    } catch (e) {
      tableBox.innerHTML = `<p class="empty">Gagal memuat data: ${esc(e.message)}</p>`;
    }
  }

  const fields = cfg.fields.filter((f) => !f.uasOnly || authMode === 'uas');
  const editableFields = () => fields.filter((f) => !f.noEdit && !(authMode === 'uas' && f.immutableInUas));

  el.addEventListener('click', async (ev) => {
    const t = ev.target;
    if (t.matches('[data-reload]')) return load();
    if (t.matches('[data-create]')) {
      return openForm({
        title: 'Tambah ' + cfg.single,
        fields,
        onSubmit: async (data) => {
          if (typeof cfg.create === 'function') await cfg.create(data);
          else await api('POST', cfg.endpoint, data);
          toast(cfg.single + ' berhasil disimpan');
          load();
        },
      });
    }
    const idx = t.dataset ? t.dataset.idx : undefined;
    if (idx === undefined) return;
    const row = rows[Number(idx)];
    if (t.matches('[data-edit]')) {
      return openForm({
        title: 'Edit ' + cfg.single,
        fields: editableFields(),
        values: row,
        onSubmit: async (data) => {
          await api('PUT', cfg.endpoint + '/' + row.id, data);
          toast(cfg.single + ' berhasil diperbarui');
          load();
        },
      });
    }
    if (t.matches('[data-del]')) {
      if (!confirm('Hapus ' + cfg.single + ' ini?')) return;
      try {
        await api('DELETE', cfg.endpoint + '/' + row.id);
        toast(cfg.single + ' dihapus');
      } catch (e) { toast(e.message, 'error'); }
      return load();
    }
    if (t.matches('[data-act]')) {
      const action = cfg.actions[Number(t.dataset.act)];
      try { await action.run(row, load); } catch (e) { toast(e.message, 'error'); }
    }
  });

  el.addEventListener('input', (ev) => {
    if (ev.target.matches('[data-search]')) {
      search = ev.target.value.trim();
      clearTimeout(el._st);
      el._st = setTimeout(load, 300);
    }
  });
  el.addEventListener('change', (ev) => {
    if (ev.target.matches('[data-filter]')) {
      filterState[ev.target.dataset.filter] = ev.target.value;
      load();
    }
  });

  load();
  if (cfg.autoRefresh) timer = setInterval(load, cfg.autoRefresh);
  return { el, destroy: () => { if (timer) clearInterval(timer); } };
}

/* ------------------------------------------------ konfigurasi layanan */
const pasienCfg = {
  title: 'Registrasi Pasien', single: 'Pasien', endpoint: '/api/pasien', search: true, create: true, update: true, remove: true,
  columns: [
    { k: 'id', label: 'ID' }, { k: 'nik', label: 'NIK' }, { k: 'nama', label: 'Nama' }, { k: 'tgl_lahir', label: 'Tgl Lahir' },
    { k: 'jaminan', label: 'Jaminan', render: (r) => badge(r.jaminan) }, { k: 'alergi', label: 'Riwayat Alergi' },
  ],
  fields: [
    { k: 'nik', label: 'NIK (16 digit)', required: true, placeholder: '3201010101010001', immutableInUas: true },
    { k: 'nama', label: 'Nama lengkap', required: true },
    { k: 'tgl_lahir', label: 'Tanggal lahir', type: 'date', required: true },
    { k: 'jaminan', label: 'Jenis jaminan', type: 'select', options: ['BPJS', 'Umum'], required: true },
    { k: 'alergi', label: 'Riwayat alergi', placeholder: 'Contoh: Alergi Penisilin (isi - jika tidak ada)' },
  ],
};

const rmCfg = {
  title: 'Rekam Medis Elektronik (EMR)', single: 'Rekam Medis', endpoint: '/api/pasien/rekam-medis', create: true, update: true, remove: true,
  columns: [
    { k: 'tanggal', label: 'Tanggal' }, { k: 'pasien_nama', label: 'Pasien' }, { k: 'keluhan', label: 'Keluhan' },
    { k: 'tanda_vital', label: 'Tanda Vital' }, { k: 'diagnosis', label: 'Diagnosis' }, { k: 'tindakan', label: 'Tindakan' }, { k: 'dokter', label: 'Dokter' },
  ],
  fields: [
    { k: 'pasien_id', label: 'Pasien', type: 'select', options: optPasien, required: true, immutableInUas: true },
    encounterField,
    { k: 'tanggal', label: 'Tanggal', type: 'date', default: todayStr, required: true },
    { k: 'keluhan', label: 'Keluhan', type: 'textarea', required: true },
    { k: 'tanda_vital', label: 'Tanda vital', placeholder: 'TD 120/80, Suhu 37.0, Nadi 80' },
    { k: 'diagnosis', label: 'Diagnosis dokter' },
    { k: 'tindakan', label: 'Tindakan' },
    { k: 'dokter', label: 'Dokter pemeriksa', type: 'select', options: optDokterNama },
  ],
};

const dokterCfg = {
  title: 'Master Data Dokter & Tenaga Medis', single: 'Dokter', endpoint: '/api/dokter', search: true, create: true, update: true, remove: true,
  filters: [{ param: 'status', label: 'Status', type: 'select', options: ['', 'On-Duty', 'Off-Duty'] }],
  columns: [
    { k: 'str_no', label: 'NIP/STR' }, { k: 'nama', label: 'Nama Dokter' }, { k: 'spesialisasi', label: 'Spesialisasi' },
    { k: 'poliklinik', label: 'Poliklinik' }, { k: 'tarif', label: 'Tarif Konsultasi', render: (r) => rp(r.tarif) },
    { k: 'status', label: 'Status Praktik', render: (r) => badge(r.status) },
  ],
  fields: [
    { k: 'str_no', label: 'NIP / No. STR', required: true },
    { k: 'nama', label: 'Nama dokter', required: true },
    { k: 'spesialisasi', label: 'Spesialisasi', type: 'select', options: ['Anak', 'Jantung', 'Penyakit Dalam', 'Bedah', 'Umum'], required: true },
    { k: 'poliklinik', label: 'Poliklinik', placeholder: 'Kosongkan untuk otomatis (Poli <spesialisasi>)' },
    { k: 'tarif', label: 'Tarif konsultasi (Rp)', type: 'number', required: true },
    { k: 'status', label: 'Status praktik', type: 'select', options: ['On-Duty', 'Off-Duty'], default: 'On-Duty' },
  ],
  actions: [{
    label: (r) => (r.status === 'On-Duty' ? 'Set Off-Duty' : 'Set On-Duty'),
    run: async (r, reload) => { await api('PATCH', '/api/dokter/' + r.id + '/status', {}); toast('Status praktik diubah'); reload(); },
  }],
};

const jadwalCfg = {
  title: 'Jadwal Praktik Poliklinik', single: 'Jadwal', endpoint: '/api/jadwal', create: true, update: true, remove: true,
  columns: [
    { k: 'hari', label: 'Hari' }, { k: 'jam', label: 'Jam', render: (r) => esc(r.jam_mulai + ' - ' + r.jam_selesai) },
    { k: 'poliklinik', label: 'Poliklinik' }, { k: 'dokter_nama', label: 'Dokter' }, { k: 'kuota_harian', label: 'Kuota/Hari' },
  ],
  fields: [
    {
      k: 'dokter_id', label: 'Dokter', type: 'select', options: optDokterId, numeric: true, required: true,
      fill: { dokter_nama: (r) => r.nama, poliklinik: (r) => r.poliklinik },
    },
    { k: 'hari', label: 'Hari praktik', type: 'select', options: ['Senin', 'Selasa', 'Rabu', 'Kamis', 'Jumat', 'Sabtu', 'Minggu'], required: true },
    { k: 'jam_mulai', label: 'Jam mulai', type: 'time', default: '08:00', required: true },
    { k: 'jam_selesai', label: 'Jam selesai', type: 'time', default: '12:00', required: true },
    { k: 'kuota_harian', label: 'Kuota pasien per hari', type: 'number', default: 20, required: true },
  ],
};

async function setBookingStatus(row, status, reload) {
  await api('PATCH', '/api/jadwal/booking/' + row.id + '/status', { status });
  toast('Antrean ' + row.no_antrean + ' -> ' + status);
  reload();
}

const bookingCfg = {
  title: 'Booking Janji Temu & Antrean Poli (real-time)', single: 'Booking', endpoint: '/api/jadwal/booking', create: true, autoRefresh: 5000,
  createLabel: 'Booking Baru',
  filters: [
    { param: 'tanggal', label: 'Tanggal', type: 'date', default: todayStr },
    { param: 'status', label: 'Status', type: 'select', options: ['', 'Menunggu', 'Diperiksa', 'Selesai', 'Dibatalkan'] },
  ],
  columns: [
    { k: 'no_antrean', label: 'No', render: (r) => `<strong>${esc(r.no_antrean)}</strong>` }, { k: 'id', label: 'ID Episode' },
    { k: 'tanggal', label: 'Tanggal' },
    { k: 'poliklinik', label: 'Poliklinik' }, { k: 'dokter_nama', label: 'Dokter' }, { k: 'pasien_nama', label: 'Pasien' },
    { k: 'status', label: 'Status', render: (r) => badge(r.status) },
  ],
  fields: [
    {
      k: 'jadwal_id', label: 'Jadwal dokter', type: 'select', options: optJadwal, numeric: true, required: true,
      onChange: (row, form) => { if (row) form.elements.tanggal.value = nextDateForHari(row.hari); },
    },
    { k: 'pasien_id', label: 'Pasien', type: 'select', options: optPasien, required: true, fill: { pasien_nama: (r) => r.nama } },
    { k: 'tanggal', label: 'Tanggal kunjungan (harus sesuai hari jadwal)', type: 'date', default: todayStr, required: true },
  ],
  actions: [
    { label: 'Panggil', show: (r) => r.status === 'Menunggu', run: (r, rl) => setBookingStatus(r, 'Diperiksa', rl) },
    { label: 'Selesai', show: (r) => r.status === 'Diperiksa', run: (r, rl) => setBookingStatus(r, 'Selesai', rl) },
    { label: 'Batalkan', show: (r) => r.status === 'Menunggu', run: (r, rl) => setBookingStatus(r, 'Dibatalkan', rl) },
  ],
};

const obatCfg = {
  title: 'Katalog & Stok Obat', single: 'Obat', endpoint: '/api/apotek/obat', search: true, create: true, update: true, remove: true,
  filters: [{ param: 'bentuk', label: 'Bentuk', type: 'select', options: ['', 'Tablet', 'Kapsul', 'Sirup', 'Injeksi'] }],
  columns: [
    { k: 'kode', label: 'Kode' }, { k: 'nama', label: 'Nama Obat' }, { k: 'bentuk', label: 'Bentuk' }, { k: 'golongan', label: 'Golongan' },
    { k: 'stok', label: 'Stok', render: (r) => (r.stok < 50 ? `<span class="badge b-red">${esc(r.stok)} (menipis)</span>` : esc(r.stok)) },
    { k: 'harga', label: 'Harga', render: (r) => rp(r.harga) },
  ],
  fields: [
    { k: 'kode', label: 'Kode obat', required: true },
    { k: 'nama', label: 'Nama obat', required: true },
    { k: 'bentuk', label: 'Bentuk sediaan', type: 'select', options: ['Tablet', 'Kapsul', 'Sirup', 'Injeksi'], required: true },
    { k: 'golongan', label: 'Golongan / zat (dipakai validasi alergi)', placeholder: 'Contoh: Penisilin antibiotik' },
    { k: 'stok', label: 'Stok', type: 'number', required: true, default: 0 },
    { k: 'harga', label: 'Harga satuan (Rp)', type: 'number', required: true },
  ],
  actions: [{
    label: '+ Stok',
    run: async (r, reload) => {
      const n = prompt('Tambah stok untuk ' + r.nama + ' (angka negatif untuk mengurangi):', '50');
      if (n === null) return;
      await api('PATCH', '/api/apotek/obat/' + r.id + '/stok', { delta: Number(n) });
      toast('Stok diperbarui');
      reload();
    },
  }],
};

const resepCfg = {
  title: 'e-Resep Dokter', single: 'Resep', endpoint: '/api/apotek/resep', create: async (data) => {
    try {
      await api('POST', '/api/apotek/resep', data);
    } catch (e) {
      if (e.status === 409 && e.data && e.data.konflik) {
        const daftar = e.data.konflik.map((k) => '- ' + k.obat + ' (alergen: ' + k.alergen.join(', ') + ')').join('\n');
        if (!confirm('PERINGATAN ALERGI!\n\n' + daftar + '\n\nTetap buat resep dengan persetujuan dokter (override)?')) throw new Error('__cancel__');
        await api('POST', '/api/apotek/resep', { ...data, override: true });
      } else throw e;
    }
  },
  createLabel: 'Buat e-Resep', remove: false,
  filters: [{ param: 'status', label: 'Status', type: 'select', options: ['', 'Menunggu', 'Diserahkan', 'Dibatalkan'] }],
  columns: [
    { k: 'no_resep', label: 'No Resep' }, { k: 'tanggal', label: 'Tanggal' }, { k: 'pasien_nama', label: 'Pasien' }, { k: 'dokter_nama', label: 'Dokter' },
    {
      k: 'items', label: 'Obat & Aturan Minum',
      render: (r) => r.items.map((i) => `${esc(i.obat_nama)} x${esc(i.jumlah)} <span class="muted">(${esc(i.aturan_minum)})</span>`).join('<br>'),
    },
    { k: 'total', label: 'Total', render: (r) => rp(r.total) },
    { k: 'status', label: 'Status', render: (r) => badge(r.status) + (r.override_alergi ? ' <span class="badge b-red">override alergi</span>' : '') },
  ],
  fields: [
    {
      k: 'pasien_id', label: 'Pasien', type: 'select', options: optPasien, required: true,
      fill: { pasien_nama: (r) => r.nama, alergi_pasien: (r) => r.alergi },
      onChange: (row, form) => {
        const n = $('#note-info', form);
        if (row && row.alergi && row.alergi.trim() !== '-') { n.style.display = 'block'; n.textContent = 'Riwayat alergi pasien: ' + row.alergi; } else n.style.display = 'none';
      },
    },
    encounterField,
    { k: 'info', label: '', type: 'note' },
    { k: 'dokter_nama', label: 'Dokter peresep', type: 'select', options: optDokterNama, required: true },
    { k: 'items', label: 'Daftar obat', type: 'items', options: optObat },
  ],
  actions: [
    {
      label: 'Serahkan Obat', roles: ['apotek'], show: (r) => r.status === 'Menunggu',
      run: async (r, reload) => { await api('POST', '/api/apotek/resep/' + r.id + '/serahkan'); toast('Obat diserahkan, stok berkurang'); reload(); },
    },
    {
      label: 'Batalkan', show: (r) => r.status === 'Menunggu',
      run: async (r, reload) => { if (!confirm('Batalkan resep ' + r.no_resep + '?')) return; await api('DELETE', '/api/apotek/resep/' + r.id); toast('Resep dibatalkan'); reload(); },
    },
  ],
};

const kamarCfg = {
  title: 'Bangsal & Ketersediaan Bed', single: 'Kamar', endpoint: '/api/rawat-inap/kamar', create: true, update: true, remove: true,
  filters: [
    { param: 'kelas', label: 'Kelas', type: 'select', options: ['', 'IGD', 'ICU', 'VIP', 'Kelas 1', 'Kelas 2', 'Kelas 3'] },
    { param: 'status', label: 'Status', type: 'select', options: ['', 'Tersedia', 'Terisi', 'Dibersihkan'] },
  ],
  columns: [
    { k: 'kode', label: 'Kode Bed' }, { k: 'kelas', label: 'Kelas' }, { k: 'tarif_malam', label: 'Tarif / Malam', render: (r) => rp(r.tarif_malam) },
    { k: 'status', label: 'Status', render: (r) => badge(r.status) },
  ],
  fields: [
    { k: 'kode', label: 'Kode kamar / bed', required: true },
    { k: 'kelas', label: 'Kelas', type: 'select', options: ['IGD', 'ICU', 'VIP', 'Kelas 1', 'Kelas 2', 'Kelas 3'], required: true },
    { k: 'tarif_malam', label: 'Tarif per malam (Rp)', type: 'number', required: true },
    { k: 'status', label: 'Status', type: 'select', options: ['Tersedia', 'Terisi', 'Dibersihkan'], default: 'Tersedia' },
  ],
  actions: [{
    label: 'Selesai Dibersihkan', show: (r) => r.status === 'Dibersihkan',
    run: async (r, reload) => { await api('PATCH', '/api/rawat-inap/kamar/' + r.id + '/status', { status: 'Tersedia' }); toast('Kamar tersedia kembali'); reload(); },
  }],
};

const admisiCfg = {
  title: 'Admisi & Pemulangan Pasien Rawat Inap', single: 'Admisi', endpoint: '/api/rawat-inap/admisi', create: true, createLabel: 'Admisi (Check-In)',
  filters: [{ param: 'status', label: 'Status', type: 'select', options: ['', 'Dirawat', 'Pulang'] }],
  columns: [
    { k: 'no_admisi', label: 'No Admisi' }, { k: 'pasien_nama', label: 'Pasien' }, { k: 'kamar_kode', label: 'Kamar', render: (r) => esc(r.kamar_kode + ' (' + r.kelas + ')') },
    { k: 'dokter_nama', label: 'DPJP' }, { k: 'diagnosis', label: 'Diagnosis' }, { k: 'tgl_masuk', label: 'Masuk', render: (r) => esc((r.tgl_masuk || '').replace('T', ' ').slice(0, 16)) },
    { k: 'lama_hari', label: 'Lama (hari)' }, { k: 'total_biaya', label: 'Biaya', render: (r) => rp(r.total_biaya) },
    { k: 'status', label: 'Status', render: (r) => badge(r.status) },
  ],
  fields: [
    { k: 'kamar_id', label: 'Kamar / bed tersedia', type: 'select', options: optKamarKosong, numeric: true, required: true },
    { k: 'pasien_id', label: 'Pasien', type: 'select', options: optPasien, required: true, fill: { pasien_nama: (r) => r.nama } },
    encounterField,
    { k: 'dokter_nama', label: 'Dokter penanggung jawab', type: 'select', options: optDokterNama },
    { k: 'diagnosis', label: 'Diagnosis awal' },
  ],
  actions: [
    {
      label: 'Catat Visite', show: (r) => r.status === 'Dirawat',
      run: async (r, reload) => openForm({
        title: 'Catatan Visite - ' + r.pasien_nama,
        fields: [
          { k: 'dokter', label: 'Dokter', type: 'select', options: optDokterNama, required: true },
          { k: 'catatan', label: 'Catatan visite', type: 'textarea', required: true },
        ],
        onSubmit: async (d) => { await api('POST', '/api/rawat-inap/admisi/' + r.id + '/visite', d); toast('Visite dicatat'); reload(); },
      }),
    },
    {
      label: 'Riwayat Visite',
      run: async (r) => {
        const v = await api('GET', '/api/rawat-inap/admisi/' + r.id + '/visite');
        openInfo('Riwayat Visite - ' + r.pasien_nama, v.length
          ? '<ul class="timeline">' + v.map((x) => `<li><strong>${esc(x.dokter)}</strong> <span class="muted">${esc(x.waktu.replace('T', ' '))}</span><br>${esc(x.catatan)}</li>`).join('') + '</ul>'
          : '<p class="empty">Belum ada catatan visite</p>');
      },
    },
    {
      label: 'Check-Out', roles: ['rawat_inap'], show: (r) => r.status === 'Dirawat',
      run: async (r, reload) => openForm({
        title: 'Pemulangan (Check-Out) - ' + r.pasien_nama,
        submitLabel: 'Pulangkan Pasien',
        fields: [{ k: 'catatan_pulang', label: 'Catatan pulang / saran kontrol', type: 'textarea' }],
        onSubmit: async (d) => { await api('POST', '/api/rawat-inap/admisi/' + r.id + '/checkout', d); toast('Pasien dipulangkan, bed masuk status Dibersihkan'); reload(); },
      }),
    },
  ],
};

const tagihanCfg = {
  title: 'Kasir & Tagihan Pasien', single: 'Tagihan', endpoint: '/api/billing/tagihan', create: true, update: true, remove: true, createLabel: 'Buat Tagihan',
  filters: [{ param: 'status', label: 'Status', type: 'select', options: ['', 'Belum Lunas', 'Lunas', 'Klaim BPJS'] }],
  columns: [
    { k: 'no_invoice', label: 'Invoice' }, { k: 'pasien_nama', label: 'Pasien' }, { k: 'jaminan', label: 'Jaminan', render: (r) => badge(r.jaminan) },
    { k: 'biaya_konsultasi', label: 'Konsultasi', render: (r) => rp(r.biaya_konsultasi) }, { k: 'biaya_obat', label: 'Obat', render: (r) => rp(r.biaya_obat) },
    { k: 'biaya_rawat', label: 'Rawat Inap', render: (r) => rp(r.biaya_rawat) }, { k: 'biaya_lain', label: 'Lain-lain', render: (r) => rp(r.biaya_lain) },
    { k: 'total', label: 'Total', render: (r) => `<strong>${rp(r.total)}</strong>` },
    { k: 'status', label: 'Status', render: (r) => badge(r.status) },
  ],
  fields: [
    {
      k: 'pasien_id', label: 'Pasien', type: 'select', options: optPasien, required: true, noEdit: true,
      fill: { pasien_nama: (r) => r.nama, jaminan: (r) => r.jaminan },
    },
    encounterField,
    { k: 'dokter_id', label: 'Dokter konsultasi (untuk rekap otomatis)', type: 'select', options: optDokterId, numeric: true, noEdit: true },
    {
      k: 'rekap', label: 'Rekap Otomatis dari Dokter, Apotek & Rawat Inap', type: 'button', noEdit: true,
      run: async (form) => {
        const pid = form.elements.pasien_id.value;
        if (!pid) throw new Error('Pilih pasien terlebih dahulu');
        const query = new URLSearchParams({ pasien_id: pid });
        const episode = form.elements.encounter_id?.value;
        if (authMode === 'uas' && !episode) throw new Error('Pilih episode pelayanan terlebih dahulu');
        if (episode) query.set('encounter_id', episode);
        const doctor = form.elements.dokter_id.value;
        if (doctor) query.set('dokter_id', doctor);
        const r = await api('GET', '/api/billing/rekap?' + query);
        if (r.peringatan?.length) throw new Error(r.peringatan.join(' | '));
        form.elements.biaya_konsultasi.value = r.biaya_konsultasi;
        form.elements.biaya_obat.value = r.biaya_obat;
        form.elements.biaya_rawat.value = r.biaya_rawat;
        toast('Rekap terisi: total ' + rp(r.total));
      },
    },
    { k: 'biaya_konsultasi', label: 'Biaya konsultasi dokter (Rp)', type: 'number', default: 0 },
    { k: 'biaya_obat', label: 'Biaya obat apotek (Rp)', type: 'number', default: 0 },
    { k: 'biaya_rawat', label: 'Biaya rawat inap (Rp)', type: 'number', default: 0 },
    { k: 'biaya_lain', label: 'Biaya lain-lain (Rp)', type: 'number', default: 0 },
    { k: 'catatan', label: 'Catatan' },
  ],
  actions: [{
    label: 'Bayar / Lunasi', show: (r) => r.status !== 'Lunas',
    run: async (r, reload) => openForm({
      title: 'Pembayaran ' + r.no_invoice + ' - ' + rp(r.total),
      submitLabel: 'Konfirmasi Lunas',
      fields: [{ k: 'metode', label: 'Metode pembayaran', type: 'select', options: ['Tunai', 'Transfer', 'QRIS', 'Kartu Debit', 'Klaim BPJS Cair'], default: 'Tunai', required: true }],
      onSubmit: async (d) => { await api('POST', '/api/billing/tagihan/' + r.id + '/bayar', d); toast('Tagihan lunas'); reload(); },
    }),
  }],
};

/* ------------------------------------------------------------ halaman */
let current = null;
let routeVersion = 0;

function tabbedPage(tabs) {
  const wrap = document.createElement('div');
  wrap.innerHTML = '<div class="tabs"></div><div data-body></div>';
  const bar = $('.tabs', wrap);
  const body = $('[data-body]', wrap);
  let active = null;
  tabs.forEach((t, i) => {
    const b = document.createElement('button');
    b.textContent = t.label;
    b.addEventListener('click', () => show(i));
    bar.appendChild(b);
  });
  function show(i) {
    if (active) active.destroy();
    [...bar.children].forEach((c, ci) => c.classList.toggle('active', ci === i));
    active = crudView(tabs[i].cfg);
    body.innerHTML = '';
    body.appendChild(active.el);
  }
  show(0);
  return { el: wrap, destroy: () => active && active.destroy() };
}

async function dashboardView() {
  const el = document.createElement('div');
  el.innerHTML = `
    <div class="note"><strong>Bukti persistensi:</strong> seluruh data di dashboard ini tersimpan di Docker Named Volume.
      Hapus container backend (<span class="mono">docker rm -f</span>), jalankan ulang dengan volume yang sama, lalu refresh halaman ini: data tetap ada.
      Perhatikan badge <strong>Container ID</strong> di kanan atas yang berubah setelah container baru dibuat.</div>
    <div class="stats" id="stats"></div>
    <div class="panel"><div class="panel-head"><h2>Antrean Poliklinik Hari Ini</h2><button class="btn btn-outline" id="dash-reload">Muat ulang</button></div>
      <div class="table-wrap" id="dash-antrean"><p class="empty">Memuat...</p></div></div>`;

  async function load() {
    const safe = (p) => p.catch(() => null);
    const [pasien, dokter, antrean, kamar, resep, tagihan] = await Promise.all([
      safe(api('GET', '/api/pasien')), safe(api('GET', '/api/dokter')),
      safe(api('GET', '/api/jadwal/antrean?tanggal=' + todayStr())), safe(api('GET', '/api/rawat-inap/kamar')),
      safe(api('GET', '/api/apotek/resep?status=Menunggu')), safe(api('GET', '/api/billing/tagihan')),
    ]);
    const card = (label, value, sub) => `<div class="stat"><div class="label">${label}</div><div class="value">${value}</div><div class="sub">${sub}</div></div>`;
    const n = (x) => (x === null ? '-' : x);
    const duty = dokter ? dokter.filter((d) => d.status === 'On-Duty').length : null;
    const kosong = kamar ? kamar.filter((k) => k.status === 'Tersedia').length : null;
    const terisi = kamar ? kamar.filter((k) => k.status === 'Terisi').length : null;
    const belum = tagihan ? tagihan.filter((t) => t.status === 'Belum Lunas') : null;
    $('#stats', el).innerHTML =
      card('Total Pasien', n(pasien && pasien.length), 'terdaftar di service-pasien') +
      card('Dokter On-Duty', n(duty), 'dari ' + n(dokter && dokter.length) + ' dokter') +
      card('Antrean Hari Ini', n(antrean && antrean.items.length), antrean ? `${antrean.ringkasan.Menunggu} menunggu, ${antrean.ringkasan.Diperiksa} diperiksa, ${antrean.ringkasan.Selesai} selesai` : '-') +
      card('Bed Tersedia', n(kosong), n(terisi) + ' terisi dari ' + n(kamar && kamar.length) + ' bed') +
      card('Resep Menunggu', n(resep && resep.length), 'belum diserahkan apotek') +
      card('Tagihan Belum Lunas', n(belum && belum.length), belum ? rp(belum.reduce((s, t) => s + t.total, 0)) : '-');

    const box = $('#dash-antrean', el);
    if (!antrean || !antrean.items.length) { box.innerHTML = '<p class="empty">Belum ada antrean hari ini</p>'; return; }
    box.innerHTML = '<table><thead><tr><th>No</th><th>Poliklinik</th><th>Dokter</th><th>Pasien</th><th>Status</th></tr></thead><tbody>' +
      antrean.items.map((r) => `<tr><td><strong>${esc(r.no_antrean)}</strong></td><td>${esc(r.poliklinik)}</td><td>${esc(r.dokter_nama)}</td><td>${esc(r.pasien_nama)}</td><td>${badge(r.status)}</td></tr>`).join('') + '</tbody></table>';
  }
  $('#dash-reload', el).addEventListener('click', load);
  load();
  const timer = setInterval(load, 8000);
  return { el, destroy: () => clearInterval(timer) };
}

const SERVICES = [
  ['pasien', 'service-pasien :5001'], ['dokter', 'service-dokter :5002'], ['jadwal', 'service-jadwal :5003'],
  ['apotek', 'service-apotek :5004'], ['rawat-inap', 'service-rawat-inap :5005'], ['billing', 'service-billing :5006'],
];

async function infraView() {
  const el = document.createElement('div');
  el.innerHTML = `
    <div class="note"><strong>Cara membuktikan Disaster Recovery:</strong> catat kolom <em>Container ID</em> dan <em>Data dibuat</em> di bawah.
      Hapus container sebuah service (<span class="mono">docker rm -f service-pasien</span>), jalankan ulang dengan volume yang sama, lalu tekan Muat ulang:
      <em>Container ID</em> berganti sedangkan <em>Data dibuat</em> dan jumlah baris tetap sama.</div>
    <div class="panel"><div class="panel-head"><h2>Status Container & Volume per Layanan</h2><button class="btn btn-outline" id="infra-reload">Muat ulang</button></div>
      <div class="table-wrap" id="infra-table"><p class="empty">Memuat...</p></div></div>
    <div class="panel"><div class="panel-head"><h2>Uji Load Balancing (Elasticity)</h2>
      <div class="toolbar"><select class="form-control" id="ping-svc">${SERVICES.map((s) => `<option value="${s[0]}">${s[0]}</option>`).join('')}</select>
      <input class="form-control" id="ping-n" type="number" min="1" max="200" value="20" style="width:90px">
      <button class="btn" id="ping-go">Kirim request</button></div></div>
      <p class="muted">Mengirim N request ke <span class="mono">/api/&lt;layanan&gt;/health</span>. Setelah <span class="mono">--scale</span> (Bab 3), beban terbagi ke beberapa Container ID.</p>
      <div class="ping-result" id="ping-result"></div></div>
    <div class="panel"><div class="panel-head"><h2>Log Request Terakhir</h2></div><div class="table-wrap" id="req-log"></div></div>`;

  async function loadInfo() {
    const box = $('#infra-table', el);
    const results = await Promise.all(SERVICES.map(async ([key, label]) => {
      try { return { key, label, d: await api('GET', '/api/' + key + '/info') }; } catch (e) { return { key, label, err: e.message }; }
    }));
    box.innerHTML = '<table><thead><tr><th>Layanan</th><th>Status</th><th>Container ID</th><th>Container mulai</th><th>Data dibuat</th><th>Database PostgreSQL</th><th>Isi tabel</th></tr></thead><tbody>' +
      results.map((r) => {
        if (r.err) return `<tr><td>${esc(r.label)}</td><td><span class="badge b-red">DOWN</span></td><td colspan="5" class="muted">${esc(r.err)}</td></tr>`;
        const d = r.d;
        const counts = Object.entries(d.counts).map(([k, v]) => `${esc(k)}: <strong>${v}</strong>`).join('<br>');
        return `<tr><td>${esc(r.label)}</td><td><span class="badge b-green">UP</span></td><td class="mono">${esc(d.container)}</td>
          <td class="mono">${esc(d.started_at.replace('T', ' '))}</td><td class="mono">${esc((d.data_created_at || '-').replace('T', ' '))}</td>
          <td class="mono">${esc(d.database)}</td><td>${counts}</td></tr>`;
      }).join('') + '</tbody></table>';
    renderLog();
  }

  function renderLog() {
    $('#req-log', el).innerHTML = requestLog.length
      ? '<table><thead><tr><th>Waktu</th><th>Endpoint</th><th>Dilayani container</th></tr></thead><tbody>' +
        requestLog.map((r) => `<tr><td>${esc(r.time)}</td><td class="mono">${esc(r.url)}</td><td class="mono">${esc(r.id)}</td></tr>`).join('') + '</tbody></table>'
      : '<p class="empty">Belum ada request</p>';
  }

  async function ping() {
    const svc = $('#ping-svc', el).value;
    const n = Math.max(1, Math.min(200, Number($('#ping-n', el).value) || 20));
    const counts = {};
    $('#ping-go', el).disabled = true;
    for (let i = 0; i < n; i++) {
      try {
        const res = await fetch('/api/' + svc + '/health', { cache: 'no-store' });
        const id = res.headers.get('X-Served-By') || '?';
        counts[id] = (counts[id] || 0) + 1;
        updateApiBadge(id, '/api/' + svc + '/health');
      } catch (e) { counts.error = (counts.error || 0) + 1; }
    }
    $('#ping-go', el).disabled = false;
    $('#ping-result', el).innerHTML = Object.entries(counts).map(([id, c]) =>
      `<div class="ping-box"><div class="id">${esc(id)}</div>${c} request (${Math.round((c / n) * 100)}%)<div class="bar" style="width:${Math.round((c / n) * 100)}%"></div></div>`).join('');
    renderLog();
  }

  $('#infra-reload', el).addEventListener('click', loadInfo);
  $('#ping-go', el).addEventListener('click', ping);
  loadInfo();
  return { el, destroy: () => {} };
}

function roleConfig(cfg, editRoles) {
  if (!session) return cfg;
  const canEdit = editRoles.includes(session.role);
  return {
    ...cfg,
    create: canEdit && cfg.create,
    update: canEdit && cfg.update,
    remove: canEdit && cfg.remove,
    actions: cfg.actions?.filter((action) => !action.roles || action.roles.includes(session.role)),
  };
}

const PAGES = [
  { id: 'dashboard', label: 'Dashboard', roles: [], build: dashboardView },
  {
    id: 'pasien', label: 'Pasien & EMR', roles: ['resepsionis', 'dokter'],
    build: () => tabbedPage([
      {
        label: 'Registrasi Pasien',
        cfg: roleConfig(authMode === 'uas' ? { ...pasienCfg, remove: false } : pasienCfg, ['resepsionis']),
      },
      ...(!session || session.role === 'dokter' ? [{ label: 'Rekam Medis', cfg: rmCfg }] : []),
    ]),
  },
  { id: 'dokter', label: 'Dokter', roles: ['dokter'], build: () => tabbedPage([{ label: 'Data Dokter', cfg: dokterCfg }]) },
  {
    id: 'jadwal', label: 'Jadwal & Antrean', roles: ['resepsionis', 'dokter'],
    build: () => tabbedPage([
      { label: 'Booking & Antrean', cfg: roleConfig(bookingCfg, ['resepsionis']) },
      { label: 'Jadwal Praktik', cfg: roleConfig(jadwalCfg, ['resepsionis']) },
    ]),
  },
  {
    id: 'apotek', label: 'Apotek', roles: ['dokter', 'apotek'],
    build: () => tabbedPage([
      { label: 'e-Resep', cfg: roleConfig(resepCfg, ['dokter']) },
      { label: 'Katalog Obat', cfg: roleConfig(obatCfg, ['apotek']) },
    ]),
  },
  {
    id: 'rawat-inap', label: 'Rawat Inap', roles: ['dokter', 'rawat_inap'],
    build: () => tabbedPage([
      { label: 'Admisi & Pemulangan', cfg: roleConfig(admisiCfg, ['rawat_inap']) },
      { label: 'Bangsal & Bed', cfg: roleConfig(kamarCfg, ['rawat_inap']) },
    ]),
  },
  {
    id: 'billing', label: 'Billing & Kasir', roles: ['kasir'],
    build: () => tabbedPage([
      { label: 'Tagihan', cfg: authMode === 'uas' ? { ...tagihanCfg, update: false, remove: false } : tagihanCfg },
    ]),
  },
  { id: 'infra', label: 'Infrastruktur & DR', roles: Object.keys(ROLE_LABELS), build: infraView },
];

function availablePages() {
  if (authMode === 'legacy') return PAGES;
  if (!session) return [];
  return PAGES.filter((page) => page.roles.includes(session.role));
}

function buildNav() {
  $('#nav').innerHTML = availablePages().map((p) => `<a href="#/${p.id}" data-page="${p.id}">${esc(p.label)}</a>`).join('');
}

function clearPage() {
  routeVersion += 1;
  closeModal();
  if (current) current.destroy();
  current = null;
  $('#view').replaceChildren();
}

async function route() {
  const pages = availablePages();
  if (!pages.length) return;
  const id = location.hash.replace('#/', '');
  const page = pages.find((p) => p.id === id) || pages[0];
  if (id !== page.id && authMode === 'uas') history.replaceState(null, '', '#/' + page.id);
  document.querySelectorAll('#nav a').forEach((link) => {
    const active = link.dataset.page === page.id;
    link.classList.toggle('active', active);
    if (active) link.setAttribute('aria-current', 'page');
    else link.removeAttribute('aria-current');
  });
  $('#page-title').textContent = page.label;
  clearPage();
  const version = routeVersion;
  const next = await page.build();
  if (version !== routeVersion) {
    next.destroy();
    return;
  }
  current = next;
  $('#view').appendChild(current.el);
}

function setSessionGate(message, { login = false, retry = false } = {}) {
  clearPage();
  session = null;
  pendingWrites.clear();
  $('#dashboard-app').hidden = true;
  $('#session-gate').hidden = false;
  $('#session-status').hidden = !message;
  $('#session-status').textContent = message;
  $('#login-form').hidden = !login;
  $('#session-retry').hidden = !retry;
  if (login) $('#login-username').focus();
  if (retry) $('#session-retry button').focus();
}

function showLogin(message = '') {
  setSessionGate(message, { login: true });
}

function showApplication(account) {
  if (authMode === 'uas' && (!account || !Object.hasOwn(ROLE_LABELS, account.role) || !account.username || !account.csrf_token)) {
    throw new Error('Informasi akun tidak valid');
  }
  session = account;
  $('#session-gate').hidden = true;
  $('#dashboard-app').hidden = false;
  $('#session-account').hidden = !account;
  $('#account-label').textContent = account ? account.username + ' · ' + ROLE_LABELS[account.role] : '';
  buildNav();
  loadFrontendBadge();
  route();
}

async function checkSession() {
  setSessionGate('Memeriksa sesi…');
  try {
    const account = await api('GET', '/api/auth/me');
    // The legacy gateway returns the frontend HTML for routes it does not expose.
    authMode = account === null ? 'legacy' : 'uas';
    showApplication(account);
  } catch (err) {
    if (err.status === 404) {
      authMode = 'legacy';
      showApplication(null);
    } else if (err.status === 401) {
      authMode = 'uas';
      showLogin();
    } else {
      setSessionGate('Pemeriksaan sesi gagal. Coba lagi dalam beberapa saat.', { retry: true });
    }
  }
}

async function logIn(event) {
  event.preventDefault();
  const form = event.currentTarget;
  const error = $('#login-error');
  const button = $('button[type="submit"]', form);
  error.textContent = '';
  error.style.display = 'none';
  button.disabled = true;
  button.textContent = 'Memproses…';
  try {
    const account = await api('POST', '/api/auth/login', {
      username: form.elements.username.value.trim(),
      password: form.elements.password.value,
    });
    authMode = 'uas';
    showApplication(account);
    form.reset();
    $('#page-title').focus();
  } catch (err) {
    error.textContent = err.status ? err.message : 'Gagal menghubungi layanan masuk. Coba lagi.';
    error.style.display = 'block';
  } finally {
    button.textContent = 'Masuk';
    button.disabled = false;
  }
}

async function logOut(event) {
  const button = event.currentTarget;
  button.disabled = true;
  try {
    await api('POST', '/api/auth/logout');
    showLogin('Anda sudah keluar.');
  } catch (err) {
    if (err.status !== 401) toast(err.message, 'error');
  } finally {
    button.disabled = false;
  }
}

document.addEventListener('keydown', (e) => { if (e.key === 'Escape') closeModal(); });
window.addEventListener('hashchange', route);
$('#login-form').addEventListener('submit', logIn);
$('#logout').addEventListener('click', logOut);
$('#session-retry button').addEventListener('click', checkSession);
checkSession();
