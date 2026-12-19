// Visor 3D de la torre para la vista de gerencia (/terreno/gerencia).
//
// Torre en alambre isométrico, un volumen por piso, coloreado con /terreno/gerencia/resumen:
// terminado (verde), en ejecución (cian), atrasado o afectado por el imprevisto (naranjo, con pulso),
// pendiente (solo líneas tenues). La escena se arma una vez; cada actualización cambia colores con una
// transición corta (sin parpadeo). Rotación lenta automática y arrastre para girar; con
// prefers-reduced-motion no hay rotación automática, pulso ni destello.
//
// Naranjo = atrasado frente al plan base o con un imprevisto sin resolver (`imprevisto_abierto`: propuesta
// abierta o lote en riesgo). Al aprobar una reprogramación que recupera el atraso, el piso vuelve a su color
// (con un destello) y queda rotulado «reprogramado».
//
// Three.js va vendorizado (static/vendor/three, r180): la demo funciona sin internet. Si no hay WebGL,
// crear() devuelve null y gerencia.html deja el SVG isométrico estático.
import * as THREE from "./vendor/three/three.module.min.js";

const A = 14, B = 9, H = 2.6, LOSA = 0.32;      // planta (x, z), altura de piso y separación entre losas
const RADIO = Math.hypot(A, B) / 2;
const ROTACION = 0.11;                            // rad/s: una vuelta en ~1 minuto
const TAU = 0.16;                                 // s: constante de la transición de color (~0,6 s)
const ROTULO_PX = 132, MARGEN_PX = 18;

const C = {verde: 0x4ADE80, cian: 0x43C6DB, naranjo: 0xFF6B1A, tenue: 0x5b656c, blanco: 0xffffff, grilla: 0x1c2226};
// Estado visual: color de líneas, opacidad de líneas, de la fachada (montantes) y del relleno.
const ESTILO = {
  terminado: {color: C.verde, linea: 0.95, fachada: 0.38, relleno: 0.10},
  en_curso: {color: C.cian, linea: 0.95, fachada: 0.34, relleno: 0.05},
  alerta: {color: C.naranjo, linea: 1.0, fachada: 0.45, relleno: 0.15},
  pendiente: {color: C.tenue, linea: 0.42, fachada: 0.14, relleno: 0.0},
};
const BLANCO = new THREE.Color(C.blanco);
const ESTADO_TEXTO = {
  terminado: "Terminado", en_curso: "En ejecución", pendiente: "Pendiente",
  atrasado: "Atrasado", afectado: "Afectado por el imprevisto", reprogramado: "Reprogramado",
};

const abierto = p => (p.imprevisto_abierto ?? p.afectado) === true;
const reprogramado = p => p.afectado && !abierto(p) && !(p.atraso_dias > 0);

export function claveVisual(p) {
  if (abierto(p) || p.estado === "atrasado") return "alerta";
  return ESTILO[p.estado] ? p.estado : "pendiente";
}

function webglDisponible() {
  try {
    const c = document.createElement("canvas");
    return !!(window.WebGLRenderingContext && (c.getContext("webgl2") || c.getContext("webgl")));
  } catch (e) {
    return false;
  }
}

function escapar(t) {
  return String(t ?? "").replace(/[&<>"']/g, c => ({"&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;"}[c]));
}

// Montantes de fachada: líneas verticales cada ~2,3 m en las cuatro caras.
function geometriaFachada(alto) {
  const pts = [];
  const y0 = -alto / 2, y1 = alto / 2;
  const vertical = (x, z) => pts.push(x, y0, z, x, y1, z);
  for (const [largo, eje] of [[A, "x"], [B, "z"]]) {
    const n = Math.round(largo / 2.3);
    for (let i = 1; i < n; i++) {
      const t = -largo / 2 + (largo * i) / n;
      if (eje === "x") { vertical(t, -B / 2); vertical(t, B / 2); }
      else { vertical(-A / 2, t); vertical(A / 2, t); }
    }
  }
  // Antepecho: una línea horizontal a un tercio de la altura del piso
  const yv = y0 + alto * 0.32, a = A / 2, b = B / 2;
  pts.push(-a, yv, b, a, yv, b, a, yv, b, a, yv, -b, a, yv, -b, -a, yv, -b, -a, yv, -b, -a, yv, b);
  const g = new THREE.BufferGeometry();
  g.setAttribute("position", new THREE.Float32BufferAttribute(pts, 3));
  return g;
}

export function crear(contenedor, ayuda = {}) {
  if (!webglDisponible()) return null;
  let renderer;
  try {
    renderer = new THREE.WebGLRenderer({antialias: true, alpha: true, powerPreference: "low-power"});
  } catch (e) {
    return null;
  }
  const rotular = ayuda.rotular || escapar;
  const fecha = ayuda.fecha || ((iso, anio = true) => (iso || "").slice(anio ? 0 : 5, 10));
  const dias = ayuda.dias || (d => `${Math.abs(d)} días`);
  const num = ayuda.num || (n => String(n));

  const movimiento = window.matchMedia("(prefers-reduced-motion: reduce)");
  let quieto = movimiento.matches;
  movimiento.addEventListener?.("change", e => { quieto = e.matches; });

  contenedor.innerHTML = "";
  contenedor.classList.add("tres");
  renderer.setPixelRatio(Math.min(window.devicePixelRatio || 1, 2));
  renderer.setClearColor(0x000000, 0);
  const canvas = renderer.domElement;
  canvas.setAttribute("role", "img");
  contenedor.appendChild(canvas);
  const capaRotulos = document.createElement("div");
  capaRotulos.className = "rotulos";
  contenedor.appendChild(capaRotulos);
  const ficha = document.createElement("div");
  ficha.className = "ficha";
  ficha.hidden = true;
  contenedor.appendChild(ficha);
  const ayudaTexto = document.createElement("div");
  ayudaTexto.className = "ayuda-giro";
  ayudaTexto.textContent = "Arrastra para girar · pasa el mouse por un piso";
  contenedor.appendChild(ayudaTexto);

  const escena = new THREE.Scene();
  const camara = new THREE.OrthographicCamera(-1, 1, 1, -1, 0.1, 2000);
  const giro = new THREE.Group();               // todo lo que rota con el arrastre
  giro.rotation.y = -0.42;
  escena.add(giro);

  // Terreno: grilla tenue y el contorno de la planta en segmentos
  const grilla = new THREE.GridHelper(44, 22, C.grilla, C.grilla);
  grilla.material.transparent = true;
  grilla.material.opacity = 0.55;
  giro.add(grilla);
  const contorno = new THREE.LineLoop(
    new THREE.BufferGeometry().setFromPoints([[-1, -1], [1, -1], [1, 1], [-1, 1]]
      .map(([x, z]) => new THREE.Vector3(x * (A / 2 + 1.6), 0.02, z * (B / 2 + 1.6)))),
    new THREE.LineDashedMaterial({color: C.cian, transparent: true, opacity: 0.35, dashSize: 0.6, gapSize: 0.5}));
  contorno.computeLineDistances();
  giro.add(contorno);

  let pisos = [];          // {datos, grupo, relleno, lineas, fachada, avance, actual, meta, destello, rotulo}
  let firma = "";
  let alto = 0, cubierta = null;
  let ahora = performance.now(), tiempo = 0;
  let arrastre = null, ultimaInteraccion = -1e9, velocidad = 0, encima = null;
  let ejeX = 0, escala = 1, anchoPx = 0, altoPx = 0;

  const geomCaja = new THREE.BoxGeometry(A, H - LOSA, B);
  const geomBordes = new THREE.EdgesGeometry(geomCaja);
  const geomFachada = geometriaFachada(H - LOSA);
  const geomAvance = new THREE.BoxGeometry(A, H - LOSA, B).translate(A / 2, 0, 0);  // crece desde x = -A/2

  function vaciar() {
    for (const p of pisos) {
      giro.remove(p.grupo);
      p.relleno.material.dispose(); p.lineas.material.dispose(); p.fachada.material.dispose(); p.avance.material.dispose();
      p.rotulo.remove();
    }
    if (cubierta) { giro.remove(cubierta); cubierta.material.dispose(); cubierta = null; }
    pisos = [];
  }

  function construir(lista) {
    vaciar();
    lista.forEach((datos, k) => {
      const grupo = new THREE.Group();
      grupo.position.y = k * H + (H - LOSA) / 2;
      const est = ESTILO[claveVisual(datos)];
      const relleno = new THREE.Mesh(geomCaja, new THREE.MeshBasicMaterial(
        {color: est.color, transparent: true, opacity: est.relleno, depthWrite: false}));
      const lineas = new THREE.LineSegments(geomBordes, new THREE.LineBasicMaterial(
        {color: est.color, transparent: true, opacity: est.linea}));
      const fachada = new THREE.LineSegments(geomFachada, new THREE.LineBasicMaterial(
        {color: est.color, transparent: true, opacity: est.fachada}));
      const avance = new THREE.Mesh(geomAvance, new THREE.MeshBasicMaterial(
        {color: C.cian, transparent: true, opacity: 0.24, depthWrite: false}));
      avance.position.x = -A / 2;
      avance.scale.set(0.0001, 1.002, 1.002);
      relleno.userData.indice = k;
      grupo.add(relleno, avance, fachada, lineas);
      giro.add(grupo);
      const rotulo = document.createElement("div");
      rotulo.className = "rotulo";
      capaRotulos.appendChild(rotulo);
      pisos.push({datos, grupo, relleno, lineas, fachada, avance, rotulo, destello: 0,
                  actual: {color: new THREE.Color(est.color), linea: est.linea, fachada: est.fachada,
                           relleno: est.relleno, avance: 0},
                  meta: null, clave: null});
    });
    alto = lista.length * H;
    // Sala de máquinas en la cubierta, en líneas tenues
    cubierta = new THREE.LineSegments(new THREE.EdgesGeometry(new THREE.BoxGeometry(A * 0.34, 1.6, B * 0.42)),
      new THREE.LineBasicMaterial({color: C.tenue, transparent: true, opacity: 0.45}));
    cubierta.position.set(A * 0.12, alto + 0.8 - LOSA, -B * 0.08);
    giro.add(cubierta);
    canvas.setAttribute("aria-label", `Torre de ${lista.length} pisos en 3D`);
    ajustar();
  }

  function claveCambio(p) {
    return `${claveVisual(p)}|${p.atraso_dias}|${abierto(p)}|${p.afectado}`;
  }

  function actualizar(lista) {
    if (!Array.isArray(lista) || !lista.length) return;
    const nueva = lista.map(p => p.piso).join(",");
    const primera = nueva !== firma;
    if (primera) { firma = nueva; construir(lista); }
    lista.forEach((datos, k) => {
      const p = pisos[k];
      const clave = claveCambio(datos);
      if (!primera && p.clave !== null && clave !== p.clave && !quieto) p.destello = 1;
      p.clave = clave;
      p.datos = datos;
      const est = ESTILO[claveVisual(datos)];
      p.meta = {color: new THREE.Color(est.color), linea: est.linea, fachada: est.fachada, relleno: est.relleno,
                avance: datos.estado === "en_curso" && claveVisual(datos) !== "alerta" ? Math.max(0, Math.min(1, datos.avance_pct / 100)) : 0};
      if (primera || quieto) {
        p.actual = {color: p.meta.color.clone(), linea: p.meta.linea, fachada: p.meta.fachada,
                    relleno: p.meta.relleno, avance: p.meta.avance};
      }
      rotulo(p);
    });
    if (encima !== null) mostrarFicha(encima);
  }

  function rotulo(p) {
    const d = p.datos, clave = claveVisual(d);
    const extra = d.atraso_dias > 0 ? `+${num(d.atraso_dias)} d`
      : abierto(d) ? "imprevisto"
      : reprogramado(d) ? "reprogramado"
      : d.estado === "en_curso" ? `${num(d.avance_pct)} %`
      : d.estado === "terminado" ? "listo" : "";
    p.rotulo.dataset.clave = clave;
    p.rotulo.dataset.reprogramado = reprogramado(d) ? "1" : "";
    p.rotulo.innerHTML = `<b>P${d.piso}</b>${extra ? `<span>${escapar(extra)}</span>` : ""}`;
  }

  // Cámara ortográfica isométrica que encuadra la torre en cualquier ángulo de giro.
  function ajustar() {
    const r = contenedor.getBoundingClientRect();
    anchoPx = Math.max(1, Math.round(r.width));
    altoPx = Math.max(1, Math.round(r.height));
    renderer.setSize(anchoPx, altoPx, false);
    canvas.style.width = "100%";
    canvas.style.height = "100%";
    const yc = alto / 2;
    camara.position.set(100, 100 * 0.82 + yc, 100);
    camara.lookAt(0, yc, 0);
    camara.updateMatrixWorld();
    let x0 = Infinity, x1 = -Infinity, y0 = Infinity, y1 = -Infinity;
    const v = new THREE.Vector3();
    for (let a = 0; a < Math.PI * 2; a += Math.PI / 24) {
      for (const y of [0, alto + 1.6]) {
        v.set(RADIO * Math.cos(a), y, RADIO * Math.sin(a)).applyMatrix4(camara.matrixWorldInverse);
        x0 = Math.min(x0, v.x); x1 = Math.max(x1, v.x); y0 = Math.min(y0, v.y); y1 = Math.max(y1, v.y);
      }
    }
    const util = Math.max(80, anchoPx - ROTULO_PX - 2 * MARGEN_PX);
    escala = Math.max((x1 - x0) / util, (y1 - y0) / Math.max(80, altoPx - 2 * MARGEN_PX));
    const cx = (x0 + x1) / 2, cy = (y0 + y1) / 2;
    camara.left = cx - (anchoPx - ROTULO_PX) * escala / 2;
    camara.right = camara.left + anchoPx * escala;
    camara.bottom = cy - altoPx * escala / 2;
    camara.top = camara.bottom + altoPx * escala;
    camara.updateProjectionMatrix();
    // El eje de la torre se proyecta en la misma columna con cualquier giro: los rótulos no se mueven.
    ejeX = (0 - camara.left) / escala;
    for (const p of pisos) {
      v.set(0, p.grupo.position.y, 0).project(camara);
      p.rotulo.style.transform =
        `translate(${(ejeX + RADIO / escala + 14).toFixed(1)}px, ${((1 - v.y) / 2 * altoPx).toFixed(1)}px) translateY(-50%)`;
    }
  }
  const observador = new ResizeObserver(ajustar);
  observador.observe(contenedor);

  // ---------------------------------------------------------------- ficha al pasar el mouse
  const rayo = new THREE.Raycaster();
  const puntero = new THREE.Vector2();
  function pisoBajo(ev) {
    const r = canvas.getBoundingClientRect();
    puntero.set(((ev.clientX - r.left) / r.width) * 2 - 1, -((ev.clientY - r.top) / r.height) * 2 + 1);
    rayo.setFromCamera(puntero, camara);
    const toque = rayo.intersectObjects(pisos.map(p => p.relleno), false)[0];
    return toque ? toque.object.userData.indice : null;
  }

  function mostrarFicha(k, ev) {
    const d = pisos[k].datos, clave = claveVisual(d);
    const estado = d.atraso_dias > 0 ? "atrasado" : abierto(d) ? "afectado" : reprogramado(d) ? "reprogramado" : d.estado;
    const desvio = d.atraso_dias > 0 ? `<b class="mal">+${dias(d.atraso_dias)}</b>`
      : d.atraso_dias < 0 ? `<b class="bien">${dias(d.atraso_dias)} antes</b>` : `<b>Sin desvío</b>`;
    const actividad = d.actividad
      ? `<div class="act"><span>${d.avance_pct > 0 ? "En curso" : "Próxima partida"}</span>${rotular(d.actividad)}</div>` : "";
    ficha.dataset.clave = clave;
    ficha.innerHTML = `
      <div class="cab"><b>Piso ${d.piso}</b><em>${ESTADO_TEXTO[estado] || escapar(estado)}</em></div>
      ${actividad}
      <div class="fila"><span>Avance</span><b>${num(d.avance_pct)} %</b></div>
      <div class="barra"><i style="width:${Math.min(100, d.avance_pct)}%"></i></div>
      <div class="fila"><span>Plan base</span><b>${tramo(d.inicio_base, d.fin_base)}</b></div>
      <div class="fila"><span>Vigente</span><b>${tramo(d.inicio, d.fin)}</b></div>
      <div class="fila"><span>Desvío</span>${desvio}</div>
      ${d.en_riesgo ? '<div class="riesgo">Tiene un lote de material en riesgo</div>' : ""}`;
    ficha.hidden = false;
    if (ev) {
      const r = contenedor.getBoundingClientRect();
      const x = ev.clientX - r.left, y = ev.clientY - r.top;
      const w = ficha.offsetWidth, h = ficha.offsetHeight;
      const fx = x + 18 + w > r.width ? x - w - 18 : x + 18;
      ficha.style.transform = `translate(${Math.max(4, fx)}px, ${Math.max(4, Math.min(r.height - h - 4, y - h / 2))}px)`;
    }
  }

  // «3 sep → 24 oct 2027»: el año una sola vez si es el mismo.
  function tramo(a, b) {
    const mismo = String(a).slice(0, 4) === String(b).slice(0, 4);
    return `${fecha(a, !mismo)} → ${fecha(b)}`;
  }

  function ocultarFicha() {
    encima = null;
    ficha.hidden = true;
    canvas.style.cursor = "grab";
  }

  canvas.style.touchAction = "pan-y";
  canvas.style.cursor = "grab";
  canvas.addEventListener("pointerdown", ev => {
    if (ev.button !== 0) return;
    arrastre = {x: ev.clientX, rot: giro.rotation.y};
    canvas.setPointerCapture(ev.pointerId);
    canvas.style.cursor = "grabbing";
    ayudaTexto.classList.add("oculta");
    ultimaInteraccion = ahora;
    ficha.hidden = true;
    encima = null;
  });
  canvas.addEventListener("pointermove", ev => {
    if (arrastre) {
      giro.rotation.y = arrastre.rot + (ev.clientX - arrastre.x) * 0.009;
      velocidad = 0;
      ultimaInteraccion = ahora;
      return;
    }
    if (ev.pointerType === "touch") return;
    const k = pisoBajo(ev);
    if (k === null) { if (encima !== null) ocultarFicha(); return; }
    encima = k;
    canvas.style.cursor = "pointer";
    mostrarFicha(k, ev);
  });
  const soltar = ev => {
    if (!arrastre) return;
    arrastre = null;
    if (canvas.hasPointerCapture(ev.pointerId)) canvas.releasePointerCapture(ev.pointerId);
    canvas.style.cursor = "grab";
    ultimaInteraccion = ahora;
  };
  canvas.addEventListener("pointerup", soltar);
  canvas.addEventListener("pointercancel", soltar);
  canvas.addEventListener("pointerleave", () => { if (!arrastre) ocultarFicha(); });

  // ---------------------------------------------------------------- animación
  function cuadro(t) {
    const dt = Math.min(0.1, (t - ahora) / 1000);
    ahora = t;
    tiempo += dt;
    // Rotación lenta: se detiene con el mouse sobre un piso y vuelve 2,5 s después de arrastrar.
    const objetivo = quieto || arrastre || encima !== null || ahora - ultimaInteraccion < 2500 ? 0 : ROTACION;
    velocidad += (objetivo - velocidad) * Math.min(1, dt * 2);
    giro.rotation.y += velocidad * dt;

    const k = quieto ? 1 : 1 - Math.exp(-dt / TAU);
    const pulso = quieto ? 0 : 0.5 + 0.5 * Math.sin(tiempo * 2.6);
    for (let i = 0; i < pisos.length; i++) {
      const p = pisos[i], a = p.actual, m = p.meta;
      if (!m) continue;
      a.color.lerp(m.color, k);
      a.linea += (m.linea - a.linea) * k;
      a.fachada += (m.fachada - a.fachada) * k;
      a.relleno += (m.relleno - a.relleno) * k;
      a.avance += (m.avance - a.avance) * k;
      p.destello = Math.max(0, p.destello - dt / 1.4);
      const alerta = claveVisual(p.datos) === "alerta";
      const realce = (i === encima ? 0.1 : 0) + (alerta ? 0.09 * pulso : 0) + 0.25 * p.destello;
      const brillo = (i === encima ? 0.22 : 0) + 0.55 * p.destello;
      p.lineas.material.color.copy(a.color).lerp(BLANCO, brillo);
      p.lineas.material.opacity = Math.min(1, a.linea * (alerta ? 0.78 + 0.22 * pulso : 1) + (i === encima ? 0.2 : 0));
      p.fachada.material.color.copy(a.color);
      p.fachada.material.opacity = Math.min(1, a.fachada + (i === encima ? 0.15 : 0));
      p.relleno.material.color.copy(a.color);
      p.relleno.material.opacity = Math.min(0.6, a.relleno + realce);
      p.avance.visible = a.avance > 0.004;
      p.avance.scale.x = Math.max(0.0001, a.avance);
    }
    renderer.render(escena, camara);
    marco = requestAnimationFrame(cuadro);
  }
  let marco = requestAnimationFrame(cuadro);

  return {
    actualizar,
    destruir() {
      cancelAnimationFrame(marco);
      observador.disconnect();
      vaciar();
      renderer.dispose();
      contenedor.classList.remove("tres");
      contenedor.innerHTML = "";
    },
  };
}

window.Visor3D = {crear, claveVisual};
window.dispatchEvent(new Event("visor3d"));
