import * as THREE from 'three';
import { GLTFLoader } from 'three/addons/loaders/GLTFLoader.js';
import { OrbitControls } from 'three/addons/controls/OrbitControls.js';

const $ = (id) => document.getElementById(id);
const PAGE_SIZE = 200;

const TYPE_ZH = {
  Character: '角色', Mesh: '模型', Texture2D: '贴图', Sprite: '精灵图', AnimationClip: '动画片段',
  AudioClip: '音频片段', Material: '材质', Shader: '着色器', TextAsset: '文本资源',
  Font: '字体', Cubemap: '立方体贴图', VideoClip: '视频片段',
  MonoBehaviour: '脚本组件', ScriptableObject: '配置对象', GameObject: '游戏对象',
};
const zh = (t) => TYPE_ZH[t] || t;
const IMAGE_TYPES = ['Texture2D', 'Sprite', 'Cubemap'];
const EDITABLE_TYPES = ['TextAsset', 'MonoBehaviour', 'ScriptableObject', 'GameObject'];
const esc = (s) => String(s ?? '').replace(/[&<>"']/g, c =>
  ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));

const state = {
  detected: null, typeFilter: null, search: '', total: 0, items: [], page: 0,
  sortKey: null, sortDir: 1, thumbs: false,
  selected: new Set(), current: null, scanTimer: null, exportTimer: null, exportIds: [],
  favMode: false, favType: null, favorites: [], favIds: new Set(), favPending: null, favRenameKey: null,
  charParts: {}, meshSubdiv: new Map(),
};

let partsAid = null, partsTextured = false, partsTimer = null, partsAsset = null;
let curTextured = false, partsPreviewTimer = null;

function toast(msg, err = false) {
  const t = $('toast');
  t.textContent = msg;
  t.className = err ? 'err' : '';
  clearTimeout(t._timer);
  t._timer = setTimeout(() => t.classList.add('hidden'), 4000);
}
function showLoad(t) { $('loadText').textContent = t || '加载中…'; $('loadOverlay').classList.remove('hidden'); }
function setLoad(t) { $('loadText').textContent = t; }
function hideLoad() { $('loadOverlay').classList.add('hidden'); }
async function api(path, opts) {
  const r = await fetch(path, opts);
  if (!r.ok) {
    let detail = r.statusText;
    try { detail = (await r.json()).detail || detail; } catch {}
    throw new Error(detail);
  }
  return r;
}
const postJson = (path, body) =>
  api(path, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) });
function fmtSize(n) {
  if (n > 1048576) return (n / 1048576).toFixed(1) + ' MB';
  if (n > 1024) return (n / 1024).toFixed(1) + ' KB';
  return n + ' B';
}

// ---------------- 可拖拽分栏 ----------------
function initDividers() {
  const layout = $('layout');
  const savedSide = localStorage.getItem('ae_sideW');
  const savedPrev = localStorage.getItem('ae_prevW');
  if (savedSide) layout.style.setProperty('--sideW', savedSide);
  if (savedPrev) layout.style.setProperty('--prevW', savedPrev);
  else layout.style.setProperty('--prevW', Math.max(380, Math.round(innerWidth * 0.44)) + 'px');

  function bind(el, varName, sign, min, maxFn) {
    el.addEventListener('pointerdown', (e) => {
      e.preventDefault();
      el.classList.add('active');
      el.setPointerCapture(e.pointerId);
      const start = e.clientX;
      const cur = parseFloat(getComputedStyle(layout).getPropertyValue(varName)) || 0;
      const move = (ev) => {
        const delta = (ev.clientX - start) * sign;
        const val = Math.min(maxFn(), Math.max(min, cur + delta));
        layout.style.setProperty(varName, val + 'px');
        viewer?.resize?.();
      };
      const up = (ev) => {
        el.classList.remove('active');
        el.removeEventListener('pointermove', move);
        el.removeEventListener('pointerup', up);
        localStorage.setItem('ae_' + varName.slice(2), getComputedStyle(layout).getPropertyValue(varName).trim());
      };
      el.addEventListener('pointermove', move);
      el.addEventListener('pointerup', up);
    });
  }
  bind($('divLeft'), '--sideW', +1, 150, () => 400);
  bind($('divRight'), '--prevW', -1, 300, () => innerWidth - 420);
  addEventListener('resize', () => viewer?.resize?.());
}

// ---------------- 文件夹选择 ----------------
let folderCur = null, folderSel = null;
async function openFolder(startPath) {
  $('folderDialog').classList.remove('hidden');
  folderSel = null;
  await loadFolder(startPath || null);
}
async function loadFolder(path) {
  const qs = new URLSearchParams();
  if (path) qs.set('path', path);
  qs.set('all', $('folderResOnly').checked ? '0' : '1');
  const d = await (await api('/api/fs/list?' + qs)).json();
  folderCur = d.path;
  $('folderPath').textContent = d.path || '此电脑';
  $('folderUp').disabled = !d.parent;
  const ul = $('folderList');
  ul.innerHTML = '';
  if (!d.entries.length) ul.innerHTML = '<li class="empty">（空目录）</li>';
  for (const e of d.entries) {
    const li = document.createElement('li');
    const ico = e.type === 'drive' ? '💽' : e.type === 'file' ? (e.resource ? '📦' : '📄') : '📁';
    li.innerHTML = `<span class="ico">${ico}</span><span>${esc(e.name)}</span>`;
    if (e.type === 'file' && !e.resource) li.classList.add('dim');
    li.ondblclick = () => {
      if (e.type === 'file') chooseFolderEntry(e.path);
      else loadFolder(e.path);
    };
    li.onclick = () => {
      folderSel = e.path;
      [...ul.children].forEach(x => x.classList.remove('sel'));
      li.classList.add('sel');
    };
    ul.appendChild(li);
  }
}
$('folderResOnly').onchange = () => loadFolder(folderCur);
$('btnBrowse').onclick = () => openFolder($('pathInput').value.trim() || null);
$('folderUp').onclick = () => loadFolder(folderCur ? parentOf(folderCur) : null);
$('folderDrives').onclick = () => loadFolder(null);
$('folderCancel').onclick = () => { state._homePick = false; $('folderDialog').classList.add('hidden'); };
async function chooseFolderEntry(p) {
  if (!p) return toast('请选择一个文件夹或文件', true);
  $('pathInput').value = p;
  $('folderDialog').classList.add('hidden');
  await doDetect();
  if (state._homePick) {
    state._homePick = false;
    if (state.detected?.supported) { closeHome(); $('btnScan').click(); }
  }
}
$('folderChoose').onclick = () => chooseFolderEntry(folderSel || folderCur);
function parentOf(p) {
  const i = Math.max(p.lastIndexOf('\\'), p.lastIndexOf('/'));
  if (i <= 2) return null;
  return p.slice(0, i);
}

// ---------------- 识别 / 扫描 ----------------
function setProject(path) {
  const row = $('projRow');
  if (!path) { row.classList.add('hidden'); return; }
  const el = $('projName');
  const name = path.replace(/[\\/]+$/, '').split(/[\\/]/).pop() || path;
  el.textContent = '📦 ' + name;
  el.title = path;
  row.classList.remove('hidden');
}
function showEngineBadge(d) {
  const badge = $('engineBadge');
  const parts = [d.engine_label];
  if (d.unity_version) parts.push(d.unity_version);
  if (d.scripting_backend && d.scripting_backend !== 'unknown') parts.push(d.scripting_backend);
  if (d.asset_files) parts.push(`${d.asset_files.length} 个资源文件`);
  else if (d.asset_file_count != null) parts.push(`${d.asset_file_count} 个资源文件`);
  badge.textContent = parts.join(' · ');
  badge.classList.remove('hidden');
}
async function doDetect() {
  const path = $('pathInput').value.trim();
  if (!path) return toast('请输入或选择路径', true);
  showLoad('识别引擎 / 解包容器…');
  try {
    const d = await (await postJson('/api/detect', { path })).json();
    state.detected = d;
    if (d.engine) {
      showEngineBadge(d);
      $('btnScan').disabled = !d.supported;
      $('btnModguide').disabled = !d.supported;
      if (!d.supported) toast(d.notes?.join('；') || '该引擎暂不支持解析', true);
      else if (d.notes?.length) toast(d.notes.join('；'));
    } else {
      $('engineBadge').classList.add('hidden');
      $('btnScan').disabled = true;
      toast(d.error || '识别失败', true);
    }
  } catch (e) { toast(e.message, true); }
  finally { hideLoad(); }
}
$('btnDetect').onclick = doDetect;

$('btnScan').onclick = async () => {
  try {
    await postJson('/api/scan', {});
    $('btnScan').disabled = true;
    $('scanProgress').classList.remove('hidden');
    state.selected.clear();
    setProject(state.detected?.root || $('pathInput').value.trim());
    pollScan();
  } catch (e) { toast(e.message, true); }
};

function pollScan() {
  clearTimeout(state.scanTimer);
  state.scanTimer = setTimeout(async () => {
    const st = await (await api('/api/scan/status')).json();
    $('btnGallery').disabled = !st.asset_count;
    $('btnKp').disabled = !st.asset_count;
    const pct = st.total_files ? Math.round(st.done_files / st.total_files * 100) : 0;
    const p = $('scanProgress');
    p.querySelector('.bar').style.width = pct + '%';
    const pauseBtn = $('btnScanPause');
    if (st.state === 'running' || st.state === 'paused') {
      pauseBtn.classList.remove('hidden');
      pauseBtn.disabled = false;
      pauseBtn.textContent = st.state === 'paused' ? '继续' : '暂停';
      p.querySelector('.label').textContent = st.state === 'paused'
        ? `已暂停 ${st.done_files}/${st.total_files} · ${st.asset_count}`
        : `扫描中 ${st.done_files}/${st.total_files} · ${st.asset_count}`;
      state._pollN = (state._pollN || 0) + 1;
      if (st.asset_count && state._pollN % 4 === 0) {
        renderTypeList(st.type_counts); loadAssets(); $('btnExportAll').disabled = false;
      }
      return pollScan();
    }
    pauseBtn.classList.add('hidden');
    $('btnScan').disabled = false;
    if (st.state === 'error') return toast('扫描出错: ' + st.error, true);
    p.querySelector('.label').textContent = `完成 · ${st.asset_count} 资源`;
    renderTypeList(st.type_counts);
    loadAssets();
    loadFavorites();
    $('btnExportAll').disabled = false;
  }, 500);
}
$('btnScanPause').onclick = async () => {
  const btn = $('btnScanPause');
  btn.disabled = true;
  try {
    const action = btn.textContent === '暂停' ? 'pause' : 'resume';
    await postJson('/api/scan/' + action, {});
  } catch (e) { toast(e.message, true); }
  btn.disabled = false;
};

$('btnRemoveProject').onclick = async () => {
  if (!confirm('移除当前项目？\n将停止扫描/导出、清空资源清单与缓存并释放内存（收藏保留）。')) return;
  try { await postJson('/api/project/remove', {}); }
  catch (e) { return toast(e.message, true); }
  resetProjectUI();
  toast('项目已移除，内存已释放');
};
function resetProjectUI() {
  clearTimeout(state.scanTimer);
  clearTimeout(state.exportTimer);
  Object.assign(state, {
    detected: null, typeFilter: null, search: '', total: 0, items: [], page: 0,
    current: null, favMode: false, favType: null, sortKey: null, sortDir: 1, thumbs: false,
  });
  syncThumbsBtn();
  state.selected.clear();
  selRow = null;
  $('pathInput').value = '';
  $('projRow').classList.add('hidden');
  $('engineBadge').classList.add('hidden');
  $('scanProgress').classList.add('hidden');
  $('btnScanPause').classList.add('hidden');
  $('btnScan').disabled = true;
  $('btnExportAll').disabled = true;
  $('btnGallery').disabled = true;
  $('btnKp').disabled = true;
  $('btnModguide').disabled = true;
  closeGallery();
  closeKp();
  closeModguide();
  $('searchInput').value = '';
  $('checkAll').checked = false;
  for (const id of ['thName', 'thSize']) $(id).querySelector('.arrow').textContent = '';
  updateExportButtons();
  $('typeList').innerHTML = '<li class="empty">尚未扫描</li>';
  $('assetTbody').innerHTML = '<tr><td colspan="7" class="empty">选择游戏目录 → 识别引擎 → 扫描资源</td></tr>';
  $('listCount').textContent = '0 项';
  $('pageLabel').textContent = '1 / 1';
  $('btnPrev').disabled = $('btnNext').disabled = true;
  loadFavorites();
  hideAnimPanel();
  Object.assign(anim, { charId: null, clipName: '', clips: [], duration: 0, textured: false, seeking: false });
  previewToken++;
  destroyViewerCanvas();
  $('previewTitle').textContent = '预览';
  $('previewMeta').innerHTML = '';
  $('previewActions').innerHTML = '';
  $('previewBody').innerHTML = '<div class="placeholder">点击左侧资源进行预览</div>';
  $('exportDialog').classList.add('hidden');
  closeFavDialog();
  openHome();
}

function renderTypeList(counts) {
  const ul = $('typeList');
  ul.innerHTML = '';
  const total = Object.values(counts).reduce((a, b) => a + b, 0);
  const entries = [['全部', '', total, null],
    ...Object.entries(counts).sort((a, b) => b[1] - a[1]).map(([t, c]) => [zh(t), t, c, t])];
  for (const [label, en, cnt, type] of entries) {
    const li = document.createElement('li');
    li.innerHTML = `<span>${label}${en ? `<span class="en">${en}</span>` : ''}</span><span class="cnt">${cnt}</span>`;
    if (type === state.typeFilter) li.classList.add('active');
    li.onclick = () => {
      state.typeFilter = type; state.page = 0;
      state.favMode = false; state.favType = null;
      [...ul.children].forEach(x => x.classList.remove('active'));
      li.classList.add('active');
      [...$('favList').querySelectorAll('.fav-group')].forEach(x => x.classList.remove('active'));
      loadAssets();
    };
    ul.appendChild(li);
  }
}

// ---------------- 资源列表（全量加载元数据，排序后分页渲染） ----------------
async function loadAssets() {
  if (state.favMode) { applyFavList(); return; }
  const params = new URLSearchParams({ offset: 0, limit: 1000000, search: state.search });
  if (state.typeFilter) params.set('type', state.typeFilter);
  const d = await (await api('/api/assets?' + params)).json();
  state.items = d.items; state.total = d.total;
  renderTable();
}
function applyFavList() {
  const q = state.search.toLowerCase();
  let arr = state.favorites;
  if (state.favType) arr = arr.filter(a => a.type === state.favType);
  if (q) arr = arr.filter(a => (a.alias || '').toLowerCase().includes(q) || a.name.toLowerCase().includes(q));
  state.items = arr; state.total = arr.length;
  renderTable();
}
function extraText(a) {
  const e = a.extra || {};
  if (e.parts) return `${e.parts} 部件 · ${e.bones} 骨骼`;
  if (e.class) return e.class;
  if (e.width) return `${e.width}×${e.height}`;
  if (e.vertices) return `${e.vertices} 顶点`;
  if (e.length) return `${Number(e.length).toFixed(1)}s`;
  if (e.shader) return e.shader;
  if (e.sample_rate) return `${e.sample_rate} fps`;
  return '';
}
let selRow = null;
function sortedItems() {
  if (!state.sortKey) return state.items;
  const dir = state.sortDir;
  const arr = [...state.items];
  if (state.sortKey === 'name')
    arr.sort((a, b) => dir * a.name.localeCompare(b.name, 'zh-CN', { numeric: true, sensitivity: 'base' }));
  else
    arr.sort((a, b) => dir * (a.size - b.size));
  return arr;
}
function pageItems() {
  return sortedItems().slice(state.page * PAGE_SIZE, (state.page + 1) * PAGE_SIZE);
}
function bindSort(thId, key) {
  $(thId).onclick = () => {
    if (state.sortKey === key) state.sortDir = -state.sortDir;
    else { state.sortKey = key; state.sortDir = 1; }
    for (const [id, k] of [['thName', 'name'], ['thSize', 'size']]) {
      $(id).querySelector('.arrow').textContent =
        state.sortKey === k ? (state.sortDir === 1 ? ' ▲' : ' ▼') : '';
    }
    state.page = 0;
    $('assetTableWrap').scrollTop = 0;
    renderTable();
  };
}
bindSort('thName', 'name');
bindSort('thSize', 'size');
function buildRow(a) {
  const tr = document.createElement('tr');
  tr.dataset.id = a.id;
  if (state.current?.id === a.id) { tr.classList.add('selected'); selRow = tr; }
  const fav = state.favIds.has(a.id);
  const thumb = (state.thumbs && IMAGE_TYPES.includes(a.type))
    ? `<img class="thumb" loading="lazy" decoding="async" alt="" src="/api/thumbnail/${a.id}" onerror="this.remove()">`
    : '';
  const nameInner = a.alias
    ? `<div class="fav-name-cell"><span>${esc(a.alias)}</span><span class="orig">${esc(a.name)}</span></div>`
    : `<span class="name-text">${esc(a.name)}</span>`;
  const nameCell = `<td class="name" title="${esc(a.name)}"><div class="name-wrap">${nameInner}${thumb}</div></td>`;
  tr.innerHTML = `
    <td class="col-check"><input type="checkbox" ${state.selected.has(a.id) ? 'checked' : ''}></td>
    <td class="col-fav"><button class="fav-star ${fav ? 'on' : ''}" title="${fav ? '取消收藏' : '收藏'}">${fav ? '★' : '☆'}</button></td>
    ${nameCell}
    <td><span class="type-tag type-${a.type}" title="${a.type}">${zh(a.type)}</span></td>
    <td class="dim" title="${esc(a.file)}${a.container ? ' → ' + esc(a.container) : ''}">${esc(a.file)}</td>
    <td class="dim">${fmtSize(a.size)}</td>
    <td class="dim">${extraText(a)}</td>`;
  const cb = tr.querySelector('input');
  cb.onclick = (ev) => {
    ev.stopPropagation();
    cb.checked ? state.selected.add(a.id) : state.selected.delete(a.id);
    updateExportButtons();
  };
  tr.querySelector('.fav-star').onclick = (ev) => { ev.stopPropagation(); toggleFavorite(a); };
  tr.onclick = () => selectAsset(a);
  return tr;
}
function selectAsset(a) {
  state.current = a;
  selRow?.classList.remove('selected');
  const tr = document.querySelector(`#assetTbody tr[data-id="${a.id}"]`);
  if (tr) {
    tr.classList.add('selected');
    selRow = tr;
    tr.scrollIntoView({ block: 'nearest' });
  }
  showPreview(a);
}
function navigateList(dir) {
  const items = pageItems();
  if (!items.length) return;
  const idx = items.findIndex(x => x.id === state.current?.id);
  const ni = idx === -1 ? (dir > 0 ? 0 : items.length - 1) : idx + dir;
  if (ni < 0) {
    if (state.page === 0) return;
    state.page--; renderTable();
    const prev = pageItems();
    selectAsset(prev[prev.length - 1]);
  } else if (ni >= items.length) {
    if (state.page >= Math.ceil(state.total / PAGE_SIZE) - 1) return;
    state.page++; renderTable();
    selectAsset(pageItems()[0]);
  } else {
    selectAsset(items[ni]);
  }
}
document.addEventListener('keydown', (e) => {
  if (e.key !== 'ArrowUp' && e.key !== 'ArrowDown') return;
  const t = e.target;
  if (t && (t.isContentEditable || t.tagName === 'TEXTAREA' || t.tagName === 'SELECT' ||
      (t.tagName === 'INPUT' && t.type !== 'checkbox'))) return;
  if (!$('folderDialog').classList.contains('hidden') || !$('exportDialog').classList.contains('hidden') ||
      !$('favDialog').classList.contains('hidden') || !$('galleryOverlay').classList.contains('hidden') ||
      !$('editDialog').classList.contains('hidden')) return;
  e.preventDefault();
  navigateList(e.key === 'ArrowDown' ? 1 : -1);
});
function renderTable() {
  const tb = $('assetTbody');
  const wrap = $('assetTableWrap');
  const scroll = wrap.scrollTop;
  selRow = null;
  const pages = Math.max(1, Math.ceil(state.total / PAGE_SIZE));
  state.page = Math.min(state.page, pages - 1);
  const items = pageItems();
  tb.innerHTML = '';
  $('listCount').textContent = `${state.total} 项`;
  $('pageLabel').textContent = `${state.page + 1} / ${pages}`;
  $('btnPrev').disabled = state.page === 0;
  $('btnNext').disabled = state.page >= pages - 1;
  if (!items.length) {
    tb.innerHTML = '<tr><td colspan="7" class="empty">无匹配资源</td></tr>';
    $('checkAll').checked = false;
    return;
  }
  const frag = document.createDocumentFragment();
  for (const a of items) frag.appendChild(buildRow(a));
  tb.appendChild(frag);
  wrap.scrollTop = scroll;
  $('checkAll').checked = items.every(a => state.selected.has(a.id));
}
$('btnPrev').onclick = () => { state.page--; $('assetTableWrap').scrollTop = 0; renderTable(); };
$('btnNext').onclick = () => { state.page++; $('assetTableWrap').scrollTop = 0; renderTable(); };
$('checkAll').onclick = (ev) => {
  for (const a of pageItems()) ev.target.checked ? state.selected.add(a.id) : state.selected.delete(a.id);
  renderTable(); updateExportButtons();
};
let searchTimer;
$('searchInput').oninput = (ev) => {
  clearTimeout(searchTimer);
  searchTimer = setTimeout(() => { state.search = ev.target.value.trim(); state.page = 0; loadAssets(); }, 300);
};
function syncThumbsBtn() {
  const b = $('btnThumbs');
  b.classList.toggle('primary', state.thumbs);
  b.classList.toggle('ghost', !state.thumbs);
  b.textContent = state.thumbs ? '缩略图 开' : '缩略图 关';
}
$('btnThumbs').onclick = () => { state.thumbs = !state.thumbs; syncThumbsBtn(); renderTable(); };
function updateExportButtons() {
  $('btnExportSelected').textContent = `导出选中 (${state.selected.size})`;
  $('btnExportSelected').disabled = state.selected.size === 0;
}

// ---------------- 我的收藏 ----------------
function initSidebarToggles() {
  const apply = (title, list, open) => {
    list.classList.toggle('hidden', !open);
    title.classList.toggle('collapsed', !open);
  };
  const typeOpen = localStorage.getItem('ae_typeOpen') !== '0';  // 资源类型默认展开
  const favOpen = localStorage.getItem('ae_favOpen') === '1';    // 我的收藏默认收起
  apply($('typeTitle'), $('typeList'), typeOpen);
  apply($('favTitle'), $('favList'), favOpen);
  $('typeTitle').onclick = () => {
    const open = $('typeList').classList.contains('hidden');
    apply($('typeTitle'), $('typeList'), open);
    localStorage.setItem('ae_typeOpen', open ? '1' : '0');
  };
  $('favTitle').onclick = () => {
    const open = $('favList').classList.contains('hidden');
    apply($('favTitle'), $('favList'), open);
    localStorage.setItem('ae_favOpen', open ? '1' : '0');
  };
  try { state.favGroupOpen = JSON.parse(localStorage.getItem('ae_favGroups') || '{}'); }
  catch { state.favGroupOpen = {}; }
}
function favGroupOpen(type) { return state.favGroupOpen[type] !== false; }
function setFavGroupOpen(type, open) {
  state.favGroupOpen[type] = open;
  localStorage.setItem('ae_favGroups', JSON.stringify(state.favGroupOpen));
}
async function loadFavorites() {
  try {
    const d = await (await api('/api/favorites')).json();
    state.favorites = d.items || [];
    state.favIds = new Set(state.favorites.map(f => f.id));
  } catch { state.favorites = []; state.favIds = new Set(); }
  renderFavMenu();
  if (state.favMode) applyFavList();
}
function renderFavMenu() {
  const ul = $('favList');
  $('favCount').textContent = state.favorites.length ? ` (${state.favorites.length})` : '';
  ul.innerHTML = '';
  if (!state.favorites.length) { ul.innerHTML = '<li class="empty">暂无收藏</li>'; return; }
  const groups = {};
  for (const f of state.favorites) (groups[f.type] ||= []).push(f);
  const order = Object.keys(groups).sort((a, b) => groups[b].length - groups[a].length);
  for (const type of order) {
    const items = groups[type];
    const open = favGroupOpen(type);
    const g = document.createElement('li');
    g.className = 'fav-group' + (state.favMode && state.favType === type ? ' active' : '');
    g.innerHTML = `<span class="chev ${open ? '' : 'closed'}">▾</span><span class="glabel">${zh(type)}</span><span class="cnt">${items.length}</span>`;
    g.title = '单击展开/收起，双击在列表中查看';
    const sub = document.createElement('ul');
    sub.className = 'fav-items' + (open ? '' : ' hidden');
    g.onclick = () => {
      const o = !favGroupOpen(type);
      setFavGroupOpen(type, o);
      sub.classList.toggle('hidden', !o);
      g.querySelector('.chev').classList.toggle('closed', !o);
    };
    g.ondblclick = () => enterFavMode(type);
    ul.appendChild(g);
    for (const f of items) {
      const li = document.createElement('li');
      li.className = 'fav-item';
      li.innerHTML = `<span class="star">★</span><span class="alias" title="原名：${esc(f.name)}（双击重命名）">${esc(f.alias)}</span><span class="rn" title="重命名">✎</span><span class="rm" title="取消收藏">✕</span>`;
      li.onclick = () => selectAsset(f);
      li.ondblclick = () => openRenameDialog(f);
      li.querySelector('.rn').onclick = (ev) => { ev.stopPropagation(); openRenameDialog(f); };
      li.querySelector('.rm').onclick = (ev) => { ev.stopPropagation(); removeFavorite(f.fav_key); };
      sub.appendChild(li);
    }
    ul.appendChild(sub);
  }
}
function enterFavMode(type) {
  state.favMode = true; state.favType = type; state.page = 0; state.typeFilter = null;
  [...$('typeList').children].forEach(x => x.classList.remove('active'));
  renderFavMenu();
  loadAssets();
}
function favKeyOf(a) {
  const f = state.favorites.find(x => x.id === a.id);
  return f ? f.fav_key : null;
}
function toggleFavorite(a) {
  if (state.favIds.has(a.id)) { const k = favKeyOf(a); if (k) removeFavorite(k); }
  else openFavDialog(a);
}
function openFavDialog(a) {
  state.favPending = a; state.favRenameKey = null;
  $('favDialogTitle').textContent = '收藏资源';
  $('favConfirm').textContent = '收藏';
  $('favOrigName').textContent = a.name;
  $('favAlias').value = a.alias || a.name;
  $('favDialog').classList.remove('hidden');
  setTimeout(() => { $('favAlias').focus(); $('favAlias').select(); }, 30);
}
function openRenameDialog(f) {
  state.favPending = null; state.favRenameKey = f.fav_key;
  $('favDialogTitle').textContent = '重命名收藏';
  $('favConfirm').textContent = '保存';
  $('favOrigName').textContent = f.name;
  $('favAlias').value = f.alias;
  $('favDialog').classList.remove('hidden');
  setTimeout(() => { $('favAlias').focus(); $('favAlias').select(); }, 30);
}
function closeFavDialog() {
  $('favDialog').classList.add('hidden');
  state.favPending = null; state.favRenameKey = null;
}
async function confirmFavorite() {
  const alias = $('favAlias').value.trim();
  if (!alias) return toast('请填写收藏名称', true);
  try {
    if (state.favRenameKey) {
      await postJson('/api/favorites/rename', { key: state.favRenameKey, alias });
      closeFavDialog();
      await loadFavorites();
      renderTable();
      toast('已重命名：' + alias);
    } else {
      const a = state.favPending;
      if (!a) return;
      await postJson('/api/favorites', { aid: a.id, alias });
      closeFavDialog();
      await loadFavorites();
      renderTable();
      toast('已收藏：' + alias);
    }
  } catch (e) { toast(e.message, true); }
}
async function removeFavorite(key) {
  try {
    await postJson('/api/favorites/remove', { key });
    await loadFavorites();
    renderTable();
    toast('已取消收藏');
  } catch (e) { toast(e.message, true); }
}
$('favConfirm').onclick = confirmFavorite;
$('favCancel').onclick = closeFavDialog;
$('favAlias').addEventListener('keydown', e => {
  if (e.key === 'Enter') confirmFavorite();
  if (e.key === 'Escape') closeFavDialog();
});
$('favDialog').addEventListener('click', e => { if (e.target === $('favDialog')) closeFavDialog(); });

// ---------------- 3D 预览 ----------------
let viewer = null;
const anim = {
  active: false, charId: null, clipId: null, clipName: '', textured: false,
  action: null, duration: 0, clips: [], scanTimer: null, seeking: false,
  mode: 'manual', binds: [], manual: [], manualTimer: null,
};
function initViewer() {
  if (viewer) return viewer;
  const body = $('previewBody');
  const renderer = new THREE.WebGLRenderer({ antialias: true, alpha: true, preserveDrawingBuffer: true });
  renderer.setPixelRatio(Math.min(devicePixelRatio, 2));
  const scene = new THREE.Scene();
  scene.background = new THREE.Color(0x191c22);
  const camera = new THREE.PerspectiveCamera(50, 1, 0.001, 5000);
  const controls = new OrbitControls(camera, renderer.domElement);
  controls.enableDamping = true;
  scene.add(new THREE.HemisphereLight(0xffffff, 0x556677, 1.4));
  const key = new THREE.DirectionalLight(0xffffff, 2.0); key.position.set(3, 5, 4); scene.add(key);
  const fill = new THREE.DirectionalLight(0x88aaff, 0.7); fill.position.set(-4, 2, -3); scene.add(fill);
  const grid = new THREE.GridHelper(10, 20, 0x334455, 0x2a2e37); scene.add(grid);
  const root = new THREE.Group(); scene.add(root);
  const v = { renderer, scene, camera, controls, root, grid, mixer: null, boneViz: null, current: null,
              wireframe: false };
  // 按包围球 + 水平/垂直视场角中较小者计算取景距离，窄画布也不会裁切模型
  v.fitDistance = () => {
    const fovV = THREE.MathUtils.degToRad(camera.fov);
    const fovH = 2 * Math.atan(Math.tan(fovV / 2) * camera.aspect);
    return (v._radius || 1) / Math.sin(Math.min(fovV, fovH) / 2) * 1.05;
  };
  v.resize = () => {
    const w = body.clientWidth, h = body.clientHeight;
    if (!w || !h) return;
    renderer.setSize(w, h);
    camera.aspect = w / h; camera.updateProjectionMatrix();
    if (v.current && v._radius) {
      // 画布比例变化后沿当前视线方向重新取景，保持角度、保证完整可见
      const dir = camera.position.clone().sub(controls.target);
      if (dir.lengthSq() > 1e-12)
        camera.position.copy(controls.target).add(dir.normalize().multiplyScalar(v.fitDistance()));
    }
  };
  new ResizeObserver(v.resize).observe(body);
  v.clear = () => {
    v.mixer = null; v.boneViz = null; v.current = null;
    while (v.root.children.length) {
      const c = v.root.children[0];
      v.root.remove(c);
      c.traverse?.(o => {
        o.geometry?.dispose?.();
        if (o.material) (Array.isArray(o.material) ? o.material : [o.material]).forEach(m => {
          for (const k of Object.keys(m)) { const t = m[k]; if (t && t.isTexture) t.dispose(); }
          m.dispose();
        });
      });
    }
  };
  v.applyWireframe = () => {
    const on = !!v.wireframe;
    v.root.traverse(o => {
      if (!o.isMesh || !o.material || o.userData.noWireframe) return;
      (Array.isArray(o.material) ? o.material : [o.material]).forEach(m => {
        if (m && 'wireframe' in m) m.wireframe = on;
      });
    });
  };
  v.toggleWireframe = () => { v.wireframe = !v.wireframe; v.applyWireframe(); return v.wireframe; };
  v.frame = (obj, keepCam = false) => {
    v.current = obj;
    const box = new THREE.Box3().setFromObject(obj);
    if (box.isEmpty()) return;
    const size = box.getSize(new THREE.Vector3());
    const center = box.getCenter(new THREE.Vector3());
    const maxDim = Math.max(size.x, size.y, size.z) || 1;
    obj.position.sub(center);
    v._radius = size.length() / 2 || 1;
    v.grid.scale.setScalar(maxDim / 10);
    v.grid.position.y = -size.y / 2;
    if (keepCam) return;   // 切换细分级别时保持视角，只重新居中
    const dist = v.fitDistance();
    camera.position.set(dist * 0.55, dist * 0.4, dist * 0.73);
    camera.near = maxDim / 1000; camera.far = maxDim * 100 + dist * 2;
    camera.updateProjectionMatrix();
    controls.target.set(0, 0, 0); controls.update();
  };
  const clock = new THREE.Clock();
  renderer.setAnimationLoop(() => {
    const dt = clock.getDelta();
    if (v.mixer) v.mixer.update(dt);
    if (v.boneViz) v.boneViz.update();
    animFrameUpdate();
    controls.update();
    renderer.render(scene, camera);
  });
  viewer = v;
  return v;
}
const gltfLoader = new GLTFLoader();
const parseGLB = (buf) => new Promise((res, rej) => gltfLoader.parse(buf, '', res, rej));

function mountCanvas() {
  const v = initViewer();
  $('previewBody').innerHTML = '';
  $('previewBody').appendChild(v.renderer.domElement);
  v.resize();
  return v;
}
function showPreviewLoading(text = '加载中…') {
  hidePreviewLoading();
  const el = document.createElement('div');
  el.className = 'spinner'; el.id = 'previewLoading'; el.textContent = text;
  $('previewBody').appendChild(el);
}
function hidePreviewLoading() {
  document.getElementById('previewLoading')?.remove();
}
async function showMeshPreview(a, token, opts = {}) {
  const { refresh = false, textured = false, keepView = false } = opts;
  curTextured = textured;
  hideAnimPanel();
  const v = mountCanvas();
  showPreviewLoading(textured ? '贴图加载中…' : '模型加载中…');
  const q = [];
  if (refresh) q.push('refresh=1');
  if (textured) q.push('textured=1');
  if (a.type === 'Character') {
    const ex = state.charParts[a.id]?.excluded;
    if (ex && ex.size) q.push('exclude=' + encodeURIComponent([...ex].join(',')));
  }
  // 已设细分等级 → 预览直接渲染细分后的网格（与导出几何一致）
  const pl = previewPartLevels(a);
  if (Object.keys(pl).length) q.push('part_levels=' + encodeURIComponent(JSON.stringify(pl)));
  const url = `/api/preview/${a.id}` + (q.length ? '?' + q.join('&') : '');
  let gltf;
  try {
    const buf = await (await api(url)).arrayBuffer();
    gltf = await parseGLB(buf);
    if (token !== previewToken) return;
    v.clear();
    v.root.add(gltf.scene);
    v.frame(gltf.scene, keepView);
    v.applyWireframe();
    updateSubdivBadge(a, gltf.scene);
  } finally {
    hidePreviewLoading();
  }
  const actions = [
    { label: '线框', primary: v.wireframe, title: '实体 / 线框切换（开关状态在切换资源、素模/贴图、刷新后保留）',
      fn: (btn) => { btn.classList.toggle('primary', v.toggleWireframe()); } },
    { label: '重置视角', fn: () => v.current && v.frame(v.current) },
  ];
  if (a.type === 'Character') {
    actions.unshift({ label: '角色组装', fn: async (btn) => {
      btn.disabled = true; btn.textContent = '组装中…';
      try {
        await showMeshPreview(a, ++previewToken, { refresh: true, textured });
      } catch (e) {
        btn.disabled = false; btn.textContent = '角色组装';
        alert('组装失败：' + e.message);
      }
    }});
    actions.unshift({ label: '动画播放', fn: () => openAnimPanel(a, textured) });
    const hidden = state.charParts[a.id]?.excluded?.size || 0;
    actions.unshift({ label: hidden ? `当前部件·隐${hidden}` : '当前部件',
                      fn: (btn) => togglePartsPanel(a, textured, btn) });
  }
  if (a.type === 'Mesh' || a.type === 'Character') {
    actions.unshift({ label: textured ? '素模' : '材质贴图', fn: async (btn) => {
      btn.disabled = true; const old = btn.textContent; btn.textContent = '加载中…';
      try {
        await showMeshPreview(a, ++previewToken, { textured: !textured });
      } catch (e) {
        btn.disabled = false; btn.textContent = old;
        alert('贴图加载失败：' + e.message);
      }
    }});
  }
  setPreviewActions(a, actions);
  if (a.type === 'Character') {
    syncPartsBtn(a);
    maybeAddQuickSubdiv(a, token);
  } else if (a.type === 'Mesh') {
    maybeAddQuickSubdiv(a, token);   // 单网格模型：交互区直接给细分
  }
}
function buildBoneViz(v, scene) {
  const nodes = [];
  scene.traverse(o => { if (o.isBone || o.type === 'Object3D' || o.isGroup) nodes.push(o); });
  const pairs = [];
  const mat = new THREE.MeshBasicMaterial({ color: 0xe8b34b });
  const geo = new THREE.SphereGeometry(0.012, 8, 8);
  for (const n of nodes) {
    const dot = new THREE.Mesh(geo, mat);
    dot.userData.noWireframe = true;  // 线框模式下骨骼标记球保持实体，便于辨认
    n.add(dot);
    if (n.parent && nodes.includes(n.parent)) pairs.push([n.parent, n]);
  }
  const lineGeo = new THREE.BufferGeometry();
  lineGeo.setAttribute('position', new THREE.BufferAttribute(new Float32Array(pairs.length * 6), 3));
  const lines = new THREE.LineSegments(lineGeo, new THREE.LineBasicMaterial({ color: 0x4f8cff }));
  lines.frustumCulled = false;
  const wp = new THREE.Vector3();
  return {
    lines,
    update() {
      const arr = lineGeo.attributes.position.array;
      pairs.forEach(([p, c], i) => {
        p.getWorldPosition(wp); arr.set([wp.x, wp.y, wp.z], i * 6);
        c.getWorldPosition(wp); arr.set([wp.x, wp.y, wp.z], i * 6 + 3);
      });
      lineGeo.attributes.position.needsUpdate = true;
    },
    dispose() { lines.geometry.dispose(); lines.material.dispose(); geo.dispose(); mat.dispose(); },
  };
}
async function showAnimPreview(a, token) {
  const r = await api(`/api/preview/${a.id}`);
  const ct = r.headers.get('content-type') || '';
  if (ct.includes('gltf-binary')) {
    const v = mountCanvas();
    showPreviewLoading('动画加载中…');
    let gltf;
    try {
      gltf = await parseGLB(await r.arrayBuffer());
      if (token !== previewToken) return;
      v.clear();
      v.root.add(gltf.scene);
      const viz = buildBoneViz(v, gltf.scene);
      v.root.add(viz.lines);
      v.boneViz = viz;
      v.frame(gltf.scene);
      v.applyWireframe();
    } finally {
      hidePreviewLoading();
    }
    if (gltf.animations.length) {
      v.mixer = new THREE.AnimationMixer(gltf.scene);
      const action = v.mixer.clipAction(gltf.animations[0]);
      action.play();
      setPreviewActions(a, [
        { label: '暂停/播放', fn: () => { action.paused = !action.paused; } },
        { label: '线框', primary: v.wireframe, title: '实体 / 线框切换',
          fn: (btn) => { btn.classList.toggle('primary', v.toggleWireframe()); } },
        { label: '重置视角', fn: () => v.current && v.frame(v.current) },
      ]);
    }
  } else {
    const d = await r.json();
    if (token !== previewToken) return;
    showHumanoidInfo(a, d.info || d);
  }
}
function showHumanoidInfo(a, info) {
  destroyViewerCanvas();
  const dur = info.stop_time ?? '?';
  $('previewBody').innerHTML = `
    <div class="anim-note">
      <h4>Humanoid 肌肉动画</h4>
      <p>名称：<b>${info.name}</b></p>
      <p>时长：${Number(dur).toFixed(2)}s · 采样率：${info.sample_rate} fps</p>
      <p>肌肉曲线：${info.muscle_curves ?? '?'} · 绑定：${info.bindings ?? '?'} · 事件：${info.events ?? 0}</p>
      <p style="margin-top:10px">该动画以 Humanoid 肌肉空间存储，导出为无损 JSON（含绑定与全部曲线数据）。骨骼重定向预览需 Avatar 数据，列入后续版本。</p>
    </div>`;
  setPreviewActions(a);
}
function destroyViewerCanvas() { if (viewer) { viewer.clear(); viewer.boneViz?.dispose?.(); } }
function setPreviewActions(a, extra = []) {
  const box = $('previewActions');
  box.innerHTML = '';
  for (const { label, fn, primary, title } of extra) {
    const b = document.createElement('button');
    b.className = 'btn small' + (primary ? ' primary' : '');
    if (title) b.title = title;
    b.textContent = label;
    b.onclick = () => fn(b);
    box.appendChild(b);
  }
  const exp = document.createElement('button');
  exp.className = 'btn small primary'; exp.textContent = '导出此资源';
  exp.onclick = () => openExportDialog([a.id]);
  box.appendChild(exp);
}

// ---------------- 角色当前部件 ----------------
function partsExcludeQuery(aid) {
  const ex = state.charParts[aid]?.excluded;
  return ex && ex.size ? '&exclude=' + encodeURIComponent([...ex].join(',')) : '';
}
function syncPartsBtn(a) {
  const open = partsAid === a.id && !$('partsPanel').classList.contains('hidden');
  [...$('previewActions').children].forEach(b => {
    if (b.textContent.startsWith('当前部件')) b.classList.toggle('primary', open);
  });
}
// 单一模型（单网格 Mesh / 单部件或未拆分角色）：交互区直接给细分等级
async function maybeAddQuickSubdiv(a, token) {
  let map, key, hint;
  if (a.type === 'Mesh') {
    if (!state.meshSubdiv) state.meshSubdiv = new Map();
    map = state.meshSubdiv;
    key = 'a' + a.id;   // 单网格没有部件标识，用 "a<id>" 作为整体细分键（后端同名约定）
    hint = '该资源是单一网格模型，可直接选择细分等级：预览与导出同时生效（预览为细分后的无贴图网格）';
  } else {
    let rec = state.charParts[a.id];
    if (!rec) {
      try {
        const d = await (await api(`/api/character_parts/${a.id}`)).json();
        if (token !== previewToken) return;
        rec = state.charParts[a.id] = { parts: d.parts || [], excluded: new Set(), subdiv: new Map() };
      } catch { return; }
    }
    if (token !== previewToken) return;
    if (!rec.subdiv) rec.subdiv = new Map();
    const parts = rec.parts || [];
    if (!parts.length) {
      map = rec.subdiv; key = 'a' + a.id;
      hint = '该角色没有可拆分部件（整体模型），可直接选择细分等级：预览与导出同时生效（预览为细分后的无贴图网格）';
    } else if (parts.length === 1) {
      map = rec.subdiv; key = parts[0].id;
      hint = `该模型只有一个部件（${parts[0].name}），可直接选择细分等级：预览与导出同时生效（预览为细分后的无贴图网格）`;
    } else {
      return;  // 多部件交给「当前部件」面板逐个设置
    }
  }
  const box = $('previewActions');
  if (box.querySelector('.quick-subdiv')) return;
  const wrap = document.createElement('span');
  wrap.className = 'quick-subdiv';
  wrap.title = hint;
  const lab = document.createElement('span');
  lab.textContent = '细分';
  const sel = document.createElement('select');
  sel.className = 'parts-subdiv';
  for (const [v, label] of [[0, '原始'], [1, '×4'], [2, '×16'], [3, '×64']]) {
    const o = document.createElement('option');
    o.value = v; o.textContent = label;
    sel.appendChild(o);
  }
  const lv = map.get(key) || 0;
  sel.value = String(lv);
  sel.classList.toggle('lv', lv > 0);
  sel.onchange = () => {
    const v = Number(sel.value) || 0;
    if (v) map.set(key, v); else map.delete(key);
    sel.classList.toggle('lv', v > 0);
    if (a.type === 'Character' && partsAid === a.id
        && !$('partsPanel').classList.contains('hidden')) renderPartsList(a);
    reloadForSubdiv(a);   // 细分后重新加载渲染，立即看到效果
  };
  wrap.append(lab, sel);
  const exp = [...box.children].find(b => b.textContent === '导出此资源');
  if (exp) box.insertBefore(wrap, exp); else box.appendChild(wrap);
}
function syncQuickSubdiv(a) {
  const wrap = $('previewActions').querySelector('.quick-subdiv');
  const rec = state.charParts[a.id];
  if (!wrap || !rec?.subdiv) return;
  const parts = rec.parts || [];
  let key = null;
  if (parts.length === 1) key = parts[0].id;
  else if (!parts.length) key = 'a' + a.id;
  if (!key) return;
  const sel = wrap.querySelector('select');
  const lv = rec.subdiv.get(key) || 0;
  sel.value = String(lv);
  sel.classList.toggle('lv', lv > 0);
}
async function togglePartsPanel(a, textured, btn) {
  const panel = $('partsPanel');
  if (partsAid === a.id && !panel.classList.contains('hidden')) {
    panel.classList.add('hidden'); syncPartsBtn(a); return;
  }
  partsAid = a.id; partsAsset = a; partsTextured = textured;
  panel.classList.remove('hidden');
  syncPartsBtn(a);
  let rec = state.charParts[a.id];
  if (!rec) {
    $('partsCount').textContent = '…';
    $('partsList').innerHTML = '<div class="parts-empty">加载部件…</div>';
    try {
      const d = await (await api(`/api/character_parts/${a.id}`)).json();
      if (partsAid !== a.id) return;
      rec = state.charParts[a.id] = { parts: d.parts || [], excluded: new Set(), subdiv: new Map() };
    } catch (e) {
      $('partsList').innerHTML = `<div class="parts-empty">加载失败：${esc(e.message)}</div>`;
      return;
    }
  }
  renderPartsList(a);
}
function renderPartsList(a) {
  const rec = state.charParts[a.id];
  const list = $('partsList');
  if (!rec) { list.innerHTML = ''; $('partsCount').textContent = '0'; return; }
  if (!rec.subdiv) rec.subdiv = new Map();
  $('partsCount').textContent = rec.parts.length;
  list.innerHTML = '';
  if (!rec.parts.length) {
    list.innerHTML = '<div class="parts-empty">该角色无可拆分部件</div>';
    return;
  }
  for (const p of rec.parts) {
    const off = rec.excluded.has(p.id);
    const row = document.createElement('label');
    row.className = 'parts-row' + (off ? ' off' : '');
    const cb = document.createElement('input');
    cb.type = 'checkbox'; cb.checked = !off;
    cb.onchange = () => {
      if (cb.checked) rec.excluded.delete(p.id); else rec.excluded.add(p.id);
      row.classList.toggle('off', !cb.checked);
      schedulePartsApply(a);
    };
    const nm = document.createElement('span');
    nm.className = 'parts-name'; nm.textContent = p.name; nm.title = p.mesh || p.name;
    // 部件级导出细分（仅 OBJ / 3MF）
    const sub = document.createElement('select');
    sub.className = 'parts-subdiv';
    sub.title = '细分等级：预览与导出同时生效（×4 / ×16 / ×64）';
    for (const [v, label] of [[0, '原始'], [1, '×4'], [2, '×16'], [3, '×64']]) {
      const o = document.createElement('option');
      o.value = v; o.textContent = label;
      sub.appendChild(o);
    }
    const lv = rec.subdiv.get(p.id) || 0;
    sub.value = String(lv);
    sub.classList.toggle('lv', lv > 0);
    sub.onclick = e => e.stopPropagation();
    sub.onchange = () => {
      const v = Number(sub.value) || 0;
      if (v) rec.subdiv.set(p.id, v); else rec.subdiv.delete(p.id);
      sub.classList.toggle('lv', v > 0);
      syncQuickSubdiv(a);  // 单部件模型：面板与交互区的选择保持一致
      schedulePartsPreview(a);  // 按该等级重新加载渲染
    };
    const meta = document.createElement('span');
    meta.className = 'parts-meta';
    meta.textContent = `${Number(p.vertices).toLocaleString()} 顶点` + (p.bones ? ` · ${p.bones} 骨` : '');
    row.append(cb, nm, sub, meta);
    list.appendChild(row);
  }
}
function sceneTriCount(root) {
  let n = 0;
  root.traverse(o => {
    if (o.isMesh && o.geometry) {
      const g = o.geometry;
      n += (g.index ? g.index.count : (g.attributes.position?.count || 0)) / 3;
    }
  });
  return Math.round(n);
}
function updateSubdivBadge(a, scene) {
  // 预览区标注当前渲染的细分级别与实际面数，确认细分确实生效
  const meta = $('previewMeta');
  if (!meta) return;
  meta.querySelector('.subdiv-sep')?.remove();
  meta.querySelector('.subdiv-badge')?.remove();
  const levels = Object.values(previewPartLevels(a));
  if (!levels.length) return;
  const uniq = [...new Set(levels)].sort((x, y) => x - y);
  const lvText = uniq.length === 1 ? `×${4 ** uniq[0]}` : '按部件';
  const badge = document.createElement('span');
  badge.className = 'subdiv-badge';
  badge.textContent = `细分 ${lvText} · ${sceneTriCount(scene).toLocaleString()} 面`;
  const sep = document.createElement('span');
  sep.className = 'subdiv-sep';
  sep.textContent = ' · ';
  meta.append(sep, badge);
}
function previewPartLevels(a) {
  const out = {};
  if (a.type === 'Character') {
    const rec = state.charParts[a.id];
    if (rec?.subdiv) for (const [k, lv] of rec.subdiv) if (lv > 0) out[k] = lv;
  } else if (a.type === 'Mesh') {
    const lv = state.meshSubdiv?.get('a' + a.id) || 0;
    if (lv > 0) out['a' + a.id] = lv;
  }
  return out;
}
function reloadForSubdiv(a) {
  // 改细分后重新加载并渲染，让细分效果立刻可见（保持当前视角）
  if (state.current?.id !== a.id) return;
  showMeshPreview(a, ++previewToken, { textured: curTextured, keepView: true });
}
function schedulePartsPreview(a) {
  clearTimeout(partsPreviewTimer);
  partsPreviewTimer = setTimeout(() => reloadForSubdiv(a), 320);
}
function collectPartLevels() {
  // 汇总所有角色的部件细分设置 → { "cab:pid": 等级 }，随导出请求提交
  const out = {};
  for (const rec of Object.values(state.charParts)) {
    if (!rec?.subdiv) continue;
    for (const [pid, lv] of rec.subdiv) if (lv > 0) out[pid] = lv;
  }
  // 单网格模型用 "a<id>" 作为整体细分键（与后端约定一致）
  for (const [k, lv] of state.meshSubdiv || []) if (lv > 0) out[k] = lv;
  return out;
}
function schedulePartsApply(a) {
  clearTimeout(partsTimer);
  partsTimer = setTimeout(() => applyPartsSelection(a), 160);
}
async function applyPartsSelection(a) {
  const rec = state.charParts[a.id];
  if (!rec) return;
  if (rec.parts.length && rec.excluded.size >= rec.parts.length) {
    hideAnimPanel();
    destroyViewerCanvas();
    $('previewBody').innerHTML =
      '<div class="placeholder">所有部件已取消勾选<br>勾选任意部件以重新组装角色</div>';
    syncPartsBtn(a);
    return;
  }
  try {
    if (anim.active && anim.charId === a.id && anim.clipId != null) {
      await loadClip(anim.clipId, anim.clipName);
    } else {
      const textured = anim.active && anim.charId === a.id ? anim.textured : partsTextured;
      await showMeshPreview(a, ++previewToken, { textured });
    }
  } catch (e) {
    toast('部件更新失败：' + e.message, true);
  }
  syncPartsBtn(a);
}
$('partsAll').onclick = () => {
  const rec = state.charParts[partsAid];
  if (!rec || !partsAsset) return;
  rec.excluded.clear();
  renderPartsList(partsAsset); schedulePartsApply(partsAsset);
};
$('partsNone').onclick = () => {
  const rec = state.charParts[partsAid];
  if (!rec || !partsAsset) return;
  rec.excluded = new Set(rec.parts.map(p => p.id));
  renderPartsList(partsAsset); schedulePartsApply(partsAsset);
};
$('partsClose').onclick = () => {
  $('partsPanel').classList.add('hidden');
  if (partsAsset) syncPartsBtn(partsAsset);
};

// ---------------- 角色动画播放 ----------------
function hideAnimPanel() {
  anim.active = false; anim.action = null; anim.clipId = null;
  clearTimeout(anim.scanTimer);
  $('animPanel').classList.add('hidden');
  $('animDropdown').classList.add('hidden');
}
function openAnimPanel(a, textured) {
  anim.active = true; anim.charId = a.id; anim.textured = textured;
  anim.clipId = null; anim.clipName = ''; anim.action = null; anim.clips = [];
  $('animPanel').classList.remove('hidden');
  $('animClipBtn').textContent = '选择动画 ▾';
  $('animPlay').disabled = true; $('animSeek').disabled = true;
  $('animExportFrame').disabled = true;
  $('animTime').textContent = '--';
  $('animSearch').value = '';
  $('animList').innerHTML = '';
  $('animDropdown').classList.remove('hidden');
  anim.mode = 'manual'; anim.binds = []; anim.manual = [];
  $('animModeManual').classList.add('primary');
  $('animModeMatch').classList.remove('primary');
  $('animScanState').textContent = '手动选择动画直接播放并绑定，无需等待匹配检索';
  loadBinds(); loadManual('');
}
function pollClips() {
  clearTimeout(anim.scanTimer);
  anim.scanTimer = setTimeout(async () => {
    if (!anim.active) return;
    let st;
    try { st = await (await api(`/api/character_clips/${anim.charId}`)).json(); }
    catch (e) { $('animScanState').textContent = '加载失败：' + e.message; return; }
    if (!anim.active) return;
    if (st.state === 'running') {
      $('animScanState').textContent = `正在搜索兼容动画… ${st.done}/${st.total}`;
      return pollClips();
    }
    if (st.state === 'error') { $('animScanState').textContent = '搜索出错：' + st.error; return; }
    anim.clips = st.results || [];
    $('animScanState').textContent = `共 ${anim.clips.length} 个兼容动画（★ 为本角色推荐）`;
    renderAnimList();
  }, 400);
}
function renderAnimList() {
  const box = $('animList');
  const q = $('animSearch').value.trim().toLowerCase();
  box.innerHTML = '';
  const frag = document.createDocumentFragment();
  const mk = (c, bound) => {
    const div = document.createElement('div');
    div.className = 'item' + (c.id === anim.clipId ? ' active' : '');
    div.innerHTML = `<span class="nm">${bound ? '<span class="boost">绑</span> ' : (c.boost ? '<span class="boost">★</span> ' : '')}${esc(c.name)}</span>` +
      `<span class="meta">${c.duration ? c.duration.toFixed(2) + 's · ' : ''}${esc(c.file || '')}</span>` +
      `<button class="bind-toggle${bound ? ' on' : ''}" title="${bound ? '取消绑定' : '绑定到角色'}">${bound ? '解绑' : '绑定'}</button>`;
    div.onclick = () => loadClip(c.id, c.name);
    div.querySelector('.bind-toggle').onclick = (ev) => { ev.stopPropagation(); bindClip(c.id, bound); };
    return div;
  };
  const sec = (t) => { const h = document.createElement('div'); h.className = 'anim-sec'; h.textContent = t; return h; };
  if (anim.mode === 'manual') {
    const binds = anim.binds.filter(c => !q || c.name.toLowerCase().includes(q));
    const boundIds = new Set(anim.binds.map(b => b.id));
    const rest = anim.manual.filter(c => !boundIds.has(c.id) && (!q || c.name.toLowerCase().includes(q))).slice(0, 200);
    if (!binds.length && !rest.length) { box.innerHTML = '<div class="empty">无动画</div>'; return; }
    if (binds.length) { frag.appendChild(sec(`已绑定 (${binds.length})`)); binds.forEach(c => frag.appendChild(mk(c, true))); }
    frag.appendChild(sec(q ? `搜索全部动画 (${rest.length})` : '全部动画（点击播放并绑定）'));
    rest.forEach(c => frag.appendChild(mk(c, false)));
  } else {
    const items = anim.clips.filter(c => !q || c.name.toLowerCase().includes(q)).slice(0, 300);
    if (!items.length) { box.innerHTML = '<div class="empty">无匹配动画（点「自动匹配兼容」检索）</div>'; return; }
    items.forEach(c => frag.appendChild(mk(c, false)));
  }
  box.appendChild(frag);
}
function setAnimMode(mode) {
  anim.mode = mode;
  $('animModeManual').classList.toggle('primary', mode === 'manual');
  $('animModeMatch').classList.toggle('primary', mode === 'match');
  if (mode === 'manual') {
    $('animScanState').textContent = '手动选择动画直接播放并绑定，无需等待匹配检索';
    loadBinds(); loadManual($('animSearch').value.trim());
  } else {
    pollClips();
  }
  renderAnimList();
}
async function loadBinds() {
  try { anim.binds = (await (await api(`/api/character_binds/${anim.charId}`)).json()).binds || []; }
  catch { anim.binds = []; }
  if (anim.mode === 'manual') renderAnimList();
}
async function loadManual(q) {
  try {
    anim.manual = (await (await api(`/api/assets?type=AnimationClip&search=${encodeURIComponent(q)}&limit=200`)).json()).items || [];
  } catch { anim.manual = []; }
  if (anim.mode === 'manual') renderAnimList();
}
async function bindClip(id, remove = false) {
  try {
    anim.binds = (await (await postJson(`/api/character_binds/${anim.charId}`, { clip: id, remove })).json()).binds || [];
  } catch {}
  if (anim.mode === 'manual') renderAnimList();
}
async function loadClip(id, name) {
  const token = ++previewToken;
  $('animDropdown').classList.add('hidden');
  $('animClipBtn').textContent = '加载中…';
  const v = viewer || initViewer();
  try {
    const url = `/api/character_anim/${anim.charId}?clip=${id}&textured=${anim.textured ? 1 : 0}` + partsExcludeQuery(anim.charId);
    const gltf = await parseGLB(await (await api(url)).arrayBuffer());
    if (token !== previewToken || !anim.active) return;
    v.clear();
    v.root.add(gltf.scene);
    v.frame(gltf.scene);
    v.applyWireframe();
    anim.clipId = id; anim.clipName = name;
    $('animClipBtn').textContent = name + ' ▾';
    if (gltf.animations.length) {
      v.mixer = new THREE.AnimationMixer(gltf.scene);
      const action = v.mixer.clipAction(gltf.animations[0]);
      action.setLoop(THREE.LoopRepeat, Infinity);
      action.play();
      anim.action = action;
      anim.duration = gltf.animations[0].duration || 0;
      $('animSeek').max = Math.max(1, Math.round(anim.duration * 1000));
      $('animSeek').value = 0;
      $('animPlay').disabled = false; $('animSeek').disabled = false;
      $('animExportFrame').disabled = false;
    } else {
      $('animClipBtn').textContent = name + '（无动画）';
    }
    renderAnimList();
  } catch (e) {
    if (token !== previewToken) return;
    $('animClipBtn').textContent = '选择动画 ▾';
    toast('动画加载失败：' + e.message, true);
  }
}
function animFrameUpdate() {
  if (!anim.active || !anim.action || anim.seeking) return;
  const t = anim.action.time;
  $('animSeek').value = Math.round(t * 1000);
  $('animTime').textContent = `${t.toFixed(2)} / ${anim.duration.toFixed(2)}s`;
  $('animPlay').textContent = anim.action.paused ? '播放' : '暂停';
}
async function exportCurrentFrame() {
  if (!anim.action) return;
  const t = anim.action.time;
  const btn = $('animExportFrame');
  btn.disabled = true; const old = btn.textContent; btn.textContent = '导出中…';
  try {
    const fmt = $('animExportFmt').value || 'glb';
    // 细分等级跟随「批量导出」面板设置（GLB 不受影响）
    const subdiv = Number($('exportSubdiv').value) || 0;
    const smooth = $('exportSmooth').checked;
    const rec = state.charParts[anim.charId];
    const pl = {};
    if (rec?.subdiv) for (const [pid, lv] of rec.subdiv) if (lv > 0) pl[pid] = lv;
    const url = `/api/character_anim/${anim.charId}?clip=${anim.clipId}&pose=${t.toFixed(4)}` +
      `&textured=${anim.textured ? 1 : 0}&format=${fmt}&subdiv=${subdiv}&smooth=${smooth ? 1 : 0}` +
      (Object.keys(pl).length ? `&part_levels=${encodeURIComponent(JSON.stringify(pl))}` : '') +
      partsExcludeQuery(anim.charId);
    const buf = await (await api(url)).arrayBuffer();
    const mime = { glb: 'model/gltf-binary', obj: 'text/plain', '3mf': 'model/3mf' }[fmt] || 'application/octet-stream';
    const a = document.createElement('a');
    a.href = URL.createObjectURL(new Blob([buf], { type: mime }));
    a.download = `${state.current?.name || 'character'}_${anim.clipName}_t${t.toFixed(2)}.${fmt}`;
    a.click();
    URL.revokeObjectURL(a.href);
    toast(`已导出当前帧姿态（${fmt.toUpperCase()}${fmt !== 'glb' && subdiv ? ` · 细分 ${subdiv} 级` : ''}）`);
  } catch (e) { toast('导出失败：' + e.message, true); }
  btn.disabled = false; btn.textContent = old;
}
function closeAnim() {
  const a = state.current;
  const textured = anim.textured;
  hideAnimPanel();
  if (a && a.type === 'Character') showMeshPreview(a, ++previewToken, { textured });
}
$('animClipBtn').onclick = () => {
  const dd = $('animDropdown');
  dd.classList.toggle('hidden');
  if (!dd.classList.contains('hidden')) { renderAnimList(); $('animSearch').focus(); }
};
$('animSearch').oninput = () => {
  if (anim.mode === 'manual') {
    clearTimeout(anim.manualTimer);
    anim.manualTimer = setTimeout(() => loadManual($('animSearch').value.trim()), 250);
  } else renderAnimList();
};
$('animModeManual').onclick = () => setAnimMode('manual');
$('animModeMatch').onclick = () => setAnimMode('match');
$('animPlay').onclick = () => { if (anim.action) anim.action.paused = !anim.action.paused; };
$('animSeek').oninput = (ev) => {
  if (!anim.action || !viewer?.mixer) return;
  anim.seeking = true;
  const t = ev.target.value / 1000;
  anim.action.time = t;
  viewer.mixer.update(0);
  $('animTime').textContent = `${t.toFixed(2)} / ${anim.duration.toFixed(2)}s`;
};
$('animSeek').onchange = () => { anim.seeking = false; };
$('animExportFrame').onclick = exportCurrentFrame;
$('animClose').onclick = closeAnim;

// ---------------- 预览分发 ----------------
let previewToken = 0;
async function showPreview(a) {
  const token = ++previewToken;
  if (a.id !== partsAid) $('partsPanel').classList.add('hidden');
  $('previewTitle').textContent = `${a.name}（${zh(a.type)}）`;
  $('previewMeta').innerHTML =
    `<b>${zh(a.type)} ${a.type}</b> · ${fmtSize(a.size)} · 来源 ${a.file}` +
    (a.container ? `<br>容器：${a.container}` : '') +
    `<br>PathID：${a.path_id}` + (extraText(a) ? ` · ${extraText(a)}` : '');
  setPreviewActions(a);
  if (EDITABLE_TYPES.includes(a.type)) {
    const b = document.createElement('button');
    b.className = 'btn small primary'; b.textContent = '编辑参数';
    b.onclick = () => openEditor(a);
    $('previewActions').insertBefore(b, $('previewActions').firstChild);
  }
  $('previewBody').innerHTML = '<div class="spinner">加载中…</div>';
  try {
    if (a.type === 'Mesh' || a.type === 'Character') return await showMeshPreview(a, token);
    if (a.type === 'AnimationClip') return await showAnimPreview(a, token);
    destroyViewerCanvas();
    if (['Texture2D', 'Sprite', 'Cubemap'].includes(a.type)) {
      const blob = await (await api(`/api/preview/${a.id}`)).blob();
      if (token !== previewToken) return;
      const img = document.createElement('img');
      img.className = 'tex';
      img.src = URL.createObjectURL(blob);
      $('previewBody').innerHTML = '';
      $('previewBody').appendChild(img);
      return;
    }
    if (a.type === 'AudioClip') {
      const blob = await (await api(`/api/preview/${a.id}`)).blob();
      if (token !== previewToken) return;
      const au = document.createElement('audio');
      au.controls = true; au.src = URL.createObjectURL(blob);
      $('previewBody').innerHTML = '';
      $('previewBody').appendChild(au);
      return;
    }
    if (a.type === 'GameObject') {
      const act = a.extra && a.extra.active;
      $('previewBody').innerHTML = `<div class="placeholder">游戏对象 <b>${esc(a.name)}</b><br>激活状态：${act ? '显示 / 启用' : '隐藏 / 禁用'}<br>点上方「编辑参数」切换激活态（如启用隐藏的内置 GM 面板）。</div>`;
      return;
    }
    const text = await (await api(`/api/preview/${a.id}`)).text();
    if (token !== previewToken) return;
    const pre = document.createElement('pre');
    pre.textContent = text.slice(0, 200000);
    $('previewBody').innerHTML = '';
    $('previewBody').appendChild(pre);
  } catch (e) {
    if (token !== previewToken) return;
    $('previewBody').innerHTML = `<div class="placeholder">预览失败：${e.message}</div>`;
  }
}

// ---------------- 导出 ----------------
function openExportDialog(ids) {
  state.exportIds = ids;
  $('exportDialog').classList.remove('hidden');
  $('exportProgress').classList.add('hidden');
  $('exportErrors').textContent = '';
  $('btnExportStart').disabled = false;
  $('btnExportStart').textContent = `开始导出 (${ids.length} 项)`;
}
$('btnExportSelected').onclick = () => openExportDialog([...state.selected]);
$('btnExportAll').onclick = async () => {
  const params = new URLSearchParams({ offset: 0, limit: 1000000, search: state.search });
  if (state.typeFilter) params.set('type', state.typeFilter);
  const d = await (await api('/api/assets?' + params)).json();
  openExportDialog(d.items.map(a => a.id));
};
$('btnExportClose').onclick = () => { $('exportDialog').classList.add('hidden'); clearTimeout(state.exportTimer); };
$('btnOpenExports').onclick = async () => {
  const st = await (await api('/api/export/status')).json();
  try { await postJson('/api/open_folder', { path: st.out_dir || 'exports' }); }
  catch { toast('导出目录尚未创建，请先执行一次导出', true); }
};
$('btnExportStart').onclick = async () => {
  const formats = [];
  if ($('fmtGlb').checked) formats.push('glb');
  if ($('fmtObj').checked) formats.push('obj');
  if ($('fmt3mf').checked) formats.push('3mf');
  try {
    const d = await (await postJson('/api/export', {
      ids: state.exportIds, out_dir: $('exportDir').value.trim() || null, mesh_formats: formats,
      subdiv: Number($('exportSubdiv').value) || 0, smooth: $('exportSmooth').checked,
      part_levels: collectPartLevels(),
    })).json();
    $('btnExportStart').disabled = true;
    $('exportProgress').classList.remove('hidden');
    toast('导出开始 → ' + d.out_dir);
    pollExport();
  } catch (e) { toast(e.message, true); }
};
function pollExport() {
  clearTimeout(state.exportTimer);
  state.exportTimer = setTimeout(async () => {
    const st = await (await api('/api/export/status')).json();
    const pct = st.total ? Math.round(st.done / st.total * 100) : 0;
    const p = $('exportProgress');
    p.querySelector('.bar').style.width = pct + '%';
    p.querySelector('.label').textContent = `${st.done}/${st.total} · ${st.current || ''}`;
    if (st.state === 'running') return pollExport();
    $('btnExportStart').disabled = false;
    if (st.errors?.length) $('exportErrors').innerHTML = st.errors.map(e => `<div>${e}</div>`).join('');
    toast(`导出完成：${st.written_count} 个文件 → ${st.out_dir}`, st.state === 'error');
  }, 500);
}

$('pathInput').addEventListener('keydown', e => { if (e.key === 'Enter') doDetect(); });

// ---------------- 参数编辑 ----------------
const editor = { aid: null, kind: null, fields: [], changed: {}, classname: '', purpose: '' };
async function openEditor(a) {
  editor.aid = a.id; editor.kind = null; editor.fields = []; editor.changed = {};
  $('editName').textContent = `${a.name}（${zh(a.type)}）`;
  $('editBody').innerHTML = '<div class="spinner">加载中…</div>';
  $('editApply').disabled = true;
  $('editDialog').classList.remove('hidden');
  refreshPending();
  try {
    const d = await (await api(`/api/asset/${a.id}/editable`)).json();
    editor.kind = d.kind;
    if (!d.editable) {
      $('editBody').innerHTML = `<div class="edit-na">${esc(d.reason || '不可编辑')}</div>`;
      return;
    }
    $('editApply').disabled = false;
    if (d.kind === 'text') {
      $('editBody').innerHTML = `<div class="edit-fmt">文本格式：<b>${esc(d.format || '纯文本')}</b>　直接编辑下方内容，保存后导出。</div><textarea id="editText" class="edit-text" spellcheck="false"></textarea>`;
      $('editText').value = d.text;
    } else {
      editor.fields = d.fields || [];
      editor.classname = d.classname || '';
      editor.purpose = d.purpose || '';
      $('editBody').innerHTML = '<div id="editBanner"></div>'
        + '<div class="field-hint">释义为自动翻译；<em class="f-guess">推测</em> 按字段名推断，<em class="f-online">在线</em> 为机器翻译，仅供参考。可搜索路径或释义。</div>'
        + '<input id="fieldSearch" class="field-search" type="text" placeholder="搜索字段路径或中文释义…"><div id="fieldTable" class="field-table"></div>';
      renderEditorBanner();
      $('fieldSearch').oninput = renderFieldRows;
      renderFieldRows();
    }
  } catch (e) {
    $('editBody').innerHTML = `<div class="edit-na">加载失败：${esc(e.message)}</div>`;
  }
}
function renderEditorBanner() {
  const el = $('editBanner'); if (!el) return;
  const cls = editor.classname, off = editor.purpose, on = cls ? onlineTr[cls] : '';
  if (!cls && !off) { el.innerHTML = ''; return; }
  const text = on || off;
  el.innerHTML = `<div class="edit-purpose"><span class="ep-label">${text ? '脚本用处' : '脚本'}</span>`
    + (text ? `<span class="ep-text">${esc(text)}${on ? '<em class="f-online">在线</em>' : ''}</span>` : '')
    + (cls ? `<code class="ep-class">${esc(cls)}</code>` : '') + `</div>`;
}
function renderFieldRows() {
  const q = ($('fieldSearch')?.value || '').toLowerCase();
  const rows = editor.fields.filter(f => !q || f.path.toLowerCase().includes(q)
    || (f.zh || '').toLowerCase().includes(q) || (onlineTr[f.name] || '').toLowerCase().includes(q)).slice(0, 500);
  const tbl = $('fieldTable');
  tbl.innerHTML = '<div class="field-head"><span>字段 / 释义</span><span>类型</span><span>值</span></div>';
  if (!rows.length) { tbl.innerHTML += '<div class="edit-na">无匹配字段</div>'; return; }
  const frag = document.createDocumentFragment();
  for (const f of rows) {
    const row = document.createElement('div');
    row.className = 'field-row' + (f.changed ? ' changed' : '');
    const on = onlineTr[f.name];
    const zhText = on || f.zh;
    const badge = on ? '<em class="f-online">在线</em>' : (f.exact ? '' : '<em class="f-guess">推测</em>');
    const zh = zhText ? `<span class="f-zh">${esc(zhText)}${badge}</span>` : '';
    const chg = f.changed ? '<em class="f-changed" title="与初始值不同">改</em>' : '';
    row.innerHTML = `<span class="f-path"><span class="f-key" title="${esc(f.path)}">${esc(f.path)}</span>${zh}${chg}</span><span class="f-type">${esc(f.type)}</span>`;
    const inp = document.createElement('input');
    inp.className = 'f-val';
    if (f.type === 'bool') { inp.type = 'checkbox'; inp.checked = !!f.value; }
    else { inp.type = (f.type === 'int' || f.type === 'float') ? 'number' : 'text'; inp.value = f.value; }
    if (editor.changed[f.path] !== undefined) {
      if (inp.type === 'checkbox') inp.checked = !!editor.changed[f.path];
      else inp.value = editor.changed[f.path];
    }
    inp.onchange = () => { editor.changed[f.path] = inp.type === 'checkbox' ? inp.checked : inp.value; };
    row.appendChild(inp);
    frag.appendChild(row);
  }
  tbl.appendChild(frag);
}
async function refreshPending() {
  try {
    const d = await (await api('/api/edit/pending')).json();
    $('editPending').textContent = d.total ? `待导出 ${d.total} 项` : '';
    $('editExport').disabled = !d.total;
    $('editLive').disabled = !d.total;
  } catch {}
  refreshApplied();
}
$('editApply').onclick = async () => {
  const body = {};
  if (editor.kind === 'text') body.text = $('editText').value;
  else {
    if (!Object.keys(editor.changed).length) return toast('尚未修改任何字段', true);
    body.fields = editor.changed;
  }
  try {
    await postJson(`/api/asset/${editor.aid}/edit`, body);
    editor.changed = {};
    toast('已保存修改（待导出）');
    refreshPending();
    if (editor.kind === 'fields') {
      const d = await (await api(`/api/asset/${editor.aid}/editable`)).json();
      if (d.editable && d.fields) { editor.fields = d.fields; renderFieldRows(); }
    }
  } catch (e) { toast(e.message, true); }
};
$('editExport').onclick = async () => {
  try {
    const r = await (await postJson('/api/edit/export', {})).json();
    toast(`已导出 ${r.written.length} 个 bundle → ${r.out_dir}`);
    refreshPending();
  } catch (e) { toast(e.message, true); }
};
$('editClose').onclick = () => $('editDialog').classList.add('hidden');
$('editDialog').addEventListener('click', e => { if (e.target === $('editDialog')) $('editDialog').classList.add('hidden'); });

// ---------------- CG 画廊 ----------------
const gallery = {
  open: false, items: [], total: 0, page: 0, pageSize: 60,
  search: '', bigOnly: true, cgOnly: true, cgAvailable: false,
  lbIndex: -1, zoom: 1, panX: 0, panY: 0,
};
function openGallery() {
  gallery.open = true;
  $('galleryOverlay').classList.remove('hidden');
  loadGallery();
}
function closeGallery() {
  gallery.open = false;
  closeLightbox();
  $('galleryOverlay').classList.add('hidden');
}
async function loadGallery() {
  const params = new URLSearchParams({
    min_side: gallery.bigOnly ? 400 : 0, search: gallery.search,
    cg_only: gallery.cgOnly, offset: gallery.page * gallery.pageSize, limit: gallery.pageSize,
  });
  const d = await (await api('/api/gallery?' + params)).json();
  gallery.cgAvailable = d.cg_available;
  // 无 CG 命名来源的游戏：自动回退到“仅大图”，避免空画廊
  if (d.total === 0 && gallery.cgOnly && !d.cg_available) {
    gallery.cgOnly = false; $('galleryCgOnly').checked = false;
    return loadGallery();
  }
  gallery.items = d.items; gallery.total = d.total;
  renderGalleryGrid();
}
function renderGalleryGrid() {
  const grid = $('galleryGrid');
  const pages = Math.max(1, Math.ceil(gallery.total / gallery.pageSize));
  gallery.page = Math.min(gallery.page, pages - 1);
  $('galleryCount').textContent = `${gallery.total} 张`;
  $('galleryPage').textContent = `${gallery.page + 1} / ${pages}`;
  $('galleryPrev').disabled = gallery.page === 0;
  $('galleryNext').disabled = gallery.page >= pages - 1;
  grid.innerHTML = '';
  if (!gallery.items.length) { grid.innerHTML = '<div class="gallery-empty">无匹配图片</div>'; return; }
  const frag = document.createDocumentFragment();
  gallery.items.forEach((a, i) => {
    const card = document.createElement('div');
    card.className = 'g-card';
    card.innerHTML = `<div class="g-img"><img loading="lazy" decoding="async" alt="" src="/api/thumbnail/${a.id}" onerror="this.parentNode.classList.add('broken')"></div><div class="g-cap" title="${esc(a.name)}">${esc(a.name)}</div>`;
    card.onclick = () => openLightbox(i);
    frag.appendChild(card);
  });
  grid.appendChild(frag);
  grid.scrollTop = 0;
}
$('btnGallery').onclick = openGallery;
$('galleryClose').onclick = closeGallery;
$('galleryPrev').onclick = () => { gallery.page--; loadGallery(); };
$('galleryNext').onclick = () => { gallery.page++; loadGallery(); };
$('galleryBigOnly').onchange = (e) => { gallery.bigOnly = e.target.checked; gallery.page = 0; loadGallery(); };
$('galleryCgOnly').onchange = (e) => { gallery.cgOnly = e.target.checked; gallery.page = 0; loadGallery(); };
let gallerySearchTimer;
$('gallerySearch').oninput = (e) => {
  clearTimeout(gallerySearchTimer);
  gallerySearchTimer = setTimeout(() => { gallery.search = e.target.value.trim(); gallery.page = 0; loadGallery(); }, 300);
};

// ---------------- 关键参数一键识别 ----------------
const kp = {
  open: false, tab: 'priority', concept: '', search: '', page: 0, pageSize: 200,
  items: [], total: 0, catCounts: {}, conceptCounts: {}, concepts: [], categoryZh: {},
  changed: {}, scanning: false, scanTimer: null,
};
async function openKp() {
  kp.open = true;
  $('kpOverlay').classList.remove('hidden');
  refreshKpPending();
  try {
    const st = await (await api('/api/keyparams/status')).json();
    if (st.state === 'idle') return kpScan();
    if (st.state === 'running') { kp.scanning = true; $('kpScan').disabled = true; $('kpScan').textContent = '识别中…'; return pollKp(); }
    applyKpCounts(st); loadKp();
  } catch (e) { toast(e.message, true); }
}
function closeKp() {
  kp.open = false; clearTimeout(kp.scanTimer);
  $('kpOverlay').classList.add('hidden');
}
async function kpScan() {
  try {
    await postJson('/api/keyparams/scan', {});
    kp.scanning = true; kp.changed = {}; kp.page = 0;
    $('kpScan').disabled = true; $('kpScan').textContent = '识别中…';
    $('kpSave').disabled = true; $('kpSave').textContent = '保存修改';
    pollKp();
  } catch (e) { toast(e.message, true); }
}
function pollKp() {
  clearTimeout(kp.scanTimer);
  kp.scanTimer = setTimeout(async () => {
    const st = await (await api('/api/keyparams/status')).json();
    $('kpProgress').textContent = `识别中 ${st.done_files}/${st.total_files} · ${st.kept} 项`;
    if (st.state === 'running') return pollKp();
    kp.scanning = false;
    $('kpScan').disabled = false; $('kpScan').textContent = '重新识别';
    $('kpProgress').textContent = '';
    if (st.state === 'error') return toast('识别出错: ' + st.error, true);
    applyKpCounts(st); loadKp();
    toast(`识别完成 · ${st.kept} 项关键参数`);
  }, 300);
}
function applyKpCounts(st) {
  kp.catCounts = st.cat_counts || {};
  kp.conceptCounts = st.concept_counts || {};
}
async function loadKp() {
  const params = new URLSearchParams({ search: kp.search, offset: kp.page * kp.pageSize, limit: kp.pageSize });
  if (kp.tab === 'priority') params.set('priority', kp.concept || 'any');
  else if (kp.tab !== 'all') params.set('category', kp.tab);
  const d = await (await api('/api/keyparams?' + params)).json();
  kp.items = d.items; kp.total = d.total;
  kp.categoryZh = d.category_zh; kp.concepts = d.concepts;
  kp.catCounts = d.cat_counts; kp.conceptCounts = d.concept_counts;
  renderKpTabs(); renderKpConcepts(); renderKpList();
}
function renderKpTabs() {
  const priTotal = Object.values(kp.conceptCounts).reduce((a, b) => a + b, 0);
  const allTotal = Object.values(kp.catCounts).reduce((a, b) => a + b, 0);
  let html = `<button class="kp-tab${kp.tab === 'priority' ? ' active' : ''}" data-tab="priority">重点参数 <b>${priTotal}</b></button>`;
  for (const [k, zh] of Object.entries(kp.categoryZh)) {
    html += `<button class="kp-tab${kp.tab === k ? ' active' : ''}" data-tab="${k}">${esc(zh)} <b>${kp.catCounts[k] || 0}</b></button>`;
  }
  html += `<button class="kp-tab${kp.tab === 'all' ? ' active' : ''}" data-tab="all">全部 <b>${allTotal}</b></button>`;
  const tabs = $('kpTabs'); tabs.innerHTML = html;
  tabs.querySelectorAll('.kp-tab').forEach(b => b.onclick = () => { kp.tab = b.dataset.tab; kp.concept = ''; kp.page = 0; loadKp(); });
}
function renderKpConcepts() {
  const el = $('kpConcepts');
  if (kp.tab !== 'priority') { el.classList.add('hidden'); el.innerHTML = ''; return; }
  el.classList.remove('hidden');
  let html = `<button class="kp-chip${kp.concept === '' ? ' active' : ''}" data-c="">全部重点</button>`;
  for (const c of kp.concepts) {
    const n = kp.conceptCounts[c] || 0;
    html += `<button class="kp-chip${kp.concept === c ? ' active' : ''}${n ? '' : ' empty'}" data-c="${esc(c)}"${n ? '' : ' disabled'}>${esc(c)} <b>${n}</b></button>`;
  }
  el.innerHTML = html;
  el.querySelectorAll('.kp-chip').forEach(b => b.onclick = () => { kp.concept = b.dataset.c; kp.page = 0; loadKp(); });
}
function renderKpList() {
  const list = $('kpList');
  const pages = Math.max(1, Math.ceil(kp.total / kp.pageSize));
  kp.page = Math.min(kp.page, pages - 1);
  $('kpCount').textContent = `${kp.total} 项`;
  $('kpPage').textContent = `${kp.page + 1} / ${pages}`;
  $('kpPrev').disabled = kp.page === 0;
  $('kpNext').disabled = kp.page >= pages - 1;
  const nChanged = Object.keys(kp.changed).length;
  $('kpSave').disabled = !nChanged;
  $('kpSave').textContent = nChanged ? `保存修改 (${nChanged})` : '保存修改';
  list.innerHTML = '';
  if (!kp.items.length) {
    list.innerHTML = '<div class="kp-empty">无匹配参数。点击「一键识别」扫描脚本组件，或调整筛选 / 搜索。</div>';
    return;
  }
  const frag = document.createDocumentFragment();
  for (const it of kp.items) {
    const key = it.aid + '|' + it.path;
    const row = document.createElement('div');
    row.className = 'kp-row' + (it.changed ? ' changed' : ''); row.dataset.key = key;
    const badge = it.priority ? `<span class="kp-badge">${esc(it.priority)}</span>` : '';
    const chg = it.changed ? '<em class="f-changed" title="与初始值不同">改</em>' : '';
    const leaf = it.path.split('.').pop().replace(/\[\d+\]/g, '');
    const on = onlineTr[leaf];
    const zhText = on || it.zh;
    const zbadge = on ? '<em class="f-online">在线</em>' : (it.zh && !it.exact ? '<em class="f-guess">推测</em>' : '');
    const zh = zhText ? `<span class="kp-zh">${esc(zhText)}${zbadge}</span>` : '';
    const cls = it.class || '';
    const clsOn = cls ? onlineTr[cls] : '';
    const purpose = clsOn || it.purpose || '';
    const pbadge = clsOn ? '<em class="f-online">在线</em>' : (purpose ? '<em class="f-guess">推测</em>' : '');
    const purposeHtml = purpose ? `<span class="kp-szh" title="${esc(purpose)}">${esc(purpose)}${pbadge}</span>` : '';
    const classHtml = (cls && cls !== it.name) ? `<span class="kp-sclass">${esc(cls)}</span>` : '';
    row.innerHTML = `<div class="kp-script" title="${esc(cls)}"><span class="kp-sname">${esc(it.name)}</span>${purposeHtml}${classHtml}</div>`
      + `<div class="kp-field"><span class="kp-keyline">${badge}${chg}<span class="kp-key" title="${esc(it.path)}">${esc(it.path)}</span></span>${zh}</div>`;
    const inp = document.createElement('input');
    inp.className = 'kp-val';
    const cur = kp.changed[key] ? kp.changed[key].value : it.value;
    if (it.type === 'bool') { inp.type = 'checkbox'; inp.checked = !!cur; }
    else { inp.type = (it.type === 'int' || it.type === 'float') ? 'number' : 'text'; inp.value = cur; }
    if (kp.changed[key]) row.classList.add('dirty');
    inp.onchange = () => {
      kp.changed[key] = { aid: it.aid, path: it.path, value: inp.type === 'checkbox' ? inp.checked : inp.value };
      row.classList.add('dirty');
      const n = Object.keys(kp.changed).length;
      $('kpSave').disabled = false; $('kpSave').textContent = `保存修改 (${n})`;
    };
    row.appendChild(inp);
    frag.appendChild(row);
  }
  list.appendChild(frag);
  list.scrollTop = 0;
}
async function kpSave() {
  const changes = Object.values(kp.changed);
  if (!changes.length) return toast('尚未修改任何参数', true);
  try {
    const r = await (await postJson('/api/keyparams/save', { changes })).json();
    kp.changed = {};
    toast(`已保存 ${r.applied} 个脚本的修改（待导出）`);
    refreshKpPending(); loadKp();
  } catch (e) { toast(e.message, true); }
}
async function kpExport() {
  try {
    const r = await (await postJson('/api/edit/export', {})).json();
    toast(`已导出 ${r.written.length} 个 bundle → ${r.out_dir}`);
    refreshKpPending();
  } catch (e) { toast(e.message, true); }
}
async function refreshKpPending() {
  try {
    const d = await (await api('/api/edit/pending')).json();
    $('kpPending').textContent = d.total ? `待导出 ${d.total} 项` : '';
    $('kpExport').disabled = !d.total;
    $('kpLive').disabled = !d.total;
  } catch {}
  refreshApplied();
}
async function refreshApplied() {
  let n = 0;
  try { n = (await (await api('/api/edit/diverged')).json()).total || 0; } catch {}
  for (const id of ['editRestore', 'kpRestore']) {
    const b = $(id); if (!b) continue;
    b.disabled = !n;
    b.textContent = n ? `脚本还原 (${n})` : '脚本还原';
  }
}
async function liveApply() {
  if (!confirm('一键生效：先备份原游戏文件，再覆盖为修改后的 bundle。\n仅建议离线单机使用；之后可随时「脚本还原」恢复原文件。是否继续？')) return;
  try {
    const r = await (await postJson('/api/edit/apply', {})).json();
    const sk = r.skipped || [];
    if (r.applied.length) {
      toast(`已生效 ${r.applied.length} 个 bundle（原文件已备份）` + (sk.length ? `；跳过 ${sk.length}（${sk[0].reason}）` : ''));
    } else {
      toast(sk[0]?.reason || '无待生效的修改', true);
    }
    refreshPending(); refreshKpPending(); refreshApplied();
  } catch (e) { toast(e.message, true); }
}
async function restoreApplied() {
  if (!confirm('脚本还原：把与初始参数不匹配的文件恢复为初始状态（覆盖当前文件）。\n是否继续？')) return;
  try {
    const r = await (await postJson('/api/edit/restore', { paths: [] })).json();
    toast(`已还原 ${r.restored.length} 个原文件` + (r.failed?.length ? `；失败 ${r.failed.length}（${r.failed[0].reason}）` : ''));
    refreshApplied(); loadKp();
  } catch (e) { toast(e.message, true); }
}
$('editLive').onclick = liveApply;
$('kpLive').onclick = liveApply;
$('editRestore').onclick = restoreApplied;
$('kpRestore').onclick = restoreApplied;
$('btnKp').onclick = openKp;
$('kpClose').onclick = closeKp;
$('kpScan').onclick = kpScan;
$('kpSave').onclick = kpSave;
$('kpExport').onclick = kpExport;
$('kpPrev').onclick = () => { kp.page--; loadKp(); };
$('kpNext').onclick = () => { kp.page++; loadKp(); };
let kpSearchTimer;
$('kpSearch').oninput = (e) => {
  clearTimeout(kpSearchTimer);
  kpSearchTimer = setTimeout(() => { kp.search = e.target.value.trim(); kp.page = 0; loadKp(); }, 300);
};

// ---------------- 修改指南（离线单机 modding 分析 + 结论笔记） ----------------
const mg = { report: null, notes: '' };
function openModguide() { $('mgOverlay').classList.remove('hidden'); loadModguide(); }
function closeModguide() { $('mgOverlay').classList.add('hidden'); }
async function loadModguide() {
  try {
    const d = await (await api('/api/modguide')).json();
    mg.report = d.report; mg.notes = d.notes || '';
    $('mgNotes').value = mg.notes;
    renderModguide();
  } catch (e) { $('mgBody').innerHTML = `<div class="mg-empty">加载失败：${esc(e.message)}</div>`; }
}
async function runModguideAnalysis() {
  const btn = $('mgAnalyze'); btn.disabled = true;
  $('mgProgress').textContent = '分析中…';
  try {
    const d = await (await postJson('/api/modguide/analyze', {})).json();
    mg.report = d.report; mg.notes = d.notes || '';
    $('mgNotes').value = mg.notes;
    renderModguide();
    $('mgProgress').textContent = '分析完成';
  } catch (e) { $('mgProgress').textContent = ''; toast(e.message, true); }
  finally { btn.disabled = false; setTimeout(() => { $('mgProgress').textContent = ''; }, 2500); }
}
function renderModguide() {
  const r = mg.report;
  $('mgGame').textContent = r ? (r.game || '') : '';
  const body = $('mgBody');
  if (!r) { body.innerHTML = '<div class="mg-empty">点「一键分析」识别当前游戏的货币 / 存档机制与可行改法，结果按项目保存供参考。</div>'; return; }
  const badges = `<div class="mg-badges"><span class="mg-badge">${esc(r.platform || '')}</span><span class="mg-badge">${esc(r.engine || '')}</span><span class="mg-badge">${esc(r.backend || '')}</span>${r.unity_version ? `<span class="mg-badge">Unity ${esc(r.unity_version)}</span>` : ''}</div>`;
  const steps = `<div class="mg-sec"><div class="mg-sec-t">分析步骤</div><ol class="mg-steps">${(r.steps || []).map(s => `<li>${esc(s)}</li>`).join('')}</ol></div>`;
  const groups = r.currency || {};
  const cur = Object.keys(groups).length ? `<div class="mg-sec"><div class="mg-sec-t">货币 / 经济关键词</div>`
    + Object.entries(groups).map(([g, arr]) => `<div class="mg-grp"><span class="mg-grp-t">${esc(g)}</span><div class="mg-tags">${arr.map(x => `<code class="mg-tag">${esc(x)}</code>`).join('')}</div></div>`).join('')
    + ((r.runtime_money || []).length ? `<div class="mg-grp"><span class="mg-grp-t">运行时货币信号</span><div class="mg-tags">${r.runtime_money.map(x => `<code class="mg-tag hot">${esc(x)}</code>`).join('')}</div></div>` : '')
    + `</div>` : '';
  const sv = r.save || {};
  const save = `<div class="mg-sec"><div class="mg-sec-t">存档机制</div>`
    + ((sv.frameworks || []).length ? `<div class="mg-grp"><span class="mg-grp-t">存档框架</span><div class="mg-tags">${sv.frameworks.map(x => `<span class="mg-tag fw">${esc(x)}</span>`).join('')}</div></div>` : '<div class="mg-na">未识别出明确存档框架</div>')
    + (sv.path ? `<div class="mg-kv"><span>存档路径</span><code>${esc(sv.path)}</code><em class="${sv.exists ? 'ok' : 'no'}">${sv.exists ? '已存在' : '不存在 / 未运行过'}</em></div>` : '')
    + ((sv.files || []).length ? `<div class="mg-kv"><span>存档文件</span><code>${esc(sv.files.join(', '))}</code></div>` : '')
    + `</div>`;
  const triggers = r.cheat_triggers || [];
  const cheat = ((r.cheat_hints || []).length || triggers.length) ? `<div class="mg-sec"><div class="mg-sec-t">内置作弊 / 调试指令</div>`
    + ((r.cheat_hints || []).length ? `<div class="mg-grp"><span class="mg-grp-t">关键词</span><div class="mg-tags">${r.cheat_hints.map(x => `<code class="mg-tag hot">${esc(x)}</code>`).join('')}</div></div>` : '')
    + (triggers.length ? `<div class="mg-grp"><span class="mg-grp-t">触发方法</span>` + triggers.map(t => `<div class="mg-trigger"><div class="mg-trigger-head"><b>${esc(t.class)}</b><span class="mg-tag fw">${esc(t.mechanism)}</span></div><div class="mg-tags">${(t.methods || []).map(m => `<code class="mg-tag hot">${esc(m)}</code>`).join('')}</div><div class="mg-trigger-desc">${esc(t.description)}</div>${(t.hosts || []).map(h => `<div class="mg-kv"><span>挂载</span><code>${esc(h.scene)} / ${esc(h.gameobject)}</code><em class="${h.active ? 'ok' : 'no'}">${h.active ? '显示' : '隐藏'}</em></div>`).join('')}</div>`).join('') + `</div>` : '')
    + `</div>` : '';
  const fe = r.feasibility || {};
  const feas = `<div class="mg-sec"><div class="mg-sec-t">可行改法评估</div><div class="mg-verdict">${esc(fe.verdict || '')}</div>`
    + ((fe.recommend || []).length ? `<ul class="mg-rec">${fe.recommend.map(x => `<li>${esc(x)}</li>`).join('')}</ul>` : '')
    + ((fe.limits || []).length ? `<div class="mg-limits">${fe.limits.map(x => `<span>⚠ ${esc(x)}</span>`).join('')}</div>` : '')
    + `</div>`;
  body.innerHTML = badges + steps + cur + save + cheat + feas;
}
async function saveModguideNotes() {
  try {
    await postJson('/api/modguide/notes', { notes: $('mgNotes').value });
    mg.notes = $('mgNotes').value;
    $('mgNotesStatus').textContent = '已保存';
    setTimeout(() => { $('mgNotesStatus').textContent = ''; }, 2000);
  } catch (e) { toast(e.message, true); }
}
$('btnModguide').onclick = openModguide;
$('mgClose').onclick = closeModguide;
$('mgAnalyze').onclick = runModguideAnalysis;
$('mgSaveNotes').onclick = saveModguideNotes;

// ---------------- 在线翻译（百度/有道，按需+缓存） ----------------
const onlineTr = {};
async function openTrSettings() {
  try {
    const c = await (await api('/api/translate/config')).json();
    $('trProvider').value = c.provider || 'baidu';
    $('trAppid').value = c.appid || '';
    $('trKey').value = '';
    $('trKey').placeholder = c.has_key ? '已保存（留空则不修改）' : '百度密钥 / 有道应用密钥';
    $('trStatus').textContent = c.configured ? `已配置 · 缓存 ${c.cached} 条` : '未配置';
    $('translateDialog').classList.remove('hidden');
  } catch (e) { toast(e.message, true); }
}
$('trSave').onclick = async () => {
  const provider = $('trProvider').value, appid = $('trAppid').value.trim();
  let key = $('trKey').value.trim();
  if (!appid) return toast('请填写 AppID', true);
  try {
    const cur = await (await api('/api/translate/config')).json();
    if (!key && cur.has_key && cur.appid === appid) {
      // 留空且 appid 未变：仅切换服务商，保留原密钥
      const c = await (await postJson('/api/translate/config', { provider, appid, key: '__KEEP__' })).json();
      $('trStatus').textContent = c.configured ? `已配置 · 缓存 ${c.cached} 条` : '未配置';
      toast('翻译设置已保存'); $('translateDialog').classList.add('hidden');
      return;
    }
    if (!key) return toast('请填写密钥', true);
    const c = await (await postJson('/api/translate/config', { provider, appid, key })).json();
    $('trStatus').textContent = c.configured ? `已配置 · 缓存 ${c.cached} 条` : '未配置';
    toast('翻译设置已保存'); $('translateDialog').classList.add('hidden');
  } catch (e) { toast(e.message, true); }
};
$('trClose').onclick = () => $('translateDialog').classList.add('hidden');
$('translateDialog').addEventListener('click', e => { if (e.target === $('translateDialog')) $('translateDialog').classList.add('hidden'); });
$('kpTrCfg').onclick = openTrSettings;
$('editTrCfg').onclick = openTrSettings;

async function doTranslate(names, onDone) {
  let cfg;
  try { cfg = await (await api('/api/translate/config')).json(); }
  catch (e) { return toast(e.message, true); }
  if (!cfg.configured) { openTrSettings(); return toast('请先配置在线翻译 API', true); }
  const uniq = [...new Set(names.filter(Boolean))];
  if (!uniq.length) return toast('无可翻译内容', true);
  const btns = [$('editTranslate'), $('kpTranslate')];
  btns.forEach(b => { if (b) { b.disabled = true; b.dataset.old = b.textContent; b.textContent = '翻译中…'; } });
  try {
    const r = await (await postJson('/api/translate', { texts: uniq })).json();
    Object.assign(onlineTr, r.results);
    toast(`在线翻译 ${Object.keys(r.results).length} 项（${r.provider}）`);
    if (onDone) onDone();
  } catch (e) { toast(e.message, true); }
  finally { btns.forEach(b => { if (b) { b.disabled = false; b.textContent = b.dataset.old || '在线翻译'; } }); }
}
$('editTranslate').onclick = () => {
  if (editor.kind !== 'fields') return toast('文本资源请直接编辑内容', true);
  doTranslate([editor.classname, ...editor.fields.map(f => f.name)], () => { renderEditorBanner(); renderFieldRows(); });
};
$('kpTranslate').onclick = () => {
  const names = [];
  for (const it of kp.items) { names.push(it.class); names.push(it.path.split('.').pop().replace(/\[\d+\]/g, '')); }
  doTranslate(names, () => renderKpList());
};

// ---------------- 全屏灯箱 ----------------
function openLightbox(i) {
  gallery.lbIndex = i;
  $('lightbox').classList.remove('hidden');
  lbShow();
}
function closeLightbox() {
  $('lightbox').classList.add('hidden');
  gallery.lbIndex = -1;
  $('lbImg').removeAttribute('src');
}
function lbShow() {
  const a = gallery.items[gallery.lbIndex];
  if (!a) return;
  gallery.zoom = 1; gallery.panX = 0; gallery.panY = 0;
  lbApply();
  $('lbName').textContent = a.name;
  $('lbCounter').textContent = `${gallery.lbIndex + 1} / ${gallery.items.length}`;
  $('lbImg').src = `/api/preview/${a.id}`;
}
function lbApply() {
  $('lbImg').style.transform = `translate(${gallery.panX}px, ${gallery.panY}px) scale(${gallery.zoom})`;
  $('lbZoomLabel').textContent = Math.round(gallery.zoom * 100) + '%';
}
function lbNav(dir) {
  const n = gallery.items.length;
  if (!n) return;
  gallery.lbIndex = (gallery.lbIndex + dir + n) % n;
  lbShow();
}
function lbZoom(factor) {
  gallery.zoom = Math.min(8, Math.max(0.2, gallery.zoom * factor));
  lbApply();
}
$('lbClose').onclick = closeLightbox;
$('lbPrev').onclick = () => lbNav(-1);
$('lbNext').onclick = () => lbNav(1);
$('lbZoomIn').onclick = () => lbZoom(1.25);
$('lbZoomOut').onclick = () => lbZoom(0.8);
$('lbZoomReset').onclick = () => { gallery.zoom = 1; gallery.panX = 0; gallery.panY = 0; lbApply(); };
$('lbStage').addEventListener('wheel', (e) => { e.preventDefault(); lbZoom(e.deltaY < 0 ? 1.15 : 0.87); }, { passive: false });
(() => {
  const stage = $('lbStage');
  let dragging = false, sx = 0, sy = 0, ox = 0, oy = 0;
  stage.addEventListener('pointerdown', (e) => {
    dragging = true; sx = e.clientX; sy = e.clientY; ox = gallery.panX; oy = gallery.panY;
    stage.setPointerCapture(e.pointerId); stage.classList.add('grabbing');
  });
  stage.addEventListener('pointermove', (e) => {
    if (!dragging) return;
    gallery.panX = ox + (e.clientX - sx); gallery.panY = oy + (e.clientY - sy);
    lbApply();
  });
  const up = () => { dragging = false; stage.classList.remove('grabbing'); };
  stage.addEventListener('pointerup', up);
  stage.addEventListener('pointercancel', up);
})();
$('lbDownload').onclick = async () => {
  const a = gallery.items[gallery.lbIndex];
  if (!a) return;
  try {
    const blob = await (await api(`/api/preview/${a.id}`)).blob();
    const url = URL.createObjectURL(blob);
    const link = document.createElement('a');
    link.href = url; link.download = `${a.name}.png`;
    link.click();
    URL.revokeObjectURL(url);
    toast('已下载：' + a.name);
  } catch (e) { toast('下载失败：' + e.message, true); }
};
document.addEventListener('keydown', (e) => {
  if (!gallery.open) return;
  const lbOpen = !$('lightbox').classList.contains('hidden');
  if (e.key === 'Escape') { lbOpen ? closeLightbox() : closeGallery(); return; }
  if (!lbOpen) return;
  if (e.key === 'ArrowLeft') lbNav(-1);
  else if (e.key === 'ArrowRight') lbNav(1);
  else if (e.key === '+' || e.key === '=') lbZoom(1.25);
  else if (e.key === '-') lbZoom(0.8);
});

// ---------------- 项目中心（初始界面：打开引导 + 历史项目 + 识别状态） ----------------
const home = { open: false, timer: null };
const SCAN_ZH = {
  idle: ['未识别', 'st-idle'], scanning: ['识别中', 'st-run'],
  paused: ['已暂停', 'st-pause'], done: ['已识别', 'st-done'],
};
function openHome() {
  home.open = true;
  $('home').classList.remove('hidden');
  loadHome();
}
function closeHome() {
  home.open = false;
  $('home').classList.add('hidden');
  clearTimeout(home.timer);
}
async function loadHome() {
  let d;
  try { d = await (await api('/api/projects')).json(); } catch { return; }
  const ps = d.projects || [];
  $('homeCount').textContent = ps.length ? `${ps.length} 个` : '';
  $('homeEmpty').classList.toggle('hidden', ps.length > 0);
  $('homeBack').classList.toggle('hidden', !ps.some(p => p.current && p.asset_count));
  const grid = $('homeGrid');
  grid.innerHTML = '';
  const frag = document.createDocumentFragment();
  for (const p of ps) frag.appendChild(homeCard(p));
  grid.appendChild(frag);
  clearTimeout(home.timer);
  if (home.open && ps.some(p => p.scan_state === 'scanning')) home.timer = setTimeout(loadHome, 2000);
}
function fmtAgo(ts) {
  if (!ts) return '';
  const s = Math.max(0, Date.now() / 1000 - ts);
  if (s < 60) return '刚刚';
  if (s < 3600) return Math.floor(s / 60) + ' 分钟前';
  if (s < 86400) return Math.floor(s / 3600) + ' 小时前';
  return Math.floor(s / 86400) + ' 天前';
}
function homeCard(p) {
  const card = document.createElement('div');
  card.className = 'home-card' + (p.current ? ' current' : '');
  const [sz, sc] = SCAN_ZH[p.scan_state] || SCAN_ZH.idle;
  const engine = [p.engine_label, p.unity_version,
    p.scripting_backend && p.scripting_backend !== 'unknown' ? p.scripting_backend : '']
    .filter(Boolean).join(' · ');
  const prog = (p.scan_state === 'scanning' && p.total_files)
    ? `<div class="hc-prog"><div class="bar" style="width:${Math.round((p.done_files || 0) / p.total_files * 100)}%"></div></div>` : '';
  card.innerHTML =
    `<div class="hc-top"><span class="hc-name" title="${esc(p.path)}">${esc(p.name)}</span>` +
    `<span class="hc-status ${sc}"><i></i>${sz}</span></div>` +
    `<div class="hc-engine">${esc(engine || '未识别引擎')}</div>` +
    `<div class="hc-path" title="${esc(p.path)}">${esc(p.path)}</div>` + prog +
    `<div class="hc-meta"><span>${p.asset_count ? p.asset_count + ' 资源' : (p.asset_file_count ? p.asset_file_count + ' 资源文件' : '—')}</span><span>${fmtAgo(p.last_opened)}</span></div>` +
    `<div class="hc-actions"><button class="btn small primary hc-open">${p.current && p.asset_count ? '继续' : '打开'}</button>` +
    `<button class="btn small ghost hc-del" title="从列表移除">✕</button></div>`;
  card.querySelector('.hc-open').onclick = () => openProject(p);
  card.querySelector('.hc-del').onclick = async (ev) => {
    ev.stopPropagation();
    if (p.current) { $('btnRemoveProject').click(); return; }
    if (!confirm(`从最近项目移除「${p.name}」？（不影响磁盘文件）`)) return;
    try { await postJson('/api/projects/remove', { path: p.path }); loadHome(); }
    catch (e) { toast(e.message, true); }
  };
  return card;
}
async function openProject(p) {
  $('pathInput').value = p.path;
  if (p.current && (p.scan_state === 'scanning' || p.scan_state === 'paused')) { closeHome(); return; }
  showLoad('打开项目…');
  let r = null;
  try { r = await (await postJson('/api/project/open', { path: p.path })).json(); } catch {}
  if (r && r.restored) {
    setLoad('载入项目缓存…');
    await syncWorkspace();
    closeHome(); hideLoad();
    return;
  }
  hideLoad();
  await doDetect();
  if (state.detected?.supported) { closeHome(); $('btnScan').click(); }
  else if (state.detected?.engine) closeHome();
}
$('homeOpen').onclick = () => { state._homePick = true; openFolder($('homePath').value.trim() || null); };
$('homeDetect').onclick = async () => {
  const v = $('homePath').value.trim();
  if (!v) return toast('请输入路径', true);
  $('pathInput').value = v;
  await doDetect();
  if (state.detected?.supported) { closeHome(); $('btnScan').click(); }
};
$('homeBack').onclick = closeHome;
$('brandHome').onclick = openHome;

// 从后端会话/扫描状态同步工作台（启动恢复与缓存切换共用）
async function syncWorkspace() {
  try {
    const sess = await (await api('/api/session')).json();
    if (sess.active) {
      $('pathInput').value = sess.path;
      if (sess.engine_label) showEngineBadge(sess);
      $('btnScan').disabled = !sess.supported;
      $('btnModguide').disabled = !sess.supported;
      setProject(sess.path);
    }
    const st = await (await api('/api/scan/status')).json();
    if (st.state === 'idle') return;
    $('scanProgress').classList.remove('hidden');
    if (st.asset_count) { renderTypeList(st.type_counts); loadAssets(); $('btnExportAll').disabled = false; $('btnGallery').disabled = false; $('btnKp').disabled = false; }
    if (st.state === 'running' || st.state === 'paused') { $('btnScan').disabled = st.state === 'running'; pollScan(); }
    else $('scanProgress').querySelector('.label').textContent = `完成 · ${st.asset_count} 资源`;
    loadFavorites();
  } catch {}
}

// 启动时恢复上一次打开的项目
(async () => {
  initDividers();
  initSidebarToggles();
  loadFavorites();
  openHome();
  syncWorkspace();
  refreshApplied();
})();