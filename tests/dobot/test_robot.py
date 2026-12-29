import socket
import threading
import unittest

from dobot.robot import ErrorRobot, Robot, interpretar


class TestInterpretar(unittest.TestCase):
    def test_valor(self):
        self.assertEqual(interpretar("0,{5},RobotMode();", "RobotMode"), "5")

    def test_rechazo(self):
        with self.assertRaises(ErrorRobot):
            interpretar("-1,{},GetPose();", "GetPose")

    def test_respuesta_de_otro_comando(self):
        with self.assertRaises(ErrorRobot):
            interpretar("0,{5},RobotMode();", "GetPose")

    def test_basura(self):
        with self.assertRaises(ErrorRobot):
            interpretar("Control Mode Is Not Tcp;", "GetPose")


class TestRobotSimulado(unittest.TestCase):
    def conectar(self, *trozos):
        servidor = socket.create_server(("127.0.0.1", 0))
        self.addCleanup(servidor.close)
        self.recibido = []

        def atender():
            con, _ = servidor.accept()
            with con:
                self.recibido.append(con.recv(1024))
                for t in trozos:
                    con.sendall(t)

        hilo = threading.Thread(target=atender, daemon=True)
        hilo.start()
        self.addCleanup(hilo.join, 2)
        robot = Robot("127.0.0.1", servidor.getsockname()[1], espera=2)
        self.addCleanup(robot.__exit__)
        return robot

    def test_pose_en_varios_trozos(self):
        robot = self.conectar(b"0,{1.5,-2,3,", b"180,0,90},GetPose();")
        self.assertEqual(robot.pose(), [1.5, -2, 3, 180, 0, 90])
        self.assertEqual(self.recibido, [b"GetPose(user=0,tool=0)"])

    def test_errores(self):
        robot = self.conectar(b"0,{[[17,22],[],[],[]]},GetErrorID();")
        self.assertEqual(robot.errores(), [17, 22])

    def test_conexion_cortada(self):
        with self.assertRaises(ErrorRobot):
            self.conectar(b"0,{1").pose()

    def test_rechaza_comandos_fuera_de_la_lista(self):
        robot = self.conectar()
        with self.assertRaises(ValueError):
            robot._enviar("SetSafeWallEnable")
        robot._sock.close()


if __name__ == "__main__":
    unittest.main()
