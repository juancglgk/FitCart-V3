// =========================================================================
// DATOS: 100 RECETAS & RUTINAS GYM POR DÍA
// =========================================================================
let RECETAS = [];

const RUTINAS_POR_DEFECTO = [
  {
    id: 'dia-1',
    nombre: 'Día 1 · Empuje',
    ejercicios: [
      { id: 101, nombre: 'Press banca barra', series: 4, reps: '8-10', peso: 60 },
      { id: 102, nombre: 'Press inclinado mancuernas', series: 3, reps: '10-12', peso: 22 },
      { id: 103, nombre: 'Elevaciones laterales', series: 4, reps: '12-15', peso: 10 },
      { id: 104, nombre: 'Extensiones tríceps polea', series: 3, reps: '12', peso: 25 }
    ]
  },
  {
    id: 'dia-2',
    nombre: 'Día 2 · Tirón',
    ejercicios: [
      { id: 201, nombre: 'Jalón al pecho', series: 4, reps: '10', peso: 55 },
      { id: 202, nombre: 'Remo con barra', series: 4, reps: '8-10', peso: 50 },
      { id: 203, nombre: 'Curl bíceps barra', series: 3, reps: '10-12', peso: 25 }
    ]
  },
  {
    id: 'dia-3',
    nombre: 'Día 3 · Pierna',
    ejercicios: [
      { id: 301, nombre: 'Sentadilla libre', series: 4, reps: '8', peso: 70 },
      { id: 302, nombre: 'Prensa de piernas', series: 3, reps: '10-12', peso: 120 },
      { id: 303, nombre: 'Peso muerto rumano', series: 3, reps: '10', peso: 60 }
    ]
  }
];

// =========================================================================
// ESTADO GLOBAL
// =========================================================================
let ofertas = [];
// Lectura segura: si localStorage está corrupto o bloqueado, la app arranca igualmente
function loadJSON(key, fallback) {
  try {
    const raw = localStorage.getItem(key);
    return raw ? JSON.parse(raw) : fallback;
  } catch (_) {
    return fallback;
  }
}
function saveJSON(key, value) {
  try { localStorage.setItem(key, JSON.stringify(value)); } catch (_) { /* cuota llena o modo privado */ }
}

let cart = loadJSON('fitcart_cart_v4', []);
let gymLogs = loadJSON('fitcart_gym_v4', []);
if (!Array.isArray(gymLogs)) gymLogs = [];
// Migración: los registros antiguos guardaban "30 nov" (sin año). El id es Date.now(), así que de ahí sale la fecha real.
gymLogs.forEach((l) => {
  if (!l.iso) {
    const d = new Date(Number(l.id) || Date.now());
    l.iso = `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}-${String(d.getDate()).padStart(2, '0')}`;
  }
  delete l.date;
});
gymLogs.sort((a, b) => (b.id || 0) - (a.id || 0));
let weeklyPlan = loadJSON('fitcart_plan_v4', null);
let customRoutines = loadJSON('fitcart_rutinas_dias_v1', null);
if (!Array.isArray(customRoutines) || !customRoutines.length) customRoutines = structuredClone(RUTINAS_POR_DEFECTO);
let activeRoutineDayId = customRoutines[0]?.id || 'dia-1';

let filterVigencia = 'ACTIVA';
let filterSuper = 'ALL';
let filterTag = 'ALL';
let filterMeal = 'ALL';
let onlyMatchedRecipes = false;
let filterSuperReceta = 'ALL';
let deferredInstallPrompt = null;

// =========================================================================
// UTILIDADES & FILTRO ALCOHOL/BEBIDAS
// =========================================================================
const $ = (id) => document.getElementById(id);
const hoyISO = () => {
  const d = new Date();
  return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}-${String(d.getDate()).padStart(2, '0')}`;
};
const fmtFecha = (iso) => {
  const d = new Date(iso + 'T12:00:00');
  return isNaN(d) ? '' : d.toLocaleDateString('es-ES', { day: '2-digit', month: 'short', year: '2-digit' });
};
const fmtEur = (n) => (Number(n || 0)).toFixed(2).replace('.', ',') + '€';
const norm = (s) => String(s || '').toLowerCase().normalize('NFD').replace(/[\u0300-\u036f]/g, '');
// Escapa texto que viene del JSON (generado por un LLM) o del usuario antes de meterlo en innerHTML
const esc = (s) => String(s ?? '').replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
const ICONOS_SUPER = { lidl: '🔵', dia: '🔴', aldi: '🟣' };
const iconoSuper = (sup) => ICONOS_SUPER[String(sup || '').toLowerCase()] || '🛍️';
const debounce = (fn, ms = 180) => { let t; return (...a) => { clearTimeout(t); t = setTimeout(() => fn(...a), ms); }; };

const REGEX_ALCOHOL_BEBIDAS = /\b(cerveza|cervezas|vino|vinos|cava|champan|champagne|sidra|ginebra|ron|vodka|whisky|whiskey|licor|vermut|vermouth|tequila|brandy|conac|sangria|tinto de verano|estrella galicia|mahou|heineken|amstel|san miguel|cruzcampo|alhambra|rioja|ribera|verdejo|albarino|refresco|refrescos|coca.?cola|pepsi|fanta|sprite|aquarius|nestea|fuze tea|kas|tonica|schweppes|gaseosa|energetica|red bull|monster|zumo|zumos|nectar|horchata|agua mineral|agua con gas|font vella|bezoya|lanjaron|bebida isotonica|bebida energetica|0[,.]0)\b/i;

function esAlcoholOBebida(oferta) {
  const texto = norm(`${oferta.producto || ''} ${oferta.unidad || ''}`);
  return REGEX_ALCOHOL_BEBIDAS.test(texto);
}

const MESES = { ene: 0, feb: 1, mar: 2, abr: 3, may: 4, jun: 5, jul: 6, ago: 7, sep: 8, set: 8, oct: 9, nov: 10, dic: 11 };

function estadoPorRango(ini, fin, hoy) {
  if (isNaN(ini) || isNaN(fin)) return null;
  // Un folleto no dura más de ~6 semanas: si el rango es mayor, la fecha se leyó mal (p. ej. "25/1" por "25/11")
  if ((fin - ini) / 86400000 > 45) return null;
  if (ini > hoy) return 'PROXIMA';
  if (fin < hoy) return 'VENCIDA';
  return 'ACTIVA';
}

function calcularEstadoVigencia(o) {
  const hoy = new Date();
  hoy.setHours(0, 0, 0, 0);

  if (o.fechaInicio && o.fechaFin) {
    const r = estadoPorRango(new Date(o.fechaInicio + 'T00:00:00'), new Date(o.fechaFin + 'T23:59:59'), hoy);
    if (r) return r;
  }

  const txt = `${o.validez || ''}`;

  // 1) Fechas ISO: "Del 2026-11-30 al 2026-12-06"
  const isos = [...txt.matchAll(/\b(20\d{2}-\d{2}-\d{2})\b/g)];
  if (isos.length >= 2) {
    const r = estadoPorRango(new Date(isos[0][1] + 'T00:00:00'), new Date(isos[1][1] + 'T23:59:59'), hoy);
    if (r) return r;
  }

  // 2) Con nombre de mes: "Del 25 nov al 1 dic"
  const mm = [...txt.toLowerCase().matchAll(/\b(\d{1,2})\s*(?:de\s+)?(ene|feb|mar|abr|may|jun|jul|ago|sep|set|oct|nov|dic)[a-z]*/g)];
  if (mm.length >= 2) {
    const d1 = Number(mm[0][1]), m1 = MESES[mm[0][2]];
    const d2 = Number(mm[1][1]), m2 = MESES[mm[1][2]];
    let y1 = hoy.getFullYear();
    if (hoy.getMonth() === 0 && m1 === 11) y1 -= 1;
    let y2 = y1;
    if (m2 < m1) y2 += 1;
    const r = estadoPorRango(new Date(y1, m1, d1, 0, 0, 0), new Date(y2, m2, d2, 23, 59, 59), hoy);
    if (r) return r;
  }

  // 3) Numérico: "Del 02/12 al 08/12"
  const m = [...txt.matchAll(/\b(\d{1,2})[./](\d{1,2})(?:[./](20\d{2}|\d{2}))?\b/g)];
  if (m.length >= 2) {
    const d1 = Number(m[0][1]), m1 = Number(m[0][2]) - 1;
    let y1 = m[0][3] ? (m[0][3].length === 2 ? 2000 + Number(m[0][3]) : Number(m[0][3])) : hoy.getFullYear();
    if (!m[0][3]) {
      if (hoy.getMonth() === 0 && m1 === 11) y1 -= 1;
      else if (hoy.getMonth() === 11 && m1 === 0) y1 += 1;
    }
    const d2 = Number(m[1][1]), m2 = Number(m[1][2]) - 1;
    let y2 = m[1][3] ? (m[1][3].length === 2 ? 2000 + Number(m[1][3]) : Number(m[1][3])) : y1;
    if (!m[1][3] && m2 < m1) y2 += 1;
    const r = estadoPorRango(new Date(y1, m1, d1, 0, 0, 0), new Date(y2, m2, d2, 23, 59, 59), hoy);
    if (r) return r;
  }

  return 'ACTIVA';
}

// Se calcula UNA vez al cargar las ofertas y se guarda en o._est / o._n (antes se recalculaba miles de veces por render)
function obtenerEstadoVigencia(o) {
  if (!o._est) o._est = calcularEstadoVigencia(o);
  return o._est;
}

function prepararOfertas(lista) {
  lista.forEach((o) => {
    o._est = calcularEstadoVigencia(o);
    o._n = norm(o.producto);
    o._drink = esAlcoholOBebida(o);
  });
  return lista;
}

function getOfertasPorVigencia() {
  return ofertas.filter((o) => {
    const est = obtenerEstadoVigencia(o);
    if (est === 'VENCIDA') return false;
    if (filterVigencia !== 'ALL' && est !== filterVigencia) return false;
    return true;
  });
}

function showToast(msg) {
  const t = $('toast');
  t.textContent = msg;
  t.classList.add('show');
  clearTimeout(window._toastTimer);
  window._toastTimer = setTimeout(() => t.classList.remove('show'), 2200);
}

function saveCart() {
  saveJSON('fitcart_cart_v4', cart);
  updateCartBadges();
}

function saveGym() {
  saveJSON('fitcart_gym_v4', gymLogs);
}

function saveRoutines() {
  saveJSON('fitcart_rutinas_dias_v1', customRoutines);
}

// =========================================================================
// PWA ANDROID CHROME: SERVICE WORKER + INSTALL PROMPT
// =========================================================================
if ('serviceWorker' in navigator) {
  window.addEventListener('load', () => {
    navigator.serviceWorker.register('./sw.js').catch(() => {});
  });
}

window.addEventListener('beforeinstallprompt', (e) => {
  e.preventDefault();
  deferredInstallPrompt = e;
  $('btnInstall').classList.add('show');
});

$('btnInstall').addEventListener('click', async () => {
  if (!deferredInstallPrompt) return;
  deferredInstallPrompt.prompt();
  const res = await deferredInstallPrompt.userChoice;
  if (res.outcome === 'accepted') {
    showToast('✅ FitCart instalada en tu Android');
    $('btnInstall').classList.remove('show');
  }
  deferredInstallPrompt = null;
});

// =========================================================================
// TEMA OSCURO / CLARO
// =========================================================================
if (localStorage.getItem('fitcart_theme') === 'dark') {
  document.body.classList.add('dark');
  $('btnTheme').textContent = '☀️';
}
$('btnTheme').addEventListener('click', () => {
  const isDark = document.body.classList.toggle('dark');
  localStorage.setItem('fitcart_theme', isDark ? 'dark' : 'light');
  $('btnTheme').textContent = isDark ? '☀️' : '🌙';
});

// =========================================================================
// NAVEGACIÓN INFERIOR
// =========================================================================
document.querySelectorAll('.nav-btn').forEach((btn) => {
  btn.addEventListener('click', () => {
    const view = btn.dataset.view;
    document.querySelectorAll('.nav-btn').forEach((b) => b.classList.toggle('active', b === btn));
    document.querySelectorAll('.view').forEach((v) => v.classList.toggle('active', v.id === 'view-' + view));
    window.scrollTo({ top: 0, behavior: 'smooth' });
    if (view === 'cesta') renderCart();
    if (view === 'recetas') renderRecipes();
    if (view === 'gym') {
      renderRoutinesUI();
      renderGymLogs();
    }
  });
});

// =========================================================================
// CARGA DE OFERTAS (ANTI-CACHÉ PARA ANDROID CHROME)
// =========================================================================
async function cargarOfertas(forceMsg = false) {
  $('syncStatus').textContent = 'Sincronizando folletos...';
  try {
    const resp = await fetch(`./ofertas.json?v=${Date.now()}`, { cache: 'no-store' });
    if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
    const data = await resp.json();
    ofertas = prepararOfertas(Array.isArray(data) ? data : (data.ofertas || []));
    const activasN = ofertas.filter((o) => obtenerEstadoVigencia(o) === 'ACTIVA').length;
    const proximasN = ofertas.filter((o) => obtenerEstadoVigencia(o) === 'PROXIMA').length;
    const fechaAct = ofertas.find((o) => o.actualizado)?.actualizado || '';
    const resumenVig = proximasN > 0 ? `${activasN} hoy · ${proximasN} próx.` : `${activasN} activas`;
    $('syncStatus').textContent = fechaAct
      ? `${resumenVig} · Act. ${fechaAct}`
      : resumenVig;
    if (forceMsg) showToast(`🔄 ${ofertas.length} ofertas actualizadas`);
  } catch (err) {
    $('syncStatus').textContent = 'Modo sin conexión (sin ofertas.json)';
    ofertas = [];
  }
  invalidarPool();
  renderOffers();
  renderRecipes();
}

$('btnRefresh').addEventListener('click', () => cargarOfertas(true));

// =========================================================================
// RENDER OFERTAS
// =========================================================================
function renderOffers() {
  const q = norm($('offerSearch').value);
  const sort = $('offerSort').value;
  const hideDrinks = $('toggleHideDrinks')?.checked ?? true;

  let countActivas = 0;
  let countProximas = 0;
  ofertas.forEach((o) => {
    if (hideDrinks && o._drink) return;
    const est = obtenerEstadoVigencia(o);
    if (est === 'ACTIVA') countActivas++;
    else if (est === 'PROXIMA') countProximas++;
  });

  const chipAct = $('vigenciaChips')?.querySelector('[data-vigencia="ACTIVA"]');
  const chipProx = $('vigenciaChips')?.querySelector('[data-vigencia="PROXIMA"]');
  const chipAll = $('vigenciaChips')?.querySelector('[data-vigencia="ALL"]');
  if (chipAct) chipAct.textContent = `✅ Activas hoy (${countActivas})`;
  if (chipProx) chipProx.textContent = `🗓️ Próxima semana (${countProximas})`;
  if (chipAll) chipAll.textContent = `Todas (${countActivas + countProximas})`;

  let drinksHiddenCount = 0;

  let list = ofertas.filter((o) => {
    const estadoVig = obtenerEstadoVigencia(o);
    if (estadoVig === 'VENCIDA') return false;
    if (filterVigencia !== 'ALL' && estadoVig !== filterVigencia) return false;

    const sup = o.super || o.supermercado || '';
    if (filterSuper !== 'ALL' && sup.toLowerCase() !== filterSuper.toLowerCase()) return false;
    if (filterTag !== 'ALL' && (o.tag || 'otro') !== filterTag) return false;
    if (q && !norm(`${o.producto} ${sup} ${o.folleto || ''}`).includes(q)) return false;
    if (hideDrinks && o._drink) {
      drinksHiddenCount++;
      return false;
    }
    return true;
  });

  if ($('hiddenDrinksCount')) {
    $('hiddenDrinksCount').textContent = hideDrinks && drinksHiddenCount > 0
      ? `${drinksHiddenCount} bebidas/alcohol ocultas`
      : '';
  }

  list.sort((a, b) => {
    if (sort === 'dto') return (b.descuentoPct || 0) - (a.descuentoPct || 0) || (b.ahorro || 0) - (a.ahorro || 0);
    if (sort === 'ahorro') return (b.ahorro || 0) - (a.ahorro || 0);
    if (sort === 'precio') return (a.precioSocio || a.precio || 999) - (b.precioSocio || b.precio || 999);
    if (sort === 'kg') return (a.precioPorKg || 9999) - (b.precioPorKg || 9999);
    return 0;
  });

  $('statTotalOffers').textContent = list.length;
  const maxDto = list.reduce((m, o) => Math.max(m, o.descuentoPct || 0), 0);
  $('statMaxDto').textContent = maxDto + '%';

  if (!list.length) {
    $('offersList').innerHTML = `<div class="empty-state">No hay ofertas que coincidan con el filtro actual.</div>`;
    return;
  }

  $('offersList').innerHTML = list.map((o) => {
    const sup = o.super || o.supermercado || 'Súper';
    const supCls = ({ lidl: 'b-lidl', dia: 'b-dia', aldi: 'b-aldi' })[sup.toLowerCase()] || 'b-other';
    const pNow = o.precioSocio || o.precio || 0;
    const pOld = o.precioAnterior || (o.precio > pNow ? o.precio : null);
    const estadoVig = obtenerEstadoVigencia(o);
    const proxHtml = estadoVig === 'PROXIMA' ? `<span class="badge b-proxima">🗓️ Próxima</span>` : '';
    const dtoHtml = o.descuentoPct > 0 ? `<span class="badge b-dto">-${o.descuentoPct}%</span>` : '';
    const kgHtml = o.precioPorKg ? `<span>⚖️ ${fmtEur(o.precioPorKg)}/kg</span>` : '';
    const valHtml = o.validez ? `<span>📅 ${esc(o.validez)}</span>` : '';

    return `
      <div class="card offer-card">
        <div class="offer-left">
          <div class="badges">
            <span class="badge ${supCls}">${esc(sup)}</span>
            ${proxHtml}
            ${dtoHtml}
            <span class="badge b-tag">${esc(o.tag || 'otro')}</span>
          </div>
          <div class="offer-title">${esc(o.producto)}</div>
          <div class="offer-meta">
            ${kgHtml}
            ${valHtml}
          </div>
        </div>
        <div class="offer-right">
          <div class="price-now">${fmtEur(pNow)}</div>
          ${pOld ? `<div class="price-old">${fmtEur(pOld)}</div>` : ''}
          <button class="btn btn-sm btn-primary" onclick='addOfferToCart(${JSON.stringify(o.id)})'>+ Cesta</button>
        </div>
      </div>
    `;
  }).join('');
}

window.addOfferToCart = (id) => {
  const o = ofertas.find((x) => x.id === id);
  if (!o) return;
  const existing = cart.find((c) => c.id === o.id);
  if (existing) {
    existing.qty += 1;
  } else {
    cart.push({
      id: o.id,
      name: o.producto,
      super: o.super || o.supermercado || 'Súper',
      price: Number(o.precioSocio || o.precio || 0),
      savings: Number(o.ahorro || 0),
      qty: 1,
      done: false
    });
  }
  saveCart();
  showToast(`🛒 Añadido: ${o.producto.slice(0, 26)}`);
};

$('offerSearch').addEventListener('input', debounce(renderOffers));
$('offerSort').addEventListener('change', renderOffers);
$('toggleHideDrinks').addEventListener('change', renderOffers);
$('vigenciaChips').addEventListener('click', (e) => {
  const btn = e.target.closest('.chip');
  if (!btn) return;
  filterVigencia = btn.dataset.vigencia;
  invalidarPool();
  $('vigenciaChips').querySelectorAll('.chip').forEach((c) => c.classList.toggle('active', c === btn));
  renderOffers();
  renderRecipes();
});
$('superChips').addEventListener('click', (e) => {
  const btn = e.target.closest('.chip');
  if (!btn) return;
  filterSuper = btn.dataset.super;
  $('superChips').querySelectorAll('.chip').forEach((c) => c.classList.toggle('active', c === btn));
  renderOffers();
});
$('tagChips').addEventListener('click', (e) => {
  const btn = e.target.closest('.chip');
  if (!btn) return;
  filterTag = btn.dataset.tag;
  $('tagChips').querySelectorAll('.chip').forEach((c) => c.classList.toggle('active', c === btn));
  renderOffers();
});

// =========================================================================
// 100 RECETAS + MATCHING CON OFERTAS + PLAN SEMANAL
// =========================================================================
let _poolCache = null;
function invalidarPool() { _poolCache = null; }
function getPool() {
  if (!_poolCache) {
    _poolCache = getOfertasPorVigencia().filter((o) => {
      if (o._drink) return false;
      const sup = o.super || o.supermercado || '';
      return filterSuperReceta === 'ALL' || sup.toLowerCase() === filterSuperReceta.toLowerCase();
    });
  }
  return _poolCache;
}

// Los ingredientes están escritos como raíz ('mejill', 'langost', 'champi'), así que se busca al INICIO de palabra:
// 'pan' casa con "Pan de molde" pero no con "Empanada" ni "Desperados" (pera).
const _reIng = new Map();
function reIngrediente(ing) {
  let r = _reIng.get(ing);
  if (!r) {
    r = new RegExp('(?:^|[^a-z0-9])' + norm(ing).replace(/[.*+?^${}()|[\]\\]/g, '\\$&'));
    _reIng.set(ing, r);
  }
  return r;
}
// Productos derivados que no sirven como ingrediente base ("caldo de pollo", "bolitas de chocolate con leche"...)
const RE_DERIVADOS = /(?:^|[^a-z0-9])(caldo|gyoza|pizza|turron|chocolate|bolitas|panettone|jengibre|galleta|helado|snack|rellen|pepperoncini|sabor|cerveza)/;

// Entre varios candidatos (Lidl, DIA y Aldi) gana el más barato: por €/kg si ambos lo tienen, si no por precio
function esMejorOferta(a, b) {
  if (a.precioPorKg && b.precioPorKg) return a.precioPorKg < b.precioPorKg;
  return (a.precioSocio || a.precio || 999) < (b.precioSocio || b.precio || 999);
}

function matchOfertasReceta(receta) {
  const poolOfertas = getPool();
  const matched = [];
  for (const ing of receta.ing) {
    const re = reIngrediente(ing);
    let mejor = null;
    for (const o of poolOfertas) {
      if (!re.test(o._n) || RE_DERIVADOS.test(o._n)) continue;
      if (!mejor || esMejorOferta(o, mejor)) mejor = o;
    }
    if (mejor) matched.push({ ing, oferta: mejor });
  }
  return matched;
}

function renderRecipes() {
  const q = norm($('recipeSearch').value);
  const dieta = $('planDieta').value;
  const obj = $('planObj').value;

  let list = RECETAS.map((r) => {
    const matches = matchOfertasReceta(r);
    const matchPct = Math.round((matches.length / r.ing.length) * 100);
    return { ...r, matches, matchPct };
  }).filter((r) => {
    if (filterMeal !== 'ALL' && r.tipo !== filterMeal) return false;
    if (dieta !== 'ALL' && !r.dietas.includes(dieta)) return false;
    if (obj !== 'ALL' && !r.obj.includes(obj)) return false;
    if (onlyMatchedRecipes && r.matches.length === 0) return false;
    if (q && !norm(`${r.n} ${r.ing.join(' ')} ${r.pasos}`).includes(q)) return false;
    return true;
  });

  list.sort((a, b) => b.matchPct - a.matchPct || b.p - a.p);

  if (!list.length) {
    $('recipesList').innerHTML = `<div class="empty-state">No hay recetas con esos filtros.</div>`;
    return;
  }

  $('recipesList').innerHTML = list.map((r) => {
        const matchByIng = Object.fromEntries(r.matches.map((m) => [m.ing, m.oferta]));
    const ingHtml = r.ing.map((i) => {
      const of = matchByIng[i];
      const sup = of ? (of.super || of.supermercado || '') : '';
      return `<span class="ing-chip ${of ? 'on-sale' : ''}" ${of ? `title="${esc(of.producto)} · ${fmtEur(of.precioSocio || of.precio)}"` : ''}>${of ? '🏷️ ' : ''}${esc(i)}${sup ? ` · ${esc(sup)}` : ''}</span>`;
    }).join('');

    return `
      <div class="card">
        <div class="recipe-header">
          <div>
            <div class="badges">
              <span class="badge b-tag">${esc(r.tipo)}</span>
              <span class="badge b-other">⏱️ ${esc(r.t)}</span>
              ${r.matchPct > 0 ? `<span class="badge b-match">🔥 ${r.matchPct}% en oferta</span>` : ''}
            </div>
            <div class="offer-title">${esc(r.n)}</div>
          </div>
          <button class="btn btn-sm btn-primary" onclick="addRecipeToCart('${r.id}')">+ Cesta</button>
        </div>
        <div class="macros-row">
          <div class="macro-pill"><b>${r.kcal}</b>kcal</div>
          <div class="macro-pill"><b>${r.p}g</b>Prot</div>
          <div class="macro-pill"><b>${r.c}g</b>Carb</div>
          <div class="macro-pill"><b>${r.g}g</b>Grasa</div>
        </div>
        <div class="ing-list">${ingHtml}</div>
        <div class="recipe-steps">${esc(r.pasos)}</div>
      </div>
    `;
  }).join('');
}

window.addRecipeToCart = (rid) => {
  const r = RECETAS.find((x) => x.id === rid);
  if (!r) return;
  const matches = matchOfertasReceta(r);
  const mapMatch = Object.fromEntries(matches.map((m) => [m.ing, m.oferta]));
  r.ing.forEach((ing) => {
    const of = mapMatch[ing];
    const id = of ? of.id : 'ing_' + norm(ing);
    const ex = cart.find((c) => c.id === id);
    if (ex) {
      ex.qty += 1;
    } else {
      cart.push({
        id,
        name: of ? of.producto : ing.charAt(0).toUpperCase() + ing.slice(1),
        super: of ? (of.super || of.supermercado) : 'Básico',
        price: of ? Number(of.precioSocio || of.precio || 0) : 0,
        savings: of ? Number(of.ahorro || 0) : 0,
        qty: 1,
        done: false
      });
    }
  });
  saveCart();
  showToast(`🛒 Ingredientes de "${r.n.slice(0, 22)}" añadidos`);
};

$('recipeSearch').addEventListener('input', debounce(renderRecipes));
$('planDieta').addEventListener('change', renderRecipes);
$('planObj').addEventListener('change', renderRecipes);
$('recipeSuperChips').addEventListener('click', (e) => {
  const btn = e.target.closest('.chip');
  if (!btn) return;
  filterSuperReceta = btn.dataset.rsuper;
  invalidarPool();
  $('recipeSuperChips').querySelectorAll('.chip').forEach((c) => c.classList.toggle('active', c === btn));
  renderRecipes();
});
$('mealChips').addEventListener('click', (e) => {
  const btn = e.target.closest('.chip');
  if (!btn) return;
  if (btn.id === 'chipOnlyMatch') {
    onlyMatchedRecipes = !onlyMatchedRecipes;
    btn.classList.toggle('active', onlyMatchedRecipes);
  } else {
    filterMeal = btn.dataset.meal;
    $('mealChips').querySelectorAll('.chip[data-meal]').forEach((c) => c.classList.toggle('active', c === btn));
  }
  renderRecipes();
});

// Generador Plan Semanal
function renderWeeklyPlan() {
  if (!weeklyPlan) {
    $('planContainer').innerHTML = '';
    $('btnPlanToCart').style.display = 'none';
    return;
  }
  $('btnPlanToCart').style.display = 'inline-flex';
  const dias = ['Lunes', 'Martes', 'Miércoles', 'Jueves', 'Viernes', 'Sábado', 'Domingo'];
  $('planContainer').innerHTML = weeklyPlan.map((d, idx) => `
    <div class="plan-day">
      <h4>${dias[idx]} · ${d.des.kcal + d.com.kcal + d.cen.kcal} kcal · ${d.des.p + d.com.p + d.cen.p}g prot</h4>
      <div class="plan-meal"><span>🌅 ${esc(d.des.n)}</span><b>${d.des.p}g P</b></div>
      <div class="plan-meal"><span>🍽️ ${esc(d.com.n)}</span><b>${d.com.p}g P</b></div>
      <div class="plan-meal"><span>🌙 ${esc(d.cen.n)}</span><b>${d.cen.p}g P</b></div>
    </div>
  `).join('');
}

$('btnGenPlan').addEventListener('click', () => {
  if (!RECETAS.length) return showToast('Recetas aún cargando...');
  const dieta = $('planDieta').value;
  const obj = $('planObj').value;
  const pool = (tipo) => {
    let p = RECETAS.filter((r) => r.tipo === tipo && (dieta === 'ALL' || r.dietas.includes(dieta)) && (obj === 'ALL' || r.obj.includes(obj)));
    if (p.length < 7) p = RECETAS.filter((r) => r.tipo === tipo);
    return p.map((r) => ({ ...r, score: matchOfertasReceta(r).length + Math.random() * 1.5 }))
      .sort((a, b) => b.score - a.score);
  };
  const des = pool('desayuno'), com = pool('comida'), cen = pool('cena');
  weeklyPlan = Array.from({ length: 7 }, (_, i) => ({
    des: des[i % des.length],
    com: com[i % com.length],
    cen: cen[i % cen.length]
  }));
  saveJSON('fitcart_plan_v4', weeklyPlan);
  $('planContainer').style.display = 'block';
  $('btnTogglePlan').textContent = 'Ocultar';
  renderWeeklyPlan();
  showToast('✨ Plan de 7 días generado con ofertas');
});

$('btnTogglePlan').addEventListener('click', () => {
  const box = $('planContainer');
  const hidden = box.style.display === 'none';
  box.style.display = hidden ? 'block' : 'none';
  $('btnTogglePlan').textContent = hidden ? 'Ocultar' : 'Mostrar';
});

$('btnPlanToCart').addEventListener('click', () => {
  if (!weeklyPlan) return;
  weeklyPlan.forEach((d) => {
    [d.des, d.com, d.cen].forEach((r) => addRecipeToCart(r.id));
  });
  showToast('🛒 Todos los ingredientes del plan en tu Cesta');
});

// =========================================================================
// CESTA DE LA COMPRA
// =========================================================================
function updateCartBadges() {
  const totalQty = cart.reduce((s, c) => s + c.qty, 0);
  $('statCartCount').textContent = totalQty;
  const badge = $('cartNavBadge');
  badge.textContent = totalQty;
  badge.classList.toggle('show', totalQty > 0);
}

function renderCart() {
  const totalQty = cart.reduce((s, c) => s + c.qty, 0);
  const totalEur = cart.reduce((s, c) => s + (c.price * c.qty), 0);
  const totalSav = cart.reduce((s, c) => s + (c.savings * c.qty), 0);

  $('cartItemsTotal').textContent = totalQty;
  $('cartPriceTotal').textContent = fmtEur(totalEur);
  $('cartSavingsTotal').textContent = fmtEur(totalSav);

  if (!cart.length) {
    $('cartList').innerHTML = `<div class="empty-state">Tu cesta está vacía. Añade ofertas o ingredientes de recetas.</div>`;
    return;
  }

  // Agrupado por supermercado con subtotal: así sabes qué comprar en cada tienda
  const grupos = {};
  cart.forEach((c, idx) => { (grupos[c.super || 'Otros'] ||= []).push([c, idx]); });
  const orden = Object.keys(grupos).sort((a, b) => a.localeCompare(b, 'es'));
  $('cartList').innerHTML = orden.map((sup) => {
    const items = grupos[sup];
    const sub = items.reduce((t, [c]) => t + c.price * c.qty, 0);
    return `
      <div class="section-title" style="margin:14px 0 6px;">
        <span>${iconoSuper(sup)} ${esc(sup)} (${items.length})</span>
        <span style="color:var(--muted); font-size:0.8rem;">${sub > 0 ? fmtEur(sub) : ''}</span>
      </div>
      ${items.map(([c, idx]) => `
        <div class="cart-item ${c.done ? 'done' : ''}">
          <input type="checkbox" class="cart-check" ${c.done ? 'checked' : ''} onchange="toggleCartDone(${idx})" />
          <div class="cart-info">
            <div class="cart-name">${esc(c.name)}</div>
            <div style="font-size:0.75rem; color:var(--muted);">${c.price > 0 ? fmtEur(c.price * c.qty) : ''}</div>
          </div>
          <div class="qty-box">
            <button class="qty-btn" onclick="changeCartQty(${idx}, -1)">-</button>
            <span style="min-width:18px;text-align:center;font-weight:700;">${c.qty}</span>
            <button class="qty-btn" onclick="changeCartQty(${idx}, 1)">+</button>
          </div>
        </div>`).join('')}`;
  }).join('');
};

window.toggleCartDone = (idx) => { cart[idx].done = !cart[idx].done; saveCart(); renderCart(); };
window.changeCartQty = (idx, delta) => {
  cart[idx].qty += delta;
  if (cart[idx].qty <= 0) cart.splice(idx, 1);
  saveCart(); renderCart();
};

$('btnAddCustom').addEventListener('click', () => {
  const val = $('customCartInput').value.trim();
  if (!val) return;
  cart.push({ id: 'man_' + Date.now(), name: val, super: 'Manual', price: 0, savings: 0, qty: 1, done: false });
  $('customCartInput').value = '';
  saveCart(); renderCart();
  showToast('➕ Añadido a la cesta');
});

$('btnClearBought').addEventListener('click', () => {
  cart = cart.filter((c) => !c.done);
  saveCart(); renderCart();
  showToast('🧹 Comprados eliminados');
});

$('btnClearAll').addEventListener('click', () => {
  if (!cart.length) return;
  cart = [];
  saveCart(); renderCart();
  showToast('🗑️ Cesta vaciada');
});

$('btnShareCart').addEventListener('click', async () => {
  if (!cart.length) return showToast('La cesta está vacía');
  const pend = cart.filter((c) => !c.done);
  if (!pend.length) return showToast('Todo está marcado como comprado');
  const porSuper = {};
  pend.forEach((c) => { (porSuper[c.super || 'Otros'] ||= []).push(c); });
  const bloques = Object.keys(porSuper).sort((a, b) => a.localeCompare(b, 'es')).map((sup) =>
    `${iconoSuper(sup)} ${sup}\n` +
    porSuper[sup].map((c) => `- ${c.qty}x ${c.name}${c.price ? ' (' + fmtEur(c.price) + ')' : ''}`).join('\n')
  );
  const txt = `🛒 Lista FitCart España:\n\n${bloques.join('\n\n')}`;
  if (navigator.share) {
    try { await navigator.share({ title: 'Lista FitCart', text: txt }); return; } catch (_) {}
  }
  await navigator.clipboard.writeText(txt).catch(() => {});
  showToast('📋 Lista copiada al portapapeles');
});

// =========================================================================
// GYM: TEMPORIZADOR, RUTINAS POR DÍA, 1RM Y CALCULADORA
// =========================================================================
let timerSeconds = 90;
let timerDefault = 90;
let timerInterval = null;

function updateTimerUI() {
  const m = String(Math.floor(timerSeconds / 60)).padStart(2, '0');
  const s = String(timerSeconds % 60).padStart(2, '0');
  $('timerDisplay').textContent = `${m}:${s}`;
}

window.setTimer = (sec) => {
  clearInterval(timerInterval);
  timerInterval = null;
  timerSeconds = sec;
  timerDefault = sec;
  $('btnTimerToggle').textContent = '▶ Iniciar';
  updateTimerUI();
};

let timerEndAt = 0;

function tickTimer() {
  timerSeconds = Math.max(0, Math.ceil((timerEndAt - Date.now()) / 1000));
  updateTimerUI();
  if (timerSeconds <= 0) {
    clearInterval(timerInterval);
    timerInterval = null;
    timerSeconds = timerDefault;
    updateTimerUI();
    $('btnTimerToggle').textContent = '▶ Iniciar';
    if (navigator.vibrate) navigator.vibrate([250, 100, 250, 100, 350]);
    showToast('🔔 ¡Descanso terminado! A por la serie');
  }
}

window.toggleTimer = () => {
  if (timerInterval) {
    clearInterval(timerInterval);
    timerInterval = null;
    tickTimer();
    $('btnTimerToggle').textContent = '▶ Seguir';
  } else {
    if (timerSeconds <= 0) timerSeconds = timerDefault;
    timerEndAt = Date.now() + timerSeconds * 1000;
    $('btnTimerToggle').textContent = '⏸ Pausar';
    timerInterval = setInterval(tickTimer, 250);
  }
};
// Al volver a la app tras bloquear el móvil, se refresca al instante
document.addEventListener('visibilitychange', () => { if (!document.hidden && timerInterval) tickTimer(); });

window.resetTimer = () => window.setTimer(timerDefault);

// Rutinas por Día (Día 1, Día 2, Día 3...)
function getActiveRoutineDay() {
  if (!customRoutines.length) {
    customRoutines = [...RUTINAS_POR_DEFECTO];
    saveRoutines();
  }
  let day = customRoutines.find((d) => d.id === activeRoutineDayId);
  if (!day) {
    day = customRoutines[0];
    activeRoutineDayId = day.id;
  }
  return day;
}

window.selectRoutineDay = (dayId) => {
  activeRoutineDayId = dayId;
  renderRoutinesUI();
};

window.addRoutineDay = () => {
  const idx = customRoutines.length + 1;
  const newDay = {
    id: 'dia-' + Date.now(),
    nombre: `Día ${idx}`,
    ejercicios: []
  };
  customRoutines.push(newDay);
  activeRoutineDayId = newDay.id;
  saveRoutines();
  renderRoutinesUI();
  showToast(`📅 ${newDay.nombre} creado`);
};

window.renameRoutineDay = (dayId, newName) => {
  const day = customRoutines.find((d) => d.id === dayId);
  if (!day) return;
  day.nombre = newName;
  saveRoutines();
  renderRoutineDayChips();
};

window.deleteRoutineDay = (dayId) => {
  if (customRoutines.length <= 1) {
    return showToast('Debe quedar al menos 1 día de rutina');
  }
  customRoutines = customRoutines.filter((d) => d.id !== dayId);
  activeRoutineDayId = customRoutines[0].id;
  saveRoutines();
  renderRoutinesUI();
  showToast('🗑️ Día eliminado');
};

window.addExerciseToDay = (dayId) => {
  const day = customRoutines.find((d) => d.id === dayId);
  if (!day) return;
  const nameEl = $('newRutExName');
  const setsEl = $('newRutExSets');
  const repsEl = $('newRutExReps');
  const weightEl = $('newRutExWeight');

  const nombre = (nameEl?.value || '').trim();
  if (!nombre) return showToast('Escribe el nombre del ejercicio');

  day.ejercicios.push({
    id: Date.now(),
    nombre,
    series: Number(setsEl?.value) || 3,
    reps: String(repsEl?.value || '10').trim() || '10',
    peso: Number(weightEl?.value) || 0
  });
  saveRoutines();
  renderRoutinesUI();
  showToast(`➕ ${nombre} añadido a ${day.nombre}`);
};

window.updateDayExercise = (dayId, ejId, field, value) => {
  const day = customRoutines.find((d) => d.id === dayId);
  const ej = day?.ejercicios.find((e) => e.id === ejId);
  if (!ej) return;
  if (field === 'nombre') ej.nombre = value;
  else if (field === 'series') ej.series = Math.max(1, Number(value) || 1);
  else if (field === 'reps') ej.reps = value;
  else if (field === 'peso') ej.peso = Math.max(0, Number(value) || 0);
  saveRoutines();
};

window.deleteDayExercise = (dayId, ejId) => {
  const day = customRoutines.find((d) => d.id === dayId);
  if (!day) return;
  day.ejercicios = day.ejercicios.filter((e) => e.id !== ejId);
  saveRoutines();
  renderRoutinesUI();
};

window.logDayExerciseToHistory = (dayId, ejId) => {
  const day = customRoutines.find((d) => d.id === dayId);
  const ej = day?.ejercicios.find((e) => e.id === ejId);
  if (!ej || !ej.nombre.trim()) return;
  const sets = Number(ej.series) || 1;
  const repsNum = parseInt(String(ej.reps).match(/\d+/)?.[0] || '10', 10) || 10;
  const weight = Number(ej.peso) || 0;
  const oneRM = Math.round(weight * (1 + repsNum / 30));
  const vol = Math.round(sets * repsNum * weight);
  gymLogs.unshift({
    id: Date.now(),
    iso: hoyISO(),
    ex: `${ej.nombre.trim()} (${day.nombre})`,
    sets,
    reps: repsNum,
    weight,
    oneRM,
    vol
  });
  saveGym();
  renderGymLogs();
  showToast(`💪 Registrado: ${ej.nombre.trim()} (${sets}×${ej.reps} · ${weight}kg)`);
};

function renderRoutineDayChips() {
  $('routineDayChips').innerHTML = customRoutines.map((d) => `
    <button class="chip ${d.id === activeRoutineDayId ? 'active-indigo' : ''}" onclick="selectRoutineDay('${d.id}')">
      ${esc(d.nombre)} (${d.ejercicios.length})
    </button>
  `).join('');
}

function renderRoutinesUI() {
  renderRoutineDayChips();
  const day = getActiveRoutineDay();

  const exsHtml = day.ejercicios.length
    ? day.ejercicios.map((ej) => `
        <div class="routine-ex-card">
          <div class="routine-row-grid">
            <input class="input rut-ej-input" style="padding:8px 10px; font-size:0.84rem; font-weight:700;" type="text" value="${esc(ej.nombre)}" onchange="updateDayExercise('${day.id}', ${ej.id}, 'nombre', this.value)" placeholder="Ejercicio" />
            <input class="input" style="padding:8px 8px; font-size:0.82rem;" type="number" min="1" value="${ej.series}" onchange="updateDayExercise('${day.id}', ${ej.id}, 'series', this.value)" title="Series" placeholder="Series" />
            <input class="input" style="padding:8px 8px; font-size:0.82rem;" type="text" value="${esc(ej.reps)}" onchange="updateDayExercise('${day.id}', ${ej.id}, 'reps', this.value)" title="Repeticiones" placeholder="Reps" />
            <input class="input" style="padding:8px 8px; font-size:0.82rem;" type="number" step="0.5" min="0" value="${ej.peso}" onchange="updateDayExercise('${day.id}', ${ej.id}, 'peso', this.value)" title="Peso (kg)" placeholder="Kg" />
            <button class="btn btn-sm btn-danger rut-del-btn" onclick="deleteDayExercise('${day.id}', ${ej.id})" title="Quitar ejercicio">✕</button>
          </div>
          <div style="display:flex; justify-content:space-between; align-items:center; margin-top:7px; font-size:0.74rem; color:var(--muted);">
            <span><b>${ej.series}</b> series · <b>${esc(ej.reps)}</b> reps · <b>${ej.peso} kg</b></span>
            <button class="btn btn-sm btn-primary" style="padding:5px 10px; font-size:0.74rem;" onclick="logDayExerciseToHistory('${day.id}', ${ej.id})">✓ Registrar serie</button>
          </div>
        </div>
      `).join('')
    : `<div class="empty-state" style="padding:14px;">Este día aún no tiene ejercicios. Añade el primero abajo.</div>`;

  $('customRoutineEditor').innerHTML = `
    <div style="display:flex; gap:8px; align-items:center; margin-bottom:8px;">
      <input class="input" style="padding:8px 11px; font-size:0.86rem; font-weight:700;" type="text" value="${esc(day.nombre)}" onchange="renameRoutineDay('${day.id}', this.value)" placeholder="Nombre del día (ej. Día 1 - Pierna)" />
      ${customRoutines.length > 1 ? `<button class="btn btn-sm btn-danger" onclick="deleteRoutineDay('${day.id}')" title="Borrar día">🗑️</button>` : ''}
    </div>
    ${exsHtml}
    <div style="margin-top:10px; padding-top:10px; border-top:1px dashed var(--border);">
      <div style="font-size:0.76rem; font-weight:700; color:var(--muted); margin-bottom:6px;">Añadir ejercicio a ${esc(day.nombre)}:</div>
      <div class="routine-row-grid">
        <input id="newRutExName" class="input rut-ej-input" style="padding:8px 10px; font-size:0.84rem;" type="text" list="exerciseSuggestions" placeholder="Ejercicio (ej. Press banca)" />
        <input id="newRutExSets" class="input" style="padding:8px 8px; font-size:0.82rem;" type="number" min="1" value="4" placeholder="Series" />
        <input id="newRutExReps" class="input" style="padding:8px 8px; font-size:0.82rem;" type="text" value="10" placeholder="Reps" />
        <input id="newRutExWeight" class="input" style="padding:8px 8px; font-size:0.82rem;" type="number" step="0.5" min="0" value="40" placeholder="Kg" />
        <button class="btn btn-sm btn-primary rut-del-btn" onclick="addExerciseToDay('${day.id}')">+ Añadir</button>
      </div>
    </div>
  `;
}

$('btnAddGym').addEventListener('click', () => {
  const ex = $('gymExercise').value.trim();
  const sets = Number($('gymSets').value) || 1;
  const reps = Number($('gymReps').value) || 1;
  const weight = Number($('gymWeight').value) || 0;
  if (!ex) return showToast('Escribe el nombre del ejercicio');
  const oneRM = Math.round(weight * (1 + reps / 30));
  const vol = Math.round(sets * reps * weight);
  gymLogs.unshift({
    id: Date.now(),
    iso: hoyISO(),
    ex, sets, reps, weight, oneRM, vol
  });
  saveGym();
  renderGymLogs();
  showToast(`💪 ${ex} guardado (1RM est: ${oneRM} kg)`);
});

function renderGymLogs() {
  renderProgress();
  if (!gymLogs.length) {
    $('gymLogsList').innerHTML = `<div class="empty-state" style="padding:18px;">Aún no hay series registradas.</div>`;
    return;
  }
  const bestPR = {};
  gymLogs.forEach((l) => {
    const k = norm(l.ex);
    bestPR[k] = Math.max(bestPR[k] || 0, l.oneRM || 0);
  });
  $('gymLogsList').innerHTML = gymLogs.slice(0, 40).map((l, idx) => {
    const isPR = l.oneRM > 0 && l.oneRM === bestPR[norm(l.ex)];
    return `
      <div class="gym-log-item">
        <div>
          <div style="font-weight:700; font-size:0.88rem;">
            ${esc(l.ex)} ${isPR ? '<span class="pr-badge">🏆 PR</span>' : ''}
          </div>
          <div style="font-size:0.75rem; color:var(--muted);">
            ${esc(fmtFecha(l.iso))} · ${l.sets}×${l.reps} con ${l.weight} kg · Vol: ${l.vol} kg · 1RM: <b>${l.oneRM} kg</b>
          </div>
        </div>
        <button class="btn btn-sm btn-danger" onclick="delGymLog(${idx})">✕</button>
      </div>
    `;
  }).join('');
}

// Nombre base sin el sufijo " (Día X)" que añade el registro desde rutinas
const baseEj = (name) => String(name).replace(/\s*\([^)]*\)\s*$/, '').trim();

function renderProgress() {
  const sel = $('progressExercise');
  const nombres = [...new Map(gymLogs.map((l) => [norm(baseEj(l.ex)), baseEj(l.ex)])).entries()];
  const actual = sel.value;
  sel.innerHTML = nombres.map(([k, n]) => `<option value="${esc(k)}" ${k === actual ? 'selected' : ''}>${esc(n)}</option>`).join('');
  if (!nombres.length) {
    $('progressChart').innerHTML = '<div class="empty-state" style="padding:14px;">Registra series para ver tu progreso.</div>';
    return;
  }
  const clave = sel.value || nombres[0][0];
  const porDia = new Map();
  gymLogs.filter((l) => norm(baseEj(l.ex)) === clave).forEach((l) => {
    porDia.set(l.iso, Math.max(porDia.get(l.iso) || 0, l.oneRM || 0));
  });
  const pts = [...porDia.entries()].sort((a, b) => a[0].localeCompare(b[0])).slice(-20);
  if (pts.length < 2) {
    $('progressChart').innerHTML = '<div class="empty-state" style="padding:14px;">Necesitas al menos 2 días registrados de este ejercicio.</div>';
    return;
  }
  const W = 320, H = 110, P = 14;
  const vals = pts.map((p) => p[1]);
  const min = Math.min(...vals), max = Math.max(...vals), rango = max - min || 1;
  const xy = pts.map((p, i) => [P + (i * (W - 2 * P)) / (pts.length - 1), H - P - ((p[1] - min) / rango) * (H - 2 * P)]);
  const delta = vals[vals.length - 1] - vals[0];
  $('progressChart').innerHTML = `
    <svg viewBox="0 0 ${W} ${H}" width="100%" role="img" aria-label="Evolución del 1RM estimado">
      <polyline fill="none" stroke="var(--primary)" stroke-width="2.5" stroke-linejoin="round" points="${xy.map((p) => p.join(',')).join(' ')}" />
      ${xy.map((p) => `<circle cx="${p[0]}" cy="${p[1]}" r="3" fill="var(--primary)" />`).join('')}
    </svg>
    <div style="font-size:0.78rem; color:var(--muted); display:flex; justify-content:space-between;">
      <span>${esc(fmtFecha(pts[0][0]))} · ${vals[0]} kg</span>
      <b style="color:${delta >= 0 ? 'var(--primary-dark)' : 'var(--danger)'};">${delta >= 0 ? '+' : ''}${delta} kg</b>
      <span>${esc(fmtFecha(pts[pts.length - 1][0]))} · ${vals[vals.length - 1]} kg</span>
    </div>`;
}
$('progressExercise').addEventListener('change', renderProgress);

window.delGymLog = (idx) => { gymLogs.splice(idx, 1); saveGym(); renderGymLogs(); };
window.clearGymLogs = () => { gymLogs = []; saveGym(); renderGymLogs(); showToast('Historial limpiado'); };

window.calcMacros = () => {
  const kg = Number($('calcWeight').value) || 75;
  const g = $('calcGoal').value;
  const kcal = Math.round(kg * (g === 'def' ? 27 : g === 'vol' ? 36 : 31));
  const prot = Math.round(kg * (g === 'def' ? 2.1 : 1.9));
  const fat = Math.round(kg * 0.85);
  const carb = Math.max(50, Math.round((kcal - prot * 4 - fat * 9) / 4));
  $('calcResult').innerHTML = `Objetivo diario estimado: <b>${kcal} kcal</b> · 🥩 ${prot}g Prot · 🍚 ${carb}g Carb · 🥑 ${fat}g Grasa`;
};

// =========================================================================
// ARRANQUE INICIAL
// =========================================================================
async function cargarRecetas() {
  try {
    const resp = await fetch('./recetas.json');
    if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
    RECETAS = await resp.json();
  } catch (err) {
    RECETAS = [];
    showToast('No se pudieron cargar las recetas');
  }
  renderRecipes();
}

updateCartBadges();
renderWeeklyPlan();
renderRoutinesUI();
renderGymLogs();
calcMacros();
cargarRecetas();
cargarOfertas();