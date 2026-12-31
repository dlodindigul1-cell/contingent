/* "இன்று விடுப்பில் உள்ளவர்கள்" பட்டியலில் எந்தப் பெயரைத் தொட்டாலும் அனைவரின் விவரமும் ஒரு கார்டில் */
(function(){
  var list = document.getElementById('todayList') || document.getElementById('lvList');
  if (!list) return;
  var css = document.createElement('style');
  css.textContent = '#todayList>.it,#lvList>div{cursor:pointer}' +
    '.tc-bg{position:fixed;inset:0;background:rgba(15,42,92,.6);display:flex;align-items:center;justify-content:center;padding:12px;z-index:100}' +
    '.tc{background:#fff;color:#1b2433;border-radius:12px;width:100%;max-width:560px;max-height:90vh;display:flex;flex-direction:column;overflow:hidden;text-align:left;line-height:1.5}' +
    '.tc h3{margin:0;padding:12px 14px;background:#1f5fae;color:#fff;font-size:1.05rem;display:flex;justify-content:space-between;align-items:center;gap:8px}' +
    '.tc button{background:#8c1d2c;color:#fff;border:0;border-radius:8px;padding:6px 12px;font:inherit;cursor:pointer;flex:none}' +
    '.tc ol{margin:0;padding:6px 14px 12px 38px;overflow-y:auto}.tc li{padding:8px 0;border-bottom:1px solid #d3dae6}.tc small{display:block;color:#56627a;font-size:.9rem}';
  document.head.appendChild(css);
  var bg = null;
  function esc(v){ return String(v == null ? '' : v).replace(/[&<>"']/g, function(c){ return {'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]; }); }
  function close(){ if (bg){ bg.remove(); bg = null; } }
  list.addEventListener('click', function(){
    fetch('/leave/api/today').then(function(r){ return r.json(); }).then(function(j){
      if (!j.success || !j.rows.length) return;
      close();
      bg = document.createElement('div'); bg.className = 'tc-bg';
      bg.innerHTML = '<div class="tc" role="dialog" aria-modal="true"><h3><span>📅 ' + esc(j.date.split('-').reverse().join('/')) + ' — விடுப்பில் ' + j.count + ' பேர்</span><button type="button">✖ மூடு</button></h3><ol>' +
        j.rows.map(function(r){ return {r: r, name: String(r.label || '').replace(/\s*-\s*\d+\s*$/, '')}; })
          .sort(function(a, b){ return a.name.localeCompare(b.name, 'en', {sensitivity: 'base'}); })
          .map(function(x){ var r = x.r; return '<li><b>' + esc(x.name) + '</b><small>' + esc(r.library) + '</small><small>' + esc(r.typeLabel) + ' · ' + esc(r.detail) + '</small></li>'; }).join('') + '</ol></div>';
      bg.addEventListener('click', function(e){ if (e.target === bg || e.target.closest('button')) close(); });
      document.body.appendChild(bg);
      bg.querySelector('button').focus();
    }).catch(function(){ alert('விவரம் பெற இயலவில்லை. மீண்டும் முயற்சிக்கவும்.'); });
  });
  document.addEventListener('keydown', function(e){ if (e.key === 'Escape') close(); });
})();
