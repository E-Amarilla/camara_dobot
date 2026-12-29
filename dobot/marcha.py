"""Marcha de la banda transportadora con la salida digital 2 del robot: 1 en marcha, 0 frenada.

- El operario la enciende y la apaga. Con ella en marcha y el descarte automático encendido, cada
  producto con defecto la frena un tiempo después de su última
  imagen entero dentro del cuadro. Vuelve a arrancar cuando el brazo sube
  con el producto, o si se sabe que el brazo no irá por él.
- Mientras está frenada, el tiempo de los demás productos no corre: ellos tampoco avanzan.
- PARAR, una alarma o un fallo la dejan frenada hasta que el operario la encienda.
- Nunca arranca sola por una orden atrasada: si no se pudo volver a arrancar enseguida, queda apagada.
"""
import json
import logging
import math
import os
import threading
import time
from pathlib import Path

from dobot.control import Rechazado
from dobot.robot import ErrorRobot

log = logging.getLogger(__name__)

TIEMPO_MAX_S = 120.0
REINTENTO_S = 1.0
ESPERA_BRAZO_S = 15.0         # frenada más que esto, se avisa (sigue frenada)
ARRANCAR_TARDE_MAX_S = 5.0     # más tarde que esto ya no se vuelve a arrancar sola


class Marcha:
    def __init__(self, control, archivo):
        self.control, self._archivo = control, Path(archivo)
        self.al_frenar = lambda producto, tarde: None   # ya frenada por ese producto: sale el brazo
        self._cond = threading.Condition()
        self._envio = threading.Lock()   # una orden a la vez; se toma siempre antes que _cond
        self.frenar_s = 1.0
        self.encendida = False           # lo que quiere el operario
        self.salida = None               # última orden aceptada por el robot; None: no se sabe
        self._usada = False              # hasta el primer uso no se conecta con el robot
        self._pendientes = []            # (producto, hora de la detección)
        self._frena = None               # producto por el que está frenada
        self._desde = 0.0                # desde cuándo
        self._sin_avisar = None          # hora prevista de un freno que falta avisar al brazo
        self._limite_arranque = math.inf
        self._reintento = 0.0
        self.error = self.motivo = None
        self._fin = False
        if self._archivo.exists():
            d = json.loads(self._archivo.read_text(encoding="utf-8"))
            self._validar(d["frenar_s"])
            self.frenar_s = float(d["frenar_s"])
        self._hilo = threading.Thread(target=self._bucle, name="marcha-banda", daemon=True)
        self._hilo.start()

    # --- parámetros ---
    @staticmethod
    def _validar(frenar_s):
        if not (math.isfinite(frenar_s) and 0 <= frenar_s <= TIEMPO_MAX_S):
            raise Rechazado(f"El tiempo hasta frenar debe estar entre 0 y {TIEMPO_MAX_S:.0f} segundos")

    def configurar(self, frenar_s):
        self._validar(frenar_s)
        with self._cond:
            temporal = self._archivo.with_suffix(".tmp")
            temporal.write_text(json.dumps({"frenar_s": frenar_s}, indent=2), encoding="utf-8")
            os.replace(temporal, self._archivo)
            self.frenar_s = float(frenar_s)
            self._cond.notify_all()

    # --- operario ---
    def encender(self):
        with self._cond:
            self._usada = self.encendida = True
            self._pendientes.clear()
            self._frena = self.motivo = None
            self._limite_arranque = math.inf
        try:
            self._aplicar()
        except (ErrorRobot, OSError):
            self._apagar(None)     # que no arranque más tarde, cuando nadie lo espera
            raise

    def apagar(self):
        with self._cond:
            self._usada = True
        self._apagar(None)
        self._aplicar()

    def _apagar(self, motivo):
        with self._cond:
            if self.encendida:
                self.motivo = motivo
            self.encendida = False
            self._pendientes.clear()
            self._frena = None
            self._cond.notify_all()

    # --- avisos ---
    def defecto(self, producto, detectado):
        """Producto con defecto que empieza a salir del cuadro. No bloquea.

        detectado: time.monotonic() de la última imagen en que se lo vio entero. Si se repite el aviso del
        mismo producto (volvió a verse entero), vale la hora más nueva. False: la banda no está encendida.
        """
        with self._cond:
            if not self.encendida:
                return False
            if producto != self._frena:
                antes = [t for p, t in self._pendientes if p == producto]
                self._pendientes = [p for p in self._pendientes if p[0] != producto]
                self._pendientes.append((producto, max([detectado, *antes])))
                self._cond.notify_all()
            return True

    def tomado(self, producto):
        """El brazo ya subió con el producto, o no va a ir por él: la banda puede seguir. No bloquea."""
        with self._cond:
            self._pendientes = [p for p in self._pendientes if p[0] != producto]
            if self._frena == producto and producto is not None:
                ahora = time.monotonic()
                self._pendientes = [(p, t + ahora - max(t, self._desde)) for p, t in self._pendientes]
                self._frena = None
                self._limite_arranque = ahora + ARRANCAR_TARDE_MAX_S
            self._cond.notify_all()

    @property
    def frena(self):
        """Producto por el que está frenada, o None."""
        return self._frena

    def pendientes(self):
        """Productos que van a frenar la banda; con ella frenada su tiempo no corre."""
        with self._cond:
            ahora = time.monotonic() if self._frena is None else self._desde
            return [{"producto": p, "faltan_s": round(max(0, t + self.frenar_s - max(t, ahora)), 1)}
                    for p, t in sorted(self._pendientes, key=lambda x: x[1])]

    def desaparecido(self, producto):
        """Se fue sin salir por el borde: puede haber alguien con la mano en la banda. No arranca sola."""
        with self._cond:
            if self._frena == producto:
                self._apagar(f"el producto #{producto} desapareció de la imagen con la banda frenada")
            self._pendientes = [p for p in self._pendientes if p[0] != producto]

    def cancelar(self, motivo, en_curso=None):
        """Ya no habrá más retiros. Si estaba frenada, así se queda, salvo que el brazo ya esté
        tomando ese producto (en_curso): entonces arranca al subir. Devuelve los productos olvidados."""
        with self._cond:
            olvidados = [p for p, _ in self._pendientes]
            self._pendientes.clear()
            if self._frena is not None and self._frena != en_curso:
                olvidados.append(self._frena)
                self._apagar(motivo)
            self._cond.notify_all()
            return olvidados

    def parar(self):
        """PARAR: frena también la banda."""
        with self._cond:
            usada = self._usada
        if usada:
            self._apagar("se pulsó PARAR")
            self._aplicar()

    def cerrar(self):
        """Al salir del programa la banda queda frenada."""
        self._apagar("programa cerrado")
        with self._cond:
            self._fin = True
            self._cond.notify_all()
        self._hilo.join(6)
        if self._usada:
            self._aplicar()

    def estado(self):
        """No consulta al robot."""
        with self._cond:
            ahora = time.monotonic()
            return {"frenar_s": self.frenar_s, "tiempo_max_s": TIEMPO_MAX_S,
                    "encendida": self.encendida, "salida": self.salida,
                    "frenada_por": self._frena,
                    "espera_larga": self._frena is not None and ahora - self._desde > ESPERA_BRAZO_S,
                    "pendientes": len(self._pendientes), "motivo": self.motivo, "error": self.error}

    # --- salida ---
    def _deseada(self):
        return int(self.encendida and self._frena is None)

    def _aplicar(self):
        """Lleva la salida a lo que corresponde AHORA: una orden vieja no puede pisar a una nueva."""
        with self._envio:
            with self._cond:
                valor = self._deseada()
                if valor == self.salida:
                    return
                self.salida = None       # si falla a medias, no se sabe cómo quedó
            try:
                self.control.banda(valor)
            except (ErrorRobot, OSError) as e:
                with self._cond:
                    self.error = f"no se pudo {'arrancar' if valor else 'FRENAR'} la banda: {e}"
                    self._reintento = time.monotonic() + REINTENTO_S
                    self._cond.notify_all()
                log.error("Banda: %s", self.error)
                raise
            with self._cond:
                self.salida, self.error = valor, None
        log.info("Banda %s", "en marcha" if valor else "frenada")

    # --- hilo ---
    def _bucle(self):
        while True:
            with self._cond:
                if self._fin:
                    return
                ahora = time.monotonic()
                if self._frena is None and self._pendientes:
                    p = min(self._pendientes, key=lambda x: x[1])
                    if p[1] + self.frenar_s <= ahora:
                        self._pendientes.remove(p)
                        self._frena, self._desde = p[0], ahora
                        self._sin_avisar = p[1] + self.frenar_s
                        log.info("Producto %s con defecto: se frena la banda", p[0])
                if (self._usada and self._deseada() and self.salida is None and self.error
                        and ahora > self._limite_arranque):
                    self._apagar("no se pudo volver a arrancar a tiempo")
                pendiente = self._usada and self.salida != self._deseada()
                frenada = None
                if self._sin_avisar is not None and (self._frena is None or self.salida == 0):
                    if self._frena is not None:
                        frenada = self._frena, ahora - self._sin_avisar
                    self._sin_avisar = None
                if frenada:
                    pass
                elif not pendiente or (self.error and ahora < self._reintento):
                    horas = [p[1] + self.frenar_s for p in self._pendientes] if self._frena is None else []
                    horas += [self._reintento] if pendiente else []
                    self._cond.wait(max(0, min(horas) - ahora) if horas else None)
                    continue
            if frenada:                  # sin _cond: el brazo toma el suyo y después el de aquí
                try:
                    self.al_frenar(*frenada)
                except Exception:  # noqa: BLE001
                    log.exception("Fallo inesperado al avisar que la banda se frenó")
                continue
            try:
                self._aplicar()
            except (ErrorRobot, OSError):
                pass                     # anotado en self.error; se reintenta
            except Exception:  # noqa: BLE001 — el hilo debe seguir para poder frenar
                log.exception("Fallo inesperado al mandar la banda")
                time.sleep(REINTENTO_S)
