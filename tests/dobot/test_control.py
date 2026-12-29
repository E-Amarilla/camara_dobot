import json
import re
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from dobot.control import Control, Rechazado
from dobot.robot import ErrorRobot, Robot
from tests.dobot.simulador import Simulador

# Banda que cruza en X, con bordes de 40 mm de alto y producto en el centro.
BANDA = [[-200, -600, 80], [-190, -600, 100], [-180, -600, 60], [180, -600, 60],
         [190, -600, 100], [200, -600, 80], [0, -600, 70]]


class TestControl(unittest.TestCase):
    def preparar(self, grabada=True, **opciones):
        opciones.setdefault("velocidad", 3000)
        self.sim = Simulador(**opciones)
        self.addCleanup(self.sim.cerrar)
        carpeta = tempfile.TemporaryDirectory()
        self.addCleanup(carpeta.cleanup)
        self.archivo = Path(carpeta.name) / "banda.json"
        c = Control(self.archivo, lambda: Robot("127.0.0.1", self.sim.puerto, espera=2))
        self.addCleanup(lambda: c._robot and c._robot.__exit__())
        if grabada:
            c.puntos = [list(map(float, p)) for p in BANDA] + [None]
            c.orientacion, c.ancho_pinza = [180.0, 0.0, -122.0], 100
        c._cerrada = False
        c.habilitar()
        return c

    def destinos(self):
        return [[float(v) for v in re.search(r"\{(.*?)\}", m)[1].split(",")][:3]
                for m in self.sim.recibido if m.startswith("MovL")]

    def test_todas_las_velocidades_elegibles_llegan_al_robot(self):
        from dobot.control import VELOCIDADES
        from dobot.robot import VELOCIDAD_MAX
        self.assertIn(1000, VELOCIDADES)
        self.assertLessEqual(max(VELOCIDADES), VELOCIDAD_MAX)

    def test_ancho_de_la_pinza(self):
        c = self.preparar()
        self.assertEqual(c.ajustes()["ancho_max"], 350)      # 360 entre bordes, menos 5 por lado
        c.fijar_ancho(351)
        with self.assertRaisesRegex(Rechazado, "no cabe"):
            c.buscar(500)
        self.assertEqual(self.destinos(), [])
        c.fijar_ancho(349)
        c.buscar(500)
        self.assertEqual(Control(self.archivo).ajustes()["ancho_pinza"], 349)

    def test_peso_y_sensibilidad(self):
        c = self.preparar()
        self.assertNotIn("SetCollisionLevel", self.sim.comandos())   # sin ajustar, no se toca
        for peso, nivel in ((-1, 3), (11, 3), (float("nan"), 3), (1, 0), (1, 6)):
            with self.assertRaises(Rechazado):
                c.ajustar(peso, nivel)
        c.ajustar(1.5, 4)
        self.assertEqual(self.sim.sensibilidad, 4)                   # la sensibilidad, ya
        self.assertTrue(c.ajustes()["peso_pendiente"])               # el peso, al habilitar
        c.deshabilitar()
        self.sim.sensibilidad = None
        c.habilitar()
        self.assertIn("EnableRobot(1.5,0,0,0)", self.sim.recibido)
        self.assertEqual(self.sim.sensibilidad, 4)
        self.assertFalse(c.ajustes()["peso_pendiente"])
        otro = Control(self.archivo)
        self.assertEqual((otro.peso_kg, otro.sensibilidad), (1.5, 4))

    def test_sensibilidad_rechazada(self):
        c = self.preparar()
        self.sim.rechaza_sensibilidad = True
        with self.assertRaises(ErrorRobot):
            c.ajustar(1.0, 5)
        self.assertIsNone(c.sensibilidad)                            # no se guarda
        c.deshabilitar()
        c.ajustar(1.0, 5)
        with self.assertRaisesRegex(ErrorRobot, "sensibilidad"):
            c.habilitar()
        self.assertEqual(self.sim.modo, 4)
        with self.assertRaises(Rechazado):
            c.mover("z", 1, 1)

    def test_buscar_y_retirar(self):
        c = self.preparar()
        self.sim.pose[:3] = [300.0, -500.0, 90.0]
        c.buscar(500)
        self.assertEqual(self.destinos(), [[300, -500, 150], [0, -600, 150], [0, -600, 70]])
        self.assertIn("EnableRobot(0.2,0,0,0)", self.sim.recibido)
        self.assertEqual(self.sim.salidas[-1], (1, 1, [0, -600, 70]))   # cierra al llegar
        c.retirar(500)
        c.buscar(500)       # desde encima, solo baja
        self.assertEqual(self.destinos()[3:], [[0, -600, 150], [0, -600, 70]])
        self.assertEqual(self.sim.salidas[-2:], [(1, 0, [0, -600, 150]), (1, 1, [0, -600, 70])])

    def test_ciclo(self):
        c = self.preparar()
        with self.assertRaisesRegex(Rechazado, "posición 8"):
            c.ciclo(500)
        self.assertEqual((self.destinos(), self.sim.salidas), ([], []))
        c.puntos[7] = [400.0, -600.0, 100.0]
        c._cerrada = None
        self.sim.pose[:3] = [0.0, -600.0, 150.0]
        c.ciclo(500)
        self.assertEqual(self.destinos(), [
            [0, -600, 70], [0, -600, 150], [400, -600, 150], [400, -600, 100],
            [400, -600, 150], [0, -600, 150]])
        self.assertEqual(self.sim.salidas, [
            (1, 0, [0, -600, 150]), (1, 1, [0, -600, 70]), (1, 0, [400, -600, 100])])

    def test_solo_redondea_la_salida_con_el_producto(self):
        c = self.preparar()
        c.puntos[7] = [400.0, -600.0, 150.0]                  # a la altura segura
        self.sim.pose[:3] = [0.0, -600.0, 150.0]
        c.ciclo(500)
        self.assertEqual(self.destinos(), [
            [0, -600, 70], [0, -600, 150], [400, -600, 150], [0, -600, 150]])
        radios = [re.search(r",r=(\d+)", m) for m in self.sim.recibido if m.startswith("MovL")]
        self.assertEqual([r and int(r[1]) for r in radios], [None, 30, None, None])
        # la curva empieza por encima del borde más alto
        self.assertGreaterEqual(150 - 30, max(p[2] for p in BANDA) + 20)

    def test_el_radio_no_pasa_de_medio_tramo(self):
        c = self.preparar()
        c.puntos[7] = [400.0, -600.0, 150.0]
        self.sim.pose[:3] = [0.0, -600.0, 130.0]              # solo sube 20 mm
        c.descartar(500)
        self.assertIn(",r=10)", next(m for m in self.sim.recibido if m.startswith("MovL")))

    def test_espera_no_baja(self):
        c = self.preparar()
        c.buscar(100, bajar=False)
        self.assertEqual(self.sim.pose[:3], [0, -600, 150])
        self.assertEqual(self.sim.salidas, [])

    def test_buscar_rechaza_posiciones_peligrosas(self):
        c = self.preparar()
        for indice, valor, motivo in (
                (6, None, "Faltan"), (6, [170.0, -600.0, 70.0], "no cabe"),
                (6, [250.0, -600.0, 70.0], "entre los bordes"), (6, [0.0, -600.0, 50.0], "debajo"),
                (3, [-190.0, -600.0, 60.0], "orden"), (0, [-200.0, -500.0, 80.0], "línea")):
            original, c.puntos[indice] = c.puntos[indice], valor
            with self.subTest(motivo), self.assertRaisesRegex(Rechazado, motivo):
                c.buscar(100)
            c.puntos[indice] = original
        self.assertEqual(self.destinos(), [])

    def test_descarte_y_archivo_de_7_puntos(self):
        c = self.preparar()
        self.archivo.write_text(json.dumps(
            {"puntos": BANDA, "orientacion": c.orientacion, "ancho_pinza": 100}), encoding="utf-8")
        self.assertEqual(Control(self.archivo).puntos, BANDA + [None])
        self.sim.pose[:3] = [0.0, -600.0, 58.5]
        with self.assertRaisesRegex(Rechazado, "banda"):
            c.mover("z", -1, 1)
        self.sim.pose[:3] = [400.0, -600.0, 20.0]      # a un lado, más bajo que la banda
        c.mover("z", -1, 10)
        c.grabar(7)
        self.assertEqual(Control(self.archivo).puntos, BANDA + [[400, -600, 10]])
        c.retirar(500)
        self.assertEqual(self.sim.pose[2], 150)

    def test_cabezal(self):
        c = self.preparar(grabada=False)
        self.sim.pose[3:] = [150.0, 20.0, -122.0]
        with self.assertRaisesRegex(Rechazado, "cabezal"):
            c.grabar(0)
        self.assertIsNone(c.puntos[0])
        c.posicionar_cabezal()
        self.assertEqual(self.sim.pose[3:], [180, 0, -122])
        c.grabar(0)
        self.assertEqual(Control(self.archivo).puntos[0], c.puntos[0])
        self.sim.pose[5] += 30
        with self.assertRaisesRegex(Rechazado, "Sube"):
            c.posicionar_cabezal()
        c.retirar(100)
        c.posicionar_cabezal()
        self.assertEqual(self.sim.pose[5], -122)

    def test_parar_durante_buscar(self):
        c = self.preparar(velocidad=50)
        errores = []

        def buscar():
            try:
                c.buscar(100)
            except ErrorRobot as e:
                errores.append(str(e))
        hilo = threading.Thread(target=buscar)
        hilo.start()
        while self.sim.modo != 7:
            time.sleep(0.01)
        c.parar()
        hilo.join(3)
        self.assertEqual(errores, ["Movimiento parado"])
        self.assertEqual((self.sim.modo, self.sim.cola), (5, []))
        self.assertNotIn(1, [s[1] for s in self.sim.salidas])       # no llegó a cerrar
        self.assertIsNone(c._cerrada)

    def test_colision(self):
        c = self.preparar()
        self.sim.velocidad = 100
        self.sim.chocar = True
        with self.assertRaisesRegex(ErrorRobot, "(?i)colisión"):
            c.buscar(100)
        self.assertTrue(c.estado()["alarma"]["colision"])
        ordenes = len(self.destinos())
        for accion in (lambda: c.buscar(100), lambda: c.mover("z", 1, 1), c.habilitar):
            with self.assertRaisesRegex(Rechazado, "alarma"):
                accion()
        c.desactivar_alarma()
        pose = list(self.sim.pose)
        time.sleep(0.2)
        estado = c.estado()
        self.assertEqual((estado["alarma"], estado["modo"]), (None, 5))
        self.assertEqual(self.sim.pose, pose)            # no reanuda lo pendiente
        self.assertEqual(len(self.destinos()), ordenes)
        c.mover("z", 1, 1)

    def test_alarma_que_no_se_borra(self):
        c = self.preparar()
        self.sim.modo, self.sim.alarmas, self.sim.rechaza_borrar = 9, "17", True
        self.assertIn("17", c.estado()["alarma"]["texto"])
        with patch("dobot.control.BORRAR_ALARMA_S", 0.2), self.assertRaisesRegex(ErrorRobot, "sigue"):
            c.desactivar_alarma()
        self.assertIsNotNone(c.alarma)
        self.sim.modo, self.sim.alarmas = 5, ""          # resuelta desde DobotStudio
        self.assertIsNone(c.estado()["alarma"])


if __name__ == "__main__":
    unittest.main()
