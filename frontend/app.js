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
  // ---- Unreal ----
  StaticMesh: '静态网格', SkeletalMesh: '骨骼网格', Skeleton: '骨架',
  PhysicsAsset: '物理资产', AnimSequence: '动画序列', AnimMontage: '动画蒙太奇',
  AnimBlueprint: '动画蓝图', BlendSpace: '混合空间', PoseAsset: '姿态资产',
  TextureCube: '立方体贴图', Texture2DArray: '贴图数组', VolumeTexture: '体积贴图',
  TextureRenderTarget2D: '渲染目标贴图', SoundWave: '音频波形', SoundCue: '音频混合',
  SoundAttenuation: '音频衰减', MaterialInstance: '材质实例',
  MaterialFunction: '材质函数', MaterialParameterCollection: '材质参数集',
  Blueprint: '蓝图', WidgetBlueprint: '控件蓝图', DataTable: '数据表',
  CurveTable: '曲线表', StringTable: '字符串表', DataAsset: '数据资产',
  FontFace: '字体资源', ParticleSystem: '粒子系统', NiagaraSystem: 'Niagara 特效',
  LevelSequence: '关卡序列', Level: '关卡', PhysicalMaterial: '物理材质',
  CurveFloat: '浮点曲线', CurveVector: '向量曲线', CurveLinearColor: '颜色曲线',
  LandscapeLayerInfoObject: '地形图层信息', Landscape: '地形', ReverbEffect: '混响效果',
  SoundClass: '音频分类', SoundMix: '音频混音', UserWidget: '控件', FoliageType: '植被类型',
  Other: '其他',
};
const zh = (t) => TYPE_ZH[t] || t;
const IMAGE_TYPES = ['Texture2D', 'Sprite', 'Cubemap'];
const UE_IMAGE_TYPES = ['Texture2D', 'TextureCube', 'Texture2DArray', 'VolumeTexture'];
const EDITABLE_TYPES = ['TextAsset', 'MonoBehaviour', 'ScriptableObject', 'GameObject'];
const esc = (s) => String(s ?? '').replace(/[&<>"']/g, c =>
  ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));

const state = {
  detected: null, typeFilter: null, search: '', total: 0, items: [], page: 0,
  sortKey: null, sortDir: 1, thumbs: false,
  selected: new Set(), current: null, scanTimer: null, exportTimer: null, exportIds: [],
  favMode: false, favType: null, favorites: [], favIds: new Set(), favPending: null, favRenameKey: null,
  charParts: {}, meshSubdiv: new Map(), materials: {}, ueKey: '',
};

let partsAid = null, partsTextured = false, partsTimer = null, partsAsset = null;
let curTextured = false, partsPreviewTimer = null;
let matAid = null, matTextured = true, matAsset = null, matTimer = null, matPickAid = null, matPickMat = null;

// ---------------- 项目自定义名称 ----------------
// 后端按项目路径存展示名（projects.json 的 name / orig_name），前端缓存一份避免每次识别都回查
const projNames = new Map();   // 规范化路径 -> { name, orig }
const projKey = (p) => String(p || '').trim().replace(/[\\/]+$/, '').replace(/\//g, '\\').toLowerCase();
function projRemember(path, name, orig) {
  const k = projKey(path);
  if (!k) return;
  const base = orig || path.replace(/[\\/]+$/, '').split(/[\\/]/).pop() || path;
  projNames.set(k, { name: (name || base).trim() || base, orig: base });
}
function projDisplay(path) {
  const rec = projNames.get(projKey(path));
  const base = path.replace(/[\\/]+$/, '').split(/[\\/]/).pop() || path;
  return { name: rec?.name || base, orig: rec?.orig || base };
}

// ---------------- 视图状态记忆（按项目路径存 localStorage，刷新 / 重开项目后恢复） ----------------
let projectPathNow = '';   // 当前项目根（切换项目时用来判断是否要重置视图记忆）
let viewSaveTimer = null;
let pendingView = null;   // 待恢复的视角 / 贴图模式（打开资源时消费一次）
const viewKeyFor = () => 'ae_view_' + (projectPathNow || state.detected?.root || $('pathInput').value.trim() || '');
function camSnapshot() {
  if (!viewer?.current) return null;
  const { camera, controls } = viewer;
  return { p: camera.position.toArray().map(n => +n.toFixed(4)), t: controls.target.toArray().map(n => +n.toFixed(4)) };
}
function scheduleViewSave() {
  clearTimeout(viewSaveTimer);
  viewSaveTimer = setTimeout(saveViewNow, 500);
}
function saveViewNow() {
  const key = viewKeyFor();
  if (!(state.detected?.root || $('pathInput').value.trim())) return;
  const parts = {};
  for (const [aid, rec] of Object.entries(state.charParts)) {
    if (!rec) continue;
    const sub = {};
    if (rec.subdiv) for (const [k, v] of rec.subdiv) if (v) sub[k] = v;
    if (rec.excluded?.size || Object.keys(sub).length) parts[aid] = { ex: [...(rec.excluded || [])], sub };
  }
  const mats = {};
  for (const [aid, rec] of Object.entries(state.materials)) {
    if (!rec) continue;
    if (rec.hidden?.size || rec.swap?.size) mats[aid] = { hid: [...(rec.hidden || [])], sw: Object.fromEntries(rec.swap || []) };
  }
  const sub = {};
  for (const [k, v] of state.meshSubdiv || []) if (v) sub[k] = v;
  const data = {
    asset: state.current ? { id: state.current.id, name: state.current.name, type: state.current.type } : null,
    parts, mats, sub, textured: curTextured, cam: camSnapshot(), ts: Date.now(),
  };
  try { localStorage.setItem(key, JSON.stringify(data)); } catch {}
}
async function restoreSavedView() {
  let v = null;
  try { v = JSON.parse(localStorage.getItem(viewKeyFor()) || 'null'); } catch {}
  if (!v || !v.asset) return;
  for (const [aid, r] of Object.entries(v.parts || {})) {
    const rec = state.charParts[aid] ||
      (state.charParts[aid] = { parts: [], excluded: new Set(), subdiv: new Map(), loaded: false });
    rec.excluded = new Set(r.ex || []);
    if (r.sub) rec.subdiv = new Map(Object.entries(r.sub));
  }
  for (const [aid, r] of Object.entries(v.mats || {})) {
    const rec = matRec({ id: Number(aid) });
    rec.hidden = new Set(r.hid || []);
    rec.swap = new Map(Object.entries(r.sw || {}));
  }
  for (const [k, lv] of Object.entries(v.sub || {})) state.meshSubdiv.set(k, lv);
  let a = null;
  try { a = await (await api(`/api/asset/${v.asset.id}/info`)).json(); } catch {}
  if (!a || a.id == null) return;
  pendingView = { id: v.asset.id, cam: v.cam || null, textured: !!v.textured };
  selectAsset({ ...a, id: v.asset.id, name: a.name || v.asset.name, type: a.type || v.asset.type,
                size: a.size || 0, file: a.file || '', path_id: a.path_id || '' });
  toast('已恢复上次查看的模型与设置');
}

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

// ---- 资源名中文释义（与后端 glossary 同一套规则，客户端做缓存）----
const zhCache = new Map();
let zhTimer = null;
const zhPending = new Set();
function zhOf(name) { return zhCache.get(name) || ''; }
function zhQueue(names) {
  for (const n of names) if (n && !zhCache.has(n)) zhPending.add(n);
  clearTimeout(zhTimer);
  zhTimer = setTimeout(flushZh, 60);
}
async function flushZh() {
  const batch = [...zhPending].slice(0, 800);
  if (!batch.length) return;
  batch.forEach(n => zhPending.delete(n));
  try {
    const d = await (await postJson('/api/zh', { names: batch, online: false })).json();
    for (const [n, v] of Object.entries(d.zh || {})) zhCache.set(n, v || '');
  } catch {
    batch.forEach(n => zhCache.set(n, ''));
    return;
  }
  if (zhPending.size) flushZh();
  zhRefreshHooks.forEach(fn => { try { fn(); } catch {} });
}
const zhRefreshHooks = [];
// 有中文释义时按「中文（原名）」展示，便于同时看懂和对照
function zhLabel(name, zh) {
  const z = zh || zhOf(name);
  return z && z !== name ? `${z}（${name}）` : name;
}
// 释义异步到达后，把已渲染的联动/收藏标签补上中文
zhRefreshHooks.push(() => {
  try {
    if (link.active) {
      if (link.aClipName) {
        $('linkAClip').textContent = zhLabel(link.aClipName);
        $('linkAClip').title = zhLabel(link.aClipName);
      }
      if (link.bClipName) {
        $('linkBClip').textContent = zhLabel(link.bClipName);
        $('linkBClip').title = zhLabel(link.bClipName);
      }
    }
    if (link.favs?.length && !$('linkFavBox').classList.contains('hidden')) renderLinkFavs();
  } catch {}
});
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

// ---------------- 文件夹选择（项目目录用应用内选择器；导出目录用系统对话框） ----------------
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
function setProject(path, name, orig) {
  const row = $('projRow');
  const norm = (path || '').replace(/[\\/]+$/, '');
  const switched = !!(projectPathNow && norm && norm !== projectPathNow);
  if (norm) projectPathNow = norm;
  if (!path) { row.classList.add('hidden'); return; }
  if (name) projRemember(path, name, orig);
  const el = $('projName');
  const d = projDisplay(path);
  el.textContent = '📦 ' + d.name;
  el.title = (d.name !== d.orig ? `原名：${d.orig}\n` : '') + path + '\n双击或点 ✎ 可自定义项目名';
  row.classList.remove('hidden');
  $('btnRenameProject').classList.remove('hidden');
  // 换成另一个项目：上一个项目的筛选 / 搜索 / 预览 / 面板都不该跟过来
  if (switched) {
    resetViewMemory();
    toast('已切换项目，视图已重置');
  }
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
    const body = {};
    const isUE = state.detected?.engine === 'unreal';
    if (isUE && state.detected?.encrypted && !state.detected?.has_key && !state.ueKey) {
      const key = prompt('这个 Unreal 项目的 pak 是加密的。\n请粘贴 AES 密钥（64 位十六进制）；点取消则不提供：');
      if (key && key.trim()) { state.ueKey = key.trim(); }
    }
    if (isUE && state.ueKey) body.aes_key = state.ueKey;
    const r = await postJson('/api/scan', body);
    if (r?.need_key) toast('未提供 AES 密钥：加密的 pak 会读不出来（可重新识别并输入密钥）', true);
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
    if (st.notes?.length) toast(st.notes.join('；'), true);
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

// ---- 项目自定义名称：弹层编辑，只改展示名，不动磁盘目录 ----
async function loadProjectNames() {
  try {
    const list = await (await api('/api/projects')).json();
    for (const p of list || []) projRemember(p.path, p.name, p.orig_name);
    if (projectPathNow) {
      const d = projDisplay(projectPathNow);
      setProject(projectPathNow, d.name, d.orig);
    }
  } catch {}
}
let renameCtx = null;   // { path, after }
function openNameDialog(o) {
  renameCtx = { path: o.path || '', after: o.after || null };
  const d = projDisplay(o.path || '');
  $('nameDialogTitle').textContent = o.title || '项目名称';
  $('nameOrig').textContent = d.orig;
  $('nameInput').value = d.name === d.orig ? '' : d.name;
  $('nameInput').placeholder = d.orig;
  $('nameDialog').classList.remove('hidden');
  setTimeout(() => { $('nameInput').focus(); $('nameInput').select(); }, 0);
}
function closeNameDialog() { $('nameDialog').classList.add('hidden'); renameCtx = null; }
async function submitProjectName(name) {
  const path = renameCtx?.path || projectPathNow || '';
  if (!path) { closeNameDialog(); return; }
  let r;
  try {
    r = await (await postJson('/api/projects/rename', { path, name: name || '' })).json();
  } catch (e) { toast('重命名失败：' + e.message, true); return; }
  projRemember(path, r.name, r.orig_name);
  if (projectPathNow && projKey(path) === projKey(projectPathNow)) {
    setProject(projectPathNow, r.name, r.orig_name);
  }
  const after = renameCtx?.after;
  closeNameDialog();
  toast(r.name === r.orig_name ? `已恢复原名：${r.name}` : `项目名已改为「${r.name}」`);
  if (after) after(r);
  if (home.open) loadHome();
}
$('nameConfirm').onclick = () => submitProjectName($('nameInput').value.trim());
$('nameReset').onclick = () => submitProjectName('');
$('nameZh').onclick = async () => {
  const btn = $('nameZh');
  const path = renameCtx?.path || projectPathNow || '';
  const src = path ? projDisplay(path).orig : $('nameInput').value.trim();
  if (!src) return toast('先识别或打开一个项目', true);
  btn.disabled = true;
  const old = btn.textContent;
  btn.textContent = '译…';
  try {
    const r = await (await postJson('/api/projects/name_zh', { name: src })).json();
    if (r.zh) {
      $('nameInput').value = r.zh;
      $('nameInput').focus();
      $('nameInput').select();
    } else {
      toast(`「${src}」没有查到中文译名，可手动填写（词典未收录，配置在线翻译后可兜底）`, true);
    }
  } catch (e) {
    toast('翻译失败：' + e.message, true);
  }
  btn.disabled = false;
  btn.textContent = old;
};
$('nameCancel').onclick = closeNameDialog;
$('nameDialog').onclick = (ev) => { if (ev.target.id === 'nameDialog') closeNameDialog(); };
$('nameInput').onkeydown = (ev) => {
  if (ev.key === 'Enter') { ev.preventDefault(); submitProjectName(ev.target.value.trim()); }
  else if (ev.key === 'Escape') { ev.preventDefault(); closeNameDialog(); }
};
$('btnRenameProject').onclick = () => {
  const path = projectPathNow || state.detected?.root || $('pathInput').value.trim();
  if (!path) return toast('先识别或打开一个项目', true);
  openNameDialog({ path, title: '项目名称' });
};
$('projName').ondblclick = () => $('btnRenameProject').click();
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
  viewRestoredFor = '';
  pendingView = null;
  $('pathInput').value = '';
  $('projRow').classList.add('hidden');
  $('btnRenameProject').classList.add('hidden');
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
  projectPathNow = '';
}

// 切换项目时清空上一个项目留下的视图记忆：筛选 / 搜索 / 排序 / 分页 / 选中 / 预览 / 各面板
function resetViewMemory() {
  clearTimeout(viewSaveTimer); viewSaveTimer = null;
  clearTimeout(partsTimer); clearTimeout(matTimer); clearTimeout(partsPreviewTimer);
  pendingView = null;
  viewRestoredFor = '';
  Object.assign(state, {
    typeFilter: null, search: '', total: 0, items: [], page: 0, current: null,
    sortKey: null, sortDir: 1, favMode: false, favType: null,
    charParts: {}, materials: {}, meshSubdiv: new Map(),
  });
  state.selected.clear();
  selRow = null;
  partsAid = null; partsAsset = null; partsTextured = false;
  matAid = null; matAsset = null; matPickAid = null; matPickMat = null;
  curTextured = false;
  anim.clips = []; anim.charId = null; anim.clipId = null;
  hideAnimPanel();
  hideLinkPanel();
  link.a = null; link.aClip = null; link.aClipName = '';
  link.b = null; link.bClip = null; link.bClipName = '';
  link.clipCache = {};
  $('partsPanel').classList.add('hidden');
  $('matPanel').classList.add('hidden');
  closeGallery(); closeKp(); closeModguide(); closeFavDialog();
  $('exportDialog').classList.add('hidden');
  $('searchInput').value = '';
  $('checkAll').checked = false;
  for (const id of ['thName', 'thSize']) $(id).querySelector('.arrow').textContent = '';
  updateExportButtons();
  $('typeList').innerHTML = '<li class="empty">切换项目…</li>';
  $('assetTbody').innerHTML = '<tr><td colspan="7" class="empty">切换项目…</td></tr>';
  $('listCount').textContent = '0 项';
  $('pageLabel').textContent = '1 / 1';
  $('btnPrev').disabled = $('btnNext').disabled = true;
  previewToken++;
  destroyViewerCanvas();
  $('previewTitle').textContent = '预览';
  $('previewMeta').innerHTML = '';
  $('previewActions').innerHTML = '';
  $('previewBody').innerHTML = '<div class="placeholder">点击左侧资源进行预览</div>';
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

// ---------------- 资源列表（后端分页 + 后端排序，只取当前页元数据） ----------------
async function fetchPage(page) {
  const params = new URLSearchParams({
    offset: page * PAGE_SIZE, limit: PAGE_SIZE, search: state.search,
  });
  if (state.typeFilter) params.set('type', state.typeFilter);
  if (state.sortKey) { params.set('sort', state.sortKey); params.set('dir', String(state.sortDir)); }
  const d = await (await api('/api/assets?' + params)).json();
  return { items: d.items || [], total: d.total || 0 };
}
async function loadAssets() {
  if (state.favMode) { applyFavList(); return; }
  const pages = Math.max(1, Math.ceil((state.total || 1) / PAGE_SIZE));
  state.page = Math.min(state.page, pages - 1);
  const d = await fetchPage(state.page);
  if (d.items.length === 0 && state.page > 0) {   // 过滤条件变了导致页码超界，退回末页
    state.page = Math.max(0, Math.ceil(d.total / PAGE_SIZE) - 1);
    const d2 = await fetchPage(state.page);
    state.items = d2.items; state.total = d2.total;
  } else {
    state.items = d.items; state.total = d.total;
  }
  renderTable();
  maybeRestoreView();
}
// 每个项目只自动恢复一次（回到上次看的模型 / 部件勾选 / 材质替换 / 视角）
let viewRestoredFor = '';
async function maybeRestoreView() {
  const key = viewKeyFor();
  if (!key || !state.total || viewRestoredFor === key || state.current) return;
  viewRestoredFor = key;
  await restoreSavedView();
}
function applyFavList() {
  const q = state.search.toLowerCase();
  let arr = state.favorites;
  if (state.favType) arr = arr.filter(a => a.type === state.favType);
  if (q) arr = arr.filter(a => (a.alias || '').toLowerCase().includes(q) || a.name.toLowerCase().includes(q));
  if (state.sortKey) {
    const dir = state.sortDir;
    arr = [...arr];
    if (state.sortKey === 'name')
      arr.sort((a, b) => dir * a.name.localeCompare(b.name, 'zh-CN', { numeric: true, sensitivity: 'base' }));
    else
      arr.sort((a, b) => dir * (a.size - b.size));
  }
  state.total = arr.length;
  const pages = Math.max(1, Math.ceil(arr.length / PAGE_SIZE));
  state.page = Math.min(state.page, pages - 1);
  state.items = arr.slice(state.page * PAGE_SIZE, (state.page + 1) * PAGE_SIZE);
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
function pageItems() {
  return state.items;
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
    loadAssets();
  };
}
bindSort('thName', 'name');
bindSort('thSize', 'size');
function buildRow(a) {
  const tr = document.createElement('tr');
  tr.dataset.id = a.id;
  tr.dataset.name = a.name;
  if (state.current?.id === a.id) { tr.classList.add('selected'); selRow = tr; }
  const fav = state.favIds.has(a.id);
  const thumb = (state.thumbs && IMAGE_TYPES.includes(a.type))
    ? `<img class="thumb" loading="lazy" decoding="async" alt="" src="/api/thumbnail/${a.id}" onerror="this.remove()">`
    : '';
  const zname = a.zh || zhOf(a.name);
  const nameInner = a.alias
    ? `<div class="fav-name-cell"><span>${esc(a.alias)}</span><span class="orig">${esc(a.name)}</span></div>`
    : `<span class="name-text">${esc(a.name)}</span>`;
  const zhLine = (zname && zname !== a.name && !a.alias)
    ? `<div class="name-zh">${esc(zname)}</div>` : '';
  const nameCell = `<td class="name" title="${esc(a.name)}${zname && zname !== a.name ? ' · ' + esc(zname) : ''}"><div class="name-wrap">${nameInner}${thumb}</div>${zhLine}</td>`;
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
  scheduleViewSave();
}
async function navigateList(dir) {
  const items = pageItems();
  if (!items.length) return;
  const idx = items.findIndex(x => x.id === state.current?.id);
  const ni = idx === -1 ? (dir > 0 ? 0 : items.length - 1) : idx + dir;
  if (ni < 0) {
    if (state.page === 0) return;
    state.page--; await loadAssets();
    const prev = pageItems();
    if (prev.length) selectAsset(prev[prev.length - 1]);
  } else if (ni >= items.length) {
    if (state.page >= Math.ceil(state.total / PAGE_SIZE) - 1) return;
    state.page++; await loadAssets();
    if (pageItems().length) selectAsset(pageItems()[0]);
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
function fillZhCells() {
  for (const tr of document.querySelectorAll('#assetTbody tr[data-name]')) {
    if (tr.querySelector('.name-zh')) continue;
    const name = tr.dataset.name;
    const z = zhOf(name);
    const td = tr.querySelector('td.name');
    if (!td || !z || z === name || td.querySelector('.fav-name-cell')) continue;
    const d = document.createElement('div');
    d.className = 'name-zh';
    d.textContent = z;
    td.appendChild(d);
  }
}
zhRefreshHooks.push(fillZhCells);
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
  zhQueue(items.map(a => a.name));
  wrap.scrollTop = scroll;
  $('checkAll').checked = items.every(a => state.selected.has(a.id));
}
$('btnPrev').onclick = () => { state.page--; $('assetTableWrap').scrollTop = 0; loadAssets(); };
$('btnNext').onclick = () => { state.page++; $('assetTableWrap').scrollTop = 0; loadAssets(); };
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
  controls.addEventListener('end', () => scheduleViewSave());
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
    linkTick(dt);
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
// ---------------- 预览加载态（进度 / 计时 / 取消） ----------------
let loadCtl = null, loadStart = 0, loadTick = null;
function showPreviewLoading(text = '加载中…') {
  hidePreviewLoading();
  loadStart = performance.now();
  const el = document.createElement('div');
  el.id = 'previewLoading';
  el.className = 'pl-box';
  el.innerHTML =
    '<div class="pl-ring"></div>' +
    `<div class="pl-text">${esc(text)}</div>` +
    '<div class="pl-bar"><i></i></div>' +
    '<div class="pl-meta"><span class="pl-size">准备中…</span><span class="pl-time">0.0s</span></div>' +
    '<button class="pl-cancel btn small ghost">取消</button>';
  el.querySelector('.pl-cancel').onclick = () => {
    previewToken++;
    try { loadCtl?.abort(); } catch {}
    hidePreviewLoading();
    toast('已取消加载');
  };
  $('previewBody').appendChild(el);
  loadCtl = loadCtl || new AbortController();
  clearInterval(loadTick);
  loadTick = setInterval(() => {
    const t = document.querySelector('#previewLoading .pl-time');
    if (!t) { clearInterval(loadTick); return; }
    t.textContent = ((performance.now() - loadStart) / 1000).toFixed(1) + 's';
  }, 100);
}
function setPreviewProgress(loaded, total) {
  const el = document.getElementById('previewLoading');
  if (!el) return;
  const pct = total ? Math.min(100, Math.round(loaded / total * 100)) : 0;
  el.querySelector('.pl-bar i').style.width = (total ? pct : 30) + '%';
  el.querySelector('.pl-size').textContent = total
    ? `${fmtSize(loaded)} / ${fmtSize(total)} · ${pct}%`
    : `已接收 ${fmtSize(loaded)}`;
}
function hidePreviewLoading() {
  clearInterval(loadTick);
  document.getElementById('previewLoading')?.remove();
  loadCtl = null;
}
// 带进度的取字节（拿不到 content-length 时退化为一次性读取）
async function fetchBuf(url, ctl) {
  const r = await fetch(url, { signal: ctl?.signal });
  if (!r.ok) {
    let detail = r.statusText;
    try { detail = (await r.json()).detail || detail; } catch {}
    throw new Error(detail);
  }
  const total = Number(r.headers.get('content-length') || 0);
  if (!r.body || !total) {
    const b = await r.arrayBuffer();
    setPreviewProgress(b.byteLength, b.byteLength);
    return b;
  }
  const reader = r.body.getReader();
  const chunks = [];
  let loaded = 0;
  setPreviewProgress(0, total);
  for (;;) {
    const { done, value } = await reader.read();
    if (done) break;
    chunks.push(value);
    loaded += value.length;
    setPreviewProgress(loaded, total);
  }
  const out = new Uint8Array(loaded);
  let off = 0;
  for (const c of chunks) { out.set(c, off); off += c.length; }
  return out.buffer;
}
function previewErrorCard(a, token, msg) {
  $('previewBody').innerHTML = '';
  const box = document.createElement('div');
  box.className = 'placeholder';
  box.innerHTML = `<div style="color:#ff8080">加载失败：${esc(msg)}</div>`;
  const btn = document.createElement('button');
  btn.className = 'btn small'; btn.textContent = '重试'; btn.style.marginTop = '10px';
  btn.onclick = () => showPreview(a);
  box.appendChild(btn);
  $('previewBody').appendChild(box);
}
async function showMeshPreview(a, token, opts = {}) {
  let { refresh = false, textured = false, keepView = false, ignoreSubdiv = false, cam = null } = opts;
  if (link.active && link.a?.id !== a.id) hideLinkPanel();
  if (pendingView?.id === a.id) {
    if (pendingView.textured) textured = true;
    cam = cam || pendingView.cam;
  }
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
  // 材质改动：不贴图的材质 / 替换后的贴图（只在贴图模式下有意义）
  if (textured) {
    const mrec = state.materials[a.id];
    if (mrec?.hidden?.size) q.push('mat_hide=' + encodeURIComponent(JSON.stringify([...mrec.hidden])));
    if (mrec?.swap?.size) q.push('mat_swap=' + encodeURIComponent(JSON.stringify(Object.fromEntries(mrec.swap))));
  }
  // 已设细分等级 → 预览直接渲染细分后的网格（与导出几何一致）
  const pl = ignoreSubdiv ? {} : previewPartLevels(a);
  if (Object.keys(pl).length) q.push('part_levels=' + encodeURIComponent(JSON.stringify(pl)));
  const url = `/api/preview/${a.id}` + (q.length ? '?' + q.join('&') : '');
  let gltf;
  loadCtl = new AbortController();
  try {
    const buf = await fetchBuf(url, loadCtl);
    if (token !== previewToken) return;
    gltf = await parseGLB(buf);
    if (token !== previewToken) return;
    v.clear();
    v.root.add(gltf.scene);
    v.frame(gltf.scene, keepView);
    if (cam) {
      // 恢复上次的视角（位置 + 目标点）
      v.camera.position.fromArray(cam.p);
      v.controls.target.fromArray(cam.t);
      v.controls.update();
    }
    if (pendingView?.id === a.id) pendingView = null;
    v.applyWireframe();
    updateSubdivBadge(a, gltf.scene, ignoreSubdiv);
    scheduleViewSave();     // 渲染完再存一次，确保视角快照是最新的
  } catch (e) {
    if (e.name === 'AbortError') return;
    if (token !== previewToken) return;
    previewErrorCard(a, token, e.message);
    throw e;
  } finally {
    hidePreviewLoading();
  }
  const actions = [
    { label: '线框', primary: v.wireframe, title: '实体 / 线框切换（开关状态在切换资源、素模/贴图、刷新后保留）',
      fn: (btn) => { btn.classList.toggle('primary', v.toggleWireframe()); } },
    { label: '重置视角', fn: () => v.current && v.frame(v.current) },
  ];
  if (a.type === 'Mesh' || a.type === 'Character') {
    actions.unshift({ label: '动画播放',
      title: a.type === 'Character' ? '选择动画直接播放' : '该模型没有骨骼，只能在联动预览里按静态模型摆位',
      fn: () => openAnimPanel(a, textured) });
    actions.unshift({ label: '联动预览',
      title: a.type === 'Character'
        ? '再拉一个角色或模型同屏，各自播动画、共用一条时间轴，并可合并导出'
        : '把当前模型当静态摆件参与联动：可与角色或另一个模型同屏，并合并导出',
      fn: (btn) => {
        if (link.active) { hideLinkPanel(); btn.classList.remove('primary'); return; }
        openLinkPanel(a, textured);
        btn.classList.add('primary');
      } });
  }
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
    const hidden = state.charParts[a.id]?.excluded?.size || 0;
    actions.unshift({ label: hidden ? `当前部件·隐${hidden}` : '当前部件',
                      fn: (btn) => togglePartsPanel(a, textured, btn) });
  }
  if (a.type === 'Mesh' || a.type === 'Character') {
    // 材质贴图：展开材质面板（勾选 / 替换贴图），不再只是贴图↔素模一键切换
    actions.unshift({ label: matButtonLabel(a, textured),
                      fn: (btn) => toggleMatPanel(a, textured, btn) });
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
// 材质改动查询串（隐藏的材质 / 替换后的贴图），只在贴图模式下有意义
function matQuery(aid, textured = true) {
  if (!textured) return '';
  const m = state.materials[aid];
  let s = '';
  if (m?.hidden?.size) s += '&mat_hide=' + encodeURIComponent(JSON.stringify([...m.hidden]));
  if (m?.swap?.size) s += '&mat_swap=' + encodeURIComponent(JSON.stringify(Object.fromEntries(m.swap)));
  return s;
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
  $('matPanel').classList.add('hidden');   // 与材质面板同一位置，互斥展开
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
// 资源名展示：中文释义在前，原始名（英文 / 拼音）在后，便于对照
function nameNode(zh, orig, cls = '') {
  const span = document.createElement('span');
  if (cls) span.className = cls;
  if (zh && zh !== orig) {
    const a = document.createElement('span');
    a.className = 'zh'; a.textContent = zh;
    const b = document.createElement('span');
    b.className = 'orig'; b.textContent = orig;
    span.append(a, b);
  } else {
    span.textContent = orig || '';
  }
  return span;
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
    const nm = nameNode(p.zh, p.name, 'parts-name');
    nm.title = [p.zh && p.zh !== p.name ? `${p.zh}（${p.name}）` : p.name, p.mesh].filter(Boolean).join(' · ');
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
function updateSubdivBadge(a, scene, ignoreSubdiv = false) {
  // 预览区标注当前渲染的细分级别与实际面数，确认细分确实生效
  const meta = $('previewMeta');
  if (!meta) return;
  meta.querySelector('.subdiv-sep')?.remove();
  meta.querySelector('.subdiv-badge')?.remove();
  if (ignoreSubdiv) return;   // 材质面板预览：按原始面数 + 贴图渲染，不显示细分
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
  scheduleViewSave();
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
  scheduleViewSave();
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

// ---------------- 材质贴图面板（勾选 / 替换 / 还原） ----------------
function matRec(a) {
  let rec = state.materials[a.id];
  if (!rec) rec = state.materials[a.id] = { list: [], hidden: new Set(), swap: new Map(), loaded: false };
  return rec;
}
function matButtonLabel(a) {
  const rec = state.materials[a.id];
  if (!rec) return '材质贴图';
  const hid = rec.hidden?.size || 0, sw = rec.swap?.size || 0;
  if (sw) return `材质贴图·换${sw}`;
  if (hid) return `材质贴图·素${hid}`;
  return '材质贴图';
}
function syncMatBtn(a) {
  const btn = [...document.querySelectorAll('#previewActions button')]
    .find(b => b.textContent.startsWith('材质贴图'));
  if (btn) btn.textContent = matButtonLabel(a);
}
async function toggleMatPanel(a, textured, btn) {
  const panel = $('matPanel');
  if (matAid === a.id && !panel.classList.contains('hidden')) {
    panel.classList.add('hidden'); syncMatBtn(a); return;
  }
  matAid = a.id; matAsset = a; matTextured = true;
  $('partsPanel').classList.add('hidden');   // 与部件面板同一位置，互斥展开
  panel.classList.remove('hidden');
  const rec = matRec(a);
  if (!rec.loaded) {
    $('matCount').textContent = '…';
    $('matList').innerHTML = '<div class="parts-empty">加载材质…</div>';
    try {
      const d = await (await api(`/api/materials/${a.id}`)).json();
      rec.list = d.materials || [];
      rec.loaded = true;
    } catch (e) {
      $('matList').innerHTML = `<div class="parts-empty">加载失败：${esc(e.message)}</div>`;
      return;
    }
  }
  renderMatList(a);
  // 打开面板即按「原始面数 + 当前贴图设置」重渲染，保证看到贴图效果
  try {
    await showMeshPreview(a, ++previewToken, { textured: true, ignoreSubdiv: true });
  } catch (e) {
    toast('贴图加载失败：' + e.message, true);
  }
  syncMatBtn(a);
}
function renderMatList(a) {
  const rec = matRec(a);
  const list = $('matList');
  const total = rec.list.length;
  $('matCount').textContent = `${total - rec.hidden.size}/${total}`;
  list.innerHTML = '';
  if (!total) {
    list.innerHTML = '<div class="parts-empty">该资源没有可用材质</div>';
    return;
  }
  for (const m of rec.list) {
    const on = !rec.hidden.has(m.id);
    const sw = rec.swap.get(m.id);
    const row = document.createElement('div');
    row.className = 'parts-row mat-row' + (on ? '' : ' off');
    const cb = document.createElement('input');
    cb.type = 'checkbox'; cb.checked = on;
    cb.onchange = () => {
      if (cb.checked) rec.hidden.delete(m.id); else rec.hidden.add(m.id);
      row.classList.toggle('off', !cb.checked);
      $('matCount').textContent = `${rec.list.length - rec.hidden.size}/${rec.list.length}`;
      scheduleMatApply(a);
    };
    const nm = nameNode(m.zh, m.name, 'parts-name mat-name');
    nm.title = (m.parts && m.parts.length)
      ? `${m.zh ? m.zh + '（' + m.name + '）' : m.name}（用于 ${m.parts.join(' / ')}）`
      : (m.zh && m.zh !== m.name ? `${m.zh}（${m.name}）` : m.name);
    const tex = document.createElement('span');
    const tzh = m.texture && m.texture.zh;
    tex.className = 'mat-tex' + (sw ? ' swapped' : '') + (m.texture || sw ? '' : ' none');
    tex.textContent = sw ? `→ ${sw.name || '贴图'}` : ((m.texture && m.texture.name) || '无贴图');
    tex.title = sw
      ? `已替换：${sw.name || ''}`
      : ((m.texture && m.texture.name ? `${tzh ? tzh + ' · ' : ''}${m.texture.name}` : '该材质没有底色贴图'));
    const pick = document.createElement('button');
    pick.className = 'btn small ghost mat-btn';
    pick.textContent = '替换';
    pick.onclick = (e) => { e.stopPropagation(); openTexPicker(a, m); };
    row.append(cb, nm, tex, pick);
    if (sw) {
      const undo = document.createElement('button');
      undo.className = 'btn small ghost mat-btn';
      undo.textContent = '还原';
      undo.title = '恢复该材质的原贴图';
      undo.onclick = (e) => {
        e.stopPropagation();
        rec.swap.delete(m.id);
        renderMatList(a);
        applyMatSelection(a);
      };
      row.append(undo);
    }
    list.appendChild(row);
  }
}
function scheduleMatApply(a) {
  clearTimeout(matTimer);
  matTimer = setTimeout(() => applyMatSelection(a), 160);
}
async function applyMatSelection(a, opts = {}) {
  if (state.current?.id !== a.id) return;
  try {
    await showMeshPreview(a, ++previewToken,
      { textured: true, ignoreSubdiv: true, keepView: opts.keepView !== false });
  } catch (e) {
    toast('材质预览失败：' + e.message, true);
  }
  syncMatBtn(a);
  scheduleViewSave();
}
$('matAll').onclick = () => {
  const a = matAsset;
  if (!a) return;
  const rec = matRec(a);
  rec.hidden.clear();
  renderMatList(a); applyMatSelection(a);
};
$('matPlain').onclick = () => {
  const a = matAsset;
  if (!a) return;
  const rec = matRec(a);
  rec.hidden = new Set(rec.list.map(m => m.id));
  renderMatList(a); applyMatSelection(a);
};
$('matClose').onclick = () => {
  $('matPanel').classList.add('hidden');
  if (matAsset) syncMatBtn(matAsset);
};

// 贴图替换选择器：列出项目里的 Texture2D，点选即替换
async function openTexPicker(a, mat) {
  matPickAid = a.id; matPickMat = mat;
  $('texDialogTitle').textContent = `替换贴图 · ${mat.name}`;
  // 预填材质名做搜索（同类贴图通常同名前缀），清空输入框即可浏览全部贴图
  const base = (mat.name || '').trim();
  $('texSearch').value = base;
  $('texList').innerHTML = '';
  $('texDialog').classList.remove('hidden');
  await loadTexChoices(base);
  setTimeout(() => { $('texSearch').focus(); $('texSearch').select(); }, 50);
}
let texTimer = null;
async function loadTexChoices(q) {
  const box = $('texList');
  box.innerHTML = '<div class="parts-empty">搜索中…</div>';
  try {
    const params = new URLSearchParams({ offset: 0, limit: 48, type: 'Texture2D', search: q || '' });
    const d = await (await api('/api/assets?' + params)).json();
    if (!d.items.length) { box.innerHTML = '<div class="parts-empty">没有匹配的贴图</div>'; return; }
    box.innerHTML = '';
    for (const it of d.items) {
      const cell = document.createElement('button');
      cell.className = 'tex-cell';
      cell.title = it.name + (it.size ? ` · ${it.size}` : '');
      const img = document.createElement('img');
      img.loading = 'lazy';
      img.src = `/api/thumbnail/${it.id}`;
      img.onerror = () => { img.style.visibility = 'hidden'; };
      const cap = document.createElement('span');
      cap.textContent = it.name;
      cell.append(img, cap);
      cell.onclick = () => {
        const rec = matRec(matAsset);
        rec.swap.set(matPickMat.id, { id: it.id, name: it.name });   // 用资源 id，跨文件的贴图也能替换
        $('texDialog').classList.add('hidden');
        renderMatList(matAsset);
        applyMatSelection(matAsset);
      };
      box.appendChild(cell);
    }
  } catch (e) {
    box.innerHTML = `<div class="parts-empty">加载失败：${esc(e.message)}</div>`;
  }
}
$('texSearch').oninput = (ev) => {
  clearTimeout(texTimer);
  const q = ev.target.value.trim();
  texTimer = setTimeout(() => loadTexChoices(q), 300);
};
$('texCancel').onclick = () => $('texDialog').classList.add('hidden');
$('texReset').onclick = () => {
  if (!matAsset || !matPickMat) return;
  matRec(matAsset).swap.delete(matPickMat.id);
  $('texDialog').classList.add('hidden');
  renderMatList(matAsset);
  applyMatSelection(matAsset);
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
  $('animModeMatch').disabled = a.type !== 'Character';
  $('animClipBtn').disabled = a.type !== 'Character';
  $('animSearch').disabled = a.type !== 'Character';
  if (a.type !== 'Character') {
    // 单网格模型没有骨骼：面板保留，但只能看说明，无法驱动动画
    $('animDropdown').classList.add('hidden');
    $('animScanState').textContent = '该模型没有骨骼，无法播放动画';
    $('animList').innerHTML = '<div class="empty">这是纯网格模型（无骨骼），动画无法驱动它。<br>' +
      '可以点「联动预览」把它当静态摆件和角色/其他模型同屏，并合并导出。</div>';
    return;
  }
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
    const czh = c.zh && c.zh !== c.name ? `<i class="nm-zh">${esc(c.zh)}</i>` : '';
    div.className = 'item' + (c.id === anim.clipId ? ' active' : '') + (bound ? ' bound' : '');
    div.innerHTML = `<span class="nm">${bound ? '<span class="boost">绑</span> ' : (c.boost ? '<span class="boost">★</span> ' : '')}${esc(c.name)}${czh}</span>` +
      `<span class="meta">${c.duration ? c.duration.toFixed(2) + 's · ' : ''}${esc(c.file || '')}</span>` +
      `<button class="bind-toggle${bound ? ' on' : ''}" title="${bound ? '取消绑定' : '绑定到角色'}">${bound ? '解绑' : '绑定'}</button>`;
    div.onclick = () => loadClip(c.id, c.name, c.zh);
    div.querySelector('.bind-toggle').onclick = (ev) => { ev.stopPropagation(); bindClip(c.id, bound); };
    return div;
  };
  const sec = (t) => { const h = document.createElement('div'); h.className = 'anim-sec'; h.textContent = t; return h; };
  const hit = (c) => !q || c.name.toLowerCase().includes(q) || (c.zh || '').includes(q);
  if (anim.mode === 'manual') {
    const binds = anim.binds.filter(hit);
    const boundIds = new Set(anim.binds.map(b => b.id));
    const rest = anim.manual.filter(c => !boundIds.has(c.id) && hit(c)).slice(0, 200);
    if (!binds.length && !rest.length) { box.innerHTML = '<div class="empty">无动画</div>'; return; }
    if (binds.length) { frag.appendChild(sec(`已绑定 (${binds.length})`)); binds.forEach(c => frag.appendChild(mk(c, true))); }
    frag.appendChild(sec(q ? `搜索全部动画 (${rest.length})` : '全部动画（点击播放并绑定）'));
    rest.forEach(c => frag.appendChild(mk(c, false)));
  } else {
    const all = anim.clips.filter(hit);
    const boundIds = new Set(anim.binds.map(b => b.id));
    const boundItems = all.filter(c => boundIds.has(c.id));
    const rest = all.filter(c => !boundIds.has(c.id)).slice(0, 300);
    if (!boundItems.length && !rest.length) { box.innerHTML = '<div class="empty">无匹配动画（点「自动匹配兼容」检索）</div>'; return; }
    if (boundItems.length) {
      frag.appendChild(sec(`已绑定 (${boundItems.length})`));
      boundItems.forEach(c => frag.appendChild(mk(c, true)));
    }
    frag.appendChild(sec(q ? `兼容动画搜索结果 (${rest.length})` : `兼容动画（点击播放并绑定）`));
    rest.forEach(c => frag.appendChild(mk(c, false)));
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
    loadBinds();
    pollClips();
  }
  renderAnimList();
}
async function loadBinds() {
  try { anim.binds = (await (await api(`/api/character_binds/${anim.charId}`)).json()).binds || []; }
  catch { anim.binds = []; }
  if (anim.active) renderAnimList();
}
async function loadManual(q) {
  try {
    anim.manual = (await (await api(`/api/assets?type=AnimationClip&search=${encodeURIComponent(q)}&limit=200`)).json()).items || [];
  } catch { anim.manual = []; }
  if (anim.mode === 'manual') renderAnimList();
}
async function bindClip(id, remove = false) {
  // 乐观更新：先改本地列表让 UI 立刻有反馈（绑上「绑」标识并从列表移到「已绑定」分组）
  const cur = anim.binds.slice();
  if (remove) anim.binds = cur.filter(b => b.id !== id);
  else if (!cur.some(b => b.id === id)) {
    const src = anim.clips.find(c => c.id === id) || anim.manual.find(c => c.id === id);
    anim.binds = cur.concat([{ id, name: src ? src.name : String(id) }]);
  }
  renderAnimList();
  try {
    anim.binds = (await (await postJson(`/api/character_binds/${anim.charId}`, { clip: id, remove })).json()).binds || anim.binds;
  } catch (e) {
    $('animScanState').textContent = `${remove ? '解绑' : '绑定'}失败：${e.message}`;
  }
  if (anim.active) renderAnimList();
}
async function loadClip(id, name, zhName) {
  const token = ++previewToken;
  $('animDropdown').classList.add('hidden');
  $('animClipBtn').textContent = '加载中…';
  const v = viewer || initViewer();
  try {
    const url = `/api/character_anim/${anim.charId}?clip=${id}&textured=${anim.textured ? 1 : 0}` +
      partsExcludeQuery(anim.charId) + matQuery(anim.charId, anim.textured);
    const gltf = await parseGLB(await (await api(url)).arrayBuffer());
    if (token !== previewToken || !anim.active) return;
    v.clear();
    v.root.add(gltf.scene);
    v.frame(gltf.scene);
    v.applyWireframe();
    anim.clipId = id; anim.clipName = name;
    const btnZh = zhName || zhOf(name);
    $('animClipBtn').textContent = (btnZh && btnZh !== name ? `${btnZh}（${name}）` : name) + ' ▾';
    $('animClipBtn').title = btnZh && btnZh !== name ? `${btnZh}（${name}）` : name;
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
  const outDir = lastExportDir || await pickExportDir();
  if (!outDir) return;
  const t = anim.action.time;
  const btn = $('animExportFrame');
  btn.disabled = true; const old = btn.textContent; btn.textContent = '导出中…';
  try {
    const fmt = $('animExportFmt').value || '3mf';
    // 细分等级跟随「批量导出」面板设置（GLB 不受影响）
    const subdiv = Number($('exportSubdiv').value) || 0;
    const smooth = $('exportSmooth').checked;
    const rec = state.charParts[anim.charId];
    const pl = {};
    if (rec?.subdiv) for (const [pid, lv] of rec.subdiv) if (lv > 0) pl[pid] = lv;
    const url = `/api/character_anim/${anim.charId}?clip=${anim.clipId}&pose=${t.toFixed(4)}` +
      `&textured=${anim.textured ? 1 : 0}&format=${fmt}&subdiv=${subdiv}&smooth=${smooth ? 1 : 0}` +
      (Object.keys(pl).length ? `&part_levels=${encodeURIComponent(JSON.stringify(pl))}` : '') +
      `&out_dir=${encodeURIComponent(outDir)}` +
      partsExcludeQuery(anim.charId) + matQuery(anim.charId, anim.textured);
    const res = await api(url);
    const ct = res.headers.get('content-type') || '';
    if (ct.includes('application/json')) {
      const d = await res.json();
      toast(`已导出 → ${d.path}`);
    } else {
      // 兜底：后端未写盘时退回浏览器下载
      const buf = await res.arrayBuffer();
      const mime = { glb: 'model/gltf-binary', obj: 'text/plain', '3mf': 'model/3mf' }[fmt] || 'application/octet-stream';
      const a = document.createElement('a');
      a.href = URL.createObjectURL(new Blob([buf], { type: mime }));
      a.download = `${state.current?.name || 'character'}_${anim.clipName}_t${t.toFixed(2)}.${fmt}`;
      a.click();
      URL.revokeObjectURL(a.href);
      toast(`已导出当前帧姿态（${fmt.toUpperCase()}${fmt !== 'glb' && subdiv ? ` · 细分 ${subdiv} 级` : ''}）`);
    }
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

// ---------------- 双角色联动（通用：任意项目任意两名角色） ----------------
const link = {
  active: false, textured: false,
  a: null, aClip: null, aClipName: '',
  b: null, bClip: null, bClipName: '',
  groupA: null, groupB: null, root: null,
  mixerA: null, mixerB: null, actA: null, actB: null,
  durA: 0, durB: 0, duration: 0, time: 0, playing: true, seeking: false,
  pickSide: null, clips: [], scanTimer: null, clipCache: {}, loadSeq: 0, dockRO: null, favs: [],
  place: { gap: 1.2, lift: 0, fwd: 0, rot: 180 },
};
function linkPlaceText() {
  const p = link.place;
  return { gap: p.gap.toFixed(2), lift: p.lift.toFixed(2), fwd: p.fwd.toFixed(2) };
}
function applyLinkPlace() {
  const p = link.place;
  if (link.groupA) link.groupA.position.set(-p.gap / 2, 0, 0);
  if (link.groupB) {
    link.groupB.position.set(p.gap / 2, p.lift, p.fwd);
    link.groupB.rotation.y = THREE.MathUtils.degToRad(p.rot);
  }
  const t = linkPlaceText();
  $('linkGapV').textContent = t.gap;
  $('linkLiftV').textContent = t.lift;
  $('linkFwdV').textContent = t.fwd;
}
function hideLinkPanel() {
  link.active = false;
  clearTimeout(link.scanTimer);
  $('linkPanel').classList.add('hidden');
  $('linkCharList').classList.add('hidden');
  $('linkClipBox').classList.add('hidden');
  $('linkFavBox').classList.add('hidden');
  $('previewBody').style.marginBottom = '';
  if (viewer) { viewer.mixer = null; }
  link.groupA = link.groupB = link.root = null;
  link.mixerA = link.mixerB = link.actA = link.actB = null;
}
// 面板固定在预览区底部：画布让出等高的空间；空间不够时保住最小画布高度，面板压在画布下沿
function syncLinkDock() {
  const p = $('linkPanel'), body = $('previewBody');
  if (!p || !body) return;
  if (!link.active || p.classList.contains('hidden')) { body.style.marginBottom = ''; return; }
  const pane = $('previewPane');
  const head = $('previewHeader')?.offsetHeight || 0;
  const meta = $('previewMeta')?.offsetHeight || 0;
  const avail = (pane?.clientHeight || 0) - head - meta;
  const reserve = Math.min(p.offsetHeight, Math.max(0, avail - 180));
  body.style.marginBottom = reserve > 4 ? reserve + 'px' : '';
}
function openLinkPanel(a, textured) {
  if (!a || (a.type !== 'Character' && a.type !== 'Mesh')) return;
  const wasActive = link.active;
  // 先记住动画面板里正在播的那条，再关掉面板
  const liveClip = anim.active && anim.charId === a.id ? anim.clipId : null;
  const liveName = liveClip ? anim.clipName : '';
  const liveBinds = anim.charId === a.id ? (anim.binds || []) : [];
  hideAnimPanel();
  link.active = true; link.textured = textured;
  link.a = { id: a.id, name: a.name, type: a.type };
  const aStatic = a.type !== 'Character';
  if (aStatic) { link.aClip = null; link.aClipName = ''; }
  if (liveClip) { link.aClip = liveClip; link.aClipName = liveName; }
  if (!aStatic && !link.aClip && liveBinds.length) {
    link.aClip = liveBinds[0].id; link.aClipName = liveBinds[0].name;
  }
  if (!aStatic && !link.aClip) {
    // 没开过动画面板 → 后台取一下该角色已绑定的动画作为默认
    api(`/api/character_binds/${a.id}`).then(r => r.json()).then(d => {
      const binds = d.binds || [];
      if (!binds.length || !link.active || link.a?.id !== a.id || link.aClip) return;
      link.aClip = binds[0].id; link.aClipName = binds[0].name;
      $('linkAClip').textContent = zhLabel(link.aClipName);
      $('linkAClip').classList.add('on');
      $('linkAClip').title = zhLabel(link.aClipName);
      linkReload();
    }).catch(() => {});
  }
  $('linkPanel').classList.remove('hidden');
  $('linkAName').textContent = link.a.name + (aStatic ? '（静态模型）' : '');
  $('linkAPick').disabled = aStatic;
  $('linkAClip').textContent = aStatic ? '静态模型' : (link.aClipName ? zhLabel(link.aClipName) : '未选动画');
  $('linkAClip').classList.toggle('on', !aStatic && !!link.aClip);
  $('linkAClip').title = aStatic ? '纯网格模型没有骨骼，按静态摆位参与联动'
    : (link.aClipName ? zhLabel(link.aClipName) : '');
  $('linkBClip').textContent = link.bClipName ? zhLabel(link.bClipName) : '—';
  $('linkBClip').classList.toggle('on', !!link.bClip);
  $('linkBName').textContent = link.b?.name || '未选搭档';
  $('linkBName').title = link.b?.name || '';
  $('linkCount').textContent = link.b ? '2 个' : '1 个';
  applyLinkPlace();
  if (!wasActive) { link.time = 0; link.playing = true; }
  syncLinkDock();
  loadLinkFavs();
  if (!link.dockRO && window.ResizeObserver) {
    link.dockRO = new ResizeObserver(() => syncLinkDock());
    link.dockRO.observe($('linkPanel'));
  }
  updateLinkPos();
  autoLinkPos();
  linkReload();
}
async function linkSearchChars(q) {
  const box = $('linkCharList');
  box.classList.remove('hidden');
  box.innerHTML = '<div class="item"><span>搜索中…</span></div>';
  let items = [];
  try {
    const qs = encodeURIComponent(q);
    const [rc, rm] = await Promise.all([
      (await api(`/api/assets?type=Character&search=${qs}&limit=14`)).json(),
      (await api(`/api/assets?type=Mesh&search=${qs}&limit=14`)).json(),
    ]);
    items = [...(rc.items || []), ...(rm.items || [])];
  } catch (e) {
    box.innerHTML = `<div class="item"><span>搜索失败：${esc(e.message)}</span></div>`;
    return;
  }
  if (!items.length) { box.innerHTML = '<div class="item"><span>没有匹配的角色或模型</span></div>'; return; }
  box.innerHTML = '';
  const frag = document.createDocumentFragment();
  for (const it of items) {
    if (it.id === link.a?.id) continue;
    const div = document.createElement('div');
    div.className = 'item';
    const izh = it.zh && it.zh !== it.name ? `<i class="nm-zh">${esc(it.zh)}</i>` : '';
    const badge = it.type === 'Character' ? '角色' : '模型·静态';
    div.innerHTML = `<span>${esc(it.name)}${izh}</span>` +
      `<span class="meta">${badge} · ${fmtSize(it.size)}</span>`;
    div.onclick = () => selectLinkPartner(it);
    frag.appendChild(div);
  }
  box.appendChild(frag);
}
async function selectLinkPartner(it) {
  const seq = ++link.loadSeq;
  const isChar = it.type === 'Character';
  link.b = { id: it.id, name: it.name, type: it.type };
  link.bClip = null; link.bClipName = '';
  $('linkBName').textContent = it.name + (isChar ? '' : '（静态模型）');
  $('linkBName').title = it.name;
  $('linkSearch').value = '';
  $('linkBPick').disabled = !isChar;
  $('linkCount').textContent = '2 个';
  $('linkCharList').classList.add('hidden');
  if (!isChar) {
    // 单网格模型没有骨骼：直接静态摆入，动画入口关掉
    $('linkBClip').textContent = '静态模型';
    $('linkBClip').classList.remove('on');
    $('linkBClip').title = '纯网格模型没有骨骼，按静态摆位参与联动';
    linkReload();
    return;
  }
  $('linkBClip').textContent = '加载可用动画…';
  $('linkBClip').classList.remove('on');
  // 默认取该角色已绑定的第一条动画；没有绑定就自动匹配一条兼容的，否则 B 根本不会加载
  let cid = null, cname = '', czh = '';
  try {
    const r = await (await api(`/api/character_binds/${it.id}`)).json();
    const b = (r.binds || [])[0];
    if (b) { cid = b.id; cname = b.name; czh = b.zh || ''; }
  } catch {}
  if (seq !== link.loadSeq || !link.active) return;
  if (cid) {
    link.bClip = cid; link.bClipName = cname;
    if (!czh) zhQueue([cname]);
    $('linkBClip').textContent = zhLabel(cname, czh);
    $('linkBClip').classList.add('on');
    $('linkBClip').title = zhLabel(cname);
  } else {
    // 没绑定动画：先静态把人摆上来，动画交给「选动画 / 自动匹配兼容」
    link.bClip = null; link.bClipName = '';
    $('linkBClip').textContent = '未绑定动画';
    $('linkBClip').classList.remove('on');
    $('linkBClip').title = '该角色没有已绑定动画，先按静态姿势摆放；点「选动画」或「自动匹配兼容」再挑一条';
  }
  linkReload();
}
function linkPickClip(side) {
  link.pickSide = side;
  const rec = side === 'a' ? link.a : link.b;
  if (!rec) return;
  if (rec.type && rec.type !== 'Character') {
    toast('该模型没有骨骼，只能按静态摆位，无法选择动画', true);
    return;
  }
  $('linkClipBox').classList.remove('hidden');
  $('linkClipSearch').value = '';
  // 已有自动匹配结果就直接给兼容列表，省得再点一次「自动匹配兼容」
  const cached = (link.clipCache[rec.id] || {}).matched;
  if (cached && cached.length) {
    const shown = cached.slice(0, 300);
    const curClip = side === 'a' ? link.aClip : link.bClip;
    const inList = curClip != null && cached.some(c => String(c.id) === String(curClip));
    $('linkClipTarget').textContent = `为 ${rec.name} 选择动画 · 兼容列表（${cached.length}${cached.length > shown.length ? `，显示前 ${shown.length}` : ''}）` +
      (inList ? '' : ' · 当前动画不在兼容列表内');
    renderLinkClips(shown, true);
  } else {
    $('linkClipTarget').textContent = `为 ${rec.name} 选择动画`;
    $('linkClipList').innerHTML = '<div class="empty">加载中…</div>';
    loadLinkClips('');
  }
}
function linkScrollToCurrent(side) {
  const box = $('linkClipList');
  const cur = box.querySelector('.item.on');
  if (!cur) return;
  // 只滚列表内部，避免整页跳动
  const top = cur.offsetTop - box.offsetTop - box.clientHeight / 2 + cur.offsetHeight / 2;
  box.scrollTop = Math.max(0, top);
}
async function loadLinkClips(q, matched = false) {
  const side = link.pickSide;
  const rec = side === 'a' ? link.a : link.b;
  if (!rec) return;
  const cur = link.clipCache[rec.id] || (link.clipCache[rec.id] = {});
  if (matched && cur.matched) {
    return renderLinkClips(cur.matched.filter(c => !q || c.name.toLowerCase().includes(q)));
  }
  // 关键字交给后端检索（本地只缓存最近一次结果，避免每敲一个字都全量拉）
  if (!matched) {
    const key = q || '';
    if (cur.q === key && cur.list) return renderLinkClips(cur.list);
    let items = [];
    try {
      const url = `/api/assets?type=AnimationClip&limit=200` +
        (q ? `&search=${encodeURIComponent(q)}` : '');
      items = (await (await api(url)).json()).items || [];
    } catch { items = []; }
    if (link.pickSide !== side) return;
    cur.q = key; cur.list = items;
    renderLinkClips(items);
    updateLinkPos();
  }
}
async function loadLinkMatched() {
  const side = link.pickSide;
  const rec = side === 'a' ? link.a : link.b;
  if (!rec) return;
  $('linkClipList').innerHTML = '<div class="empty">正在检索兼容动画…</div>';
  clearTimeout(link.scanTimer);
  const tick = async () => {
    if (link.pickSide !== side) return;
    let st;
    try { st = await (await api(`/api/character_clips/${rec.id}`)).json(); }
    catch (e) { $('linkClipList').innerHTML = `<div class="empty">检索失败：${esc(e.message)}</div>`; return; }
    if (st.state === 'running') {
      $('linkClipList').innerHTML = `<div class="empty">检索中… ${st.done}/${st.total}</div>`;
      link.scanTimer = setTimeout(tick, 500);
      return;
    }
    const res = st.results || [];
    link.clipCache[rec.id] = { ...(link.clipCache[rec.id] || {}), matched: res };
    const curClip = side === 'a' ? link.aClip : link.bClip;
    const inList = curClip != null && res.some(c => String(c.id) === String(curClip));
    $('linkClipTarget').textContent = `为 ${rec.name} 选择动画 · 兼容列表（${res.length}${res.length > 300 ? '，显示前 300' : ''}）` +
      (inList ? '' : ' · 当前动画不在兼容列表内');
    renderLinkClips(res.slice(0, 300), true);
    updateLinkPos();
  };
  tick();
}
function renderLinkClips(items, matched = false) {
  const box = $('linkClipList');
  if (!items.length) { box.innerHTML = '<div class="empty">没有动画</div>'; return; }
  const side = link.pickSide;
  const curClip = side === 'a' ? link.aClip : link.bClip;
  box.innerHTML = '';
  const frag = document.createDocumentFragment();
  for (const c of items) {
    const div = document.createElement('div');
    const on = curClip !== null && curClip !== undefined && String(c.id) === String(curClip);
    div.className = 'item' + (on ? ' on' : '');
    const czh = c.zh && c.zh !== c.name ? `<i class="nm-zh">${esc(c.zh)}</i>` : '';
    div.innerHTML = `<span class="nm">${c.boost ? '<span class="boost">★</span> ' : ''}${esc(c.name)}${czh}</span>` +
      (on ? '<span class="cur">当前</span>' : '') +
      `<span class="meta">${c.duration ? c.duration.toFixed(2) + 's' : ''}</span>`;
    div.onclick = () => {
      const label = zhLabel(c.name, c.zh);
      if (link.pickSide === 'a') {
        link.aClip = c.id; link.aClipName = c.name;
        $('linkAClip').textContent = label; $('linkAClip').classList.add('on');
        $('linkAClip').title = label;
      } else {
        link.bClip = c.id; link.bClipName = c.name;
        $('linkBClip').textContent = label; $('linkBClip').classList.add('on');
        $('linkBClip').title = label;
      }
      $('linkClipBox').classList.add('hidden');
      linkReload();
    };
    frag.appendChild(div);
  }
  box.appendChild(frag);
  linkScrollToCurrent(side);
}
function linkUrl(side) {
  const rec = side === 'a' ? link.a : link.b;
  const clip = side === 'a' ? link.aClip : link.bClip;
  if (!rec) return null;
  if (!clip) {
    // 没有动画也照样摆上来（静态）：角色是绑定姿势，单网格模型是纯静态几何
    return `/api/preview/${rec.id}?textured=${link.textured ? 1 : 0}` +
      partsExcludeQuery(rec.id) + matQuery(rec.id, link.textured);
  }
  return `/api/character_anim/${rec.id}?clip=${clip}&textured=${link.textured ? 1 : 0}` +
    partsExcludeQuery(rec.id) + matQuery(rec.id, link.textured);
}
async function linkReload() {
  if (!link.active) return;
  $('linkExport').disabled = true;
  $('linkPlay').disabled = true;
  $('linkSeek').disabled = true;
  if (!link.aClip && link.a?.type === 'Character') {
    $('linkAClip').textContent = '未选动画（点「选动画」）';
    $('linkAClip').classList.remove('on');
  }
  const ua = linkUrl('a'), ub = linkUrl('b');
  if (!ua) return;
  const v = mountCanvas();
  if (link.root) { v.clear(); link.root = null; }
  showPreviewLoading('联动加载中…');
  try {
    const ga = await parseGLB(await (await api(ua)).arrayBuffer());
    let gb = null;
    if (ub) gb = await parseGLB(await (await api(ub)).arrayBuffer());
    if (!link.active) return;
    v.clear();
    const root = new THREE.Group();
    link.root = root; v.root.add(root);
    link.groupA = ga.scene; root.add(ga.scene);
    link.groupB = gb ? gb.scene : null;
    if (gb) root.add(gb.scene);
    link.mixerA = new THREE.AnimationMixer(ga.scene);
    link.actA = ga.animations.length ? link.mixerA.clipAction(ga.animations[0]) : null;
    link.durA = ga.animations.length ? (ga.animations[0].duration || 0) : 0;
    if (link.actA) { link.actA.setLoop(THREE.LoopRepeat, Infinity); link.actA.play(); }
    link.mixerB = null; link.actB = null; link.durB = 0;
    if (gb) {
      link.mixerB = new THREE.AnimationMixer(gb.scene);
      link.actB = gb.animations.length ? link.mixerB.clipAction(gb.animations[0]) : null;
      link.durB = gb.animations.length ? (gb.animations[0].duration || 0) : 0;
      if (link.actB) { link.actB.setLoop(THREE.LoopRepeat, Infinity); link.actB.play(); }
    }
    link.duration = Math.max(link.durA, link.durB) || 0;
    applyLinkPlace();
    v.frame(root);
    v.applyWireframe();
    $('linkSeek').max = Math.max(1, Math.round(link.duration * 1000));
    $('linkSeek').value = Math.min(Math.round(link.time * 1000), Number($('linkSeek').max));
    $('linkPlay').disabled = false;
    $('linkSeek').disabled = false;
    $('linkExport').disabled = !link.b;
    linkExportHint();
    updateLinkPos();
    autoLinkPos();
  } catch (e) {
    toast('联动加载失败：' + e.message, true);
  } finally {
    hidePreviewLoading();
  }
}
function linkExportHint() {
  const wrap = $('linkExport');
  if (!link.b) { wrap.title = '先选一个搭档（角色或模型）才能导出联动'; return; }
  const ba = link.b.type !== 'Character' || !link.bClip;
  wrap.title = `导出 ${link.a?.name || 'A'} + ${link.b?.name || 'B'}（对位：间距 ${link.place.gap.toFixed(2)}m / 朝向 ${link.place.rot}°）` +
    (ba ? '；B 为静态摆位，导出后保持静止' : '');
}
// ---- 联动选动画：当前在兼容列表里的位置 + 快速切下一条 ----
// 优先用该角色算过的兼容列表；没有再退回空关键字的全局动画列表（搜索子集不算位置）
function linkClipList(side) {
  const rec = side === 'a' ? link.a : link.b;
  if (!rec || rec.type !== 'Character') return null;
  const c = link.clipCache[rec.id];
  if (!c) return null;
  if (c.matched && c.matched.length) return c.matched;
  if (c.list && c.list.length && !c.q) return c.list;
  return null;
}
function linkClipIndexOf(side) {
  const list = linkClipList(side);
  const clip = side === 'a' ? link.aClip : link.bClip;
  if (!list || clip == null) return -1;
  return list.findIndex(c => String(c.id) === String(clip));
}
function updateLinkPos() {
  for (const side of ['a', 'b']) {
    const rec = side === 'a' ? link.a : link.b;
    const clip = side === 'a' ? link.aClip : link.bClip;
    const pos = $(side === 'a' ? 'linkAPos' : 'linkBPos');
    const prev = $(side === 'a' ? 'linkAPrev' : 'linkBPrev');
    const next = $(side === 'a' ? 'linkANext' : 'linkBNext');
    const steps = $(side === 'a' ? 'linkASteps' : 'linkBSteps');
    const show = !!(rec && rec.type === 'Character' && clip != null);
    steps.classList.toggle('hidden', !show);
    for (const b of [prev, next]) b.disabled = !show;
    const list = show ? linkClipList(side) : null;
    if (!list) { pos.classList.add('hidden'); pos.textContent = ''; pos.title = ''; continue; }
    const i = linkClipIndexOf(side);
    const nxt = list[(i + 1) % list.length];
    const prv = list[(i - 1 + list.length) % list.length];
    pos.textContent = (i >= 0 ? (i + 1) : '—') + '/' + list.length;
    pos.classList.remove('hidden');
    pos.title = `当前动画在兼容列表里的位置（第 ${i >= 0 ? i + 1 : '?'} 条 / 共 ${list.length} 条）` +
      `，上一个：${zhLabel(prv?.name || '', prv?.zh)}，下一个：${zhLabel(nxt?.name || '', nxt?.zh)}`;
  }
}
// 兼容检索是后端扫全景的慢活：同一条并发只跑一次，出结果后回填位置
function linkEnsureMatched(aid) {
  const cache = link.clipCache[aid] || (link.clipCache[aid] = {});
  if (cache.matched && cache.matched.length) return Promise.resolve(cache.matched);
  link.posBusy = link.posBusy || new Set();
  if (link.posBusy.has(aid)) return Promise.resolve(null);
  link.posBusy.add(aid);
  return (async () => {
    try {
      for (let i = 0; i < 600; i++) {
        let st;
        try { st = await (await api(`/api/character_clips/${aid}`)).json(); }
        catch { return null; }
        if (st.state === 'running') { await new Promise(r => setTimeout(r, 500)); continue; }
        if (st.state === 'error') return null;
        cache.matched = st.results || [];
        return cache.matched;
      }
      return null;
    } finally { link.posBusy.delete(aid); }
  })();
}
// 打开面板/换人后，两侧都有动画时后台补一次兼容列表，把 x/y 位置显示出来
function autoLinkPos() {
  // 只有 A/B 两侧都选了动画时才值得去算列表位置（用户明确想要的场景）
  if (!link.a || !link.b || link.aClip == null || link.bClip == null) return;
  for (const side of ['a', 'b']) {
    const rec = side === 'a' ? link.a : link.b;
    const clip = side === 'a' ? link.aClip : link.bClip;
    if (!rec || rec.type !== 'Character' || clip == null || linkClipList(side)) continue;
    const aid = rec.id;
    linkEnsureMatched(aid).then(list => {
      if (list && link.active) updateLinkPos();
    });
  }
}
function setLinkClip(side, c) {
  const label = zhLabel(c.name, c.zh);
  if (side === 'a') {
    link.aClip = c.id; link.aClipName = c.name;
    $('linkAClip').textContent = label; $('linkAClip').classList.add('on');
    $('linkAClip').title = label;
  } else {
    link.bClip = c.id; link.bClipName = c.name;
    $('linkBClip').textContent = label; $('linkBClip').classList.add('on');
    $('linkBClip').title = label;
  }
}
async function linkStepClip(side, dir) {
  const rec = side === 'a' ? link.a : link.b;
  const clip = side === 'a' ? link.aClip : link.bClip;
  if (!rec || rec.type !== 'Character' || clip == null) return;
  const btn = $(side === 'a' ? (dir < 0 ? 'linkAPrev' : 'linkANext')
                             : (dir < 0 ? 'linkBPrev' : 'linkBNext'));
  let list = linkClipList(side);
  if (!list) {
    const old = btn.textContent;
    btn.disabled = true; btn.textContent = '检索中…';
    list = await linkEnsureMatched(rec.id);
    btn.textContent = old;
    if (!list || !list.length) { toast('没有可切换的兼容动画', true); updateLinkPos(); return; }
  }
  const i = list.findIndex(c => String(c.id) === String(clip));
  const idx = i < 0
    ? (dir < 0 ? list.length - 1 : 0)
    : (i + dir + list.length) % list.length;
  const pick = list[idx];
  if (!pick) { updateLinkPos(); return; }
  setLinkClip(side, pick);
  updateLinkPos();
  linkReload();
}
function linkTick(dt) {
  if (!link.active || !link.mixerA) return;
  if (link.playing) {
    link.time += dt;
    if (link.duration) link.time %= link.duration;
  }
  const t = link.time;
  if (link.actA) link.actA.time = link.durA ? t % link.durA : 0;
  if (link.actB) link.actB.time = link.durB ? t % link.durB : 0;
  link.mixerA.update(0);
  link.mixerB?.update(0);
  if (!link.seeking) {
    $('linkSeek').value = Math.round(t * 1000);
    $('linkTime').textContent = `${t.toFixed(2)} / ${link.duration.toFixed(2)}s`;
    $('linkPlay').textContent = link.playing ? '暂停' : '播放';
  }
}
async function saveLinkFav() {
  if (!link.active || !link.a) return;
  const body = {
    a_aid: link.a.id, a_name: link.a.name,
    a_clip_aid: link.aClip || null, a_clip_name: link.aClipName || '',
    b_aid: link.b?.id ?? null, b_name: link.b?.name || '',
    b_clip_aid: link.bClip || null, b_clip_name: link.bClipName || '',
    gap: link.place.gap, lift: link.place.lift, fwd: link.place.fwd, rot: link.place.rot,
    textured: !!link.textured,
  };
  try {
    const d = await (await postJson('/api/link_favorites', body)).json();
    toast(d.updated ? '已更新这条联动收藏' : '已收藏当前联动（点「收藏夹」可还原）');
    await loadLinkFavs();
  } catch (e) { toast('收藏失败：' + e.message, true); }
}
async function loadLinkFavs(open) {
  try {
    const d = await (await api('/api/link_favorites')).json();
    link.favs = d.items || [];
  } catch { link.favs = []; }
  $('linkFavCount').textContent = String(link.favs.length);
  const nm = [];
  for (const f of link.favs) {
    if (f.a?.name) nm.push(f.a.name);
    if (f.a?.clip_name) nm.push(f.a.clip_name);
    if (f.b?.name) nm.push(f.b.name);
    if (f.b?.clip_name) nm.push(f.b.clip_name);
  }
  if (nm.length) zhQueue(nm);
  renderLinkFavs();
  if (open) $('linkFavBox').classList.remove('hidden');
}
function favMetaText(f) {
  if (!f.ok || !f.a) return '当前项目里找不到这两个角色';
  const f1 = (n) => (Number(n) >= 0 ? '+' : '') + Number(n).toFixed(2);
  const zh = f.zh || {};
  const nm = (n) => zhLabel(n, zh[n]);
  const aChar = (f.a.type || 'Character') === 'Character';
  const bChar = !f.b || (f.b.type || 'Character') === 'Character';
  const aTxt = `${nm(f.a.name)}${aChar
    ? (f.a.clip_name ? ' · ' + nm(f.a.clip_name) : ' · 未选动画')
    : ' · 静态模型'}`;
  const bTxt = f.b ? `${nm(f.b.name)}${bChar
    ? (f.b.clip_name ? ' · ' + nm(f.b.clip_name) : ' · 未绑定动画')
    : ' · 静态模型'}` : '单人';
  return `${aTxt}  ｜  ${bTxt}  ｜  间距 ${Number(f.gap).toFixed(2)} 高 ${f1(f.lift)} 前 ${f1(f.fwd)} ${Number(f.rot)}°`;
}
function renderLinkFavs() {
  const box = $('linkFavBox');
  if (!link.favs.length) {
    box.innerHTML = '<div class="empty">还没有联动收藏。调好两方与对位后点右上角「☆ 收藏」。</div>';
    return;
  }
  box.innerHTML = '';
  for (const f of link.favs) {
    const el = document.createElement('div');
    el.className = 'fav' + (f.ok ? '' : ' bad');
    el.innerHTML = `<span class="fav-name">${esc(f.name)}</span><span class="fav-meta">${esc(favMetaText(f))}</span>` +
      '<button class="fav-del" title="删除这条收藏">✕</button>';
    el.querySelector('.fav-del').onclick = async (ev) => {
      ev.stopPropagation();
      if (!confirm(`删除收藏「${f.name}」？`)) return;
      try {
        await postJson('/api/link_favorites/remove', { id: f.id });
        await loadLinkFavs();
        toast('已删除收藏');
      } catch (e) { toast('删除失败：' + e.message, true); }
    };
    el.onclick = () => applyLinkFav(f);
    box.appendChild(el);
  }
}
function applyLinkFav(f) {
  if (!f.ok || !f.a) { toast('这条收藏在当前项目里找不到角色，请在本项目里重新收藏一次', true); return; }
  const aChar = (f.a.type || 'Character') === 'Character';
  const bChar = !f.b || (f.b.type || 'Character') === 'Character';
  link.a = { id: f.a.aid, name: f.a.name, type: f.a.type || 'Character' };
  link.aClip = aChar ? (f.a.clip || null) : null;
  link.aClipName = aChar ? (f.a.clip_name || '') : '';
  link.b = f.b ? { id: f.b.aid, name: f.b.name, type: f.b.type || 'Character' } : null;
  link.bClip = bChar ? (f.b?.clip || null) : null;
  link.bClipName = bChar ? (f.b?.clip_name || '') : '';
  link.textured = !!f.textured;
  link.place = { gap: +f.gap, lift: +f.lift, fwd: +f.fwd, rot: +f.rot };
  $('linkGap').value = link.place.gap;
  $('linkLift').value = link.place.lift;
  $('linkFwd').value = link.place.fwd;
  $('linkRot').value = String(link.place.rot);
  $('linkAName').textContent = link.a.name + (aChar ? '' : '（静态模型）');
  $('linkAPick').disabled = !aChar;
  $('linkAClip').textContent = aChar
    ? (link.aClipName ? zhLabel(link.aClipName, f.zh?.['a_clip_name']) : '未选动画（点「选动画」）')
    : '静态模型';
  $('linkAClip').classList.toggle('on', aChar && !!link.aClip);
  $('linkAClip').title = aChar
    ? (link.aClipName ? zhLabel(link.aClipName, f.zh?.['a_clip_name']) : '')
    : '纯网格模型没有骨骼，按静态摆位参与联动';
  $('linkBName').textContent = link.b ? link.b.name + (bChar ? '' : '（静态模型）') : '未选搭档';
  $('linkBName').title = link.b?.name || '';
  $('linkBPick').disabled = !link.b || !bChar;
  $('linkBClip').textContent = !link.b ? '—'
    : (bChar ? (link.bClipName ? zhLabel(link.bClipName, f.zh?.['b_clip_name']) : '未绑定动画') : '静态模型');
  $('linkBClip').classList.toggle('on', bChar && !!link.bClip);
  $('linkBClip').title = bChar
    ? (link.bClipName ? zhLabel(link.bClipName, f.zh?.['b_clip_name']) : '')
    : '纯网格模型没有骨骼，按静态摆位参与联动';
  $('linkCount').textContent = link.b ? '2 个' : '1 个';
  $('linkFavBox').classList.add('hidden');
  applyLinkPlace();
  linkReload();
  toast('已还原联动：' + f.name);
}
async function exportLinked() {
  if (!link.a || !link.b) return;
  const outDir = lastExportDir || await pickExportDir();
  if (!outDir) return;
  const fmt = $('linkFmt').value || '3mf';
  const btn = $('linkExport');
  btn.disabled = true; const old = btn.textContent; btn.textContent = '导出中…';
  try {
    const sideBody = (aid, clip) => ({
      aid, clip: clip || null, textured: !!link.textured,
      exclude: [...(state.charParts[aid]?.excluded || [])].join(','),
      mat_hide: state.materials[aid]?.hidden?.size ? JSON.stringify([...state.materials[aid].hidden]) : '',
      mat_swap: state.materials[aid]?.swap?.size ? JSON.stringify(Object.fromEntries(state.materials[aid].swap)) : '',
    });
    const body = {
      a: sideBody(link.a.id, link.aClip),
      b: sideBody(link.b.id, link.bClip),
      x: link.place.gap, y: link.place.lift, z: link.place.fwd, rot_y: link.place.rot,
      formats: [fmt], subdiv: Number($('exportSubdiv').value) || 0,
      smooth: $('exportSmooth').checked, pose: link.time, out_dir: outDir,
    };
    const d = await (await postJson('/api/linked/export', body)).json();
    const f = (d.files || [])[0];
    if (f) {
      link.lastExport = f;
      pushExportHistory({ dir: outDir, total: 1, written_count: 1, failed: 0,
                          formats: [fmt], state: 'done' });
      toast(`联动已导出 → ${f.path}`);
    } else toast('导出失败', true);
  } catch (e) { toast('导出失败：' + e.message, true); }
  btn.disabled = false; btn.textContent = old;
  linkExportHint();
}
let linkSearchTimer = null;
$('linkSearch').oninput = () => {
  clearTimeout(linkSearchTimer);
  const q = $('linkSearch').value.trim();
  linkSearchTimer = setTimeout(() => linkSearchChars(q), 260);
};
$('linkSearch').onfocus = () => linkSearchChars($('linkSearch').value.trim());
$('linkAPick').onclick = () => linkPickClip('a');
$('linkBPick').onclick = () => linkPickClip('b');
$('linkAPrev').onclick = () => linkStepClip('a', -1);
$('linkANext').onclick = () => linkStepClip('a', 1);
$('linkBPrev').onclick = () => linkStepClip('b', -1);
$('linkBNext').onclick = () => linkStepClip('b', 1);
$('linkClipSearch').oninput = () => {
  const q = $('linkClipSearch').value.trim();
  if (!q) { linkPickClip(link.pickSide); return; }  // 清空搜索 → 回到默认列表（有兼容结果就是兼容列表）
  const rec = link.pickSide === 'a' ? link.a : link.b;
  if (rec) $('linkClipTarget').textContent = `为 ${rec.name} 选择动画 · 搜索“${q}”`;
  loadLinkClips(q.toLowerCase());
};
$('linkClipMatch').onclick = loadLinkMatched;
for (const [id, key] of [['linkGap', 'gap'], ['linkLift', 'lift'], ['linkFwd', 'fwd']]) {
  $(id).oninput = (ev) => { link.place[key] = Number(ev.target.value); applyLinkPlace(); linkExportHint(); };
}
$('linkRot').onchange = (ev) => { link.place.rot = Number(ev.target.value); applyLinkPlace(); };
$('linkPlay').onclick = () => { link.playing = !link.playing; };
$('linkSeek').oninput = (ev) => {
  link.seeking = true;
  link.time = ev.target.value / 1000;
  const t = link.time;
  if (link.actA) link.actA.time = link.durA ? t % link.durA : 0;
  if (link.actB) link.actB.time = link.durB ? t % link.durB : 0;
  link.mixerA?.update(0); link.mixerB?.update(0);
  $('linkTime').textContent = `${t.toFixed(2)} / ${link.duration.toFixed(2)}s`;
};
$('linkSeek').onchange = () => { link.seeking = false; };
$('linkExport').onclick = exportLinked;
$('linkFavSave').onclick = saveLinkFav;
$('linkFavOpen').onclick = async () => {
  const box = $('linkFavBox');
  const willOpen = box.classList.contains('hidden');
  box.classList.toggle('hidden', !willOpen);
  if (willOpen) { await loadLinkFavs(); box.classList.remove('hidden'); }
};
$('linkClose').onclick = () => {
  const a = state.current, textured = link.textured;
  hideLinkPanel();
  if (a) showMeshPreview(a, ++previewToken, { textured, keepView: true });
};

// ---------------- 预览分发 ----------------
let previewToken = 0;
async function showPreview(a) {
  const token = ++previewToken;
  if (a.id !== partsAid) $('partsPanel').classList.add('hidden');
  if (a.id !== matAid) $('matPanel').classList.add('hidden');
  $('previewTitle').textContent = `${a.name}（${zh(a.type)}）`;
  const aZh = a.zh || zhOf(a.name);
  $('previewMeta').innerHTML =
    (aZh && aZh !== a.name ? `<b class="meta-zh">${esc(aZh)}</b> · ` : '') +
    `<b>${zh(a.type)} ${a.type}</b> · ${fmtSize(a.size)} · 来源 ${a.file}` +
    (a.container ? `<br>容器：${a.container}` : '') +
    `<br>PathID：${a.path_id}` + (extraText(a) ? ` · ${extraText(a)}` : '');
  if (!a.zh) zhQueue([a.name]);
  setPreviewActions(a);
  if (EDITABLE_TYPES.includes(a.type)) {
    const b = document.createElement('button');
    b.className = 'btn small primary'; b.textContent = '编辑参数';
    b.onclick = () => openEditor(a);
    $('previewActions').insertBefore(b, $('previewActions').firstChild);
  }
  showPreviewLoading('加载中…');
  try {
    if (a.engine === 'unreal') {
      const text = await (await api(`/api/preview/${a.id}`)).text();
      if (token !== previewToken) return;
      const pre = document.createElement('pre');
      pre.textContent = text;
      $('previewBody').innerHTML = '';
      // 贴图类：先放解码出来的 mip0 画面，再放包结构文本
      if (UE_IMAGE_TYPES.includes(a.type)) {
        const img = document.createElement('img');
        img.className = 'tex';
        img.src = `/api/ue/texture/${a.id}?max_side=1024`;
        img.onerror = () => img.remove();
        $('previewBody').appendChild(img);
      }
      $('previewBody').appendChild(pre);
      hidePreviewLoading();
      return;
    }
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
      hidePreviewLoading();
      return;
    }
    if (a.type === 'AudioClip') {
      const blob = await (await api(`/api/preview/${a.id}`)).blob();
      if (token !== previewToken) return;
      const au = document.createElement('audio');
      au.controls = true; au.src = URL.createObjectURL(blob);
      $('previewBody').innerHTML = '';
      $('previewBody').appendChild(au);
      hidePreviewLoading();
      return;
    }
    if (a.type === 'GameObject') {
      const act = a.extra && a.extra.active;
      $('previewBody').innerHTML = `<div class="placeholder">游戏对象 <b>${esc(a.name)}</b><br>激活状态：${act ? '显示 / 启用' : '隐藏 / 禁用'}<br>点上方「编辑参数」切换激活态（如启用隐藏的内置 GM 面板）。</div>`;
      hidePreviewLoading();
      return;
    }
    const text = await (await api(`/api/preview/${a.id}`)).text();
    if (token !== previewToken) return;
    const pre = document.createElement('pre');
    pre.textContent = text.slice(0, 200000);
    $('previewBody').innerHTML = '';
    $('previewBody').appendChild(pre);
    hidePreviewLoading();
  } catch (e) {
    if (e.name === 'AbortError') return;
    if (token !== previewToken) return;
    hidePreviewLoading();
    previewErrorCard(a, token, e.message);
  }
}

// ---------------- 导出 ----------------
const EXPORT_CFG_KEY = 'ae_exportCfg', EXPORT_HIST_KEY = 'ae_exportHist';
function fmtDur(s) {
  s = Math.max(0, Number(s) || 0);
  if (s < 60) return s.toFixed(1) + 's';
  const m = Math.floor(s / 60);
  return `${m}m${String(Math.round(s % 60)).padStart(2, '0')}s`;
}
function exportFormats() {
  const f = [];
  if ($('fmtGlb').checked) f.push('glb');
  if ($('fmtObj').checked) f.push('obj');
  if ($('fmt3mf').checked) f.push('3mf');
  return f;
}
function loadExportCfg() { try { return JSON.parse(localStorage.getItem(EXPORT_CFG_KEY) || 'null'); } catch { return null; } }
function saveExportCfg() {
  try {
    localStorage.setItem(EXPORT_CFG_KEY, JSON.stringify({
      formats: exportFormats(), subdiv: Number($('exportSubdiv').value) || 0,
      smooth: $('exportSmooth').checked,
    }));
  } catch {}
}
function applyExportCfg() {
  const cfg = loadExportCfg();
  if (!cfg) { $('fmt3mf').checked = true; return; }
  const fs = cfg.formats || [];
  $('fmtGlb').checked = fs.includes('glb');
  $('fmtObj').checked = fs.includes('obj');
  $('fmt3mf').checked = fs.includes('3mf');
  if (!fs.length) $('fmt3mf').checked = true;
  $('exportSubdiv').value = String(cfg.subdiv || 0);
  $('exportSmooth').checked = cfg.smooth !== false;
}
// 非模型资源的直出格式说明（与后端 ExportJob 一一对应）
const DIRECT_EXPORT_NOTE = {
  Texture2D: 'PNG', Sprite: 'PNG', Cubemap: 'PNG', AudioClip: 'WAV/OGG',
  TextAsset: '原后缀', Font: 'TTF/OTF', Material: 'JSON', Shader: 'JSON',
  MonoBehaviour: 'JSON', ScriptableObject: 'JSON', GameObject: 'JSON',
  AnimationClip: 'GLB/JSON',
};
const MODEL_SET = new Set(['Mesh', 'Character']);
const UE_DIRECT = '原包(uasset/uexp/ubulk)';
let exportKinds = { counts: {}, hasModel: false, engine: 'unity' };
function renderExportKinds() {
  const c = exportKinds.counts || {};
  const ue = exportKinds.engine === 'unreal';
  const parts = [];
  let direct = 0;
  for (const [t, n] of Object.entries(c)) {
    if (MODEL_SET.has(t)) parts.push(`${zh(t)} ${n}`);
    else { parts.push(`${zh(t)} ${n}（${ue ? UE_DIRECT : (DIRECT_EXPORT_NOTE[t] || '原格式')}）`); direct += n; }
  }
  $('exportKinds').innerHTML = parts.length
    ? `<div class="ek-line"><b>本次选择</b>${parts.map(p => `<span class="ek-chip">${esc(p)}</span>`).join('')}</div>`
    : '';
  if (ue) {
    $('exportKindNote').textContent = 'Unreal 资源按原包导出：uasset 连同同名的 uexp / ubulk 一起写出，可直接用 UAssetGUI / FModel / UModel 打开；下面的模型格式与细分只对 Unity 模型有效。';
    $('exportKindNote').classList.remove('hidden');
    $('exportFmtRow').classList.add('dim-row');
    return;
  }
  $('exportKindNote').classList.toggle('hidden', exportKinds.hasModel || !direct);
  $('exportFmtRow').classList.toggle('dim-row', !exportKinds.hasModel);
}
async function loadExportKinds(ids) {
  exportKinds = { counts: {}, hasModel: false, engine: 'unity' };
  try {
    const d = await (await postJson('/api/assets/meta', { ids })).json();
    exportKinds.counts = d.counts || {};
    exportKinds.engine = d.engine || 'unity';
    exportKinds.hasModel = Object.keys(exportKinds.counts).some(t => MODEL_SET.has(t));
  } catch {}
  renderExportKinds();
}
function openExportDialog(ids) {
  state.exportIds = ids;
  $('exportDialog').classList.remove('hidden');
  $('exportProgress').classList.add('hidden');
  $('exportRunRow').classList.add('hidden');
  $('exportDone').classList.add('hidden');
  $('exportErrors').textContent = '';
  $('btnExportStart').disabled = false;
  $('btnExportStart').textContent = `开始导出 (${ids.length} 项)`;
  applyExportCfg();          // 回填上次用的格式 / 细分
  renderExportHistory();
  loadExportKinds(ids);
  // 点导出即询问保存位置：直接弹系统原生文件夹对话框，页面不做任何目录 UI
  pickExportDir();
}
// 导出位置只临时记在内存里，由系统原生文件夹对话框决定（取消返回空串）
let lastExportDir = '';
async function pickExportDir() {
  try {
    const d = await (await api('/api/pick_folder?initial=' + encodeURIComponent(lastExportDir || ''))).json();
    if (d.path) lastExportDir = d.path;
    return d.path || '';
  } catch (e) {
    toast('打开系统文件夹选择失败：' + e.message, true);
    return '';
  }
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
  let dir = lastExportDir;
  if (!dir) {
    const st = await (await api('/api/export/status')).json();
    dir = st.out_dir || '';
  }
  if (!dir) return toast('还没有导出过，目录未知', true);
  try { await postJson('/api/open_folder', { path: dir }); }
  catch { toast('导出目录不存在，可能已被移动或删除', true); }
};
// 预览里做过的可见性/材质改动，随导出一起提交，保证导出与预览一致
function collectEdits(ids) {
  const out = {};
  for (const id of ids) {
    const rec = {};
    const ex = state.charParts[id]?.excluded;
    if (ex && ex.size) rec.exclude = [...ex];
    const m = state.materials[id];
    if (m?.hidden?.size) rec.hide = [...m.hidden];
    if (m?.swap?.size) rec.swap = Object.fromEntries(m.swap);
    if (Object.keys(rec).length) out[String(id)] = rec;
  }
  return out;
}
async function startExport(ids) {
  const formats = exportFormats();
  if (!ids.length) return toast('没有需要导出的资源', true);
  if (!exportKinds.counts || !Object.keys(exportKinds.counts).length) await loadExportKinds(ids);
  if (exportKinds.hasModel && !formats.length) return toast('选择里有模型 / 角色，请至少选一种模型格式（GLB / OBJ / 3MF）', true);
  // 保存位置一律由系统文件夹对话框给出（本次导出没选过就先弹）
  const outDir = lastExportDir || await pickExportDir();
  if (!outDir) return toast('未选择导出目录，已取消本次导出', true);
  saveExportCfg();
  state.exportIds = ids;
  try {
    const d = await (await postJson('/api/export', {
      ids, out_dir: outDir, mesh_formats: formats,
      subdiv: Number($('exportSubdiv').value) || 0, smooth: $('exportSmooth').checked,
      part_levels: collectPartLevels(),
      edits: collectEdits(ids),
    })).json();
    $('btnExportStart').disabled = true;
    $('exportDone').classList.add('hidden');
    $('exportErrors').textContent = '';
    $('exportProgress').classList.remove('hidden');
    $('exportProgress').querySelector('.bar').style.width = '0%';
    $('exportProgress').querySelector('.label').textContent = `0/${ids.length}`;
    $('exportRunRow').classList.remove('hidden');
    toast(d.has_model ? '导出开始 → ' + d.out_dir : '按原格式直出 → ' + d.out_dir);
    pollExport();
  } catch (e) { toast(e.message, true); }
}
$('btnExportStart').onclick = () => startExport(state.exportIds);
$('btnExportCancel').onclick = async () => {
  $('btnExportCancel').disabled = true;
  try { await postJson('/api/export/cancel', {}); } catch {}
  setTimeout(() => { $('btnExportCancel').disabled = false; }, 1500);
};
$('btnExportOpenDir').onclick = async () => {
  const dir = state.exportLast?.out_dir || lastExportDir;
  if (!dir) return;
  try { await postJson('/api/open_folder', { path: dir }); }
  catch { toast('目录不存在，可能已被移动', true); }
};
$('btnExportRetry').onclick = () => {
  const ids = state.exportLast?.failed_ids || [];
  if (!ids.length) return;
  startExport(ids);
};
function pollExport() {
  clearTimeout(state.exportTimer);
  state.exportTimer = setTimeout(async () => {
    let st;
    try { st = await (await api('/api/export/status')).json(); }
    catch { return pollExport(); }
    if (st.state === 'idle') { $('btnExportStart').disabled = false; return; }
    const pct = st.total ? Math.round(st.done / st.total * 100) : 0;
    const p = $('exportProgress');
    p.classList.remove('hidden');
    p.querySelector('.bar').style.width = pct + '%';
    p.querySelector('.label').textContent = `${st.done}/${st.total} · ${pct}%` + (st.current ? ` · ${st.current}` : '');
    const eta = st.state === 'running' && st.done
      ? ` · 预计剩余 ${fmtDur(st.elapsed / st.done * (st.total - st.done))}` : '';
    $('exportElapsed').textContent = `用时 ${fmtDur(st.elapsed)}${eta}`;
    if (st.state === 'running') return pollExport();
    finishExport(st);
  }, 500);
}
function finishExport(st) {
  state.exportLast = st;
  $('btnExportStart').disabled = false;
  $('exportRunRow').classList.add('hidden');
  const label = st.state === 'done' ? '导出完成'
    : st.state === 'cancelled' ? '已取消导出' : '导出失败';
  const byType = Object.entries(st.by_type || {})
    .sort((a, b) => b[1] - a[1])
    .map(([t, n]) => `${zh(t)} ${n}`).join(' · ');
  $('exportSummary').innerHTML =
    `<div class="ex-line ${st.state === 'done' ? 'ok' : 'warn'}">${label}：${st.written_count} 个文件` +
    (st.failed_count ? ` · 失败 ${st.failed_count} 项` : '') +
    ` · 用时 ${fmtDur(st.elapsed)}</div>` +
    (byType ? `<div class="ex-kinds">${esc(byType)}</div>` : '') +
    `<div class="ex-dir" title="${esc(st.out_dir || '')}">${esc(st.out_dir || '')}</div>`;
  const files = st.files || [];
  $('exportFiles').innerHTML = files.slice(-8).map(f => `<div>${esc(f)}</div>`).join('') +
    (st.written_count > 8 ? `<div class="dim">…共 ${st.written_count} 个文件</div>` : '');
  $('exportDone').classList.remove('hidden');
  $('exportErrors').innerHTML = (st.errors || []).map(e => `<div>${esc(e)}</div>`).join('');
  $('btnExportRetry').classList.toggle('hidden', !(st.failed_ids || []).length);
  pushExportHistory(st);
  toast(`${label}：${st.written_count} 个文件 → ${st.out_dir}`, st.state === 'error');
}
function exportHistory() {
  try { return JSON.parse(localStorage.getItem(EXPORT_HIST_KEY) || '[]'); } catch { return []; }
}
function pushExportHistory(st) {
  const h = exportHistory();
  h.unshift({
    ts: Date.now(), dir: st.out_dir, total: st.total, written: st.written_count,
    failed: st.failed_count || 0, formats: st.formats || [], state: st.state,
    ids: (state.exportIds || []).slice(0, 5000),
  });
  try { localStorage.setItem(EXPORT_HIST_KEY, JSON.stringify(h.slice(0, 10))); } catch {}
  renderExportHistory();
}
function renderExportHistory() {
  const h = exportHistory();
  $('exportHistBox').classList.toggle('hidden', !h.length);
  const box = $('exportHistoryList');
  box.innerHTML = '';
  for (const it of h) {
    const row = document.createElement('div');
    row.className = 'hist-row';
    const when = new Date(it.ts).toLocaleString('zh-CN', { month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit' });
    row.innerHTML = `<span class="hist-time">${when}</span>` +
      `<span class="hist-main">${it.written || 0} 文件 · ${(it.formats || []).join('/').toUpperCase() || '—'}` +
      `${it.failed ? ` · <b class="warn">失败 ${it.failed}</b>` : ''}` +
      `<span class="hist-dir">${esc(it.dir || '')}</span></span>` +
      '<button class="btn small ghost hist-open">打开</button>' +
      '<button class="btn small ghost hist-again">重导</button>';
    row.querySelector('.hist-open').onclick = async (ev) => {
      ev.stopPropagation();
      try { await postJson('/api/open_folder', { path: it.dir }); }
      catch { toast('目录不存在，可能已被移动', true); }
    };
    row.querySelector('.hist-again').onclick = (ev) => {
      ev.stopPropagation();
      if (!(it.ids || []).length) return toast('该记录没有资源列表', true);
      openExportDialog(it.ids);
    };
    box.appendChild(row);
  }
}

// ---------------- 缓存管理 ----------------
async function openCacheDialog() {
  $('cacheDialog').classList.remove('hidden');
  $('cacheList').innerHTML = '<div class="parts-empty">统计中…</div>';
  $('cacheTotal').textContent = '';
  await refreshCacheInfo();
}
async function refreshCacheInfo() {
  try { renderCacheInfo(await (await api('/api/cache/info')).json()); }
  catch (e) { $('cacheList').innerHTML = `<div class="parts-empty">读取失败：${esc(e.message)}</div>`; }
}
function renderCacheInfo(info) {
  const pb = info.preview_budget || {};
  const used = Math.round((pb.used || 0) / 1048576);
  $('cacheTotal').innerHTML =
    `目录 <code>${esc(info.dir)}</code><br>共占用 <b>${fmtSize(info.total.size)}</b> · ${info.total.files} 个文件` +
    `<div class="cache-budget">预览缓存 <b>${fmtSize(pb.used || 0)}</b> / 上限 ` +
    `<input id="cacheBudgetMb" class="cache-budget-input" type="number" min="256" step="256" ` +
    `value="${pb.budget_mb || 5120}" title="超过上限会自动淘汰最久没看的预览"> MB ` +
    `<button id="btnCacheBudget" class="btn small ghost">保存</button>` +
    `<span class="cache-hint">超过上限时按最久未访问自动淘汰${used ? `（现在 ${used} MB）` : ''}</span></div>`;
  const btnBudget = $('btnCacheBudget');
  if (btnBudget) btnBudget.onclick = async () => {
    const v = parseInt($('cacheBudgetMb').value, 10);
    if (!v || v < 256) return toast('上限至少 256 MB', true);
    btnBudget.disabled = true;
    try {
      const d = await (await postJson('/api/cache/budget', { preview_budget_mb: v })).json();
      toast(d.freed ? `已设为 ${v} MB，释放 ${fmtSize(d.freed)}` : `已设为 ${v} MB`);
      await refreshCacheInfo();
    } catch (e) { toast('保存失败：' + e.message, true); btnBudget.disabled = false; }
  };
  renderCacheProjects(info.projects || []);
  const box = $('cacheList');
  box.innerHTML = '';
  for (const c of info.categories) {
    const empty = !c.files;
    const row = document.createElement('label');
    row.className = 'cache-row' + (c.danger ? ' danger' : '') + (empty ? ' empty' : '');
    row.innerHTML = `<input type="checkbox" value="${c.key}"${empty ? ' disabled' : ''}>` +
      `<span class="cache-name">${esc(c.name)}<span class="cache-hint">${esc(c.hint || '')}</span></span>` +
      `<span class="cache-size">${empty ? '—' : fmtSize(c.size)}<i>${c.files} 个</i></span>`;
    box.appendChild(row);
  }
}
// 按项目清理：每个项目一行，只删自己的清单 / 预览 / 容器
function renderCacheProjects(projects) {
  const box = $('cacheProjects');
  if (!box) return;
  box.innerHTML = '';
  if (!projects.length) {
    box.innerHTML = '<div class="parts-empty">还没有项目缓存</div>';
    return;
  }
  for (const p of projects) {
    const row = document.createElement('div');
    row.className = 'cache-proj' + (p.is_current ? ' current' : '') + (p.exists ? '' : ' missing');
    const parts = [];
    if (p.manifest_files) parts.push(`清单 ${fmtSize(p.manifest_size)}`);
    if (p.preview_files) parts.push(`预览 ${fmtSize(p.preview_size)}`);
    if (p.container_files) parts.push(`解包 ${fmtSize(p.container_size)}`);
    row.innerHTML = `<span class="cache-name"><b>${esc(p.name)}${p.is_current ? ' · 当前' : ''}</b>` +
      `<span class="cache-hint">${esc(p.path)}${p.exists ? '' : '（资源已不存在）'}</span></span>` +
      `<span class="cache-size">${p.total_size ? fmtSize(p.total_size) : '—'}` +
      `<i>${parts.length ? parts.join(' · ') : '无缓存'}</i></span>`;
    const b = document.createElement('button');
    b.className = 'btn small';
    b.textContent = '清理';
    b.disabled = !p.manifest_files && !p.preview_files && !p.container_files;
    b.onclick = async () => {
      const warn = p.manifest_files ? '\n扫描清单也会删除，下次打开该项目需重新扫描。' : '';
      if (!confirm(`清理项目缓存？\n${p.name}\n${p.path}${warn}\n\n其它项目的缓存与收藏不受影响。`)) return;
      b.disabled = true;
      try {
        const d = await (await postJson('/api/cache/clean_project', { path: p.path })).json();
        renderCacheInfo(d.info);
        toast(`已清理 ${d.removed} 个文件，释放 ${fmtSize(d.freed)}`);
        if (p.is_current) refreshAfterProjectCacheClean();
      } catch (e) { toast('清理失败：' + e.message, true); b.disabled = false; }
    };
    row.appendChild(b);
    box.appendChild(row);
  }
}
// 当前项目清单被清后：资源列表要回到“未扫描”，否则界面还在展示内存里的旧清单
async function refreshAfterProjectCacheClean() {
  try {
    const s = await (await api('/api/session')).json();
    if (!s.active) return;
    if (!s.asset_count) {
      state.current = null;
      if (typeof openHome === 'function') openHome();
    } else {
      await loadAssets();
    }
  } catch (e) { /* 忽略：界面保持原样 */ }
}
$('btnCache').onclick = openCacheDialog;
$('btnCacheClose').onclick = () => $('cacheDialog').classList.add('hidden');
$('btnCacheClean').onclick = async () => {
  const scopes = [...document.querySelectorAll('#cacheList input:checked')].map(i => i.value);
  if (!scopes.length) return toast('请先勾选要清理的缓存', true);
  const danger = scopes.includes('orig_backup');
  if (!confirm(`确定清理所选 ${scopes.length} 类缓存？${danger ? '\n注意：原文件备份删除后无法再「脚本还原」。' : ''}`)) return;
  $('btnCacheClean').disabled = true;
  try {
    const d = await (await postJson('/api/cache/clean', { scopes })).json();
    renderCacheInfo(d.info);
    toast(`已清理 ${d.removed} 个文件，释放 ${fmtSize(d.freed)}`);
    if (scopes.includes('preview') || scopes.includes('thumbs')) {
      // 画面里的预览可能已被删除，重新拉一次当前资源
      if (state.current) showPreview(state.current);
    }
  } catch (e) { toast('清理失败：' + e.message, true); }
  $('btnCacheClean').disabled = false;
};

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
    const gz = a.zh && a.zh !== a.name ? `<i class="g-zh">${esc(a.zh)}</i>` : '';
    card.innerHTML = `<div class="g-img"><img loading="lazy" decoding="async" alt="" src="/api/thumbnail/${a.id}" onerror="this.parentNode.classList.add('broken')"></div><div class="g-cap" title="${esc(a.name)}${a.zh && a.zh !== a.name ? ' · ' + esc(a.zh) : ''}"><span class="g-nm">${esc(a.name)}</span>${gz}</div>`;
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
  $('lbName').textContent = zhLabel(a.name, a.zh);
  $('lbName').title = a.name;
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
  for (const p of ps) { projRemember(p.path, p.name, p.orig_name); frag.appendChild(homeCard(p)); }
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
  const gone = p.exists === false;
  const [sz, sc] = gone ? ['资源已删除', 'st-missing'] : (SCAN_ZH[p.scan_state] || SCAN_ZH.idle);
  const engine = [p.engine_label, p.unity_version,
    p.scripting_backend && p.scripting_backend !== 'unknown' ? p.scripting_backend : '']
    .filter(Boolean).join(' · ');
  const prog = (!gone && p.scan_state === 'scanning' && p.total_files)
    ? `<div class="hc-prog"><div class="bar" style="width:${Math.round((p.done_files || 0) / p.total_files * 100)}%"></div></div>` : '';
  const orig = p.orig_name || p.path.replace(/[\\/]+$/, '').split(/[\\/]/).pop() || p.path;
  const renamed = p.name && p.name !== orig;
  if (gone) card.classList.add('missing');
  card.innerHTML =
    `<div class="hc-top"><span class="hc-name" title="${esc(p.path)}${renamed ? esc('\n原名：' + orig) : ''}\n双击可改名">${esc(p.name || orig)}</span>` +
    `<button class="hc-rename" title="自定义项目名">✎</button>` +
    `<span class="hc-status ${sc}"><i></i>${sz}</span></div>` +
    `<div class="hc-engine">${esc(engine || '未识别引擎')}</div>` +
    `<div class="hc-path" title="${esc(p.path)}">${esc(p.path)}</div>` + prog +
    `<div class="hc-meta"><span>${p.asset_count ? p.asset_count + ' 资源' : (p.asset_file_count ? p.asset_file_count + ' 资源文件' : '—')}</span><span>${fmtAgo(p.last_opened)}</span></div>` +
    `<div class="hc-actions"><button class="btn small primary hc-open">${gone ? '已失效 · 移除' : (p.current && p.asset_count ? '继续' : '打开')}</button>` +
    `<button class="btn small ghost hc-del" title="从列表移除">✕</button></div>`;
  card.querySelector('.hc-open').onclick = () => openProject(p);
  const renameIt = (ev) => {
    ev.stopPropagation();
    openNameDialog({ path: p.path, title: '项目名称', after: () => loadHome() });
  };
  card.querySelector('.hc-rename').onclick = renameIt;
  card.querySelector('.hc-name').ondblclick = renameIt;
  card.querySelector('.hc-del').onclick = async (ev) => {
    ev.stopPropagation();
    if (p.current) { $('btnRemoveProject').click(); return; }
    if (!confirm(`从最近项目移除「${p.name}」？（不影响磁盘文件）`)) return;
    try { await postJson('/api/projects/remove', { path: p.path }); loadHome(); }
    catch (e) { toast(e.message, true); }
  };
  return card;
}
// 项目对应的游戏资源已被删除 / 移动：提示是否从列表移除（连带该项目的扫描清单缓存）
async function askDropMissing(p) {
  const nm = p.name || p.orig_name || p.path;
  if (!confirm(`找不到游戏资源：\n${p.path}\n\n它可能已被删除或移动，工作台里还留着它的清单缓存。\n\n是否移除本项目「${nm}」？（只清本地清单/缓存，不动磁盘文件，收藏保留）`)) {
    toast('已保留该项目记录，可稍后重新接入', true);
    return;
  }
  try {
    if (p.current) await postJson('/api/project/remove', {});
    else await postJson('/api/projects/forget', { path: p.path, purge: true });
  } catch (e) { return toast(e.message, true); }
  projNames.delete(projKey(p.path));
  if (p.current) { resetProjectUI(); projectPathNow = ''; }
  loadHome();
  toast('已移除失效项目「' + nm + '」');
}
async function openProject(p) {
  $('pathInput').value = p.path;
  if (p.current && (p.scan_state === 'scanning' || p.scan_state === 'paused')) { closeHome(); return; }
  showLoad('打开项目…');
  let r = null;
  try { r = await (await postJson('/api/project/open', { path: p.path })).json(); } catch {}
  if (r && r.missing) {
    hideLoad();
    await askDropMissing(p);
    return;
  }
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
$('homeOpen').onclick = () => { state._homePick = true; openFolder($('homePath').value.trim() || null); };$('homeDetect').onclick = async () => {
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
  let missing = null;
  try {
    const sess = await (await api('/api/session')).json();
    if (sess.active) {
      $('pathInput').value = sess.path;
      if (sess.engine_label) showEngineBadge(sess);
      $('btnScan').disabled = !sess.supported;
      $('btnModguide').disabled = !sess.supported;
      setProject(sess.path, sess.name, sess.orig_name);
      if (sess.exists === false) missing = sess;
    }
    const st = await (await api('/api/scan/status')).json();
    if (st.state !== 'idle') {
      $('scanProgress').classList.remove('hidden');
      if (st.asset_count) { renderTypeList(st.type_counts); loadAssets(); $('btnExportAll').disabled = false; $('btnGallery').disabled = false; $('btnKp').disabled = false; }
      if (st.state === 'running' || st.state === 'paused') { $('btnScan').disabled = st.state === 'running'; pollScan(); }
      else $('scanProgress').querySelector('.label').textContent = `完成 · ${st.asset_count} 资源`;
      loadFavorites();
    }
  } catch {}
  // 恢复出来的项目，磁盘上已经没有了：问一次要不要移除
  if (missing) await askDropMissing({ path: missing.path, name: missing.name, orig_name: missing.orig_name, current: true });
}

// 启动时恢复上一次打开的项目
(async () => {
  initDividers();
  initSidebarToggles();
  loadFavorites();
  openHome();
  syncWorkspace();
  refreshApplied();
  loadProjectNames();
})();