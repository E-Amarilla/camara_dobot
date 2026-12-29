"use strict";
/* Hoja "Robot": manejo del DOBOT CR10A y descarte automático. Usa las utilidades de app.js. */

const R = { estado: null, auto: null, error: null, ocupado: false, remoto: false, visto: null, motivoOculto: null, pintar: null };
const RES = { retirado: ["Retirado", "ok"], fallido: ["Falló", "bad"], no_retirado: ["No retirado", "bad"] };
const robotApi = (ruta, json, method = "POST") => api(`/api/robot/${ruta}`, json === undefined && method === "GET" ? {} : { method, json: json ?? {}, headers: { "X-Dobot": "1", "Content-Type": "application/json" } });
const robotLeer = (ruta) => robotApi(ruta, undefined, "GET");

async function robotParar() {
  try { await robotApi("parar"); toast("Orden de parada enviada", "ok"); }
  catch (e) { toast(`NO SE PUDO PARAR: use la parada de emergencia. ${e.message}`, "bad"); }
  robotAuto();
}
const autoVivo = () => !!(R.auto && (R.auto.activo || R.auto.en_curso !== null));

// ---------- vigilancia desde cualquier pantalla ----------
async function robotAuto() {
  let a;
  try { a = await robotLeer("auto"); }
  catch (e) { if (/solo se maneja/.test(e.message)) { R.remoto = true; R.error = e.message; } return; }
  const nuevos = R.visto === null ? [] : a.historial.filter((h) => h.id > R.visto);
  R.visto = a.historial.length ? a.historial[0].id : 0;
  for (const h of nuevos.reverse()) if (h.resultado !== "retirado") toast(`Producto #${h.producto} ${h.resultado === "fallido" ? "NO RETIRADO, falló el brazo" : "NO RETIRADO"}: ${h.detalle}`, "bad robot");
  const mb = a.banda.error || (a.banda.motivo !== "se pulsó PARAR" && a.banda.motivo) || null;
  if (mb && mb !== R.avisoBanda) toast(`BANDA: ${mb}`, "bad robot");
  R.avisoBanda = mb;
  if (a.activo) R.motivoOculto = null;
  R.auto = a;
  pintarFlotante();
  if (R.pintar) R.pintar();
}
function pintarFlotante() {
  const a = R.auto, f = $("#auto-flot");
  const mal = !autoVivo() && a.motivo && a.motivo !== R.motivoOculto;
  f.hidden = !!R.pintar || (!autoVivo() && !mal);   // la hoja Robot ya muestra todo esto
  f.classList.toggle("mal", !!mal);
  $(".parar", f).hidden = !!mal;
  $(".cerrar", f).hidden = !mal;
  const p = a.pendientes[0];
  $("span", f).textContent = mal ? `Descarte automático APAGADO: ${a.motivo}`
    : a.en_curso !== null ? `Retirando el producto #${a.en_curso}`
    : a.espera !== null ? `Producto #${a.espera}: esperando al brazo`
    : p ? `Producto #${p.producto}: banda y brazo en ${num(p.faltan_s)} s` : "Descarte automático encendido";
}
document.addEventListener("DOMContentLoaded", () => {
  const f = document.createElement("div");
  f.id = "auto-flot"; f.hidden = true; f.setAttribute("role", "status");
  f.innerHTML = `<button class="parar">PARAR (Esc)</button><span></span><button class="cerrar small">Entendido</button>`;
  document.body.append(f);
  $(".parar", f).onclick = robotParar;
  $(".cerrar", f).onclick = () => { R.motivoOculto = R.auto.motivo; pintarFlotante(); };
  addEventListener("keydown", (e) => { if (e.key === "Escape" && !R.remoto && (autoVivo() || R.pintar)) robotParar(); });
  (async function ciclo() { await robotAuto(); if (!R.remoto) setTimeout(ciclo, 700); })();
});

// ---------- banda (salida 2: 1 en marcha, 0 frenada) ----------
const seg = (x) => String(x).replace(".", ",");
const textoAncho = (aj) => `Ancho de la pinza: ${aj.ancho_pinza ? `${num(aj.ancho_pinza)} mm.` : "sin guardar."}${aj.ancho_max === null ? "" : ` Con estas posiciones cabe una pinza de hasta ${num(aj.ancho_max)} mm.`}`;
function pintarBanda(b) {
  const [t, k] = b.error ? ["Sin confirmar", "bad"] : b.frenada_por !== null ? ["Frenada por defecto", "warn"] : b.salida === 1 ? ["En marcha", "ok"] : b.salida === 0 ? ["Frenada", "neutral"] : ["Sin usar", "neutral"];
  $("#b-pill").innerHTML = `<span class="pill ${k}">${t}</span>`;
  const x = $("#b-boton");
  x.textContent = b.encendida ? "Apagar banda" : "Encender banda";
  x.className = `big ${b.encendida ? "stop" : "go"}`;
  $("#b-info").textContent = b.frenada_por !== null ? `Arranca cuando el brazo suba con el producto #${b.frenada_por}` : b.pendientes ? "Defecto detectado: se va a frenar" : "";
  const avisos = [b.error && `Atención: ${b.error}`, b.motivo && `La banda quedó apagada: ${b.motivo}`, b.espera_larga && "La banda sigue frenada y el brazo todavía no tomó el producto. Si no va a ir, pulse Apagar y Encender banda"].filter(Boolean);
  $("#b-error").hidden = !avisos.length;
  $("#b-error").textContent = avisos.join(". ");
  const p = $("#b-param");
  if (p) p.textContent = `Con el descarte automático encendido, frena ${seg(b.frenar_s)} s después de la última imagen con el producto defectuoso entero, y en ese momento sale el brazo. Vuelve a arrancar cuando el brazo sube con el producto.`;
}
async function botonBanda(ev) {
  const x = ev.currentTarget;
  x.disabled = true;
  try { await robotApi(R.auto.banda.encendida ? "banda/apagar" : "banda/encender"); }
  catch (e) { toast(e.message, "bad"); }
  x.disabled = false;
  robotAuto();
}

// ---------- hoja 6: configuración ----------
async function viewRobotConfig(v) {
  const o = await robotLeer("opciones");
  let aj = o.ajustes;
  R.auto = await robotLeer("auto");
  const a = R.auto, b = a.banda;
  v.innerHTML = `
  <div class="view-head"><div><h1>Banda</h1><p>Tiempo de la banda, velocidad del brazo y datos de la pinza. Las posiciones se graban en la hoja Robot.</p></div></div>
  <button id="r-parar">PARAR (Esc)</button>
  <div class="split">
    <div class="stack">
      <div class="panel" id="r-banda"><div class="panel-head"><h2>Banda</h2><span id="b-pill"></span></div>
        <p class="muted">Salida 2 del robot: en 1 la banda anda, en 0 está frenada.</p>
        <div class="row"><button id="b-boton" class="big"></button><span id="b-info" class="muted"></span></div>
        <div id="b-error" class="note bad" style="margin-top:10px" hidden></div><hr>
        <div class="row" style="margin-top:10px"><label class="f">Frenar a los (segundos desde la última imagen con el producto entero)<input id="c-frenar" type="number" min="0" max="${b.tiempo_max_s}" step="0.1" value="${b.frenar_s}"></label>
          <button id="c-guardar-banda" class="primary">Guardar</button></div>
        <p class="faint">Cuenta desde el último cuadro en que el producto con defecto se ve entero, justo antes de empezar a salir de la imagen.</p>
        <p class="faint">Solo actúa con la banda encendida desde aquí y el descarte automático encendido. Vuelve a arrancar sola cuando el brazo sube con el producto, antes de descartarlo.</p>
        <p class="faint">El brazo sale en cuanto la banda se frena. Si todavía está descartando otro producto, la banda lo espera frenada.</p></div>
    </div>
    <div class="stack">
      <div class="panel"><h2>Brazo</h2>
        <div class="row"><label class="f">Velocidad del brazo<select id="a-vel">${o.velocidades.map((x) => `<option value="${x}"${x === a.velocidad ? " selected" : ""}>${x} mm/s</option>`).join("")}</select></label>
          <button id="a-guardar" class="primary">Guardar</button></div>
        <p class="faint">Se puede cambiar en marcha. El brazo no tiene tiempo propio: sale cuando se frena la banda.</p></div>
      <div class="panel"><h2>Pinza y colisión</h2>
        <div class="row"><label class="f">Peso de la pinza (kg)<input id="r-peso" type="number" min="0" max="${aj.peso_max}" step="0.05" value="${aj.peso_kg}"></label>
          <label class="f">Sensibilidad de colisión<select id="r-sens"><option value="">No cambiar (la del robot)</option>${aj.sensibilidades.map((n) => `<option value="${n}"${n === aj.sensibilidad ? " selected" : ""}>${n}${n === 1 ? " (menos sensible)" : n === 5 ? " (más sensible)" : ""}</option>`).join("")}</select></label>
          <button id="r-guardar-ajustes">Guardar</button></div>
        <p id="r-ajustes-t" class="muted"></p>
        <p class="faint">Ponga el peso real: si es incorrecto, el robot puede detectar choques falsos o tardar en notar uno de verdad. El peso se aplica al habilitar.</p><hr>
        <div class="row"><label class="f">Ancho de la pinza abierta, a lo ancho de la banda (mm)<input id="r-ancho" type="number" min="1" max="500" step="1" value="${aj.ancho_pinza ?? ""}"></label>
          <button id="r-guardar-ancho">Guardar</button></div>
        <p id="r-ancho-t" class="muted"></p>
        <p class="faint">Es una medida de seguridad: sirve para comprobar que la pinza cabe entre los bordes antes de bajar. No cambia cuánto se abre la pinza, que solo tiene abierto y cerrado.</p></div>
    </div>
  </div>`;
  function pintar() {
    pintarBanda(R.auto.banda);
    $("#r-guardar-ajustes").disabled = $("#r-guardar-ancho").disabled = R.auto.activo;
    $("#r-ancho-t").textContent = textoAncho(aj);
    $("#r-ajustes-t").textContent = `Guardado: ${num(aj.peso_kg, 2)} kg, sensibilidad ${aj.sensibilidad ?? "del robot"}.${aj.peso_pendiente ? " EL PESO AÚN NO SE HA APLICADO: pulse Deshabilitar y luego Habilitar." : ""}${R.auto.activo ? " Para cambiarlo, apague antes el descarte automático." : ""}`;
  }
  // un campo vacío no debe guardarse como 0
  const valor = (id, texto) => { const x = $(id).value.trim(); if (x === "") toast(texto, "bad"); return x === "" ? null : Number(x); };
  async function ajustar(ruta, cuerpo, texto) {
    try { aj = await robotApi(ruta, cuerpo); toast(texto, "ok"); } catch (e) { toast(e.message, "bad"); }
    if (R.pintar === pintar) pintar();
  }
  $("#r-parar").onclick = robotParar;
  $("#b-boton").onclick = botonBanda;
  $("#c-guardar-banda").onclick = (ev) => {
    const f = valor("#c-frenar", "Indique a los cuántos segundos frenar");
    if (f !== null) act(ev.target, () => robotApi("banda", { frenar_s: f }, "PUT"), "Tiempo de la banda guardado").then(robotAuto);
  };
  $("#a-guardar").onclick = (ev) => {
    act(ev.target, () => robotApi("auto", { velocidad: +$("#a-vel").value }, "PUT"), "Velocidad guardada").then(robotAuto);
  };
  $("#r-guardar-ajustes").onclick = () => {
    const peso = valor("#r-peso", "Indique el peso de la pinza en kg"), sens = $("#r-sens").value;
    if (peso !== null) ajustar("ajustes", { peso_kg: peso, sensibilidad: sens === "" ? null : +sens }, "Ajustes guardados");
  };
  $("#r-guardar-ancho").onclick = () => { const x = valor("#r-ancho", "Indique el ancho en mm"); if (x !== null) ajustar("pinza", { ancho: x }, "Ancho de la pinza guardado"); };
  R.pintar = pintar;
  onLeave(() => { if (R.pintar === pintar) R.pintar = null; pintarFlotante(); });
  pintar();
  pintarFlotante();
}

// ---------- hoja 5 ----------
async function viewRobot(v) {
  const o = await robotLeer("opciones");
  let aj = o.ajustes;   // guardados en este equipo: se ven aunque no haya conexión con el robot
  R.auto = await robotLeer("auto");
  let vel = null; try { vel = +localStorage.getItem("velocidad"); } catch (_) { /* */ }
  if (!o.velocidades.includes(vel)) vel = 100;
  const opciones = (sel) => o.velocidades.map((x) => `<option value="${x}"${x === sel ? " selected" : ""}>${x} mm/s</option>`).join("");
  v.innerHTML = `
  <div class="view-head"><div><h1>Robot</h1><p>Descarte automático de los productos con defecto y manejo del DOBOT CR10A.</p></div></div>
  <button id="r-parar">PARAR (Esc)</button>
  <div id="r-alarma" class="note bad" role="alert" hidden><b id="r-alarma-t"></b>
    <p>El robot no se moverá hasta que la desactive. Compruebe antes que no haya nadie ni nada atrapado.</p><button id="r-desactivar">Desactivar alarma</button></div>
  <div class="split">
    <div class="stack">
      <div class="panel" id="r-auto"><div class="panel-head"><h2>Descarte automático</h2><span id="a-pill"></span></div>
        <p class="muted">Con la inspección en vivo en marcha, cuando un producto con DEFECTO empieza a salir de la imagen se frena la banda y, en ese momento, el brazo sale y hace «Tomar y descartar».</p>
        <p class="faint"><span id="a-guardado"></span> <a href="#/robot-config">Cambiar</a></p>
        <div class="row"><button id="a-boton" class="big"></button><span id="a-info" class="muted"></span></div>
        <div id="a-motivo" class="note bad" style="margin-top:10px" hidden></div></div>
      <div class="panel"><h2>Últimos descartes</h2><div id="a-hist"></div></div>
      <div class="panel"><h2>Posiciones</h2>
<pre class="robot-dibujo">      2                      5
    ┌───┐                  ┌───┐
  1 │   │ 3      7       4 │   │ 6
    │   └────producto──────┘   │</pre>
        <p class="muted">La 8 es el sitio donde se deja el producto, fuera del dibujo. Grabe del 1 al 6 en línea recta, cruzando la banda, siempre con el mismo punto de la pinza.</p>
        <div class="robot-puntos">${o.nombres.map((n, i) => `<button data-punto="${i}">Grabar ${i + 1}. ${esc(n)}</button><span></span>`).join("")}</div><hr>
        <div class="row"><span id="r-ancho-t" class="muted"></span><span class="spacer"></span><button id="r-borrar" class="danger">Borrar todas las posiciones</button></div></div>
    </div>
    <div class="stack">
      <div class="panel"><h2>Estado</h2><div id="r-estado">Conectando...</div>
        <div class="row" style="margin-top:10px"><button id="r-habilitar" class="go">Habilitar</button><button id="r-deshabilitar">Deshabilitar</button><button id="r-cabezal">Posicionar cabezal (180°)</button></div>
        <p id="r-cabezal-t" class="muted"></p></div>
      <div class="panel" id="r-banda"><div class="panel-head"><h2>Banda</h2><span id="b-pill"></span></div>
        <div class="row"><button id="b-boton" class="big"></button><span id="b-info" class="muted"></span></div>
        <div id="b-error" class="note bad" style="margin-top:10px" hidden></div>
        <p class="faint"><span id="b-param"></span> <a href="#/robot-config">Cambiar</a></p></div>
      <div class="panel"><h2>Producto</h2>
        <div class="row"><button id="r-ciclo" class="primary big">Tomar y descartar</button><label class="f">Velocidad<select id="r-vel">${opciones(vel)}</select></label></div>
        <div class="row" style="margin-top:10px"><button id="r-buscar">Buscar</button><button id="r-descartar">Descartar</button><button id="r-espera">Ir encima (espera)</button><button id="r-retirar">Retirar (subir)</button></div>
        <div class="row" style="margin-top:10px"><button id="r-abrir">Abrir pinza</button><button id="r-cerrar">Cerrar pinza</button><span id="r-pinza" class="muted"></span></div>
        <p id="r-problema"></p><p id="r-tiempo" class="muted"></p></div>
      <div class="panel"><h2>Mover la pinza</h2>
        <div class="row" id="r-pasos">${[["0.1", "0,1 mm"], ["1", "1 mm"], ["10", "10 mm"], ["50", "50 mm (no baja)"]].map(([x, t]) => `<label class="c"><input type="radio" name="r-paso" value="${x}"${x === "1" ? " checked" : ""}> ${t}</label>`).join("")}</div>
        <div class="row robot-ejes" style="margin-top:10px">${[["x", -1, "X −"], ["x", 1, "X +"], ["y", -1, "Y −"], ["y", 1, "Y +"], ["z", 1, "▲ Subir"], ["z", -1, "▼ Bajar"]].map(([e, s, t]) => `<button data-eje="${e}" data-sentido="${s}">${t}</button>`).join("")}</div></div>
    </div>
  </div>`;

  const enPantalla = () => R.pintar === pintar;
  async function leer() {
    try { const e = await robotLeer("estado"); if (enPantalla()) { R.estado = e; R.error = null; } }
    catch (e) { if (enPantalla()) { R.estado = null; R.error = e.message; } }
    if (enPantalla()) pintar();
  }
  async function orden(ruta, cuerpo) {
    if (R.ocupado) return undefined;
    let d;
    R.ocupado = true; pintar();
    try { d = await robotApi(ruta, cuerpo); } catch (e) { toast(e.message, "bad"); }
    R.ocupado = false;
    if (enPantalla()) await leer();
    return d;
  }
  async function recorrido(ruta, nombre) {
    $("#r-tiempo").textContent = "";
    const d = await orden(ruta, { velocidad: +$("#r-vel").value });
    if (d && enPantalla()) $("#r-tiempo").textContent = `${nombre}: ${num(d.segundos, 2)} s`;
  }
  const soltar = () => !R.estado.pinza_cerrada || confirmBox("La pinza está cerrada: se abrirá aquí mismo y soltará lo que tenga. ¿Seguir?");

  function pintar() {
    const e = R.estado, a = R.auto, listo = !!e && e.modo === 5 && !R.ocupado && !e.alarma && !a.activo && a.en_curso === null;
    // automático
    $("#a-pill").innerHTML = a.activo ? `<span class="pill ok">Encendido</span>` : `<span class="pill neutral">Apagado</span>`;
    const b = $("#a-boton");
    b.textContent = a.activo ? "Apagar" : "Encender descarte automático";
    b.className = `big ${a.activo ? "stop" : "go"}`;
    b.disabled = !a.activo && (R.ocupado || !e);
    const p = a.pendientes[0];
    $("#a-info").textContent = a.en_curso !== null ? `Retirando el producto #${a.en_curso}` : p ? `Producto #${p.producto}: banda y brazo en ${num(p.faltan_s)} s` : a.activo ? "Esperando un producto con defecto" : "";
    $("#a-motivo").hidden = a.activo || !a.motivo;
    $("#a-motivo").textContent = a.motivo ? `Se apagó: ${a.motivo}` : "";
    pintarBanda(a.banda);
    $("#a-guardado").textContent = `Velocidad del brazo: ${a.velocidad} mm/s.`;
    const t = a.totales;
    $("#a-hist").innerHTML = `<div class="figures"><div class="fig ok"><div class="v">${t.retirado || 0}</div><div class="l">Retirados</div></div><div class="fig bad"><div class="v">${t.no_retirado || 0}</div><div class="l">No retirados</div></div><div class="fig bad"><div class="v">${t.fallido || 0}</div><div class="l">Fallidos</div></div></div>
      ${a.historial.length ? `<table style="margin-top:10px"><thead><tr><th>Hora</th><th>Producto</th><th>Resultado</th><th>Detalle</th></tr></thead><tbody>${a.historial.slice(0, 12).map((h) => `<tr><td>${h.hora}</td><td>#${h.producto}</td><td><span class="pill ${RES[h.resultado][1]}">${RES[h.resultado][0]}</span></td><td>${esc(h.detalle)}</td></tr>`).join("")}</tbody></table>` : `<p class="faint">Todavía no hubo descartes desde que arrancó el programa.</p>`}`;
    // manual
    $("#r-alarma").hidden = !(e && e.alarma);
    if (e && e.alarma) $("#r-alarma-t").textContent = `${e.alarma.texto} (${e.alarma.hora})`;
    $("#r-desactivar").disabled = R.ocupado;
    $$("[data-eje]").forEach((x) => { x.disabled = !listo; });
    if ($("[name=r-paso]:checked").value === "50") $('[data-eje=z][data-sentido="-1"]').disabled = true;
    $$("[data-punto]").forEach((x) => { x.disabled = !listo || !e.cabezal_listo; });
    $("#r-habilitar").disabled = !e || R.ocupado || !!e.alarma || a.activo;
    $("#r-borrar").disabled = R.ocupado || a.activo;
    if (e) aj = e.ajustes;
    $("#r-ancho-t").textContent = textoAncho(aj);
    $("#r-cabezal").disabled = !listo || e.cabezal_listo;
    $("#r-espera").disabled = $("#r-buscar").disabled = !listo || !!e.problema || !e.cabezal_listo;
    $("#r-ciclo").disabled = $("#r-descartar").disabled = $("#r-espera").disabled || !e.puntos[7];
    $("#r-abrir").disabled = $("#r-cerrar").disabled = !listo;
    $("#r-retirar").disabled = !listo || !e.puntos.some((x) => x);
    if (!e) { $("#r-estado").textContent = R.error ? `Sin datos del robot: ${R.error}` : "Conectando..."; return; }
    $("#r-estado").textContent = `Estado: ${e.texto}. Alarmas: ${e.alarmas.length ? e.alarmas.join(", ") : "ninguna"}. Brida: X ${num(e.pose[0])}, Y ${num(e.pose[1])}, Z ${num(e.pose[2])} mm`;
    $("#r-cabezal-t").textContent = `${e.cabezal_listo ? "Cabezal en posición" : "Cabezal girado"} (${e.pose.slice(3).map((x) => num(x)).join(" / ")}°)`;
    $("#r-pinza").textContent = e.pinza_cerrada == null ? "Pinza: sin confirmar" : e.pinza_cerrada ? "Pinza cerrada" : "Pinza abierta";
    $("#r-problema").textContent = e.problema || "Posiciones correctas.";
    $$(".robot-puntos span").forEach((s, i) => { const q = e.puntos[i]; s.textContent = q ? `X ${num(q[0])}, Y ${num(q[1])}, Z ${num(q[2])}` : "sin grabar"; });
  }

  $("#r-parar").onclick = robotParar;
  $("#b-boton").onclick = botonBanda;
  $("#a-boton").onclick = async () => {
    if (R.auto.activo) await orden("auto/apagar");
    else if (confirmBox("El brazo se moverá SOLO cuando salga un producto con defecto. ¿La zona está despejada y la parada de emergencia a mano?")) await orden("auto/activar");
    robotAuto();
  };
  $("#r-desactivar").onclick = () => { if (confirmBox("¿Ha revisado el robot y no hay nadie ni nada atrapado?")) orden("alarma/desactivar"); };
  $("#r-habilitar").onclick = () => orden("habilitar");
  $("#r-deshabilitar").onclick = async () => { await orden("deshabilitar"); robotAuto(); };
  $("#r-cabezal").onclick = () => { if (confirmBox("El cabezal va a girar y la punta de la pinza se desplazará. ¿Hay espacio libre alrededor?")) orden("cabezal"); };
  $("#r-ciclo").onclick = () => { if (soltar()) recorrido("ciclo", "Circuito completo"); };
  $("#r-buscar").onclick = () => { if (soltar()) recorrido("buscar", "Buscar"); };
  $("#r-descartar").onclick = () => recorrido("descartar", "Descartar");
  $("#r-espera").onclick = () => recorrido("espera", "Ir encima");
  $("#r-retirar").onclick = () => recorrido("retirar", "Retirar");
  $("#r-abrir").onclick = () => { if (!R.estado.pinza_cerrada || confirmBox("La pinza soltará lo que tenga. ¿Abrir?")) orden("pinza/abrir"); };
  $("#r-cerrar").onclick = () => orden("pinza/cerrar");
  $("#r-vel").onchange = () => { try { localStorage.setItem("velocidad", $("#r-vel").value); } catch (_) { /* */ } };
  $$("[data-eje]").forEach((x) => { x.onclick = () => orden("mover", { eje: x.dataset.eje, sentido: +x.dataset.sentido, paso: +$("[name=r-paso]:checked").value }); });
  $("#r-pasos").onchange = pintar;
  $$("[data-punto]").forEach((x) => { const i = +x.dataset.punto; x.onclick = () => { if (!R.estado.puntos[i] || confirmBox(`¿Sustituir la posición ${i + 1}?`)) orden(`puntos/${i + 1}`); }; });
  $("#r-borrar").onclick = () => { if (confirmBox("¿Borrar todas las posiciones grabadas?")) orden("borrar-puntos"); };

  R.estado = null; R.pintar = pintar;
  onLeave(() => { if (enPantalla()) R.pintar = null; pintarFlotante(); });
  pintar();
  pintarFlotante();
  (async function ciclo() { if (!enPantalla()) return; await leer(); setTimeout(ciclo, 500); })();
}
