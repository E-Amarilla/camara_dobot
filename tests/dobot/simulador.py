"""Robot simulado para las pruebas: responde como el puerto 29999."""
import math
import re
import socket
import threading
import time


class Simulador:
    def __init__(self, modo=4, ignora_parada=False, alarma_al_mover=False, velocidad=40):
        self.velocidad = velocidad
        self.modo, self.ignora_parada, self.alarma_al_mover = modo, ignora_parada, alarma_al_mover
        self.pose = [-32.5, -498.7, 399.9, 180.0, 0.0, -122.0]
        self.destino = None
        self.cola = []
        self.numero = self.actual = 0
        self.recorrido = []
        self.salidas = []          # (salida, estado, posición al activarse)
        self.recibido = []
        self.alarmas = ""
        self.chocar = self.rechaza_borrar = self.rechaza_sensibilidad = False
        self.sensibilidad = None
        self.banda, self.rechaza_banda = [], False     # (hora, salida, estado) inmediatas
        self._servidor = socket.create_server(("127.0.0.1", 0))
        self.puerto = self._servidor.getsockname()[1]
        threading.Thread(target=self._atender, daemon=True).start()

    def cerrar(self):
        self._servidor.close()

    def comandos(self):
        return [m.split("(")[0] for m in self.recibido]

    def _avanzar(self):
        ahora = time.monotonic()
        dt, self._t = ahora - self._t, ahora
        if self.chocar and self.destino:     # queda en pausa, con lo pendiente en cola
            self.chocar, self.modo = False, 11
        if self.destino and self.modo == 7:
            avance = self.velocidad * dt
            while self.destino and (falta := math.dist(self.pose[:3], self.destino[:3])) <= avance:
                avance -= falta
                self.pose = self.destino
                self.recorrido.append(self.pose)
                self._siguiente()
            if self.destino:
                for i in range(3):
                    self.pose[i] += (self.destino[i] - self.pose[i]) * avance / falta

    def _siguiente(self):
        self.destino = None
        while self.cola and isinstance(self.cola[0][1], tuple):
            self.actual, salida = self.cola.pop(0)
            self.salidas.append((*salida, list(self.pose[:3])))
        if self.cola:
            self.actual, destino = self.cola.pop(0)
            self.destino, self.pose, self.modo = destino, list(self.pose), 7
        else:
            self.destino, self.modo = None, 5

    def _responder(self, mensaje):
        nombre = mensaje.split("(")[0]
        codigo, valor = 0, ""
        if nombre == "RobotMode":
            valor = self.modo
        elif nombre == "GetErrorID":
            valor = f"[[{self.alarmas}],[],[]]"
        elif nombre == "GetPose":
            valor = ",".join(f"{v:.4f}" for v in self.pose)
        elif nombre == "EnableRobot":
            self.modo = 5
        elif nombre == "DisableRobot":
            self.modo, self.destino, self.cola = 4, None, []
        elif nombre == "Stop":
            if not self.ignora_parada:
                self.destino, self.cola = None, []
                self.modo = 5 if self.modo == 7 else self.modo
        elif nombre == "MovL":
            if self.modo not in (5, 7):
                codigo = -1
            elif self.alarma_al_mover:
                self.modo, self.alarmas = 9, "17"
            else:
                destino = [float(v) for v in re.search(r"pose=\{(.*?)\}", mensaje)[1].split(",")]
                self.numero += 1
                valor = self.numero
                self.cola.append((self.numero, destino))
                if not self.destino:
                    self._siguiente()
        elif nombre == "ClearError":
            if not self.rechaza_borrar:
                self.alarmas = ""
                if self.modo in (9, 11):
                    self.modo = 7 if self.destino else 5
        elif nombre == "SetCollisionLevel":
            if self.rechaza_sensibilidad:
                codigo = -1
            else:
                self.sensibilidad = int(re.search(r"\d+", mensaje)[0])
        elif nombre == "DO":
            if self.modo not in (5, 7):
                codigo = -1
            else:
                self.numero += 1
                valor = self.numero
                self.cola.append((self.numero, tuple(map(int, re.findall(r"\d+", mensaje)))))
                if not self.destino:
                    self._siguiente()
        elif nombre == "DOInstant":
            if self.rechaza_banda:
                codigo = -1
            else:
                self.banda.append((time.monotonic(), *map(int, re.findall(r"\d+", mensaje))))
        elif nombre == "GetCurrentCommandID":
            valor = self.actual
        else:
            codigo = -10000
        return f"{codigo},{{{valor}}},{mensaje};"

    def _atender(self):
        try:
            con, _ = self._servidor.accept()
        except OSError:
            return
        self._t = time.monotonic()
        with con:
            try:
                while datos := con.recv(1024):
                    mensaje = datos.decode()
                    self._avanzar()
                    self.recibido.append(mensaje)
                    con.sendall(self._responder(mensaje).encode())
            except OSError:
                pass
