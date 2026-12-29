"""Descarte automático: lanza "Tomar y descartar" un tiempo después de que un producto con defecto
salga de la imagen.

- El delay cuenta desde la última imagen en que se vio el producto hasta que el brazo arranca. Se
  puede cambiar en marcha: vale también para los productos que ya están esperando su turno.
- El brazo va siempre al mismo punto, así que ir tarde es agarrar otro producto. Si al vencer el
  delay está ocupado, no va: el producto queda anotado como "no retirado".
- Arranca siempre apagado. Parar, una alarma o un fallo lo apagan y cancelan lo pendiente.
"""
import json
import logging
import math
import os
import threading
import time
from collections import Counter
from pathlib import Path

from dobot.control import VELOCIDADES, Rechazado
from dobot.robot import REPOSO, ErrorRobot

log = logging.getLogger(__name__)

DELAY_MAX_S = 120.0
# Confirmar la salida tarda unos 0,5 s (15 cuadros a 30 FPS): con un delay menor se sale con ese
# retraso. Más tarde que esto, el producto ya no está donde se lo espera.
TARDE_MAX_S = 1.25
EN_ESPERA_MM = 2.0
VIGILAR_S = 1.0            # cada cuánto se comprueba el robot mientras no se mueve
SIN_VIGILAR_S = 0.5        # justo antes de una salida no se consulta, para no retrasarla
HISTORIAL = 50


class Automatico:
    def __init__(self, control, archivo, vigilar_s=VIGILAR_S):
        self.control = control
        self._archivo = Path(archivo)
        self._vigilar_s = vigilar_s
        self._cond = threading.Condition()
        self.delay_s, self.velocidad = 1.0, 100
        self.activo = False
        self.motivo = None             # por qué se apagó solo
        self._pendientes = []          # {"producto", "visto"}
        self._en_curso = None
        self._turno = 0                # cambia al apagar: invalida un ciclo que esté por empezar
        self.totales = Counter()
        self.historial = []
        self._numero = 0
        self._fin = False
        if self._archivo.exists():
            datos = json.loads(self._archivo.read_text(encoding="utf-8"))
            self._validar(datos["delay_s"], datos["velocidad"])
            self.delay_s, self.velocidad = float(datos["delay_s"]), datos["velocidad"]
        self._hilo = threading.Thread(target=self._bucle, name="descarte-automatico", daemon=True)
        self._hilo.start()

    # --- parámetros ---
    @staticmethod
    def _validar(delay_s, velocidad):
        if not (math.isfinite(delay_s) and 0 <= delay_s <= DELAY_MAX_S):
            raise Rechazado(f"El delay debe estar entre 0 y {DELAY_MAX_S:.0f} segundos")
        if velocidad not in VELOCIDADES:
            raise Rechazado("Velocidad no válida")

    def configurar(self, delay_s, velocidad):
        self._validar(delay_s, velocidad)
        with self._cond:
            self._archivo.parent.mkdir(parents=True, exist_ok=True)
            temporal = self._archivo.with_suffix(".tmp")
            temporal.write_text(json.dumps({"delay_s": delay_s, "velocidad": velocidad}, indent=2),
                                encoding="utf-8")
            os.replace(temporal, self._archivo)
            self.delay_s, self.velocidad = float(delay_s), velocidad
            self._cond.notify_all()

    # --- encender y apagar ---
    def _impedimento(self, e):
        """Motivo por el que el brazo no puede trabajar solo, o None. e: Control.estado()."""
        if e["alarma"]:
            return "hay una alarma en el robot"
        if e["modo"] != REPOSO or not self.control._habilitado_aqui:
            return "el robot no está habilitado"
        if e["problema"]:
            return e["problema"]
        if e["puntos"][7] is None:
            return "falta grabar la posición 8 (descarte)"
        if not e["cabezal_listo"]:
            return "falta Posicionar cabezal"
        if e["pinza_cerrada"]:
            return "la pinza está cerrada: ábrela antes"
        # El delay solo sirve si el brazo sale siempre del mismo sitio.
        if math.dist(e["pose"][:3], self.control._espera()) > EN_ESPERA_MM:
            return "el brazo no está en la posición de espera: pulsa Ir encima (espera)"
        return None

    def activar(self):
        impedimento = self._impedimento(self.control.estado())
        if impedimento:
            raise Rechazado(f"No se puede activar: {impedimento}")
        with self._cond:
            self.activo, self.motivo = True, None
            self._pendientes.clear()
            self._cond.notify_all()

    def apagar(self, motivo=None):
        with self._cond:
            if self.activo:
                self.motivo = motivo
            self.activo = False
            self._turno += 1
            self._cancelar(motivo or "automático apagado")
            self._cond.notify_all()

    def parar(self):
        """Primero se apaga y luego se para: así no puede empezar otro ciclo entre medias."""
        self.apagar("se pulsó PARAR")
        self.control.parar()

    def cancelar(self, motivo):
        """Olvida los productos que esperan; un ciclo ya empezado termina."""
        with self._cond:
            self._cancelar(motivo)
            self._cond.notify_all()

    def _cancelar(self, motivo):
        for p in self._pendientes:
            self._anotar(p["producto"], "no_retirado", motivo)
        self._pendientes.clear()

    def cerrar(self):
        self.apagar("programa cerrado")
        with self._cond:
            self._fin = True
            self._cond.notify_all()
        self._hilo.join(6)

    # --- avisos de la cámara ---
    def producto_fuera(self, producto, visto, por_el_borde=True):
        """Un producto con defecto dejó de verse. visto: time.monotonic() de su última imagen.

        No bloquea: lo llama el hilo que sigue los productos.
        """
        with self._cond:
            if not self.activo:
                return
            if not por_el_borde:
                self._anotar(producto, "no_retirado",
                             "desapareció sin salir por el borde de la imagen")
                return
            self._pendientes.append({"producto": producto, "visto": visto})
            self._cond.notify_all()

    # --- consulta ---
    def estado(self):
        """No consulta al robot."""
        with self._cond:
            ahora = time.monotonic()
            return {"activo": self.activo, "motivo": self.motivo, "delay_s": self.delay_s,
                    "velocidad": self.velocidad, "velocidades": VELOCIDADES,
                    "delay_max_s": DELAY_MAX_S, "en_curso": self._en_curso,
                    "pendientes": [{"producto": p["producto"],
                                    "faltan_s": round(max(0, p["visto"] + self.delay_s - ahora), 1)}
                                   for p in self._pendientes],
                    "totales": dict(self.totales), "historial": self.historial[::-1]}

    def _anotar(self, producto, resultado, detalle=""):
        with self._cond:
            self._numero += 1
            self.totales[resultado] += 1
            self.historial.append({"id": self._numero, "producto": producto, "resultado": resultado,
                                   "detalle": detalle, "hora": time.strftime("%H:%M:%S")})
            del self.historial[:-HISTORIAL]
        log.info("Descarte automático, producto %s: %s %s", producto, resultado, detalle)

    # --- hilo ---
    def _bucle(self):
        proxima_vigilancia = 0.0
        while True:
            vigilar = False
            with self._cond:
                if self._fin:
                    return
                ahora = time.monotonic()
                if not self.activo:
                    self._cond.wait()
                    continue
                for p in [p for p in self._pendientes if p["visto"] + self.delay_s <= ahora]:
                    self._pendientes.remove(p)
                    self._salir(p, ahora - p["visto"] - self.delay_s)
                falta = min((p["visto"] + self.delay_s - ahora for p in self._pendientes),
                            default=math.inf)
                if self._en_curso is None and ahora >= proxima_vigilancia and falta > SIN_VIGILAR_S:
                    vigilar, turno = True, self._turno
                else:
                    self._cond.wait(min(falta, self._vigilar_s))
            if vigilar:
                self._vigilar(turno)
                proxima_vigilancia = time.monotonic() + self._vigilar_s

    def _salir(self, p, tarde):
        if self._en_curso is not None:
            self._anotar(p["producto"], "no_retirado", "el brazo estaba ocupado")
        elif tarde > TARDE_MAX_S:
            self._anotar(p["producto"], "no_retirado", f"se confirmó {tarde:.1f} s tarde")
        else:
            self._en_curso = p["producto"]
            threading.Thread(target=self._ciclo, args=(p["producto"], self.velocidad, self._turno),
                             name="descarte-ciclo", daemon=True).start()

    def _ciclo(self, producto, velocidad, turno):
        resultado, detalle = "fallido", ""
        try:
            segundos = self.control.ciclo(
                velocidad, permitido=lambda: self.activo and self._turno == turno)
            resultado, detalle = "retirado", f"{segundos:.1f} s"
        except Exception as e:  # noqa: BLE001 — cualquier fallo apaga el automático
            detalle = str(e) or type(e).__name__
            if not isinstance(e, (Rechazado, ErrorRobot, OSError)):
                log.exception("Fallo inesperado en el descarte automático")
        with self._cond:
            self._en_curso = None
            self._anotar(producto, resultado, detalle)
            if resultado == "fallido" and self._turno == turno:
                self.apagar(detalle)
            self._cond.notify_all()

    def _vigilar(self, turno):
        """Una alarma se detecta aunque no haya ninguna página abierta."""
        try:
            impedimento = self._impedimento(self.control.estado())
        except (ErrorRobot, OSError) as e:
            impedimento = f"sin respuesta del robot ({e})"
        with self._cond:
            if impedimento and self._turno == turno and self._en_curso is None:
                self.apagar(impedimento)
