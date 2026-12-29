"""Descarte automático: lanza "Tomar y descartar" en cuanto la banda se frena por un producto con defecto.

- El único tiempo es el de la banda (dobot/marcha.py): el brazo sale al confirmar el robot que la frenó.
- Si al frenarse la banda el brazo todavía está descartando otro producto, sale al quedar libre: el
  producto lo espera quieto.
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

# Si la banda se frenó más tarde que esto respecto de lo previsto, el producto ya no está donde se lo espera.
TARDE_MAX_S = 1.25
EN_ESPERA_MM = 2.0
VIGILAR_S = 1.0            # cada cuánto se comprueba el robot mientras no se mueve
HISTORIAL = 50


class Automatico:
    def __init__(self, control, banda, archivo, vigilar_s=VIGILAR_S):
        self.control, self.banda = control, banda
        banda.al_frenar = self.banda_frenada
        self._archivo = Path(archivo)
        self._vigilar_s = vigilar_s
        self._cond = threading.Condition()
        self.velocidad = 100
        self.activo = False
        self.motivo = None             # por qué se apagó solo
        self._espera = None            # producto con la banda ya frenada, a la espera del brazo
        self._atendidos = set()        # ya se decidió si el brazo va: no se repite
        self._en_curso = None
        self._turno = 0                # cambia al apagar: invalida un ciclo que esté por empezar
        self.totales = Counter()
        self.historial = []
        self._numero = 0
        self._fin = False
        if self._archivo.exists():
            datos = json.loads(self._archivo.read_text(encoding="utf-8"))
            self._validar(datos["velocidad"])
            self.velocidad = datos["velocidad"]
        self._hilo = threading.Thread(target=self._bucle, name="descarte-automatico", daemon=True)
        self._hilo.start()

    # --- parámetros ---
    @staticmethod
    def _validar(velocidad):
        if velocidad not in VELOCIDADES:
            raise Rechazado("Velocidad no válida")

    def configurar(self, velocidad):
        self._validar(velocidad)
        with self._cond:
            self._archivo.parent.mkdir(parents=True, exist_ok=True)
            temporal = self._archivo.with_suffix(".tmp")
            temporal.write_text(json.dumps({"velocidad": velocidad}, indent=2), encoding="utf-8")
            os.replace(temporal, self._archivo)
            self.velocidad = velocidad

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
        if math.dist(e["pose"][:3], self.control._espera()) > EN_ESPERA_MM:
            return "el brazo no está en la posición de espera: pulsa Ir encima (espera)"
        return None

    def activar(self):
        impedimento = self._impedimento(self.control.estado())
        if impedimento:
            raise Rechazado(f"No se puede activar: {impedimento}")
        with self._cond:
            self.activo, self.motivo = True, None
            self._espera = None
            self._atendidos.clear()
            self._cond.notify_all()

    def apagar(self, motivo=None):
        """motivo None: lo apagó el operario."""
        with self._cond:
            if self.activo:
                self.motivo = motivo
                # tras un fallo no se espera al brazo; si lo apagó el operario, el ciclo en curso termina
                self._cancelar(motivo or "se apagó el descarte automático",
                               None if motivo else self._en_curso)
            self.activo = False
            self._turno += 1
            self._cond.notify_all()

    def parar(self):
        """Primero se apaga y luego se para: así no puede empezar otro ciclo entre medias."""
        self.apagar("se pulsó PARAR")
        self.control.parar()

    def cancelar(self, motivo):
        """Olvida los productos que esperan; un ciclo ya empezado termina."""
        with self._cond:
            self._cancelar(motivo, self._en_curso)
            self._atendidos.clear()     # otra inspección vuelve a numerar los productos

    def _cancelar(self, motivo, en_curso):
        self._espera = None
        for producto in self.banda.cancelar(motivo, en_curso):
            if producto not in self._atendidos:
                self._anotar(producto, "no_retirado", motivo)

    def cerrar(self):
        self.apagar("programa cerrado")
        with self._cond:
            self._fin = True
            self._cond.notify_all()
        self._hilo.join(6)

    # --- avisos de la cámara ---
    def detectado(self, producto, entero):
        """Un producto con defecto empieza a salir del cuadro. entero: time.monotonic() de su última
        imagen entero; desde ahí cuenta el tiempo de la banda.

        Si se repite (volvió a verse entero) vale la hora más nueva. No bloquea: lo llama el hilo que
        sigue los productos.
        """
        with self._cond:
            if self.activo and producto not in self._atendidos and not self.banda.defecto(producto, entero):
                self._atendidos.add(producto)
                self._anotar(producto, "no_retirado", "la banda no está encendida desde el programa")

    def producto_fuera(self, producto, visto, por_el_borde=True):
        """Un producto con defecto dejó de verse. Si no fue por el borde, alguien lo retiró: no se va."""
        with self._cond:
            if not self.activo or por_el_borde or producto in self._atendidos:
                return
            self._atendidos.add(producto)
            if self._espera == producto:
                self._espera = None
            self._anotar(producto, "no_retirado", "desapareció sin salir por el borde de la imagen")
            self.banda.desaparecido(producto)

    # --- aviso de la banda ---
    def banda_frenada(self, producto, tarde):
        """El robot confirmó que la banda se frenó por este producto. tarde: segundos de retraso."""
        with self._cond:
            if not self.activo:
                return
            if tarde > TARDE_MAX_S:
                self._atendidos.add(producto)
                self._anotar(producto, "no_retirado", f"la banda se frenó {tarde:.1f} s tarde")
                self.banda.tomado(producto)
                return
            self._espera = producto
            self._salir()

    # --- consulta ---
    def estado(self):
        """No consulta al robot."""
        with self._cond:
            return {"activo": self.activo, "motivo": self.motivo,
                    "velocidad": self.velocidad, "velocidades": VELOCIDADES,
                    "en_curso": self._en_curso, "espera": self._espera,
                    "pendientes": self.banda.pendientes(),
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
        while True:
            with self._cond:
                if self._fin:
                    return
                if not self.activo:
                    self._cond.wait()
                    continue
                turno, libre = self._turno, self._en_curso is None
            if libre:
                self._vigilar(turno)
            with self._cond:
                if not self._fin:
                    self._cond.wait(self._vigilar_s)

    def _salir(self):
        """Manda el brazo por el producto que espera, si está libre. Con _cond tomado."""
        producto = self._espera
        if producto is None or self._en_curso is not None or not self.activo:
            return
        self._espera = None
        self._atendidos.add(producto)
        if self.banda.frena != producto:       # el operario la movió mientras tanto
            self._anotar(producto, "no_retirado", "la banda se movió antes de que llegara el brazo")
            return
        self._en_curso = producto
        threading.Thread(target=self._ciclo, args=(producto, self.velocidad, self._turno),
                         name="descarte-ciclo", daemon=True).start()

    def _ciclo(self, producto, velocidad, turno):
        resultado, detalle = "fallido", ""
        try:
            segundos = self.control.ciclo(
                velocidad, permitido=lambda: self.activo and self._turno == turno,
                al_subir=lambda: self.banda.tomado(producto))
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
            elif resultado == "fallido":        # ya estaba apagado: la banda no debe esperar más
                self.banda.cancelar(detalle)
            self._salir()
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
