/**
 * 二级弹出菜单：点击按钮 → 显示厂商列表 → hover 厂商 → 右侧展开模型列表
 */
const ModelPicker = (() => {
  let _cache = {};
  let _openEl = null;

  async function fetchProviders(endpoint) {
    if (_cache[endpoint]) return _cache[endpoint];
    const r = await fetch(endpoint);
    _cache[endpoint] = await r.json();
    return _cache[endpoint];
  }

  function close() {
    if (_openEl) { _openEl.remove(); _openEl = null; }
    document.removeEventListener('click', _outsideClick);
    document.removeEventListener('keydown', _esc);
  }
  function _outsideClick(e) { if (_openEl && !_openEl.contains(e.target)) close(); }
  function _esc(e) { if (e.key === 'Escape') close(); }

  function buildMenu(providers, current, onSelect) {
    const menu = document.createElement('div');
    menu.className = 'mp-menu';
    menu.style.cssText = 'position:fixed;z-index:9999;background:#1c2230;border:1px solid #2b3446;border-radius:10px;padding:4px 0;min-width:140px;box-shadow:0 8px 32px #0008;font-size:13px';

    for (const p of providers) {
      const models = p.models || [];
      if (!models.length) continue;

      const item = document.createElement('div');
      item.className = 'mp-item';
      item.style.cssText = 'position:relative;padding:7px 12px;cursor:pointer;color:#cfd5df;display:flex;align-items:center;justify-content:space-between;transition:background .15s';
      item.innerHTML = `<span>${p.display||p.provider}</span><span style="color:#5b6675;font-size:11px">›</span>`;

      const sub = document.createElement('div');
      sub.className = 'mp-sub';
      sub.style.cssText = 'position:absolute;left:100%;top:-4px;background:#1c2230;border:1px solid #2b3446;border-radius:10px;padding:4px 0;min-width:160px;box-shadow:0 8px 32px #0008;display:none';

      for (const m of models) {
        const mid = typeof m === 'string' ? m : (m.id || m.name);
        const mlabel = typeof m === 'string' ? m : (m.name || m.id);
        const opt = document.createElement('div');
        opt.className = 'mp-opt';
        opt.style.cssText = 'padding:6px 14px;cursor:pointer;color:#cfd5df;display:flex;align-items:center;gap:6px;transition:background .15s';
        const isActive = current && current.model === mid;
        opt.innerHTML = (isActive ? '<span style="color:#57b86b">✓</span>' : '<span style="width:14px"></span>') + mlabel;
        opt.onmouseenter = () => opt.style.background = '#2a3a5a';
        opt.onmouseleave = () => opt.style.background = '';
        opt.onclick = (e) => { e.stopPropagation(); onSelect({ provider: p.provider, model: mid }); close(); };
        sub.appendChild(opt);
      }

      item.appendChild(sub);
      item.onmouseenter = () => {
        item.style.background = '#243050';
        sub.style.display = 'block';
      };
      item.onmouseleave = (e) => {
        if (!sub.contains(e.relatedTarget)) {
          item.style.background = '';
          sub.style.display = 'none';
        }
      };
      menu.appendChild(item);
    }
    return menu;
  }

  async function init(container, opts) {
    const { task, current, onChange, endpoint } = opts;
    const data = await fetchProviders(endpoint || '/api/available_models');
    const providers = (data.providers || []).filter(p => (p.models || []).length);
    const dispName = (provider, model) => {
      if (!model) return '';
      const p = providers.find(x => x.provider === provider);
      const m = p && (p.models || []).find(x => (typeof x === 'string' ? x : x.id) === model);
      return m ? (typeof m === 'string' ? m : (m.name || m.id)) : model;
    };

    const btn = document.createElement('button');
    btn.className = 'mp-btn';
    const curLabel = current?.label || (current?.model ? (dispName(current.provider, current.model) || current.model) : '选择模型');
    const lbl = document.createElement('span'); lbl.className = 'mp-lbl'; lbl.textContent = curLabel;
    lbl.style.cssText = 'overflow:hidden;text-overflow:ellipsis;white-space:nowrap;min-width:0';
    const chev = document.createElement('span'); chev.className = 'mp-chev'; chev.textContent = '\u25BE';
    chev.style.cssText = 'flex:0 0 auto;color:#78828f;font-size:10px;line-height:1';
    btn.appendChild(lbl); btn.appendChild(chev);
    btn.style.cssText = 'background:#1c2230;border:1px solid #2b3446;border-radius:7px;padding:6px 10px;color:#cfd5df;font-size:12.5px;cursor:pointer;white-space:nowrap;transition:border-color .2s;display:flex;align-items:center;justify-content:space-between;gap:8px;max-width:118px';
    btn.onmouseenter = () => btn.style.borderColor = '#4f8cff';
    btn.onmouseleave = () => btn.style.borderColor = '#2b3446';

    btn.onclick = (e) => {
      e.stopPropagation();
      if (_openEl) { close(); return; }
      const rect = btn.getBoundingClientRect();
      const menu = buildMenu(providers, container._current || current, (sel) => {
        container._current = sel;
        lbl.textContent = dispName(sel.provider, sel.model) || sel.model;
        if (onChange) onChange(sel);
      });
      menu.style.top = (rect.bottom + 4) + 'px';
      menu.style.left = rect.left + 'px';
      document.body.appendChild(menu);
      _openEl = menu;
      document.addEventListener('click', _outsideClick);
      document.addEventListener('keydown', _esc);
    };

    container._current = current;
    container._get = () => container._current || {};
    container.replaceChildren(btn);
  }

  function invalidate() { _cache = {}; }
  return { init, invalidate, close };
})();
