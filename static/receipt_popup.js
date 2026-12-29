/* வங்கித் தொகை சரிபார்ப்புக்குப் பின் ரசீது வாரியாக இனம் பதிவு செய்யும் பாப்-அப் */
const RC_HEADS = [['deposit','உறுப்பினர் காப்புத் தொகை'],['subscription','ஆண்டுச் சந்தா'],['lateFee','காலக் கடப்புக் கட்டணம்'],
  ['bookFine','நூல் விலைப் பிடித்தம்'],['oldPaperSale','பழைய பத்திரிக்கை விற்பனை'],['oldBookSale','பழைய நூல்கள் விற்பனை'],
  ['patron','புரவலர்'],['chiefPatron','பெரும்புரவலர்'],['donor','கொடையாளர்'],['otherIncome','இதர வரவுகள்']];
let rcList = [], rcDraft = {}, rcInfo = null, rcLib = '', rcDate = '', rcNo = {G: '', L: ''};

const rcEl = id => document.getElementById(id);
const rcSum = o => Object.values(o).reduce((a, b) => a + b, 0);
const rcAllotted = () => rcList.reduce((a, r) => a + rcSum(r.heads), 0);
const rcLeft = () => Math.round((bankAmount - rcAllotted() - rcSum(rcDraft)) * 100) / 100;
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
  rcList = []; rcDraft = {}; rcInfo = null; rcDate = ''; rcNo = {G: '', L: ''}; window.rcptHasStats = false;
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
  if (!confirmedUpis.length) return;
  if (rcLib && rcLib !== selectedLib) { rcList = []; rcDraft = {}; }
  if (rcAllotted() > bankAmount) { rcList = []; rcDraft = {}; }
  rcLoad(rcRender);
}

function rcRender() {
  let box = rcEl('rcModal');
  if (!box) {
    box = document.createElement('div'); box.id = 'rcModal';
    box.style.cssText = 'position:fixed;inset:0;z-index:100000;background:rgba(15,23,42,.65);overflow:auto;padding:12px;';
    document.body.appendChild(box);
  }
  const left = rcLeft(), next = rcNext('G');
  if (!rcDate) rcDate = rcList.length ? rcList[rcList.length - 1].date : rcInfo.today;
  const field = 'width:100%;box-sizing:border-box;padding:9px;margin:4px 0 10px;font-size:16px;';
  const btn = (id, text, color) => '<button type="button" id="' + id + '" style="padding:10px 14px;border:0;border-radius:8px;margin:4px;color:#fff;font-weight:700;background:' + color + '">' + text + '</button>';
  let h = '<div style="background:#fff;color:#0f172a;max-width:560px;margin:0 auto;padding:16px;border-radius:12px;">' +
    '<h3 style="margin:0 0 8px;text-align:center">🧾 ரசீதுப் பதிவு</h3>' +
    '<p style="text-align:center;font-weight:700">வங்கித் தொகை ₹' + bankAmount + ' | பதிவு செய்தது ₹' + (rcAllotted() + rcSum(rcDraft)) +
    ' | <span style="color:' + (left ? '#b91c1c' : '#15803d') + '">மீதம் ₹' + left + '</span></p>' + rcTable();
  if (left > 0 || rcSum(rcDraft)) {
    h += '<label>ரசீது எண்<input id="rcNoG" type="number" min="1" style="' + field + '" value="' + (rcNo.G || next || '') + '"' + (next && !rcInfo.free ? ' readonly' : ' placeholder="புத்தகத்தின் முதல் எண்"') + '></label>' +
      '<label>ரசீது நாள்<input id="rcDate" type="date" max="' + rcInfo.today + '" style="' + field + '" value="' + rcDate + '"></label>';
    if (rcSum(rcDraft)) h += '<div style="background:#eff6ff;padding:8px;border-radius:8px;margin-bottom:8px">' +
      Object.entries(rcDraft).map(([k, v]) => rcName(k) + ' ₹' + v + ' <a href="#" data-del="' + k + '" style="color:#b91c1c">[நீக்கு]</a>').join('<br>') + '</div>';
    if (left > 0) {
      h += '<label>வரவின இனம்<select id="rcHead" style="' + field + '"><option value="">-- தேர்வு செய்க --</option>' +
        RC_HEADS.filter(([k]) => !(k in rcDraft)).map(([k, n]) => '<option value="' + k + '">' + n + '</option>').join('') + '</select></label>' +
        '<div id="rcLate" style="display:none;margin-bottom:10px;background:#fef9c3;padding:8px;border-radius:8px">' +
        '<label><input type="radio" name="rcLk" value="multi"> பல்வகை ரசீது</label> &nbsp; <label><input type="radio" name="rcLk" value="sep"> தனி ரசீது</label>' +
        '<div id="rcLbox" style="display:none">காலக் கடப்பு ரசீது எண்<input id="rcNoL" type="number" min="1" style="' + field + '" value="' + (rcNo.L || rcNext('L') || '') + '"' + (rcNext('L') && !rcInfo.free ? ' readonly' : ' placeholder="புத்தகத்தின் முதல் எண்"') + '></div></div>' +
        '<label>தொகை ₹<input id="rcAmt" type="number" min="1" step="1" style="' + field + '"></label>' + btn('rcAdd', '+ இனம் சேர்', '#0ea5e9');
    }
    if (rcSum(rcDraft)) h += '<div style="margin:8px 4px">இதே போன்ற ரசீதுகள் எத்தனை? <input id="rcCount" type="number" min="1" max="100" value="1" style="width:80px;padding:6px"></div>' +
      btn('rcSave', '✔ இந்த ரசீதைப் பதிவு செய்', '#16a34a');
  } else h += '<p style="color:#15803d;font-weight:700;text-align:center">✅ முழுத் தொகைக்கும் ரசீது பதிவாகிவிட்டது.</p>' +
    (rcInfo.hasStats ? '' : '<p style="text-align:center">அடுத்து நூலகப் புள்ளி விவரத்தைப் பதிவு செய்யவும்.</p>');
  h += '<p style="text-align:center">' + (rcList.length ? btn('rcPop', 'கடைசி ரசீதை நீக்கு', '#ef4444') : '') +
    btn('rcClose', left || rcSum(rcDraft) ? 'மூடு' : 'தொடர்க ➜', '#475569') + '</p></div>';
  box.innerHTML = h;
  rcBind();
}

/* தற்போதைய உள்ளீட்டிலிருந்து ரசீது எண், நாள் */
function rcHeader(series) {
  const date = rcEl('rcDate').value, no = parseInt(rcEl('rcNo' + series).value, 10);
  if (!date) { alert('ரசீது நாளைத் தேர்ந்தெடுக்கவும்.'); return null; }
  if (date > rcInfo.today) { alert('ரசீது நாள் இன்றைய நாளுக்குப் பின் இருக்கக் கூடாது.'); return null; }
  if (!(no > 0)) { alert('ரசீது எண்ணை உள்ளிடவும்.'); return null; }
  if (rcTaken(series, no)) { alert('ரசீது எண் ' + no + ' ஏற்கனவே பதிவாகியுள்ளது.'); return null; }
  return {series: series, no: no, date: date};
}

function rcBind() {
  const on = (id, ev, fn) => { if (rcEl(id)) rcEl(id)[ev] = fn; };
  const kind = () => (document.querySelector('input[name=rcLk]:checked') || {}).value;
  on('rcDate', 'onchange', e => rcDate = e.target.value);
  on('rcNoG', 'oninput', e => rcNo.G = e.target.value);
  on('rcNoL', 'oninput', e => rcNo.L = e.target.value);
  on('rcHead', 'onchange', e => {
    const k = e.target.value, left = rcLeft();
    rcEl('rcLate').style.display = k === 'lateFee' ? 'block' : 'none';
    const unit = k === 'deposit' ? rcInfo.fee : k === 'subscription' ? rcInfo.rate : 0;
    rcEl('rcAmt').value = unit && left >= unit ? unit : '';
  });
  document.querySelectorAll('input[name=rcLk]').forEach(x => x.onchange = () => rcEl('rcLbox').style.display = kind() === 'sep' ? 'block' : 'none');
  document.querySelectorAll('#rcModal [data-del]').forEach(a => a.onclick = () => { delete rcDraft[a.dataset.del]; rcRender(); return false; });
  on('rcAdd', 'onclick', () => {
    const k = rcEl('rcHead').value, amt = Number(rcEl('rcAmt').value);
    if (!k) return alert('வரவின இனத்தைத் தேர்ந்தெடுக்கவும்.');
    if (!Number.isInteger(amt) || amt <= 0) return alert('தொகையை முழு ரூபாயில் உள்ளிடவும்.');
    if (amt > rcLeft()) return alert('மீதத் தொகை ₹' + rcLeft() + '-ஐ விட அதிகமாக உள்ளது.');
    if (k === 'lateFee') {
      if (!kind()) return alert('தனி ரசீதா, பல்வகை ரசீதா என்று தேர்ந்தெடுக்கவும்.');
      if (kind() === 'sep') {
        const r = rcHeader('L'); if (!r) return;
        rcList.push(Object.assign(r, {heads: {lateFee: amt}})); rcNo.L = '';
        rcApply(); return rcRender();
      }
    }
    rcDraft[k] = amt; rcRender();
  });
  on('rcSave', 'onclick', () => {
    const r = rcHeader('G'), count = parseInt(rcEl('rcCount').value, 10);
    if (!r) return;
    if (!(count >= 1 && count <= 100)) return alert('ரசீதுகளின் எண்ணிக்கை 1 முதல் 100 வரை.');
    const one = rcSum(rcDraft);
    if (one * (count - 1) > rcLeft()) return alert(count + ' ரசீதுகளுக்கு ₹' + one * count + ' தேவை; மீதத் தொகை போதாது.');
    for (let i = 0; i < count; i++) {
      const no = !i ? r.no : rcInfo.free ? rcFree(r.no) : rcNext('G');
      if (!no) { alert('புத்தகம் முடிந்தது. அடுத்த புத்தகத்தின் முதல் எண்ணுடன் மீதியைப் பதிவு செய்யவும்.'); break; }
      rcList.push({series: 'G', no: no, date: r.date, heads: Object.assign({}, rcDraft)});
    }
    rcDraft = {}; rcNo.G = ''; rcApply(); rcRender();
  });
  on('rcPop', 'onclick', () => { rcList.pop(); rcApply(); rcRender(); });
  on('rcClose', 'onclick', () => { rcEl('rcModal').remove(); rcApply(); });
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
