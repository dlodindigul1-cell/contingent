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
function rcFree(no) { while (rcTaken('G', no)) no++; return no; }

function rcCall(name, args, ok) {
  const run = google.script.run.withSuccessHandler(ok).withFailureHandler(e => alert('சர்வர் பிழை: ' + e.message));
  run[name](...args);
}

function rcLoad(done) {
  const lib = selectedLib, month = confirmedUpis.length ? confirmedUpis[0].month : '';
  rcCall('getReceiptNumberInfo', [lib, month], res => {
    if (!res.success) return alert(res.message);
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

function rcTable() {
  return '<table style="width:100%;border-collapse:collapse;font-size:14px">' +
    rcList.map(r => '<tr>' + [rcLabel(r), rcDmy(r.date), rcText(r), '₹' + rcSum(r.heads)]
      .map(x => '<td style="border:1px solid #cbd5e1;padding:4px">' + x + '</td>').join('') + '</tr>').join('') + '</table>';
}

function openReceiptPopup() {
  rcStep = null;
  if (!confirmedUpis.length) return;
  if (rcLib && rcLib !== selectedLib) { rcList = []; rcDraft = {}; }
  if (rcAllotted() > bankAmount) { rcList = []; rcDraft = {}; }
  rcLoad(rcRender);
}

const RC_FIELD = 'width:100%;box-sizing:border-box;padding:9px;margin:4px 0 10px;font-size:16px;';
const rcBtn = (id, text, color) => '<button type="button" id="' + id + '" style="padding:10px 14px;border:0;border-radius:8px;margin:4px;color:#fff;font-weight:700;background:' + color + '">' + text + '</button>';

/* rcStep: null = ரசீது எண் கேட்கும் திரை; இல்லையெனில் {series,no} = அந்த ரசீதின் நாள், தொகை, விவரத் திரை */
function rcRender() {
  let box = rcEl('rcModal');
  if (!box) {
    box = document.createElement('div'); box.id = 'rcModal';
    box.style.cssText = 'position:fixed;inset:0;z-index:100000;background:rgba(15,23,42,.65);overflow:auto;padding:12px;';
    document.body.appendChild(box);
  }
  const left = rcLeft();
  let h = '<div style="background:#fff;color:#0f172a;max-width:560px;margin:0 auto;padding:16px;border-radius:12px;">' +
    '<h3 style="margin:0 0 8px;text-align:center">🧾 ரசீதுப் பதிவு</h3>' +
    '<p style="text-align:center;font-weight:700">வங்கித் தொகை ₹' + bankAmount + ' | பதிவு செய்தது ₹' + rcAllotted() +
    ' | <span style="color:' + (left ? '#b91c1c' : '#15803d') + '">மீதம் ₹' + left + '</span></p>';
  if (left > 0 && !rcStep) {
    h += rcTable() + '<p style="margin:12px 0 4px"><label><input type="radio" name="rcKind" value="G" checked> பல்வகை ரசீது</label> &nbsp; ' +
      '<label><input type="radio" name="rcKind" value="L"> காலக் கடப்புத் தனி ரசீது</label></p>' +
      '<label>ரசீது எண் உள்ளிடவும்<input id="rcNo" type="number" min="1" style="' + RC_FIELD + '"></label>' +
      '<p style="text-align:center">' + rcBtn('rcNextBtn', 'அடுத்து ➜', '#16a34a') + '</p>';
  } else if (left > 0) {
    const late = rcStep.series === 'L';
    if (!rcDate) rcDate = rcList.length ? rcList[rcList.length - 1].date : rcInfo.today;
    h += '<p style="text-align:center;font-size:18px;font-weight:700;background:#eff6ff;padding:8px;border-radius:8px">' +
      (late ? 'காலக் கடப்புத் தனி ரசீது' : 'பல்வகை ரசீது') + ' எண்: ' + rcStep.no + '</p>' +
      '<label>ரசீது நாள்<input id="rcDate" type="date" max="' + rcInfo.today + '" style="' + RC_FIELD + '" value="' + rcDate + '"></label>' +
      '<label>இந்த ரசீதின் மொத்தத் தொகை ₹<input id="rcTotal" type="number" min="1" step="1" style="' + RC_FIELD + '"></label>';
    if (!late) {
      h += '<h4 style="margin:6px 0">ரசீது எண் ' + rcStep.no + '-க்கு உண்டான விவரங்களைப் பதிவு செய்யுங்கள்</h4><table style="width:100%;border-collapse:collapse">' +
        RC_HEADS.map(([k, n]) => {
          const hint = k === 'deposit' && rcInfo.fee ? ' <small>(₹' + rcInfo.fee + '-இன் மடங்கு)</small>' : k === 'subscription' ? ' <small>(₹' + rcInfo.rate + '-இன் மடங்கு)</small>' : '';
          return '<tr><td style="padding:2px 4px">' + n + hint + '</td><td style="width:120px"><input class="rcHeadAmt" data-k="' + k + '" type="number" min="0" step="1" style="width:100%;box-sizing:border-box;padding:6px;font-size:16px"></td></tr>';
        }).join('') + '</table><p id="rcCheck" style="text-align:center;font-weight:700"></p>' +
        '<div style="margin:8px 4px">இதே போன்ற ரசீதுகள் எத்தனை? <input id="rcCount" type="number" min="1" max="100" value="1" style="width:80px;padding:6px"></div>';
    }
    h += '<p style="text-align:center">' + rcBtn('rcBack', '← ரசீது எண்', '#64748b') + rcBtn('rcSave', '✔ பதிவு செய்', '#16a34a') + '</p>';
  } else h += rcTable() + '<p style="color:#15803d;font-weight:700;text-align:center">✅ முழுத் தொகைக்கும் ரசீது பதிவாகிவிட்டது.</p>' +
    (rcInfo.hasStats ? '' : '<p style="text-align:center">அடுத்து நூலகப் புள்ளி விவரத்தைப் பதிவு செய்யவும்.</p>');
  h += '<p style="text-align:center">' + (!rcStep && rcList.length ? rcBtn('rcPop', 'கடைசி ரசீதை நீக்கு', '#ef4444') : '') +
    rcBtn('rcClose', left ? 'மூடு' : 'தொடர்க ➜', '#475569') + '</p></div>';
  box.innerHTML = h;
  box.scrollTop = 0;
  rcBind();
}

function rcShowNo() {
  const series = document.querySelector('input[name=rcKind]:checked').value, next = rcNext(series), inp = rcEl('rcNo');
  inp.value = next || '';
  inp.readOnly = !!next && !rcInfo.free;
  inp.placeholder = next ? '' : 'புத்தகத்தின் முதல் எண்';
}

/* உள்ளிட்ட இனத் தொகைகள்; தவறான மதிப்பு இருந்தால் null */
function rcReadHeads() {
  const heads = {};
  for (const inp of document.querySelectorAll('.rcHeadAmt')) {
    if (inp.validity.badInput) return null;
    if (inp.value === '') continue;
    const v = Number(inp.value);
    if (!Number.isInteger(v) || v < 0) return null;
    if (v) heads[inp.dataset.k] = v;
  }
  return heads;
}

/* விவரங்களின் கூடுதல் = ரசீதுத் தொகை எனில் மட்டும் "பதிவு செய்" இயங்கும் */
function rcCheckSum() {
  const total = Number(rcEl('rcTotal').value), heads = rcReadHeads();
  let ok = Number.isInteger(total) && total > 0 && total <= rcLeft();
  let msg = total > rcLeft() ? 'ரசீதுத் தொகை மீதத் தொகை ₹' + rcLeft() + '-ஐ விட அதிகம்.' : '';
  if (rcStep.series === 'G') {
    const sum = heads ? rcSum(heads) : 0;
    if (!msg) msg = !heads ? 'தொகைகளை முழு ரூபாயில் உள்ளிடவும்.' : 'விவரங்களின் கூடுதல் ₹' + sum + (total > 0 ? ' / ரசீதுத் தொகை ₹' + total : '') + (ok && sum === total ? ' ✅' : '');
    ok = ok && !!heads && sum === total;
    // காப்புத் தொகை, சந்தா: நூலகக் கட்டணத்தின் மடங்கு மட்டும் (Admin-க்கு விலக்கு)
    if (heads && !(typeof isAdminMode !== 'undefined' && isAdminMode)) {
      const bad = [['deposit', rcInfo.fee], ['subscription', rcInfo.rate]].filter(([k, unit]) => unit > 0 && (heads[k] || 0) % unit !== 0);
      if (bad.length) {
        ok = false;
        msg = bad.map(([k, unit]) => rcName(k) + ' ₹' + heads[k] + ' — ₹' + unit + '-இன் மடங்காக இல்லை').join('; ');
      }
    }
    rcEl('rcCheck').textContent = msg;
    rcEl('rcCheck').style.color = ok ? '#15803d' : '#b91c1c';
  }
  rcEl('rcSave').disabled = !ok;
  rcEl('rcSave').style.opacity = ok ? 1 : 0.45;
}

function rcBind() {
  const on = (id, ev, fn) => { if (rcEl(id)) rcEl(id)[ev] = fn; };
  if (rcEl('rcNo')) {
    document.querySelectorAll('input[name=rcKind]').forEach(x => x.onchange = rcShowNo);
    rcShowNo();
  }
  on('rcNextBtn', 'onclick', () => {
    const series = document.querySelector('input[name=rcKind]:checked').value, no = Number(rcEl('rcNo').value);
    if (!Number.isInteger(no) || no <= 0) return alert('ரசீது எண்ணை உள்ளிடவும்.');
    if (rcTaken(series, no)) return alert('ரசீது எண் ' + no + ' ஏற்கனவே பதிவாகியுள்ளது.');
    rcStep = {series: series, no: no}; rcRender();
  });
  if (rcEl('rcTotal')) {
    document.querySelectorAll('#rcTotal, .rcHeadAmt').forEach(x => x.oninput = rcCheckSum);
    rcCheckSum();
  }
  on('rcDate', 'onchange', e => rcDate = e.target.value);
  on('rcBack', 'onclick', () => { rcStep = null; rcRender(); });
  on('rcSave', 'onclick', () => {
    const series = rcStep.series, date = rcEl('rcDate').value, total = Number(rcEl('rcTotal').value);
    const heads = series === 'L' ? {lateFee: total} : rcReadHeads();
    const count = series === 'L' ? 1 : Number(rcEl('rcCount').value);
    if (!date) return alert('ரசீது நாளைத் தேர்ந்தெடுக்கவும்.');
    if (date > rcInfo.today) return alert('ரசீது நாள் இன்றைய நாளுக்குப் பின் இருக்கக் கூடாது.');
    if (!heads || !(total > 0) || rcSum(heads) !== total) return alert('விவரங்களின் கூடுதல் ரசீதுத் தொகையுடன் பொருந்தவில்லை.');
    if (!Number.isInteger(count) || count < 1 || count > 100) return alert('ரசீதுகளின் எண்ணிக்கை 1 முதல் 100 வரை.');
    if (total * count > rcLeft()) return alert(count + ' ரசீதுகளுக்கு ₹' + total * count + ' தேவை; மீதத் தொகை ₹' + rcLeft() + ' மட்டுமே.');
    for (let i = 0; i < count; i++) {
      const no = !i ? rcStep.no : rcInfo.free ? rcFree(rcStep.no) : rcNext('G');
      if (!no) { alert('புத்தகம் முடிந்தது. மீதி ரசீதுகளை அடுத்த புத்தகத்தின் எண்ணுடன் பதிவு செய்யவும்.'); break; }
      rcList.push({series: series, no: no, date: date, heads: Object.assign({}, heads)});
    }
    rcStep = null; rcApply(); rcRender();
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
    if (!res.success) return alert(res.message);
    const u = res.undo;
    if (!u) return alert('ரத்து செய்யக்கூடிய நிலுவைப் பதிவு இல்லை.');
    if (!confirm(u.month + ' மாதக் கடைசிப் பதிவு (ரசீது ' + u.numbers + ', ₹' + u.amount + ') ரத்து செய்யப்படும். தொடரவா?')) return;
    rcCall('undoReceiptEntry', [lib, u.month], r => { alert(r.message); if (r.success) { confirmedUpis = []; bankAmount = 0; rcptReset(); renderConfirmedUpis(); updateDetailsVisibility(); } });
  });
}
