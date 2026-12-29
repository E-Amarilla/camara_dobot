"""De punta a punta: video con producto sano, defectuoso y sano -> el brazo (simulado) retira solo el
defectuoso, en cuanto se frena la banda. Usa la red real y ningún robot real."""
import time

import cv2
import numpy as np
import pytest
from fastapi.testclient import TestClient

from api.app import create_app
from dobot.robot import Robot
from inspection.core.config import SystemConfig
from tests.dobot.simulador import Simulador
from tests.test_automatico import preparar
from tests.test_pipeline import png, product, wait_job

pytestmark = pytest.mark.slow
DELAY = 0.5      # deja parte del producto todavía a la vista cuando sale el brazo


def test_solo_se_retira_el_defectuoso(tmp_path):
    video, vacio = tmp_path / "banda.mp4", np.full((480, 640, 3), 245, np.uint8)
    vw = cv2.VideoWriter(str(video), cv2.VideoWriter_fourcc(*"mp4v"), 30.0, (640, 480))
    for _ in range(150):
        vw.write(vacio)
    for k, defecto in enumerate((False, True, False)):
        for cx in range(-240, 880, 12):
            vw.write(product(500 + k, defecto, at=(cx, 240)))
        for _ in range(25):
            vw.write(vacio)
    for _ in range(90):
        vw.write(vacio)
    vw.release()
    sim = Simulador(velocidad=3000)
    cfg = SystemConfig.model_validate({
        "data_dir": str(tmp_path / "data"), "anomaly": {"cv_folds": 3, "min_train_samples": 3},
        "camera": {"type": "video_file", "video_path": str(video), "video_loop": True},
        "live": {"count_on": "live", "live_min_frames": 3, "max_speed_px": 20}})
    h = {"X-Dobot": "1"}
    with TestClient(create_app(cfg, connect_robot=lambda: Robot("127.0.0.1", sim.puerto)),
                    base_url="http://127.0.0.1", client=("127.0.0.1", 1)) as c:
        s = c.app.state.s
        sid = c.post("/api/skus", json={"code": "T1", "name": "x"}).json()["id"]
        c.post(f"/api/skus/{sid}/samples/upload",
               files=[("files", (f"s{i}.png", png(product(i)), "image/png")) for i in range(8)])
        assert wait_job(c, c.post(f"/api/skus/{sid}/train", json={}).json()["id"])["status"] == "done"
        preparar(s.robot)
        c.post("/api/robot/habilitar", headers=h)
        c.post("/api/robot/espera", json={"velocidad": 500}, headers=h)
        c.put("/api/robot/auto", json={"velocidad": 500}, headers=h)
        assert c.post("/api/robot/auto/activar", headers=h).status_code == 200

        c.put("/api/robot/banda", json={"frenar_s": DELAY}, headers=h)
        assert c.post("/api/robot/banda/encender", headers=h).status_code == 200

        avisos, salidas = [], []
        aviso, ciclo = s.auto.producto_fuera, s.robot.ciclo

        def ver_aviso(producto, visto, borde):
            avisos.append((producto, visto, borde))
            aviso(producto, visto, borde)

        def ver_ciclo(*a, **k):
            salidas.append(time.monotonic())
            return ciclo(*a, **k)
        s.live_engine().on_defect_gone, s.robot.ciclo = ver_aviso, ver_ciclo
        enteros, defecto_banda = [], s.live.on_defect

        def ver_entero(producto, hora):
            enteros.append((producto, hora))
            defecto_banda(producto, hora)
        s.live.on_defect = ver_entero

        assert c.post("/api/live/start", json={"sku_mode": "fixed", "sku_id": sid}).status_code == 200
        limite = time.monotonic() + 45
        while time.monotonic() < limite and not (
                s.auto.totales["retirado"] and s.live.counts["ok"] >= 2):
            time.sleep(0.05)
        st, auto = c.get("/api/live/status").json(), s.auto.estado()
        c.post("/api/live/stop")
        banda = list(sim.banda)
    sim.cerrar()
    assert [b[1:] for b in banda] == [(2, 1), (2, 0), (2, 1)]     # solo el defectuoso frena la banda
    assert [e[0] for e in enteros] == [avisos[0][0]]
    print(f"\nentero por última vez {avisos[0][1] - enteros[0][1]:.3f} s antes de dejar de verse; "
          f"frenó {banda[1][0] - enteros[0][1]:.3f} s después (delay 0,5)")
    assert avisos[0][1] - enteros[0][1] > 0.3                  # tarda en terminar de salir de la imagen
    assert DELAY <= banda[1][0] - enteros[0][1] <= DELAY + 0.15
    assert 0 <= salidas[0] - banda[1][0] <= 0.1                # el brazo sale con el freno
    assert banda[1][0] < salidas[0] < banda[2][0]      # arranca después de que el brazo salió a buscarlo
    assert st["counts"].get("defect") == len(avisos) == len(salidas) == 1, (st["counts"], avisos)
    assert st["counts"]["ok"] >= 2, st["counts"]
    assert auto["totales"] == {"retirado": 1} and avisos[0][2]
    defecto = next(r for r in st["recent"] if r["decision"] == "defect")
    assert auto["historial"][0]["producto"] == defecto["track_id"]
    print(f"el brazo salió {salidas[0] - banda[1][0]:.3f} s después de frenar la banda")
