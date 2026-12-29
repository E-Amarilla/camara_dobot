"""Banda transportadora (salida 2: 1 en marcha, 0 frenada) contra el robot simulado."""
import threading
import time
from types import SimpleNamespace

import pytest

from dobot import marcha as modulo
from dobot.control import Control, Rechazado
from dobot.marcha import Marcha
from dobot.robot import ErrorRobot, Robot
from inspection.engine.live import LiveEngine
from tests.dobot.simulador import Simulador
from tests.test_automatico import equipo, esperar, servidor  # noqa: F401


@pytest.fixture
def linea(tmp_path, monkeypatch):
    monkeypatch.setattr(modulo, "REINTENTO_S", 0.1)
    sim = Simulador()
    c = Control(tmp_path / "b.json", lambda: Robot("127.0.0.1", sim.puerto, espera=2))
    m = Marcha(c, tmp_path / "marcha.json")
    m.configurar(0.2)
    sim.estados = lambda: [b[2] for b in sim.banda]
    yield sim, m
    sim.rechaza_banda = False
    m.cerrar()
    if c._robot:
        c._robot.__exit__()
    sim.cerrar()


def frenar(m, producto=1):
    m.defecto(producto, time.monotonic())
    esperar(lambda: m._frena == producto and m.salida == 0)


def test_frena_y_espera_al_brazo(linea):
    sim, m = linea
    assert sim.recibido == []                      # sin usarla no se conecta con el robot
    m.encender()
    t = time.monotonic()
    frenar(m)
    assert 0.19 <= sim.banda[1][0] - t <= 0.4 and all(b[1] == 2 for b in sim.banda)
    time.sleep(0.5)
    m.tomado(99)                                   # otro producto no la suelta
    time.sleep(0.1)
    assert sim.estados() == [1, 0]
    m.tomado(1)
    esperar(lambda: sim.estados() == [1, 0, 1])


def test_tomado_antes_de_frenar_ya_no_frena(linea):
    sim, m = linea
    m.encender()
    m.defecto(1, time.monotonic())
    m.tomado(1)
    time.sleep(0.4)
    assert sim.estados() == [1]


def test_el_tiempo_de_los_demas_no_corre_con_la_banda_frenada(linea):
    sim, m = linea
    m.encender()
    t = time.monotonic()
    m.defecto(1, t)
    m.defecto(2, t + 0.15)
    esperar(lambda: m.salida == 0)
    time.sleep(0.5)
    m.tomado(1)
    esperar(lambda: sim.estados() == [1, 0, 1, 0])
    assert 0.12 <= sim.banda[3][0] - sim.banda[2][0] <= 0.35
    assert m._frena == 2


def test_apagada_no_actua(linea):
    sim, m = linea
    assert m.defecto(1, time.monotonic()) is False
    m.encender()
    time.sleep(0.4)
    assert sim.estados() == [1]


@pytest.mark.parametrize("accion", [
    lambda m: m.apagar(), lambda m: m.cancelar("alarma"), lambda m: m.desaparecido(1)])
def test_queda_frenada(linea, accion):
    sim, m = linea
    m.encender()
    frenar(m)
    accion(m)
    m.tomado(1)
    time.sleep(0.3)
    assert sim.estados() == [1, 0] and not m.encendida


def test_cancelar_en_marcha_o_con_el_brazo_tomandolo(linea):
    sim, m = linea
    m.encender()
    m.defecto(1, time.monotonic())
    m.cancelar("x")
    time.sleep(0.3)
    assert sim.estados() == [1] and m.encendida
    frenar(m, 2)
    m.cancelar("x", en_curso=2)
    m.tomado(2)
    esperar(lambda: sim.estados() == [1, 0, 1])


def test_avisa_si_el_brazo_no_llega(linea, monkeypatch):
    _, m = linea
    monkeypatch.setattr(modulo, "ESPERA_BRAZO_S", 0.2)
    m.encender()
    frenar(m)
    assert not m.estado()["espera_larga"]
    time.sleep(0.3)
    assert m.estado()["espera_larga"] and m.salida == 0


def test_reintenta_arrancar_pero_no_mucho_mas_tarde(linea, monkeypatch):
    sim, m = linea
    for limite, final in ((5.0, 1), (0.3, 0)):
        monkeypatch.setattr(modulo, "ARRANCAR_TARDE_MAX_S", limite)
        m.encender()
        frenar(m)
        sim.rechaza_banda = True
        m.tomado(1)
        esperar(lambda: m.error)
        time.sleep(0.6)
        sim.rechaza_banda = False
        esperar(lambda: m.salida == final and m.error is None)
        assert m.encendida == bool(final)


@pytest.fixture
def completo(equipo):  # noqa: F811
    sim, _, a = equipo
    a.banda.configurar(0.0)
    a.activar()
    return sim, a, a.banda


def test_arranca_al_subir_y_no_al_descartar(completo):
    sim, a, m = completo
    sim.velocidad = 300
    vistas, banda = [], m.control.banda
    m.control.banda = lambda v: (banda(v), vistas.append((v, list(sim.pose[:3]), len(sim.salidas))))
    a.detectado(1, time.monotonic())
    esperar(lambda: a.totales["retirado"] == 1)
    assert [v[0] for v in vistas] == [0, 1]
    _, pose, salidas = vistas[1]
    assert salidas == 2                            # abrió y cerró: lleva el producto, aún sin soltarlo
    assert pose[2] > 70 + 35                       # producto a Z 70, altura segura a Z 150
    assert pose[0] < 200                           # lejos todavía del descarte (X 400)
    assert m.encendida and m.salida == 1


def test_el_aviso_repetido_no_manda_dos_veces(completo):
    sim, a, m = completo
    m.configurar(0.2)
    t = time.monotonic()
    a.detectado(1, t)
    a.detectado(1, t + 0.1)                        # volvió a verse entero
    esperar(lambda: a._en_curso == 1)
    assert 0.29 <= sim.banda[1][0] - t <= 0.45
    a.detectado(1, time.monotonic())               # ya está yendo
    esperar(lambda: a.totales["retirado"] == 1)
    time.sleep(0.5)
    assert a.totales == {"retirado": 1} and [b[2] for b in sim.banda] == [1, 0, 1]


def test_desaparecido_mientras_espera_al_brazo(completo):
    sim, a, m = completo
    sim.velocidad = 300
    a.detectado(1, time.monotonic())
    esperar(lambda: a._en_curso == 1)
    a.detectado(2, time.monotonic())
    esperar(lambda: a._espera == 2)
    a.producto_fuera(2, time.monotonic(), por_el_borde=False)
    esperar(lambda: a.totales["retirado"] == 1)
    time.sleep(0.3)
    assert a.totales == {"retirado": 1, "no_retirado": 1} and sim.movs() == sim.base + 6
    assert m.salida == 0 and not m.encendida


def test_fallo_del_brazo_deja_la_banda_frenada(completo):
    sim, a, m = completo
    sim.chocar = True
    a.detectado(1, time.monotonic())
    esperar(lambda: a.totales["fallido"] == 1)
    time.sleep(0.3)
    assert m.salida == 0 and not m.encendida and m.motivo


def test_si_no_se_pudo_encender_no_arranca_despues(linea):
    sim, m = linea
    sim.rechaza_banda = True
    with pytest.raises(ErrorRobot):
        m.encender()
    sim.rechaza_banda = False
    esperar(lambda: m.salida == 0)
    assert 1 not in sim.estados()


def test_parametros(linea, tmp_path):
    _, m = linea
    viejo = tmp_path / "viejo.json"                # guardado cuando había tiempo de parada
    viejo.write_text('{"activa": true, "frenar_s": 3.2, "parada_s": 1.2}', encoding="utf-8")
    v = Marcha(m.control, viejo)
    assert v.frenar_s == 3.2
    v.cerrar()
    for malo in (-1, float("nan"), 500):
        with pytest.raises(Rechazado):
            m.configurar(malo)
    otra = Marcha(m.control, tmp_path / "marcha.json")
    assert (otra.frenar_s, otra.encendida) == (0.2, False)
    otra.cerrar()


def test_frena_aunque_el_brazo_se_este_moviendo(completo):
    sim, a, m = completo
    sim.velocidad = 60
    a.detectado(1, time.monotonic())
    esperar(lambda: sim.movs() > sim.base and sim.modo == 7)
    m.encender()
    m.apagar()
    assert [b[1:] for b in sim.banda[-2:]] == [(2, 1), (2, 0)] and sim.modo == 7 and a.activo


def test_aviso_repetido_vale_el_mas_nuevo(linea):
    sim, m = linea
    m.encender()
    t = time.monotonic()
    m.defecto(1, t)
    m.defecto(1, t + 0.2)
    m.defecto(1, t + 0.1)
    assert m.estado()["pendientes"] == 1
    esperar(lambda: m.salida == 0)
    assert sim.banda[1][0] - t >= 0.39
    m.defecto(1, t + 0.3)                          # ya está frenada por él
    assert m.estado()["pendientes"] == 0


def test_motor_avisa_con_la_ultima_imagen_entero():
    avisos = []
    m = SimpleNamespace(on_defect=lambda *x: avisos.append(x), _stop=threading.Event())
    t = SimpleNamespace(id=4, data={})

    def cuadro(hora, borde):
        t.data["last_seen"] = (hora, borde)
        if not borde:
            t.data["whole"] = hora
        LiveEngine._notify_defect(m, t)
    cuadro(1, True)                                # entrando
    cuadro(2, False)
    t.data["final"] = "defect"                     # se decide con el producto entero a la vista
    cuadro(3, False)
    assert avisos == []
    cuadro(4, True)
    cuadro(5, True)
    assert avisos == [(4, 3)]
    cuadro(6, False)                               # el borde parpadeó
    cuadro(7, True)
    assert avisos == [(4, 3), (4, 6)]
    for final, esperado in (("ok", 2), ("defect", 3)):      # decidido cuando ya salía, y nunca visto entero
        t.data = {"final": final}
        cuadro(8, True)
        cuadro(9, True)
        assert len(avisos) == esperado
    assert avisos[-1] == (4, 8)


def test_api_banda(servidor):  # noqa: F811
    app, c, sim = servidor
    h, s = {"X-Dobot": "1"}, app.state.s
    d = {"frenar_s": 0.1}
    assert c.post("/api/robot/parar", headers=h).status_code == 200 and sim.banda == []
    assert c.put("/api/robot/banda", json=d, headers=h).json()["frenar_s"] == 0.1
    assert c.put("/api/robot/banda", json={"frenar_s": -1}, headers=h).status_code == 409
    assert c.post("/api/robot/banda/encender").status_code == 403
    assert c.post("/api/robot/banda/encender", headers=h).json()["salida"] == 1
    s.auto.detectado(1, time.monotonic())          # con el automático apagado no frena
    assert c.get("/api/robot/auto").json()["banda"]["pendientes"] == 0
    assert c.post("/api/robot/parar", headers=h).status_code == 200
    assert sim.banda[-1][1:] == (2, 0) and not c.get("/api/robot/banda").json()["encendida"]
    c.post("/api/robot/banda/encender", headers=h)
    s.shutdown()
    assert sim.banda[-1][1:] == (2, 0)
