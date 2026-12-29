"""Modelo entrenado de la banda vacía. Imágenes SINTÉTICAS (banda modular azul con agujeros): validan la
lógica (sin fantasmas con la grilla corrida, producto detectado con su medida, umbral automático,
validación con cuadros reservados), no la precisión en la banda real."""
import threading
import time

import cv2
import numpy as np
import pytest

from inspection.capture.base import Frame
from inspection.core.config import SegmentationConfig, SystemConfig
from inspection.storage import DataPaths
from inspection.training.belt import BeltTrainer, load_belt_model
from inspection.vision.belt_model import BeltColorModel, split, train_belt_model
from inspection.vision.segment import BeltSegmenter


def belt(dx=0, dy=0, gain=1.0, seed=0):
    img = np.empty((480, 640, 3), np.uint8)
    img[:] = (190, 120, 90)
    yy, xx = np.mgrid[0:480, 0:640]
    holes = (((xx + dx) % 47) < 14) & (((yy + dy) % 18) < 10)
    img[holes] = (170, 225, 220)
    img[:20] = (40, 40, 45)                           # riel oscuro arriba (como en la banda real)
    noise = np.random.default_rng(seed).normal(0, 2.0, img.shape)
    return np.clip(img * gain + noise, 0, 255).astype(np.uint8)


def with_box(img):
    img = img.copy()
    cv2.rectangle(img, (40, 150), (40 + 557, 150 + 132), (90, 160, 200), -1)    # caja kraft (BGR)
    cv2.rectangle(img, (470, 160), (590, 270), (245, 245, 245), -1)             # etiqueta blanca
    return img


def moving(n=24):
    return [belt(3 * i, i, seed=i) for i in range(n)]


def trained(frames=None, **kw):
    cfg = SegmentationConfig(mode="trained", **kw)
    helper = BeltSegmenter(cfg)
    model = train_belt_model(frames or moving(), cfg,
                             lambda d, t, sh: helper.mask_from_distance(d, t, cfg.trained_morph_kernel, sh),
                             helper.segment_mask)
    return BeltSegmenter(cfg, None, model), model


def test_split_reserves_one_in_four():
    tr, va = split(12)
    assert va == [3, 7, 11] and len(tr) == 9 and not set(tr) & set(va)
    assert split(3) == ([0, 1, 2], [])


def test_trained_belt_no_ghosts_on_new_positions_and_exposure():
    seg, model = trained()
    assert model.meta["n_val"] == 6 and model.meta["validated_on"] == "reservados"
    assert model.meta["val_false_fg_pct"] <= 0.2
    # posiciones de la grilla y exposiciones que el modelo no vio
    for dx, dy, g in ((5, 2, 1.0), (23, 9, 1.0), (40, 17, 0.95), (11, 4, 1.05)):
        assert seg.segment(belt(dx, dy, g, seed=99)) == [], (dx, dy, g)


def test_trained_belt_finds_box_with_its_size():
    seg, _ = trained()
    dets = seg.segment(with_box(belt(17, 7, seed=5)))
    assert len(dets) == 1
    assert abs(dets[0].length_px - 558) < 8 and abs(dets[0].width_px - 133) < 8, dets[0].size


def test_manual_threshold_overrides_auto():
    seg, model = trained()
    seg.cfg = seg.cfg.model_copy(update={"trained_threshold": 59.0})
    assert seg.segment(with_box(belt(17, 7))) == []          # umbral absurdo: ya no ve la caja
    assert model.threshold < 59


def test_object_in_training_frames_is_learned_as_belt_warning_case():
    """Si alguien deja un objeto en la banda al grabar, sus colores pasan a ser 'banda' (por eso el aviso)."""
    frames = moving()
    frames = [with_box(f) for f in frames]
    seg, _ = trained(frames)
    assert seg.segment(with_box(belt(17, 7))) == []


def test_without_model_trained_mode_falls_back_to_belt_colors():
    seg = BeltSegmenter(SegmentationConfig(mode="trained"), belt())
    assert not seg.trained_mode and seg.color_mode and seg.effective_mode == "belt_colors"


def test_model_roundtrip(tmp_path):
    _, model = trained()
    p = tmp_path / "m.npz"
    model.save(p)
    m2 = BeltColorModel.load(p)
    assert m2.threshold == model.threshold
    img = belt(9, 3)
    from inspection.vision.belt_model import lab_u8
    assert np.allclose(m2.distance(lab_u8(img, 2)), model.distance(lab_u8(img, 2)), atol=0.05)


class FakeBuffer:
    """Entrega una banda que avanza, como la cámara (index creciente)."""
    def __init__(self, fps=30.0):
        self.i, self.period = 0, 1 / fps

    def wait_newer(self, last, timeout):
        time.sleep(self.period)
        self.i += 1
        return Frame(belt(2 * self.i, self.i // 2, seed=self.i), self.i, time.monotonic(), time.time(), None)


def run_trainer(tr, **kw):
    tr.start(**kw)
    tr._thread.join(30)
    st = tr.status()
    assert st["state"] == "done", st
    return st


def test_belt_trainer_end_to_end(tmp_path):
    cfg = SystemConfig()
    cfg.segmentation = SegmentationConfig(mode="belt_colors", trained_fps=10)
    paths = DataPaths(tmp_path)
    seg = BeltSegmenter(cfg.segmentation, None)
    installed = []
    tr = BeltTrainer(cfg, paths, FakeBuffer(), seg, installed.append)
    st = run_trainer(tr, seconds=2.0)
    rep = st["report"]
    assert 15 <= rep["new_frames"] <= 21 and rep["n_val"] >= 3 and rep["movement"] > 3
    assert rep["warnings"] == [] and installed
    assert paths.belt_model.is_file() and paths.belt_reference.is_file()
    assert len(list(paths.belt_frames.glob("*.png"))) == rep["new_frames"]
    assert load_belt_model(paths.belt_model).threshold == rep["threshold"]
    seg.cfg = seg.cfg.model_copy(update={"mode": "trained"})
    assert seg.trained_mode and len(seg.segment(with_box(belt(17, 7)))) == 1
    # agregar otra sesión: entrena con todos los cuadros guardados
    st2 = run_trainer(tr, seconds=2.0, append=True)
    assert st2["report"]["n_frames"] == rep["new_frames"] + st2["report"]["new_frames"]


def test_belt_trainer_warns_when_belt_is_still(tmp_path):
    class Still(FakeBuffer):
        def wait_newer(self, last, timeout):
            time.sleep(self.period)
            self.i += 1
            return Frame(belt(0, 0, seed=self.i), self.i, time.monotonic(), time.time(), None)
    cfg = SystemConfig()
    cfg.segmentation = SegmentationConfig(trained_fps=10)
    tr = BeltTrainer(cfg, DataPaths(tmp_path), Still(), BeltSegmenter(cfg.segmentation), None)
    st = run_trainer(tr, seconds=2.0)
    assert any("quieta" in w for w in st["report"]["warnings"])
