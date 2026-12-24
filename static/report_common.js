/* ---- நடப்பு ஆண்டு சுருக்கம் – நூலக வரவுகள் & கடந்த ஆண்டு தணிக்கைப் படிவம் (A4 portrait PDF) ---- */
function ryCss() {
  return '#ryPage{box-sizing:border-box;width:794px;padding:34px 30px 40px;background:#fff;color:#000;font-family:"Noto Sans Tamil","Latha","Nirmala UI",Arial,sans-serif;font-size:13px;line-height:1.4}' +
    '#ryPage .h1{text-align:center;font-weight:700;font-size:20px}#ryPage .h2{text-align:center;font-weight:700;font-size:17px;margin-top:8px}' +
    '#ryPage .h3{text-align:center;font-weight:700;font-size:15px;margin:10px 0 4px}#ryPage .lib{text-align:center;font-weight:700;font-size:14px;margin:6px 0 16px}' +
    '#ryPage table.t{width:84%;margin:0 auto;border-collapse:collapse}#ryPage table.t th,#ryPage table.t td{border:1px solid #000;padding:6px 4px;text-align:center;vertical-align:middle}' +
    '#ryPage table.t th{background:#dff1fd;font-size:12px}#ryPage table.t td.r{text-align:center}#ryPage table.t tr.b td{font-weight:700;background:#f4f4f4}' +
    '#ryPage .two{display:flex;gap:28px;width:84%;margin:26px auto 0}#ryPage .two>div{flex:1}#ryPage .two .ttl{font-weight:700;text-align:center;margin-bottom:6px}' +
    '#ryPage table.k{width:100%;border-collapse:collapse}#ryPage table.k td{padding:5px 4px;font-size:13px}#ryPage table.k td.n{text-align:center;white-space:nowrap;width:70px}' +
    '#ryPage .ver{width:84%;margin:90px auto 0;text-align:right;font-weight:700;font-size:12px;line-height:1.6}';
}
function ryTable(d, withSno) {
  const heads = d.cols.map(c => '<th>' + aeEsc(c.title) + '</th>').join("");
  const body = d.rows.map((r, i) => '<tr>' + (withSno ? '<td>' + (i + 1) + '</td>' : '') + '<td>' + aeEsc(r.label) + '</td>' +
    r.vals.map(v => '<td class="r">' + aeMoney(v) + '</td>').join("") + '<td class="r">' + aeMoney(r.total) + '</td></tr>').join("");
  const foot = '<tr class="b"><td' + (withSno ? ' colspan="2"' : '') + '>மொத்தம்</td>' +
    d.totals.vals.map(v => '<td class="r">' + aeMoney(v) + '</td>').join("") + '<td class="r">' + aeMoney(d.totals.total) + '</td></tr>';
  return '<table class="t"><thead><tr>' + (withSno ? '<th>வ.எண்</th>' : '') + '<th>மாதம்</th>' + heads + '<th>மொத்தம்</th></tr></thead><tbody>' + body + foot + '</tbody></table>';
}
function rySummaryHtml(d) {
  return '<div id="ryPage"><div class="h1">திண்டுக்கல் மாவட்ட நூலக ஆணைக்குழு</div>' +
    '<div class="h2">' + aeEsc(d.library) + '</div>' +
    '<div class="h3">நூலக வரவு சுருக்கம் ' + aeEsc(d.fyLabel) + '</div><div style="height:12px"></div>' + ryTable(d, true) + '</div>';
}
function ryAuditHtml(d, f) {
  const total = f.ob + d.officeReceipts + d.totals.total, closing = total - f.exp, bookEnd = f.bo + f.ba - f.bw;
  const kv = (k, v) => '<tr><td>' + k + '</td><td class="n">' + v + '</td></tr>';
  return '<div id="ryPage"><div class="h1">திண்டுக்கல் மாவட்ட நூலக ஆணைக்குழு</div>' +
    '<div class="h2">தணிக்கை படிவம்</div>' +
    '<div class="h3">நூலக வரவினங்கள் -' + aeEsc(d.fyLabel) + '</div>' +
    '<div class="lib">நூலகம் பெயர் : ' + aeEsc(d.library) + '</div>' + ryTable(d, false) +
    '<div class="two"><div><div class="ttl">வரவு செலவு சுருக்கம்</div><table class="k">' +
    kv('ஆரம்ப இருப்பு', aeMoney(f.ob)) + kv('அலுவலக வரவுகள்', aeMoney(d.officeReceipts)) +
    kv('நூலக வரவுகள் இரசீது வழி', aeMoney(d.totals.total)) + kv('மொத்தம்', aeMoney(total)) +
    kv('செலவு', aeMoney(f.exp)) + kv('இறுதி இருப்பு', aeMoney(closing)) + '</table></div>' +
    '<div><div class="ttl">நூல் இருப்பு விவரம்</div><table class="k">' +
    kv(aeEsc(d.fyLabel) + ' ஆரம்ப இருப்பு', f.bo) + kv(aeEsc(d.fyLabel) + ' சேர்க்கை', f.ba) +
    kv(aeEsc(d.fyLabel) + ' விலகல்', f.bw) + kv(aeEsc(d.fyLabel) + ' இறுதி இருப்பு', bookEnd) + '</table></div></div>' +
    '<div class="ver">VERIFIED WITH OFFICE ACCOUNTS<br>AND FOUND CORRECT</div></div>';
}
async function makePortraitPdf(html, fname) {
  if (typeof html2canvas === "undefined" || !window.jspdf) throw new Error("PDF நூலகம் ஏற்றப்படவில்லை. இணைய இணைப்பைச் சரிபார்க்கவும்.");
  const host = document.createElement("div");
  host.style.cssText = "position:absolute;left:0;top:0;width:794px;z-index:-1;pointer-events:none;background:#fff;";
  host.innerHTML = "<style>" + ryCss() + "</style>" + html;
  document.body.appendChild(host);
  try {
    try { await document.fonts.load('14px "Noto Sans Tamil"'); await document.fonts.ready; } catch (e) {}
    const page = host.querySelector("#ryPage");
    const canvas = await html2canvas(page, { scale: 2, useCORS: true, backgroundColor: "#ffffff", scrollX: 0, scrollY: 0,
                                             width: 794, height: page.scrollHeight, windowWidth: 794 });
    const pdf = new window.jspdf.jsPDF({ unit: "mm", format: "a4", orientation: "portrait" });
    const PW = 210, PH = 297, M = 8;
    let w = PW - 2 * M, h = canvas.height * w / canvas.width;
    if (h > PH - 2 * M) { h = PH - 2 * M; w = canvas.width * h / canvas.height; }
    pdf.addImage(canvas.toDataURL("image/jpeg", 0.98), "JPEG", (PW - w) / 2, M, w, h);
    pdf.save(fname);
  } finally { host.remove(); }
}
function ryFile(prefix, d) { return prefix + "_" + String(d.library).replace(/[\\/:*?"<>|\s]+/g, "_") + "_" + d.fy + ".pdf"; }

const YE_HEAD_BREAK = {      // ஒற்றைச் சொல் தலைப்புகள் — அசை எல்லையில் மட்டும் வரி உடைப்பு; மற்றவை இடைவெளியில் தானாக wrap ஆகும்
  "நாளிதழ்கள்": "நாளி<br>தழ்கள்", "நுகர்பொருள் வாங்குதல்": "நுகர்<br>பொருள்<br>வாங்குதல்",
  "மின்சாதனங்கள் வாங்குதல்": "மின்<br>சாதனங்கள்<br>வாங்குதல்", "நகலெடுக்கும் கட்டணம்": "நகலெடுக்கும்<br>கட்டணம்"
};
function yeHead(t) { return YE_HEAD_BREAK[t] || aeEsc(t); }
function yeLongest(html) {        // தலைப்பின் நீளமான துண்டு (எழுத்து எண்ணிக்கை)
  return Math.max.apply(null, String(html).replace(/<br>/g, " ").split(/\s+/).map(w => w.length).concat([1]));
}
function yeCell(n) { return Number(n) === 0 ? "" : aeMoney(n); }
function yeCss() {
  return '#yePage{box-sizing:border-box;padding:18px 14px;background:#fff;color:#000;font-family:"Noto Sans Tamil","Latha","Nirmala UI",Arial,sans-serif;font-size:13px;line-height:1.35}' +
    '#yePage .h1{text-align:center;font-weight:700;font-size:20px}#yePage .h2{text-align:center;font-weight:700;font-size:17px;margin-top:6px}' +
    '#yePage .h3{text-align:center;font-weight:700;font-size:15px;margin:4px 0 14px}' +
    '#yePage table{width:100%;min-width:1100px;border-collapse:collapse;table-layout:fixed}#yePage th,#yePage td{border:1px solid #000;padding:5px 3px;text-align:center;vertical-align:middle;overflow-wrap:break-word;word-wrap:break-word}' +
    '#yePage th{background:#dff1fd;font-size:12px}#yePage .r{text-align:right;white-space:nowrap}#yePage td{white-space:nowrap}#yePage tr.b td{font-weight:700;background:#f4f4f4}';
}
function yeTable(d) {
  const t = d.totals;
  const NET_HEAD = "மொத்த செலவினம் (நாளிதழ் / வாடகை தவிர்த்து)";
  const heads = d.cols.map(c => yeHead(c.title)).concat([aeEsc(NET_HEAD), "மொத்த செலவினம்"]);
  const sums = t.vals.concat([t.net, t.total]);
  // நெடுவரிசை அகலம்: 'மொத்தம்' வரியின் தொகை (₹ உடன்) மற்றும் தலைப்பின் நீளமான சொல் — இவற்றில் பெரியதற்கு ஏற்ப
  const w = heads.map((h, i) => Math.max(yeLongest(h) * 1.05 + 2, ("₹" + aeMoney(sums[i])).length * 1.35 + 2, 6));
  const fixed = [7, 8.5], total = fixed[0] + fixed[1] + w.reduce((a, b) => a + b, 0);
  const pct = x => (x * 100 / total).toFixed(2) + "%";
  const colgroup = '<colgroup><col style="width:' + pct(fixed[0]) + '"><col style="width:' + pct(fixed[1]) + '">' +
    w.map(x => '<col style="width:' + pct(x) + '">').join("") + '</colgroup>';
  const head = '<tr><th>வரிசை<br>எண்</th><th>மாதம்</th>' + heads.map(h => '<th>' + h + '</th>').join("") + '</tr>';
  const body = d.rows.map((r, i) => '<tr><td>' + (i + 1) + '</td><td>' + aeEsc(r.label) + '</td>' +
    r.vals.map(v => '<td class="r">' + yeCell(v) + '</td>').join('') +
    '<td class="r">' + aeMoney(r.net) + '</td><td class="r">' + aeMoney(r.total) + '</td></tr>').join('');
  const foot = '<tr class="b"><td colspan="2">' + aeEsc(t.label) + '</td>' +
    sums.map(v => '<td class="r">₹' + aeMoney(v) + '</td>').join('') + '</tr>';
  return '<table>' + colgroup + '<thead>' + head + '</thead><tbody>' + body + foot + '</tbody></table>';
}
function yePageHtml(d) {
  return '<div id="yePage">' +
    '<div class="h1">திண்டுக்கல் மாவட்ட நூலக ஆணைக்குழு</div>' +
    '<div class="h2">' + aeEsc(d.library) + '</div>' +
    '<div class="h3">நூலக ஆண்டு செலவின சுருக்கம் ' + aeEsc(d.fy.slice(0, 4) + '-' + (parseInt(d.fy.slice(0, 4), 10) + 1)) + '</div>' +
    yeTable(d) + '</div>';
}

function aeEsc(t) {
  return String(t == null ? "" : t).replace(/[&<>"]/g, c => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]));
}

function aeMoney(n) { return Number(n).toLocaleString("en-IN", { maximumFractionDigits: 2 }).replace(/,/g, ""); }

async function makeYearlyExpensePdf(d) {
  if (typeof html2canvas === "undefined" || !window.jspdf) throw new Error("PDF நூலகம் ஏற்றப்படவில்லை. இணைய இணைப்பைச் சரிபார்க்கவும்.");
  const host = document.createElement("div");
  host.style.cssText = "position:absolute;left:0;top:0;width:1400px;z-index:-1;pointer-events:none;background:#fff;";
  host.innerHTML = "<style>" + yeCss() + "</style>" + yePageHtml(d);
  document.body.appendChild(host);
  try {
    try { await document.fonts.load('14px "Noto Sans Tamil"'); await document.fonts.ready; } catch (e) {}
    const page = host.querySelector("#yePage");
    const canvas = await html2canvas(page, { scale: 2, useCORS: true, backgroundColor: "#ffffff", scrollX: 0, scrollY: 0,
                                             width: 1400, height: page.scrollHeight, windowWidth: 1400 });
    const pdf = new window.jspdf.jsPDF({ unit: "mm", format: "a4", orientation: "landscape" });
    const PW = 297, PH = 210, M = 8;
    let w = PW - 2 * M, h = canvas.height * w / canvas.width;
    if (h > PH - 2 * M) { h = PH - 2 * M; w = canvas.width * h / canvas.height; }
    pdf.addImage(canvas.toDataURL("image/jpeg", 0.98), "JPEG", (PW - w) / 2, M, w, h);
    pdf.save("Yearly_Expense_" + String(d.library).replace(/[\\/:*?"<>|\s]+/g, "_") + "_" + d.fy + ".pdf");
  } finally { host.remove(); }
}
