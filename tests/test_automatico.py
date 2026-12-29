"""Descarte automático contra el robot simulado (no mueve nada real)."""
import threading
import time
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from api.app import create_app
from dobot.automatico import Automatico
from dobot.control import Control, Rechazado
from dobot.robot import Robot
from inspection.core.config import SystemConfig
from inspection.engine.live import LiveEngine
from tests.dobot.simulador import Simulador
from tests.dobot.test_control import BANDA


def esperar(cond, s=8):
    limite = time.monotonic() + s
    while not cond():
        assert time.monotonic() < limite, "no ocurrió a tiempo"
        time.sleep(0.01)


def preparar(control):
    control.puntos = [list(map(float, p)) for p in BANDA] + [[400.0, -600.0, 100.0]]
    control.orientacion, control.ancho_pinza = [180.0, 0.0, -122.0], 100
    control._cerrada = False


@pytest.fixture
def equipo(tmp_path):
    sim = Simulador(velocidad=3000)
    c = Control(tmp_path / "banda.json", lambda: Robot("127.0.0.1", sim.puerto, espera=2))
    preparar(c)
    a = Automatico(c, tmp_path / "auto.json", vigilar_s=0.1)
    c.habilitar()
    c.buscar(500, bajar=False)
    a.configurar(0.3, 500)
    sim.movs = lambda: sim.comandos().count("MovL")
    sim.base = sim.movs()
    yield sim, c, a
    a.cerrar()
    if c._robot:
        c._robot.__exit__()
    sim.cerrar()


def test_respeta_el_delay_y_hace_el_ciclo(equipo):
    sim, c, a = equipo
    a.activar()
    visto = time.monotonic()
    a.producto_fuera(7, visto)
    esperar(lambda: a._en_curso == 7)
    assert 0.28 <= time.monotonic() - visto <= 0.6
    esperar(lambda: a.totales["retirado"] == 1)
    assert [s[:2] for s in sim.salidas] == [(1, 0), (1, 1), (1, 0)]
    assert sim.pose[:3] == [0, -600, 150] and a.activo


def test_apagado_no_se_mueve(equipo):
    sim, _, a = equipo
    a.producto_fuera(1, time.monotonic())
    time.sleep(0.6)
    assert sim.movs() == sim.base and a.historial == []


def test_ocupado_no_va_despues(equipo):
    sim, _, a = equipo
    a.activar()
    t = time.monotonic()
    a.producto_fuera(1, t)
    a.producto_fuera(2, t + 0.2)
    esperar(lambda: a.totales["retirado"] == 1)
    time.sleep(0.5)
    assert a.totales == {"retirado": 1, "no_retirado": 1}
    assert next(h for h in a.historial if h["producto"] == 2)["detalle"] == "el brazo estaba ocupado"
    assert sim.movs() == sim.base + 6


def test_delay_se_cambia_con_un_producto_esperando(equipo):
    _, _, a = equipo
    a.configurar(60, 500)
    a.activar()
    a.producto_fuera(1, time.monotonic())
    time.sleep(0.1)
    assert a.estado()["pendientes"][0]["faltan_s"] > 50
    a.configurar(0.2, 500)
    esperar(lambda: a.totales["retirado"] == 1)


def test_demasiado_tarde_o_no_salio_por_el_borde(equipo):
    sim, _, a = equipo
    a.activar()
    a.producto_fuera(1, time.monotonic() - 5)
    a.producto_fuera(2, time.monotonic(), por_el_borde=False)
    esperar(lambda: a.totales["no_retirado"] == 2)
    assert sim.movs() == sim.base


def test_parar_cancela_lo_pendiente_y_apaga(equipo):
    sim, _, a = equipo
    a.activar()
    a.producto_fuera(1, time.monotonic())
    a.parar()
    time.sleep(0.6)
    assert not a.activo and sim.movs() == sim.base and a.totales["no_retirado"] == 1


def test_parar_en_pleno_ciclo(equipo):
    sim, _, a = equipo
    sim.velocidad = 60
    a.activar()
    a.producto_fuera(1, time.monotonic())
    esperar(lambda: sim.movs() > sim.base)
    a.parar()
    esperar(lambda: a._en_curso is None)
    n = sim.movs()
    time.sleep(0.4)
    assert sim.movs() == n and sim.modo == 5 and not a.activo
    assert a.totales["fallido"] == 1 and a.motivo == "se pulsó PARAR"


def test_parar_justo_antes_de_empezar_no_se_pierde(equipo):
    """ciclo() rearma la parada al empezar: un PARAR anterior no debe quedar borrado."""
    sim, c, a = equipo
    a.activar()
    turno = a._turno
    a.parar()
    a._ciclo(1, 500, turno)
    assert sim.movs() == sim.base and a.totales["fallido"] == 1


def test_choque_apaga(equipo):
    sim, c, a = equipo
    a.activar()
    sim.chocar = True
    a.producto_fuera(1, time.monotonic())
    esperar(lambda: a.totales["fallido"] == 1)
    assert not a.activo and c.alarma["colision"]


def test_alarma_en_reposo_apaga_sin_pagina_abierta(equipo):
    sim, _, a = equipo
    a.activar()
    sim.alarmas = "17"
    esperar(lambda: not a.activo)
    assert "alarma" in a.motivo


def test_perdida_de_red_apaga(equipo):
    sim, c, a = equipo
    a.activar()
    sim.cerrar()
    c._robot._sock.close()
    esperar(lambda: not a.activo)
    assert "sin respuesta" in a.motivo


def test_no_se_enciende_si_no_puede_trabajar(equipo):
    _, c, a = equipo
    c.mover("z", 1, 10.0)
    with pytest.raises(Rechazado, match="espera"):
        a.activar()
    c.buscar(500, bajar=False)
    c.puntos[7] = None
    with pytest.raises(Rechazado, match="posición 8"):
        a.activar()
    c.deshabilitar()
    with pytest.raises(Rechazado, match="habilitado"):
        a.activar()


def test_parametros_se_guardan_y_validan(equipo, tmp_path):
    _, c, a = equipo
    a.configurar(3.7, 250)
    for malo in ((-1, 250), (float("nan"), 250), (500, 250), (1, 9999)):
        with pytest.raises(Rechazado):
            a.configurar(*malo)
    b = Automatico(c, tmp_path / "auto.json")
    assert (b.delay_s, b.velocidad, b.activo) == (3.7, 250, False)
    b.cerrar()


# ---------- aviso del motor en vivo ----------
def _track(final="defect", gone=True):
    return SimpleNamespace(id=4, data={"final": final, "gone": gone, "last_seen": (12.5, True)})


def test_motor_avisa_una_vez_y_solo_defectos():
    avisos = []
    m = SimpleNamespace(on_defect_gone=lambda *x: avisos.append(x), _stop=threading.Event())
    t = _track()
    LiveEngine._notify_gone(m, t)
    LiveEngine._notify_gone(m, t)
    for d in ("ok", "unknown_sku", "wrong_sku", "no_model", "not_inspected", None):
        LiveEngine._notify_gone(m, _track(d))
    LiveEngine._notify_gone(m, _track(gone=False))      # decidido, pero todavía a la vista
    assert avisos == [(4, 12.5, True)]
    m._stop.set()
    LiveEngine._notify_gone(m, _track())
    assert len(avisos) == 1


# ---------- API ----------
@pytest.fixture
def servidor(video_file, tmp_path):
    sim = Simulador(velocidad=3000)
    cfg = SystemConfig.model_validate({
        "camera": {"type": "video_file", "video_path": str(video_file[0]), "video_loop": True},
        "data_dir": str(tmp_path / "data")})
    app = create_app(cfg, connect_robot=lambda: Robot("127.0.0.1", sim.puerto, espera=2))
    with TestClient(app, base_url="http://127.0.0.1:8000", client=("127.0.0.1", 5000)) as c:
        yield app, c, sim
    sim.cerrar()


def test_api_robot(servidor):
    app, c, sim = servidor
    h = {"X-Dobot": "1"}
    preparar(app.state.s.robot)
    assert sim.recibido == []                                  # arrancar no conecta con el robot
    assert c.get("/api/robot/estado").json()["problema"] is None
    assert c.post("/api/robot/habilitar").status_code == 403   # sin cabecera
    assert c.post("/api/robot/habilitar", headers=h).status_code == 200
    assert c.post("/api/robot/pinza", json={"ancho": 120}, headers=h).json()["ancho_pinza"] == 120
    r = c.post("/api/robot/ajustes", json={"peso_kg": 1.2, "sensibilidad": 3}, headers=h)
    assert r.json()["peso_kg"] == 1.2 and sim.sensibilidad == 3
    assert c.post("/api/robot/ajustes", json={"peso_kg": 1.2, "sensibilidad": 0}, headers=h).status_code == 409
    assert c.get("/api/robot/opciones").json()["ajustes"]["sensibilidad"] == 3
    r = c.post("/api/robot/auto/activar", headers=h)
    assert r.status_code == 409 and "espera" in r.json()["detail"]
    assert c.post("/api/robot/espera", json={"velocidad": 500}, headers=h).status_code == 200
    assert c.put("/api/robot/auto", json={"delay_s": 2.5, "velocidad": 250}, headers=h).json()["delay_s"] == 2.5
    assert c.put("/api/robot/auto", json={"delay_s": -1, "velocidad": 250}, headers=h).status_code == 409
    assert c.post("/api/robot/auto/activar", headers=h).json()["activo"]
    r = c.post("/api/robot/mover", json={"eje": "x", "sentido": 1, "paso": 1}, headers=h)
    assert r.status_code == 409 and "automático" in r.json()["detail"]
    assert c.post("/api/robot/parar", headers=h).status_code == 200
    assert not c.get("/api/robot/auto").json()["activo"]
    # el resto de la red ve las cámaras, pero no el robot
    otro = TestClient(app, base_url="http://192.168.1.5:8000", client=("192.168.1.77", 5000))
    assert otro.get("/api/camera/status").status_code == 200
    assert otro.post("/api/robot/ciclo", json={"velocidad": 50}, headers=h).status_code == 403
    assert c.get("/api/robot/auto", headers={"Host": "web-ajena.com"}).status_code == 403


def test_al_cerrar_deshabilita(video_file, tmp_path):
    sim = Simulador()
    cfg = SystemConfig.model_validate({
        "camera": {"type": "video_file", "video_path": str(video_file[0])}, "data_dir": str(tmp_path / "data")})
    with TestClient(create_app(cfg, connect_robot=lambda: Robot("127.0.0.1", sim.puerto)),
                    base_url="http://127.0.0.1", client=("127.0.0.1", 1)) as c:
        assert c.post("/api/robot/habilitar", headers={"X-Dobot": "1"}).status_code == 200
    assert sim.comandos()[-2:] == ["Stop", "DisableRobot"]
    sim.cerrar()
