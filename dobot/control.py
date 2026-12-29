"""Graba las posiciones de la banda y lleva la pinza al producto, con límites de seguridad."""
import json
import math
import os
import threading
import time
from pathlib import Path

from dobot.banda import (
    DE_BANDA, DESCARTE, NOMBRES, PRODUCTO, ErrorBanda, altura_segura, ancho_maximo, comprobar,
    fuera_de_la_banda)
from dobot.robot import (
    CARGA_KG, CARGA_MAX_KG, COLISION, CON_ERROR, DESHABILITADO, MODOS, MODOS_DE_FALLO, REPOSO,
    SENSIBILIDADES, TOLERANCIA_MM, ErrorRobot, Robot)

VELOCIDADES = (50, 100, 250, 500, 1000)      # mm/s que se pueden elegir para Buscar
PASOS = (0.1, 1.0, 10.0, 50.0)
BAJADA_MAX = 10.0          # mm por pulsación
VELOCIDAD_BAJAR = 10       # mm/s, moviendo por pasos
VELOCIDAD_PASOS = 50
SUELO_MM = 2.0             # lo máximo que se puede bajar del punto más bajo
DESPEGUE_MM = 5.0          # altura sobre los bordes para desplazarse más de 1 mm
RADIO_MIN, RADIO_MAX = 250.0, 1100.0   # distancia horizontal al eje de la base
GIRO_MAX = 0.5             # grados
INCLINACION_MAX = 90.0     # grados que se pueden corregir con Posicionar cabezal
SOBRE_PUNTO_MM = 1.0       # desvío lateral con el que se baja directamente
RADIO_ESQUINA_MM = 30.0    # al salir con el producto; menor que SOBRE_BORDE_MM (50)
ESCALON_MM = 1.0           # diferencias de altura que no merecen una parada
SIN_AVANCE_S = 5.0
BORRAR_ALARMA_S = 3.0
PINZA_CERRAR_S = 0.3       # lo que se espera a que la pinza agarre
PINZA_ABRIR_S = 0.2        # lo que se espera a que suelte

EJES = {"x": 0, "y": 1, "z": 2}


class Rechazado(Exception):
    """Orden no permitida; no se ha enviado al robot."""


def _giro(a, b):
    return max(abs((x - y + 180) % 360 - 180) for x, y in zip(a, b))


def _inclinacion(pose):
    """Grados entre el cabezal y la vertical hacia abajo."""
    coseno = -math.cos(math.radians(pose[3])) * math.cos(math.radians(pose[4]))
    return math.degrees(math.acos(max(-1.0, min(1.0, coseno))))


def _distancia_a_base(a, b):
    """Distancia horizontal mínima del segmento a-b al eje de la base."""
    dx, dy = b[0] - a[0], b[1] - a[1]
    largo2 = dx * dx + dy * dy
    t = 0 if largo2 == 0 else max(0, min(1, -(a[0] * dx + a[1] * dy) / largo2))
    return math.hypot(a[0] + t * dx, a[1] + t * dy)


class Control:
    def __init__(self, archivo="banda.json", conectar=Robot):
        self._archivo = Path(archivo)
        self._conectar = conectar
        self._robot = None
        self._conexion = threading.Lock()
        self._operacion = threading.Lock()
        self._parar = threading.Event()
        self._habilitado_aqui = False
        self.puntos = [None] * len(NOMBRES)
        self.orientacion = None        # la del primer punto grabado; común a todos
        self.ancho_pinza = None
        self.peso_kg = CARGA_KG        # de la pinza; se declara al habilitar
        self._peso_aplicado = None     # None: no se ha habilitado desde aquí
        self.sensibilidad = None       # de colisión, 1 a 5; None: la que tenga el robot
        self._cerrada = None           # None: todavía no se sabe
        self.alarma = None             # {"colision", "texto", "hora"}; bloquea el movimiento
        if self._archivo.exists():
            datos = json.loads(self._archivo.read_text(encoding="utf-8"))
            self.puntos, self.orientacion = datos["puntos"], datos["orientacion"]
            # Los archivos anteriores tienen 7 puntos: se conservan y se añade el que falta.
            self.puntos += [None] * (len(NOMBRES) - len(self.puntos))
            self.ancho_pinza = datos["ancho_pinza"]
            self.peso_kg = datos.get("peso_kg", CARGA_KG)
            self.sensibilidad = datos.get("sensibilidad")

    # --- conexión ---
    def _usar(self, accion):
        """Ejecuta accion(robot); si falla la red, descarta la conexión."""
        with self._conexion:
            if self._robot is None:
                self._robot = self._conectar()
            robot = self._robot
        try:
            return accion(robot)
        except OSError:
            with self._conexion:
                if self._robot is robot:
                    self._robot = None
            robot.__exit__()
            raise

    def _exclusivo(self, accion):
        """Una sola operación a la vez."""
        if not self._operacion.acquire(blocking=False):
            raise Rechazado("Hay otra operación en curso")
        try:
            self._parar.clear()
            return accion()
        finally:
            self._operacion.release()

    # --- consultas ---
    def estado(self):
        modo, alarmas, pose = self._usar(lambda r: (r.modo(), r.errores(), r.pose()))
        self._vigilar_alarma(modo, alarmas)
        try:
            comprobar(self.puntos, self.ancho_pinza)
            problema = None
        except ErrorBanda as e:
            problema = str(e)
        return {"modo": modo, "texto": MODOS.get(modo, "desconocido"), "alarmas": alarmas,
                "pose": pose, "puntos": self.puntos, "ajustes": self.ajustes(),
                "problema": problema, "cabezal_listo": self._cabezal_listo(pose),
                "pinza_cerrada": self._cerrada, "alarma": self.alarma}

    def ajustes(self):
        """No consulta al robot."""
        return {"ancho_pinza": self.ancho_pinza, "ancho_max": ancho_maximo(self.puntos),
                "peso_kg": self.peso_kg, "peso_max": CARGA_MAX_KG,
                "peso_pendiente": self._habilitado_aqui and self._peso_aplicado != self.peso_kg,
                "sensibilidad": self.sensibilidad, "sensibilidades": SENSIBILIDADES}

    def _cabezal_listo(self, pose):
        if self.orientacion:
            return _giro(pose[3:], self.orientacion) <= GIRO_MAX
        return _giro(pose[3:5], [180, 0]) <= GIRO_MAX

    # --- alarma ---
    def _vigilar_alarma(self, modo, alarmas):
        """Una colisión queda avisada hasta que el usuario la desactiva; el resto, mientras dure."""
        if modo == COLISION:
            self._avisar(True, "COLISIÓN: el robot ha chocado con algo")
        elif modo == CON_ERROR or alarmas:
            codigos = ", ".join(map(str, alarmas)) or "sin código"
            self._avisar(False, f"ALARMA DEL ROBOT ({codigos}). Puede deberse a un choque")
        elif self.alarma and not self.alarma["colision"]:
            self.alarma = None

    def _avisar(self, colision, texto):
        if self.alarma is None or (colision and not self.alarma["colision"]):
            self.alarma = {"colision": colision, "texto": texto, "hora": time.strftime("%H:%M:%S")}

    def _sin_alarma(self):
        if self.alarma:
            raise Rechazado("Hay una alarma activa: revisa el robot y pulsa Desactivar alarma")

    def desactivar_alarma(self):
        """Borra la alarma sin mover el robot. No cambia la detección de colisión."""
        self._exclusivo(lambda: self._usar(self._desactivar_alarma))

    def _desactivar_alarma(self, robot):
        # Se vacía la cola antes y después: tras un choque, el robot puede haber quedado
        # en pausa y seguir con lo pendiente al borrar el error.
        self._parar_sin_fallar(robot)
        robot.borrar_error()
        self._parar_sin_fallar(robot)
        limite = time.monotonic() + BORRAR_ALARMA_S
        while (modo := robot.modo()) in (CON_ERROR, COLISION) or robot.errores():
            if time.monotonic() > limite:
                raise ErrorRobot(f"La alarma sigue activa ({MODOS.get(modo, modo)}, "
                                 f"{robot.errores()}): corrige la causa y vuelve a intentarlo")
            time.sleep(0.1)
        self.alarma = None

    @staticmethod
    def _parar_sin_fallar(robot):
        """Stop, admitiendo que el robot lo rechace por estar en alarma."""
        try:
            robot.parar()
        except ErrorRobot as e:
            return str(e)
        return None

    # --- órdenes básicas ---
    def habilitar(self):
        self._exclusivo(lambda: self._usar(self._habilitar))

    def _habilitar(self, robot):
        modo, alarmas = robot.modo(), robot.errores()
        self._vigilar_alarma(modo, alarmas)
        self._sin_alarma()
        if modo not in (DESHABILITADO, REPOSO):
            raise Rechazado(f"El robot está {MODOS.get(modo, modo)}")
        self._habilitado_aqui = True
        if modo == DESHABILITADO:
            self._peso_aplicado = None
            robot.habilitar(carga=self.peso_kg)
            self._peso_aplicado = self.peso_kg
        if self.sensibilidad is not None:
            try:
                robot.sensibilidad(self.sensibilidad)
            except ErrorRobot as e:
                # Mejor sin habilitar que moviéndose con una sensibilidad distinta de la elegida.
                robot.deshabilitar()
                self._habilitado_aqui = False
                raise ErrorRobot(f"El robot no aceptó la sensibilidad de colisión: {e}") from e

    def deshabilitar(self):
        self._parar.set()
        self._usar(lambda r: (r.parar(), r.deshabilitar()))
        self._habilitado_aqui = False

    def parar(self):
        self._parar.set()
        self._usar(lambda r: r.parar())

    def cerrar(self):
        """Al salir del programa: deja el robot parado y deshabilitado."""
        if self._habilitado_aqui:
            self.deshabilitar()

    def _pose_en_reposo(self, robot):
        self._sin_alarma()
        if robot.modo() != REPOSO or not self._habilitado_aqui:
            raise Rechazado("Pulsa antes Habilitar")
        return robot.pose()

    def _ejecutar(self, robot, ordenes, destino, al_llegar=None, al_ver=None):
        """Encola las órdenes y vigila hasta terminar. Devuelve los segundos empleados.

        al_llegar encola una orden más, que el robot ejecuta en cuanto acaba de moverse.
        al_ver(pose) se llama con cada posición leída durante el movimiento; no debe bloquear.
        """
        comienzo = time.monotonic()
        try:
            for ordenar in ordenes:
                if self._parar.is_set():
                    raise ErrorRobot("Movimiento parado")
                respuesta = ordenar()
                if not respuesta.strip().isdigit():
                    raise ErrorRobot(
                        f"El robot no numeró la orden ({respuesta!r}), alarmas {robot.errores()}")
                ultimo = int(respuesta)
            if al_llegar:
                if self._parar.is_set():
                    raise ErrorRobot("Movimiento parado")
                al_llegar()
            ultima, cambio = None, time.monotonic()
            while True:
                if self._parar.is_set():
                    raise ErrorRobot("Movimiento parado")
                modo = robot.modo()
                if modo in MODOS_DE_FALLO:
                    alarmas = robot.errores()
                    self._vigilar_alarma(modo, alarmas)
                    raise ErrorRobot(f"Movimiento interrumpido: {MODOS[modo]}, alarmas {alarmas}")
                pose = robot.pose()
                if al_ver:
                    al_ver(pose)
                # Terminado: última orden alcanzada, en reposo y en el destino.
                if (modo == REPOSO and robot.orden_actual() >= ultimo
                        and math.dist(pose[:3], destino[:3]) <= TOLERANCIA_MM
                        and _giro(pose[3:], destino[3:]) <= GIRO_MAX):
                    return time.monotonic() - comienzo
                ahora = time.monotonic()
                if ultima is None or max(abs(a - b) for a, b in zip(pose, ultima)) > 0.02:
                    ultima, cambio = pose, ahora
                elif ahora - cambio > SIN_AVANCE_S:
                    self._avisar(True, "POSIBLE COLISIÓN: el robot se detuvo sin llegar a su destino")
                    raise ErrorRobot("El robot dejó de avanzar")
                time.sleep(0.01)
        except BaseException as e:
            aviso = None
            try:
                # Antes de parar: Stop podría borrar el modo de colisión.
                if isinstance(e, ErrorRobot) and not self.alarma and not self._parar.is_set():
                    self._vigilar_alarma(robot.modo(), robot.errores())
                    aviso = self.alarma
            finally:
                rechazo = self._parar_sin_fallar(robot)
            if aviso:
                raise ErrorRobot(aviso["texto"]) from e
            if rechazo and not self.alarma:
                raise ErrorRobot(f"{e}. ADEMÁS, EL ROBOT RECHAZÓ LA PARADA: {rechazo}") from e
            raise

    # --- mover por pasos ---
    def mover(self, eje, sentido, paso):
        if eje not in EJES or sentido not in (-1, 1) or paso not in PASOS:
            raise Rechazado("Movimiento no válido")
        self._exclusivo(lambda: self._usar(lambda r: self._mover(r, EJES[eje], sentido * paso)))

    def _mover(self, robot, eje, avance):
        inicio = self._pose_en_reposo(robot)
        destino = list(inicio)
        if self.orientacion and self._cabezal_listo(inicio):
            destino[3:] = self.orientacion      # evita que el giro derive paso a paso
        destino[eje] += avance
        self._comprobar_limites(inicio, destino)
        velocidad = VELOCIDAD_BAJAR if destino[2] < inicio[2] else VELOCIDAD_PASOS
        self._ejecutar(robot, [lambda: robot.iniciar_movimiento(destino, velocidad)], destino)

    def _comprobar_limites(self, inicio, destino):
        if inicio[2] - destino[2] > BAJADA_MAX + 0.01:
            raise Rechazado(f"Solo se puede bajar de {BAJADA_MAX:.0f} en {BAJADA_MAX:.0f} mm")
        antes, radio = math.hypot(*inicio[:2]), math.hypot(*destino[:2])
        if (radio < RADIO_MIN and radio < antes) or (radio > RADIO_MAX and radio > antes):
            raise Rechazado("Demasiado cerca o demasiado lejos de la base del robot")
        alturas = [p[2] for p in self.puntos[:DE_BANDA] if p]
        if not alturas:
            return
        # Hasta grabar el producto, el punto más bajo todavía no se conoce.
        if (self.puntos[PRODUCTO] and destino[2] < inicio[2]
                and destino[2] < min(alturas) - SUELO_MM
                and not fuera_de_la_banda(self.puntos, *destino[:2], self.ancho_pinza)):
            raise Rechazado("Límite de altura: por debajo está la banda. "
                            "Para bajar más, sal antes por un lado")
        if (math.dist(inicio[:2], destino[:2]) > 1.01
                and inicio[2] < max(alturas) + DESPEGUE_MM):
            raise Rechazado(f"Sube al menos {DESPEGUE_MM:.0f} mm sobre el borde antes de desplazarte")

    # --- pinza ---
    def pinza(self, cerrar):
        self._exclusivo(lambda: self._usar(lambda r: self._accionar_pinza(r, cerrar)))

    def _accionar_pinza(self, robot, cerrar):
        self._pose_en_reposo(robot)
        self._cerrada = None
        robot.pinza(cerrar)
        self._esperar_pinza(cerrar)

    def _esperar_pinza(self, cerrada):
        if self._parar.wait(PINZA_CERRAR_S if cerrada else PINZA_ABRIR_S):
            raise ErrorRobot("Movimiento parado")
        self._cerrada = cerrada

    # --- banda transportadora ---
    def banda(self, en_marcha):
        """Inmediata: no espera a que termine la operación en curso ni la interrumpe."""
        self._usar(lambda r: r.banda(en_marcha))

    # --- cabezal ---
    def posicionar_cabezal(self):
        self._exclusivo(lambda: self._usar(self._posicionar_cabezal))

    def _posicionar_cabezal(self, robot):
        inicio = self._pose_en_reposo(robot)
        if _inclinacion(inicio) > INCLINACION_MAX:
            raise Rechazado("El cabezal mira hacia arriba: bájalo antes con DobotStudio Pro")
        if self._cabezal_listo(inicio):
            return
        if any(self.puntos[:DE_BANDA]) and inicio[2] < altura_segura(self.puntos) - TOLERANCIA_MM:
            raise Rechazado("Sube antes la pinza por encima de la banda (botón Retirar)")
        destino = [*inicio[:3], *(self.orientacion or (180.0, 0.0, inicio[5]))]
        self._ejecutar(robot, [lambda: robot.iniciar_giro(destino)], destino)

    # --- producto ---
    def buscar(self, velocidad, bajar=True):
        """Abre la pinza, la lleva al producto y la cierra. Devuelve los segundos hasta llegar.

        Con bajar=False se queda encima y no toca la pinza.
        """
        self._validar_velocidad(velocidad)
        return self._exclusivo(
            lambda: self._usar(lambda r: self._buscar(r, velocidad, bajar)))

    def _comprobar_banda(self, robot):
        """Comprueba posiciones, reposo y cabezal. Devuelve la pose actual."""
        try:
            comprobar(self.puntos, self.ancho_pinza)
        except ErrorBanda as e:
            raise Rechazado(str(e)) from e
        inicio = self._pose_en_reposo(robot)
        if not self._cabezal_listo(inicio):
            raise Rechazado("Pulsa antes Posicionar cabezal")
        return inicio

    @staticmethod
    def _comprobar_alcance(*puntos):
        for a, b in zip(puntos, puntos[1:]):
            if _distancia_a_base(a, b) < RADIO_MIN or math.hypot(*b[:2]) > RADIO_MAX:
                raise Rechazado("El recorrido pasa demasiado cerca o lejos de la base")

    def _ruta(self, inicio, final):
        """Primero en vertical, luego de lado por encima de los bordes y por último baja."""
        if math.dist(inicio[:2], final[:2]) <= SOBRE_PUNTO_MM:
            return [final]                      # ya está encima: directo en vertical
        viaje = max(inicio[2], final[2], altura_segura(self.puntos))
        plan = []
        if viaje - inicio[2] > ESCALON_MM:
            plan.append((*inicio[:2], viaje))
        if viaje - final[2] > ESCALON_MM:
            plan.append((*final[:2], viaje))
        return [*plan, final]

    def _espera(self):
        return (*self.puntos[PRODUCTO][:2], altura_segura(self.puntos))

    def _buscar(self, robot, velocidad, bajar):
        inicio = self._comprobar_banda(robot)
        final = tuple(self.puntos[PRODUCTO]) if bajar else self._espera()
        self._comprobar_alcance(inicio, final)
        plan = self._ruta(inicio, final)
        if not bajar:
            return self._recorrer(robot, inicio, plan, velocidad)
        comienzo = time.monotonic()
        self._asegurar_abierta(robot)
        self._cerrada = None        # si algo falla a medias, no se sabe cómo queda
        self._recorrer(robot, inicio, plan, velocidad, lambda: robot.pinza(True))
        segundos = time.monotonic() - comienzo
        self._esperar_pinza(True)
        return segundos

    def _asegurar_abierta(self, robot):
        """Ordena abrir siempre; solo espera si no constaba ya abierta."""
        if self._cerrada is False:
            robot.pinza(False)
        else:
            self._accionar_pinza(robot, False)

    def descartar(self, velocidad):
        """Lleva lo que tenga la pinza al punto 8, la abre y vuelve encima del producto."""
        self._validar_velocidad(velocidad)
        return self._exclusivo(lambda: self._usar(lambda r: self._descartar(r, velocidad)))

    def _descartar(self, robot, velocidad, al_subir=None):
        inicio = self._comprobar_descarte(robot)
        comienzo, descarte = time.monotonic(), tuple(self.puntos[DESCARTE])
        ruta = self._ruta(inicio, descarte)
        self._recorrer(robot, inicio, ruta, velocidad, radio=RADIO_ESQUINA_MM,
                       al_ver=self._aviso_subida(inicio, ruta, al_subir))
        if al_subir:
            al_subir()          # por si no se leyó ninguna posición a tiempo; repetirlo no hace nada
        self._accionar_pinza(robot, False)
        inicio = robot.pose()
        self._recorrer(robot, inicio, self._ruta(inicio, self._espera()), velocidad)
        return time.monotonic() - comienzo

    @staticmethod
    def _aviso_subida(inicio, ruta, al_subir):
        """Avisa al terminar de subir con el producto: donde empieza la curva hacia el descarte."""
        if al_subir is None:
            return None
        subida = max(0, ruta[0][2] - inicio[2])
        arriba = inicio[2] + subida - min(RADIO_ESQUINA_MM, subida / 2) - TOLERANCIA_MM
        avisado = False

        def ver(pose):
            nonlocal avisado
            # Si ya va de lado es que subió, aunque no se leyera la posición de arriba.
            if not avisado and (pose[2] >= arriba or math.dist(pose[:2], inicio[:2]) > 5):
                avisado = True
                al_subir()
        return ver

    def _comprobar_descarte(self, robot):
        inicio = self._comprobar_banda(robot)
        if self.puntos[DESCARTE] is None:
            raise Rechazado("Falta grabar la posición 8 (descarte)")
        self._comprobar_alcance(inicio, self.puntos[DESCARTE], self.puntos[PRODUCTO])
        return inicio

    def ciclo(self, velocidad, permitido=lambda: True, al_subir=None):
        """Circuito completo: abrir, tomar el producto, descartarlo y volver a esperar.

        permitido() se mira con la parada ya rearmada: quien ordena el ciclo desde otro hilo no
        puede ganarle a un PARAR que llegue justo antes de empezar.
        al_subir() avisa de que el brazo ya subió con el producto (antes de descartarlo).
        """
        self._validar_velocidad(velocidad)

        def completo(robot):
            if not permitido():
                raise Rechazado("Cancelado antes de empezar")
            comienzo = time.monotonic()
            self._comprobar_descarte(robot)     # todo se valida antes de empezar a moverse
            self._buscar(robot, velocidad, True)
            self._descartar(robot, velocidad, al_subir)
            return time.monotonic() - comienzo
        return self._exclusivo(lambda: self._usar(completo))

    def retirar(self, velocidad):
        """Sube en vertical hasta la altura segura."""
        self._validar_velocidad(velocidad)
        return self._exclusivo(lambda: self._usar(lambda r: self._retirar(r, velocidad)))

    def _retirar(self, robot, velocidad):
        if not any(self.puntos[:DE_BANDA]):
            raise Rechazado("Todavía no hay posiciones grabadas")
        inicio = self._pose_en_reposo(robot)
        seguro = max(inicio[2], altura_segura(self.puntos))
        return self._recorrer(robot, inicio, [(*inicio[:2], seguro)], velocidad)

    def _recorrer(self, robot, inicio, plan, velocidad, al_llegar=None, radio=0, al_ver=None):
        """Rectas enteras y sin enlazar: enlazarlas recortaría la esquina hacia el borde.

        Con radio se redondea solo la esquina entre subir y desplazarse. Esa esquina está como
        mínimo a la altura segura, así que la curva empieza ya por encima de los bordes.
        """
        giro = self.orientacion if self._cabezal_listo(inicio) else inicio[3:]
        poses, previo = [], inicio
        for punto in plan:
            if math.dist(previo[:3], punto) > 0.05:
                poses.append([*punto, *giro])
                previo = punto
        if not poses:
            if al_llegar:
                al_llegar()
            return 0.0
        radios = [0] * len(poses)
        if (radio and len(poses) > 1 and math.dist(inicio[:2], poses[0][:2]) <= 0.05
                and poses[0][2] > inicio[2]
                and poses[0][2] >= altura_segura(self.puntos) - TOLERANCIA_MM):
            radios[0] = min(radio, math.dist(inicio[:3], poses[0][:3]) / 2,
                            math.dist(poses[0][:3], poses[1][:3]) / 2)
        return self._ejecutar(
            robot, [lambda p=p, r=r: robot.iniciar_movimiento(p, velocidad, radio=r)
                    for p, r in zip(poses, radios)], poses[-1], al_llegar, al_ver)

    @staticmethod
    def _validar_velocidad(velocidad):
        if velocidad not in VELOCIDADES:
            raise Rechazado("Velocidad no válida")

    # --- posiciones ---
    def grabar(self, indice):
        if indice not in range(len(NOMBRES)):
            raise Rechazado("Posición no válida")
        self._exclusivo(lambda: self._grabar(indice))

    def _grabar(self, indice):
        pose = self._usar(self._pose_en_reposo)
        if not self._cabezal_listo(pose):
            raise Rechazado("Pulsa antes Posicionar cabezal")
        if self.orientacion is None:
            self.orientacion = pose[3:]
        self.puntos[indice] = pose[:3]
        self._guardar()

    def borrar_puntos(self):
        def borrar():
            self.puntos, self.orientacion = [None] * len(NOMBRES), None
            self._guardar()
        self._exclusivo(borrar)

    def fijar_ancho(self, mm):
        if not 1 <= mm <= 500:
            raise Rechazado("El ancho de la pinza debe estar entre 1 y 500 mm")

        def fijar():
            self.ancho_pinza = mm
            self._guardar()
        self._exclusivo(fijar)

    def ajustar(self, peso_kg, sensibilidad):
        """Peso de la pinza (vale desde la próxima habilitación) y sensibilidad de colisión."""
        if not 0 <= peso_kg <= CARGA_MAX_KG:
            raise Rechazado(f"El peso de la pinza debe estar entre 0 y {CARGA_MAX_KG:.0f} kg")
        if sensibilidad is not None and sensibilidad not in SENSIBILIDADES:
            raise Rechazado("La sensibilidad de colisión debe estar entre 1 y 5")

        def fijar():
            # Primero el robot: si la rechaza, no se guarda.
            if (self._habilitado_aqui and sensibilidad is not None
                    and sensibilidad != self.sensibilidad):
                self._usar(lambda r: r.sensibilidad(sensibilidad))
            self.peso_kg, self.sensibilidad = peso_kg, sensibilidad
            self._guardar()
        self._exclusivo(fijar)

    def _guardar(self):
        temporal = self._archivo.with_suffix(".tmp")
        temporal.write_text(json.dumps(
            {"puntos": self.puntos, "orientacion": self.orientacion,
             "ancho_pinza": self.ancho_pinza, "peso_kg": self.peso_kg,
             "sensibilidad": self.sensibilidad}, indent=2), encoding="utf-8")
        os.replace(temporal, self._archivo)
