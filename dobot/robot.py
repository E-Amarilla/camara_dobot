"""Conexión con el DOBOT CR10A (protocolo TCP/IP V4).

Ejecutado directamente solo lee el estado; no mueve el robot.
"""
import math
import re
import socket
import sys
import threading
import time

IP_ROBOT = "192.168.201.1"
PUERTO_ORDENES = 29999

# Únicos comandos que se pueden enviar.
COMANDOS_PERMITIDOS = frozenset({
    "RobotMode", "GetErrorID", "GetPose", "GetAngle", "GetCurrentCommandID",   # lectura
    "EnableRobot", "DisableRobot", "MovL", "Stop", "DO", "DOInstant", "ClearError",   # control
    "SetCollisionLevel",
})

CARGA_KG = 0.2          # peso de la pinza si no se ha ajustado otro; influye en la detección de colisión
CARGA_MAX_KG = 10.0     # carga máxima del CR10A
SENSIBILIDADES = (1, 2, 3, 4, 5)   # de colisión; 5 es la más sensible. El 0 la apagaría: no se admite
SUBIDA_MAX_MM = 20.0
VELOCIDAD_MAX = 1000     # mm/s
GIRO_PORCENTAJE = 10    # % de velocidad al enderezar el cabezal
TOLERANCIA_MM = 0.3
SALIDA_PINZA = 1        # salida digital DO del controlador: 1 cierra, 0 abre
SALIDA_BANDA = 2        # 1 banda en marcha, 0 frenada

DESHABILITADO, REPOSO, MOVIENDO = 4, 5, 7
CON_ERROR, COLISION = 9, 11
MODOS_DE_FALLO = frozenset({3, 4, 9, 10, 11})

MODOS = {
    1: "inicializando", 2: "freno suelto", 3: "sin alimentación", 4: "deshabilitado",
    5: "habilitado, en reposo", 6: "arrastre", 7: "en movimiento",
    8: "movimiento único", 9: "con error", 10: "en pausa", 11: "colisión",
}


class ErrorRobot(Exception):
    """El robot rechazó la orden o su respuesta no es válida."""


def interpretar(respuesta, comando):
    """Devuelve lo que hay entre llaves en 'ErrorID,{valor},Comando();'."""
    m = re.fullmatch(r"\s*(-?\d+),\{(.*?)\},\s*(\w+)\(.*\);\s*", respuesta, re.DOTALL)
    if not m:
        raise ErrorRobot(f"Respuesta no reconocida a {comando}: {respuesta!r}")
    codigo, valor, eco = int(m[1]), m[2], m[3]
    if eco.lower() != comando.lower():
        raise ErrorRobot(f"Esperaba respuesta a {comando} y llegó {respuesta!r}")
    if codigo != 0:
        raise ErrorRobot(f"{comando} rechazado con código {codigo}: {respuesta!r}")
    return valor


class Robot:
    def __init__(self, ip=IP_ROBOT, puerto=PUERTO_ORDENES, espera=5.0):
        self._sock = socket.create_connection((ip, puerto), timeout=espera)
        self._pendiente = b""
        self._turno = threading.RLock()   # una orden y su respuesta cada vez

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self._sock.close()

    def _leer_mensaje(self):
        while b";" not in self._pendiente:
            trozo = self._sock.recv(4096)
            if not trozo:
                raise ErrorRobot("El robot cerró la conexión")
            self._pendiente += trozo
        mensaje, _, self._pendiente = self._pendiente.partition(b";")
        return mensaje.decode("utf-8", "replace") + ";"

    def _enviar(self, comando, argumentos=""):
        if comando not in COMANDOS_PERMITIDOS:
            raise ValueError(f"Comando no permitido: {comando}")
        with self._turno:
            self._sock.sendall(f"{comando}({argumentos})".encode("ascii"))
            while True:
                respuesta = self._leer_mensaje()
                # Tras un Ctrl+C puede quedar sin leer la respuesta de la orden anterior.
                eco = re.search(r"\},\s*(\w+)\(", respuesta)
                if eco and eco[1].lower() != comando.lower():
                    continue
                return interpretar(respuesta, comando)

    def _seis_numeros(self, comando, argumentos=""):
        valores = [float(v) for v in self._enviar(comando, argumentos).split(",")]
        if len(valores) != 6:
            raise ErrorRobot(f"{comando} devolvió {len(valores)} valores, no 6")
        return valores

    def modo(self):
        return int(self._enviar("RobotMode"))

    def errores(self):
        """Códigos de alarma activos."""
        return [int(n) for n in re.findall(r"-?\d+", self._enviar("GetErrorID"))]

    def pose(self):
        """X, Y, Z en mm y Rx, Ry, Rz en grados, de la brida respecto a la base."""
        return self._seis_numeros("GetPose", "user=0,tool=0")

    def angulos(self):
        """J1 a J6 en grados."""
        return self._seis_numeros("GetAngle")

    def habilitar(self, espera=20.0, carga=CARGA_KG):
        if not 0 <= carga <= CARGA_MAX_KG:
            raise ValueError(f"La carga debe estar entre 0 y {CARGA_MAX_KG} kg")
        self._enviar("EnableRobot", f"{carga},0,0,0")
        limite = time.monotonic() + espera
        while (modo := self.modo()) != REPOSO:
            if modo in (9, 11) or time.monotonic() > limite:
                raise ErrorRobot(f"No se pudo habilitar: modo {modo}, alarmas {self.errores()}")
            time.sleep(0.1)

    def sensibilidad(self, nivel):
        """Sensibilidad de la detección de colisión, de 1 a 5. No permite apagarla."""
        if nivel not in SENSIBILIDADES:
            raise ValueError("La sensibilidad debe estar entre 1 y 5")
        self._enviar("SetCollisionLevel", str(int(nivel)))

    def deshabilitar(self):
        self._enviar("DisableRobot")

    def parar(self):
        self._enviar("Stop")

    def borrar_error(self):
        """Borra la alarma del robot. Vacía antes la cola con parar(): podría reanudarla."""
        self._enviar("ClearError")

    def iniciar_subida(self, mm, velocidad):
        """Ordena subir en vertical sin girar. Devuelve (pose inicial, destino)."""
        if not 0 < mm <= SUBIDA_MAX_MM:
            raise ValueError(f"La subida debe estar entre 0 y {SUBIDA_MAX_MM} mm")
        inicio = self.pose()
        destino = [inicio[0], inicio[1], inicio[2] + mm, *inicio[3:]]
        self.iniciar_movimiento(destino, velocidad)
        return inicio, destino

    def iniciar_movimiento(self, destino, velocidad, suavizado=0, radio=0):
        """Encola una recta hasta una pose y devuelve la respuesta (número de orden).

        Con radio (mm) no frena en el destino: redondea la esquina con la recta siguiente.

        Los límites de zona los pone quien llama.
        """
        if not 1 <= velocidad <= VELOCIDAD_MAX:
            raise ValueError(f"La velocidad debe estar entre 1 y {VELOCIDAD_MAX} mm/s")
        if len(destino) != 6 or not all(math.isfinite(v) for v in destino):
            raise ValueError("Destino no válido")
        punto = ",".join(f"{v:.4f}" for v in destino)
        extra = f",cp={int(suavizado)}" if suavizado else ""
        if radio >= 1:
            extra = f",r={int(radio)}"      # el robot no admite cp y r a la vez
        return self._enviar(
            "MovL", f"pose={{{punto}}},user=0,tool=0,speed={int(velocidad)}{extra}")

    def iniciar_giro(self, destino):
        """Encola un cambio de orientación lento, sin mover la brida de sitio."""
        if len(destino) != 6 or not all(math.isfinite(v) for v in destino):
            raise ValueError("Destino no válido")
        punto = ",".join(f"{v:.4f}" for v in destino)
        return self._enviar("MovL", f"pose={{{punto}}},user=0,tool=0,v={GIRO_PORCENTAJE}")

    def pinza(self, cerrar):
        """Encola cerrar o abrir la pinza: actúa al terminar los movimientos anteriores."""
        self._enviar("DO", f"{SALIDA_PINZA},{int(bool(cerrar))}")

    def banda(self, en_marcha):
        """Arranca o frena la banda ya, aunque el brazo se esté moviendo (no pasa por la cola)."""
        self._enviar("DOInstant", f"{SALIDA_BANDA},{int(bool(en_marcha))}")

    def orden_actual(self):
        """Número de la orden que se está ejecutando."""
        return int(self._enviar("GetCurrentCommandID"))

    def esperar_hasta(self, condicion, espera=30.0, en_reposo=False,
                      cancelado=lambda: False):
        """Vigila el movimiento hasta que condicion(pose) se cumpla.

        Con en_reposo=True exige además que el robot haya terminado de moverse.
        """
        limite = time.monotonic() + espera
        while True:
            if cancelado():
                raise ErrorRobot("Movimiento parado")
            modo = self.modo()
            if modo in MODOS_DE_FALLO:
                raise ErrorRobot(
                    f"Movimiento interrumpido: {MODOS[modo]}, alarmas {self.errores()}")
            pose = self.pose()
            if condicion(pose) and (modo == REPOSO or not en_reposo):
                return pose
            if time.monotonic() > limite:
                raise ErrorRobot(f"El movimiento no terminó en {espera} s; posición {pose}")
            time.sleep(0.03)


def main():
    lecturas = [
        ("Modo", lambda r: (lambda m: f"{m} ({MODOS.get(m, 'desconocido')})")(r.modo())),
        ("Alarmas", lambda r: r.errores() or "ninguna"),
        ("Pose", lambda r: r.pose()),
        ("Articulaciones", lambda r: r.angulos()),
    ]
    fallos = 0
    try:
        with Robot() as robot:
            for nombre, leer in lecturas:
                try:
                    print(f"{nombre}: {leer(robot)}")
                except ErrorRobot as e:
                    fallos += 1
                    print(f"{nombre}: FALLO - {e}")
    except OSError as e:
        print(f"Fallo de conexión: {e}")
        return 1
    return 1 if fallos else 0


if __name__ == "__main__":
    sys.exit(main())
