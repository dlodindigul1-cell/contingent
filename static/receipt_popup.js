/* வங்கித் தொகை சரிபார்ப்புக்குப் பின் ரசீது வாரியாக இனம் பதிவு செய்யும் பாப்-அப் */
const RC_HEADS = [['deposit','உறுப்பினர் காப்புத் தொகை'],['subscription','ஆண்டுச் சந்தா'],['lateFee','காலக் கடப்புக் கட்டணம்'],
  ['bookFine','நூல் விலைப் பிடித்தம்'],['oldPaperSale','பழைய பத்திரிக்கை விற்பனை'],['oldBookSale','பழைய நூல்கள் விற்பனை'],
  ['patron','புரவலர்'],['chiefPatron','பெரும்புரவலர்'],['donor','கொடையாளர்'],['otherIncome','இதர வரவுகள்']];
let rcList = [], rcDraft = {}, rcInfo = null, rcLib = '', rcDate = '', rcStep = null;

const rcEl = id => document.getElementById(id);
const rcSum = o => Object.values(o).reduce((a, b) => a + b, 0);
const rcAllotted = () => rcList.reduce((a, r) => a + rcSum(r.heads), 0);
const rcLeft = () => Math.round((bankAmount - rcAllotted()) * 100) / 100;
const rcName = k => RC_HEADS.find(h => h[0] === k)[1];
const rcDmy = d => d.split('-').reverse().join('-');
const rcText = r => Object.entries(r.heads).map(([k, v]) => rcName(k) + ' ₹' + v).join(' + ');
const rcLabel = r => (r.series === 'L' ? 'கா.க. ' : '') + r.no;

/* சேவையகத்தின் next_no-வுக்கு இணையானது: null = புதிய புத்தகத்தின் தொடக்க எண் தேவை */
function rcNext(series) {
  const used = new Set();
  ((rcInfo && rcInfo.receipts) || []).filter(r => r.series === series)
    .forEach(r => { for (let n = r.first_no; n <= r.last_no; n++) used.add(n); });
  rcList.filter(r => r.series === series).forEach(r => used.add(r.no));
  const books = [...new Set([...used].map(n => Math.floor((n - 1) / 100)))].sort((a, b) => a - b);
  for (const b of books) {
    const low = Math.min(...[...used].filter(n => Math.floor((n - 1) / 100) === b));
    for (let n = low; n <= (b + 1) * 100; n++) if (!used.has(n)) return n;
  }
  return null;
}

function rcTaken(series, no) {
  return rcInfo.receipts.some(r => r.series === series && r.first_no <= no && no <= r.last_no) ||
    rcList.some(r => r.series === series && r.no === no);
}

/* உலாவியின் பாப்-அப்புக்குப் பதில் தனி அட்டை */
function rcCard(body, ok, cancel) {
  if (rcEl('rcCard')) rcEl('rcCard').remove();
  const box = document.createElement('div'); box.id = 'rcCard';
  box.style.cssText = 'position:fixed;inset:0;z-index:100001;background:rgba(15,23,42,.6);display:flex;align-items:center;justify-content:center;padding:16px;';
  const btn = (id, t, color) => '<button type="button" id="' + id + '" style="flex:1;margin:0;padding:12px;border:0;border-radius:8px;color:#fff;font-weight:700;background:' + color + '">' + t + '</button>';
  box.innerHTML = '<div role="dialog" aria-modal="true" style="background:#fff;color:#0f172a;width:100%;max-width:420px;max-height:90vh;overflow:auto;border-radius:14px;border-top:6px solid #174a78;padding:20px;text-align:center;box-shadow:0 10px 40px rgba(0,0,0,.35)">' +
    '<div style="font-size:18px;font-weight:700;line-height:1.7;margin-bottom:16px">' + body + '</div><div style="display:flex;gap:10px">' +
    (ok ? btn('rcCardNo', 'இல்லை', '#64748b') + btn('rcCardOk', 'ஆம், சரி', '#16a34a') : btn('rcCardNo', 'சரி', '#174a78')) + '</div></div>';
  document.body.appendChild(box);
  rcEl('rcCardNo').onclick = () => { box.remove(); if (cancel) cancel(); };
  if (ok) rcEl('rcCardOk').onclick = () => { const vals = [...box.querySelectorAll('input')].map(i => i.value.trim()); box.remove(); ok(vals); };
  rcEl(ok ? 'rcCardOk' : 'rcCardNo').focus();
}
const rcTell = msg => rcCard(String(msg));

/* அதே புத்தகத்தில் முந்தைய / பிந்தைய எண்களின் நாள்களே இந்த ரசீதின் நாள் வரம்பு */
function rcDateRange(series, no) {
  const book = n => Math.floor((n - 1) / 100);
  const all = rcInfo.receipts.map(r => [r.series, r.first_no, r.date]).concat(rcList.map(r => [r.series, r.no, r.date]))
    .filter(([s, n]) => s === series && n !== no && book(n) === book(no));
  return {min: all.filter(x => x[1] < no).map(x => x[2]).sort().pop() || '',
    max: all.filter(x => x[1] > no).map(x => x[2]).sort()[0] || rcInfo.today};
}

function rcDateError(series, no, date) {
  const r = rcDateRange(series, no);
  if (r.min && date < r.min) return 'ரசீது எண் ' + no + '-இன் நாள் ' + rcDmy(r.min) + ' அல்லது அதற்குப் பிந்தைய நாளாக இருக்க வேண்டும்.';
  if (date > r.max) return 'ரசீது எண் ' + no + '-இன் நாள் ' + rcDmy(r.max) + '-க்குப் பின் இருக்கக் கூடாது.';
  return '';
}

function rcCall(name, args, ok) {
  const run = google.script.run.withSuccessHandler(ok).withFailureHandler(e => rcTell('சர்வர் பிழை: ' + e.message));
  run[name](...args);
}

function rcLoad(done) {
  const lib = selectedLib, month = confirmedUpis.length ? confirmedUpis[0].month : '';
  rcCall('getReceiptNumberInfo', [lib, month], res => {
    if (!res.success) return rcTell(res.message);
    rcInfo = res; rcLib = lib; window.rcptHasStats = res.hasStats;
    if (done) done();
  });
}

function rcptReset() {
  rcList = []; rcDraft = {}; rcInfo = null; rcDate = ''; rcStep = null; window.rcptHasStats = false;
  if (rcEl('rcModal')) rcEl('rcModal').remove();
  rcApply();
}

function rcptPayload() { return rcList.map(r => ({series: r.series, no: r.no, date: r.date, heads: r.heads})); }

function rcptPreviewRows(data, addHeading, addRow) {
  if (!data.receipts || !data.receipts.length) return;
  addHeading('ரசீதுகள்', 'income');
  data.receipts.forEach(r => addRow('ரசீது ' + rcLabel(r) + ' (' + rcDmy(r.date) + ')', rcText(r)));
}

/* ரசீதுகளின் கூடுதலை (படிக்க மட்டும்) இனப் புலங்களில் நிரப்புதல் */
function rcApply() {
  RC_HEADS.forEach(([k]) => { rcEl(k).value = rcList.reduce((a, r) => a + (r.heads[k] || 0), 0); rcEl(k).readOnly = true; });
  calculateTotal();
  if (confirmedUpis.length) calculateRemainingAmount();
  rcEl('rcptSummary').innerHTML = rcList.length ? rcTable() : '';
  updateDetailsVisibility();
}

const rcRows = list => '<table style="width:100%;border-collapse:collapse;font-size:14px"><tr>' +
  ['ரசீது எண்', 'நாள்', 'விவரம்', 'தொகை'].map(x => '<th style="border:1px solid #cbd5e1;padding:4px;background:#eff6ff;color:#0f172a">' + x + '</th>').join('') + '</tr>' +
  list.map(r => '<tr>' + [rcLabel(r), rcDmy(r.date), rcText(r), '₹' + rcSum(r.heads)]
    .map(x => '<td style="border:1px solid #cbd5e1;padding:4px">' + x + '</td>').join('') + '</tr>').join('') + '</table>';

function rcTable() { return rcList.length ? rcRows(rcList) : ''; }

function openReceiptPopup() {
  rcStep = null;
  if (!confirmedUpis.length) return;
  if (rcLib && rcLib !== selectedLib) { rcList = []; rcDraft = {}; }
  if (rcAllotted() > bankAmount) { rcList = []; rcDraft = {}; }
  rcLoad(rcRender);
}

/* rcStep: null = ரசீது எண் திரை; {pick} = திருத்த ரசீது தேர்வு; இல்லையெனில் ரசீது: தொகை → இனங்கள் → உறுதி */
const RC_FIELD = 'width:100%;box-sizing:border-box;padding:9px;margin:4px 0 10px;font-size:16px;';
const rcBtn = (id, text, color) => '<button type="button" id="' + id + '" style="padding:10px 14px;border:0;border-radius:8px;margin:4px;color:#fff;font-weight:700;background:' + color + '">' + text + '</button>';
const rcAdmin = () => typeof isAdminMode !== 'undefined' && isAdminMode;
const rcUnit = k => Number(({deposit: rcInfo.fee, subscription: rcInfo.rate}[k]) || (rcInfo.units || {})[k] || 0);
const rcBad = (k, v) => rcUnit(k) > 0 && v > 0 && v % rcUnit(k) !== 0;
const rcVals = () => Object.fromEntries(rcStep.rows.filter(r => Number(r.v) > 0).map(r => [r.k, Number(r.v)]));
const rcTitle = () => (rcStep.series === 'L' ? 'காலக் கடப்புத் தனி ரசீது' : 'பல்வகை ரசீது') + ' எண்: ' + rcStep.no;
const rcHead = t => '<p style="text-align:center;font-size:18px;font-weight:700;background:#eff6ff;padding:8px;border-radius:8px">' + t + '</p>';

const RC_STATS = [['visitors', 'வாசகர் வருகை'], ['issues', 'நூலிரவல்'], ['usage', 'நூல்கள் பயன்பாடு'],
  ['stock', 'நூல் இருப்பு (விலக்கம் செய்தது போக உள்ள நிகர நூல்கள்)']];

/* அட்டையிலிருந்து சமர்ப்பித்தல்: படிவத்தின் சரிபார்ப்பையும் இறுதி உறுதிப்படுத்தலையும் பயன்படுத்துகிறது */
function rcSubmit() {
  if (!rcInfo.hasStats && RC_STATS.some(([id]) => !(Number(rcEl(id).value) > 0))) return rcTell('புள்ளி விவரங்கள் நான்கையும் 0-ஐ விட அதிகமாகப் பதிவு செய்யவும்.');
  rcEl('rcModal').remove();
  rcApply();
  submitReceipt();
  const shown = rcEl('receiptPreview').style.display === 'block';
  rcEl(shown ? 'receiptPreview' : 'receiptError').scrollIntoView({block: 'start'});
}

function rcRender() {
  let box = rcEl('rcModal');
  if (!box) {
    box = document.createElement('div'); box.id = 'rcModal';
    box.style.cssText = 'position:fixed;inset:0;z-index:100000;background:rgba(15,23,42,.65);overflow:auto;padding:12px;';
    document.body.appendChild(box);
  }
  const left = rcLeft(), st = rcStep;
  let h = '<div style="background:#fff;color:#0f172a;max-width:560px;margin:0 auto;padding:16px;border-radius:12px;">' +
    '<h3 style="margin:0 0 8px;text-align:center">🧾 ரசீதுப் பதிவு</h3>' +
    '<p style="text-align:center;font-weight:700">வங்கித் தொகை ₹' + bankAmount + ' | பதிவு செய்தது ₹' + rcAllotted() +
    ' | <span style="color:' + (left ? '#b91c1c' : '#15803d') + '">மீதம் ₹' + left + '</span></p>';
  if (st && st.pick) {
    const opt = (v, t) => '<option value="' + v + '">' + t + '</option>';
    h += '<label>எந்த ரசீதைத் திருத்த வேண்டும்?<select id="rcPick" style="' + RC_FIELD + '"><option value="">-- ரசீதைத் தேர்வு செய்யவும் --</option>' +
      rcList.map((r, i) => opt('u:' + i, rcLabel(r) + ' — ₹' + rcSum(r.heads))).join('') +
      rcInfo.receipts.filter(r => r.editable).map(r => opt('s:' + r.id, (r.series === 'L' ? 'கா.க. ' : '') + r.first_no + ' — ₹' + rcSum(r.keys) + ' (சேமித்தது)')).join('') +
      '</select></label><p style="text-align:center">' + rcBtn('rcCancel', '← திரும்பு', '#64748b') + '</p>';
  } else if (st && st.preview) {
    h += rcHead('இதைப் பதிவு செய்யலாமா?') + rcRows(st.preview) +
      '<p style="text-align:center">' + rcBtn('rcNo2', '✎ இல்லை, திருத்து', '#64748b') + rcBtn('rcYes', '✔ ஆம், பதிவு செய்', '#16a34a') + '</p>';
  } else if (st && (st.ok || st.editing)) {
    const saved = !!st.savedId, max = st.max;
    h += rcHead((st.editing ? 'திருத்தம் — ' : '') + rcTitle());
    if (st.editing) h += '<label>ரசீது நாள்<input id="rcDate" type="date" max="' + rcInfo.today + '" style="' + RC_FIELD + '" value="' + st.date + '"></label>' +
      '<label>இந்த ரசீதின் மொத்தத் தொகை ₹<input id="rcTotal" type="number" min="1" step="1" style="' + RC_FIELD + '" value="' + (st.total || '') + '"' + (st.ok || saved ? ' readonly' : '') + '></label>';
    else h += '<p style="text-align:center;font-weight:700">நாள்: ' + rcDmy(st.date) + ' | தொகை: ₹' + st.total + ' ' + rcBtn('rcBack', '✎ மாற்று', '#64748b') + '</p>';
    if (!st.ok) h += '<p style="text-align:center">' + rcBtn('rcAmt', 'தொடர்க ➜', '#16a34a') + '</p>';
    else {
      if (st.editing && !saved) h += '<p style="text-align:right;margin:0">' + rcBtn('rcAmtEdit', 'தொகையை மாற்ற', '#64748b') + '</p>';
      if (st.series === 'G') {
        h += st.rows.map((r, i) => '<div style="margin:6px 0"><div style="display:flex;gap:6px;align-items:center"><span style="flex:1">' + rcName(r.k) +
          (rcUnit(r.k) ? ' <small>(₹' + rcUnit(r.k) + '-இன் மடங்கு)</small>' : '') + '</span>' +
          '<input class="rcAmtIn" data-i="' + i + '" type="number" min="0" step="1" value="' + r.v + '" style="width:110px;padding:6px;font-size:16px;margin:0">' +
          '<button type="button" class="rcDel" data-i="' + i + '" aria-label="நீக்கு" style="width:auto;margin:0;padding:6px 10px">✕</button></div>' +
          '<div id="rcWarn' + i + '" style="color:#b91c1c;font-weight:700;font-size:13px"></div></div>').join('') +
          '<select id="rcAdd" style="' + RC_FIELD + '"><option value="">+ இனத்தைத் தேர்வு செய்யவும்</option>' +
          RC_HEADS.filter(([k]) => !st.rows.some(r => r.k === k)).map(([k, n]) => '<option value="' + k + '">' + n + '</option>').join('') + '</select>' +
          '<p id="rcCheck" style="text-align:center;font-weight:700"></p>';
      }
      if (!st.editing && st.series === 'G') h += '<div style="margin:8px 4px">இதே போன்ற ரசீதுகள் எத்தனை? <input id="rcCount" type="number" min="1" max="100" value="' + st.count + '" style="width:80px;padding:6px"></div>';
      h += '<p style="text-align:center">' + rcBtn('rcSave', st.editing ? '✔ திருத்தத்தைச் சேமி' : '✔ பதிவு செய்', '#16a34a') + '</p>';
      if (saved) h += '<p style="text-align:center">' + rcBtn('rcNoReq', 'ரசீது எண் மாற்ற Admin அனுமதி கோரு', '#b45309') + '</p>';
    }
  } else {
    h += rcTable();
    const d = st || {series: 'G', date: rcList.length ? rcList[rcList.length - 1].date : rcInfo.today, total: ''};
    if (left > 0) h += '<p style="margin:12px 0 4px">' + ['G|பல்வகை ரசீது', 'L|காலக் கடப்புத் தனி ரசீது'].map((x, i) => {
        const [v, t] = x.split('|');
        return '<label style="display:block"><input type="radio" name="rcKind" value="' + v + '"' + (v === d.series ? ' checked' : '') + ' style="width:auto;margin:0 8px 0 0">' + t + '</label>';
      }).join('') + '</p><label>ரசீது எண்<input id="rcNo" type="number" min="1" style="' + RC_FIELD + '"></label>' +
      '<label>ரசீது நாள்<input id="rcDate" type="date" max="' + rcInfo.today + '" style="' + RC_FIELD + '" value="' + d.date + '"></label>' +
      '<label>ரசீது தொகை ₹<input id="rcTotal" type="number" min="1" step="1" style="' + RC_FIELD + '" value="' + (d.total || '') + '"></label>' +
      '<p style="text-align:center">' + rcBtn('rcNextBtn', 'அடுத்து ➜', '#16a34a') + '</p>';
    else {
      h += '<p style="color:#15803d;font-weight:700;text-align:center">✅ முழுத் தொகைக்கும் ரசீது பதிவாகிவிட்டது.</p>';
      if (rcInfo.hasStats) h += '<p style="text-align:center">✓ இம்மாதப் புள்ளி விவரம் ஏற்கனவே பதிவாகியுள்ளது.</p>';
      else h += rcHead('நூலகப் புள்ளி விவரம் பதிவு செய்யுங்கள்') + RC_STATS.map(([id, t]) =>
        '<label>' + t + '<input class="rcStat" data-id="' + id + '" type="number" min="1" step="1" style="' + RC_FIELD + '" value="' + (rcEl(id).value || '') + '"></label>').join('');
      h += '<p style="text-align:center">' + rcBtn('rcSubmit', '✅ சமர்ப்பிக்கவும்', '#16a34a') + '</p>';
    }
  }
  h += '<p style="text-align:center">' + (!st && rcList.length ? rcBtn('rcPop', 'கடைசி ரசீதை நீக்கு', '#ef4444') : '') +
    (!(st && (st.pick || st.preview)) && (rcList.length || rcInfo.receipts.some(r => r.editable)) ? rcBtn('rcFix', 'தவறான ரசீது திருத்தம் செய்ய வேண்டுமா?', '#b45309') : '') +
    rcBtn('rcClose', 'மூடு', '#475569') + '</p></div>';
  box.innerHTML = h;
  rcBind();
}

function rcShowNo() {
  const series = document.querySelector('input[name=rcKind]:checked').value, next = rcNext(series), inp = rcEl('rcNo');
  const used = rcInfo.receipts.filter(r => r.series === series).map(r => r.last_no).concat(rcList.filter(r => r.series === series).map(r => r.no));
  inp.value = next || (used.length ? Math.max(...used) + 1 : '');
  inp.readOnly = !!next;
  const date = rcEl('rcDate'), limit = () => { const r = rcDateRange(series, Number(inp.value)); date.min = r.min; date.max = r.max; if (r.min && date.value < r.min) date.value = r.min; };
  inp.onchange = limit;
  limit();
  inp.placeholder = next ? '' : 'ரசீது எண்ணை உள்ளிடவும்';
}

/* மடங்கு எச்சரிக்கை (உடனுக்குடன்), கூடுதல், டிராப்டவுன் காட்டுதல் / மறைத்தல் */
function rcCheckSum() {
  const st = rcStep;
  if (st.series === 'L') return;
  let ok = true;
  st.rows.forEach((r, i) => {
    const v = Number(r.v), bad = rcBad(r.k, v);
    rcEl('rcWarn' + i).textContent = bad ? 'தொகை ₹' + rcUnit(r.k) + '-இன் மடங்காக இருக்க வேண்டும். சரி செய்யுங்கள்.' : '';
    document.querySelector('.rcAmtIn[data-i="' + i + '"]').style.border = bad ? '2px solid #b91c1c' : '';
    if (!Number.isInteger(v) || v <= 0 || (bad && !rcAdmin())) ok = false;
  });
  const sum = rcSum(rcVals());
  ok = ok && sum === st.total;
  rcEl('rcAdd').style.display = sum >= st.total ? 'none' : '';
  rcEl('rcCheck').textContent = 'விவரங்களின் கூடுதல் ₹' + sum + ' / ரசீதுத் தொகை ₹' + st.total + (ok ? ' ✅' : sum > st.total ? ' — ₹' + (sum - st.total) + ' அதிகம்' : '');
  rcEl('rcCheck').style.color = ok ? '#15803d' : '#b91c1c';
  rcEl('rcSave').disabled = !ok;
  rcEl('rcSave').style.opacity = ok ? 1 : 0.45;
}

/* அடுத்தடுத்த எண்களுடன் பதிவாகப் போகும் ரசீதுகள் */
function rcBuild(heads) {
  const st = rcStep, out = [], keep = rcList.length;
  for (let i = 0; i < st.count; i++) {
    const no = !i ? st.no : rcNext(st.series);
    if (!no) { rcTell('புத்தகம் முடிந்தது. மீதி ரசீதுகளை அடுத்த புத்தகத்தின் எண்ணுடன் பதிவு செய்யவும்.'); break; }
    const r = {series: st.series, no: no, date: st.date, heads: Object.assign({}, heads)};
    out.push(r); rcList.push(r);
  }
  rcList.length = keep;
  return out;
}

function rcStartEdit(v) {
  const [kind, id] = v.split(':');
  const src = kind === 'u' ? rcList[id] : rcInfo.receipts.find(r => String(r.id) === id);
  const heads = kind === 'u' ? src.heads : src.keys;
  rcStep = {editing: true, ok: true, count: 1, series: src.series, no: kind === 'u' ? src.no : src.first_no, date: src.date,
    total: rcSum(heads), max: rcLeft() + rcSum(heads), idx: kind === 'u' ? Number(id) : null, savedId: kind === 's' ? src.id : null,
    rows: Object.entries(heads).map(([k, x]) => ({k: k, v: x}))};
  rcRender();
}

function rcBind() {
  const on = (id, ev, fn) => { if (rcEl(id)) rcEl(id)[ev] = fn; };
  const go = s => { rcStep = s; rcRender(); };
  if (rcEl('rcNo')) {
    document.querySelectorAll('input[name=rcKind]').forEach(x => x.onchange = rcShowNo);
    rcShowNo();
  }
  on('rcNextBtn', 'onclick', () => {
    const series = document.querySelector('input[name=rcKind]:checked').value, no = Number(rcEl('rcNo').value);
    if (!Number.isInteger(no) || no <= 0) return rcTell('ரசீது எண்ணை உள்ளிடவும்.');
    if (rcTaken(series, no)) return rcTell('ரசீது எண் ' + no + ' ஏற்கனவே பதிவாகியுள்ளது.');
    const date = rcEl('rcDate').value, total = Number(rcEl('rcTotal').value);
    if (!date || date > rcInfo.today) return rcTell('ரசீது நாளைச் சரியாகத் தேர்ந்தெடுக்கவும்.');
    if (rcDateError(series, no, date)) return rcTell(rcDateError(series, no, date));
    if (!Number.isInteger(total) || total <= 0) return rcTell('ரசீது தொகையை முழு ரூபாயில் உள்ளிடவும்.');
    if (total > rcLeft()) return rcTell('ரசீதுத் தொகை மீதத் தொகை ₹' + rcLeft() + '-ஐ விட அதிகம்.');
    const last = Math.max(0, ...rcInfo.receipts.filter(r => r.series === series).map(r => r.last_no), ...rcList.filter(r => r.series === series).map(r => r.no));
    const skip = !rcNext(series) && last && no !== last + 1 ? '<br><span style="color:#b91c1c">கவனம்: கடைசி எண் ' + last + '. அடுத்த எண் ' + (last + 1) + ' அல்ல.</span>' : '';
    rcCard('ரசீது எண்: ' + no + '<br>நாள்: ' + rcDmy(date) + '<br>தொகை: ₹' + total + '<br>சரியா?' + skip, () => {
      const old = rcStep || {rows: [], count: 1};
      go({series: series, no: no, date: date, total: total, max: rcLeft(), rows: old.rows, count: old.count, ok: true});
    });
  });
  on('rcBack', 'onclick', () => { rcStep.ok = false; rcRender(); });
  const amount = () => {
    const t = Number(rcEl('rcTotal').value);
    if (!Number.isInteger(t) || t <= 0) return rcTell('ரசீதின் மொத்தத் தொகையை முழு ரூபாயில் உள்ளிடவும்.');
    if (t > rcStep.max) return rcTell('ரசீதுத் தொகை மீதத் தொகை ₹' + rcStep.max + '-ஐ விட அதிகம்.');
    rcCard('ரசீது எண் ' + rcStep.no + '-க்கு ₹' + t + ' சரியா?', () => { rcStep.total = t; rcStep.ok = true; rcRender(); });
  };
  on('rcAmt', 'onclick', amount);
  if (rcStep && rcStep.editing && !rcStep.ok) on('rcTotal', 'onkeydown', e => { if (e.key === 'Enter') { e.preventDefault(); amount(); } });
  on('rcAmtEdit', 'onclick', () => { rcStep.ok = false; rcRender(); });
  on('rcDate', 'onchange', e => rcStep.date = e.target.value);
  on('rcCount', 'oninput', e => rcStep.count = Number(e.target.value));
  on('rcAdd', 'onchange', e => {
    if (!e.target.value) return;
    rcStep.rows.push({k: e.target.value, v: ''}); rcRender();
    const all = document.querySelectorAll('.rcAmtIn'); all[all.length - 1].focus();
  });
  document.querySelectorAll('.rcDel').forEach(b => b.onclick = () => { rcStep.rows.splice(Number(b.dataset.i), 1); rcRender(); });
  document.querySelectorAll('.rcAmtIn').forEach(x => x.oninput = () => { rcStep.rows[x.dataset.i].v = x.value; rcCheckSum(); });
  if (rcEl('rcCheck')) rcCheckSum();
  on('rcSave', 'onclick', () => {
    const st = rcStep, heads = st.series === 'L' ? {lateFee: st.total} : rcVals();
    if (!st.date || st.date > rcInfo.today) return rcTell('ரசீது நாளைச் சரியாகத் தேர்ந்தெடுக்கவும்.');
    if (rcDateError(st.series, st.no, st.date)) return rcTell(rcDateError(st.series, st.no, st.date));
    if (rcSum(heads) !== st.total) return rcTell('விவரங்களின் கூடுதல் ரசீதுத் தொகையுடன் பொருந்தவில்லை.');
    if (st.editing) {
      return rcCard('ரசீது எண் ' + st.no + ' திருத்தத்தைச் சேமிக்கலாமா?', () => {
        if (st.savedId) return rcCall('editSavedReceipt', [rcLib, st.savedId, st.date, heads], r => { if (r.success) { rcStep = null; rcLoad(rcRender); } rcTell(r.message); });
        Object.assign(rcList[st.idx], {date: st.date, heads: heads});
        rcStep = null; rcApply(); rcRender();
      });
    }
    if (!Number.isInteger(st.count) || st.count < 1 || st.count > 100) return rcTell('ரசீதுகளின் எண்ணிக்கை 1 முதல் 100 வரை.');
    if (st.total * st.count > rcLeft()) return rcTell(st.count + ' ரசீதுகளுக்கு ₹' + st.total * st.count + ' தேவை; மீதத் தொகை ₹' + rcLeft() + ' மட்டுமே.');
    st.preview = rcBuild(heads); rcRender();
  });
  document.querySelectorAll('.rcStat').forEach(x => x.oninput = () => { rcEl(x.dataset.id).value = x.value; });
  on('rcSubmit', 'onclick', rcSubmit);
  on('rcNo2', 'onclick', () => { rcStep.preview = null; rcRender(); });
  on('rcYes', 'onclick', () => { rcList.push(...rcStep.preview); rcStep = null; rcApply(); rcRender(); });
  on('rcFix', 'onclick', () => rcCard('தவறான ரசீது திருத்தம் செய்ய வேண்டுமா?', () => go({pick: true, ok: true})));
  on('rcPick', 'onchange', e => { if (e.target.value) rcStartEdit(e.target.value); });
  on('rcCancel', 'onclick', () => go(null));
  on('rcNoReq', 'onclick', () => {
    const f = (t, type) => '<label style="display:block;text-align:left">' + t + '<input type="' + type + '" style="' + RC_FIELD + '"></label>';
    rcCard('ரசீது எண் ' + rcStep.no + ' — எண் மாற்றக் கோரிக்கை' + f('சரியான புதிய எண்', 'number') + f('காரணம்', 'text'),
      ([no, why]) => rcCall('requestReceiptNoChange', [rcLib, rcStep.savedId, no, why], r => rcTell(r.message)));
  });
  on('rcPop', 'onclick', () => { rcList.pop(); rcApply(); rcRender(); });
  on('rcClose', 'onclick', () => { rcStep = null; rcEl('rcModal').remove(); rcApply(); });
}

/* UPI உறுதி → புள்ளி விவரப் பகுதி முழுத் தொகையும் ரசீதாகப் பதிவான பின்னரே */
const rcBaseVisibility = updateDetailsVisibility;
updateDetailsVisibility = function () {
  rcBaseVisibility();
  const income = rcEl('receiptModeSelect').value === 'income';
  const full = confirmedUpis.length > 0 && rcAllotted() === bankAmount;
  if (income && !full) rcEl('detailsSection').style.display = 'none';
  const done = income && window.rcptHasStats;
  rcEl('statsSection').style.display = done ? 'none' : 'block';
  rcEl('statsDone').style.display = done ? 'block' : 'none';
  ['visitors', 'issues', 'usage', 'stock'].forEach(id => rcEl(id).required = !done);
  rcEl('rcptOpenBtn').style.display = income && confirmedUpis.length ? 'block' : 'none';
  rcEl('rcptSummary').style.display = income ? 'block' : 'none';
};

/* நிலுவையில் உள்ள கடைசிப் பதிவை ரத்து செய்தல் */
function rcUndoLast() {
  const lib = selectedLib;
  rcCall('getReceiptNumberInfo', [lib, ''], res => {
    if (!res.success) return rcTell(res.message);
    const u = res.undo;
    if (!u) return rcTell('ரத்து செய்யக்கூடிய நிலுவைப் பதிவு இல்லை.');
    if (!confirm(u.month + ' மாதக் கடைசிப் பதிவு (ரசீது ' + u.numbers + ', ₹' + u.amount + ') ரத்து செய்யப்படும். தொடரவா?')) return;
    rcCall('undoReceiptEntry', [lib, u.month], r => { rcTell(r.message); if (r.success) { confirmedUpis = []; bankAmount = 0; rcptReset(); renderConfirmedUpis(); updateDetailsVisibility(); } });
  });
}
