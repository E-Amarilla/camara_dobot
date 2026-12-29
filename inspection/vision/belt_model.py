"""Modelo entrenado de la banda vacía (modo de segmentación "trained").

Se graban unos segundos de la banda vacía EN MARCHA (todas las posiciones de la grilla, sombras de los
agujeros, tornillos, bordes y el riel que se vea) y se aprende qué colores son banda:

  1. Histograma 3D de colores Lab (L en 32 niveles, a y b en 64) de todos los píxeles de los cuadros de
     entrenamiento, más copias con el brillo ±`brightness_aug` (la webcam ajusta sola la exposición).
     Los colores muy raros (< `min_count_frac` del total: polvo, una mano que pasó) se descartan.
  2. Tabla de búsqueda: para cada color posible, la distancia (Lab, con el brillo ponderado) al color de
     banda visto más cercano. En vivo, cada píxel es UNA lectura de la tabla: no depende de dónde esté la
     grilla y cuesta ~1,5 ms por cuadro (el k-means de "belt_colors" ~14 ms, medido 2026-12-28).
  3. Umbral automático medido en cuadros RESERVADOS (uno de cada `VAL_EVERY`, no usados para aprender):
     el menor umbral con el que esos cuadros de banda vacía no dan ningún producto fantasma, más un margen.

Medido 2026-12-28 en 5 cuadros reales de la banda azul con caja kraft (2 reservados): distancia de la banda
p99,9 = 4,0 (máx 9,6) frente a producto p5 = 13,3; con el k-means: banda p99,9 = 20,9 frente a producto
p1 = 25,7. Pocos cuadros: es una señal, no una medida de precisión.
"""
from __future__ import annotations

import json
import time
from dataclasses import dataclass, field
from pathlib import Path

import cv2
import numpy as np

# Cuantización del color (corrimientos de bits sobre Lab de 8 bits de OpenCV)
Q_L, Q_AB = 3, 2
N_L, N_AB = 256 >> Q_L, 256 >> Q_AB
N_BINS = N_L * N_AB * N_AB
VAL_EVERY = 4            # uno de cada 4 cuadros se reserva para validar
MAX_DIST = 60.0          # la tabla satura acá (un color así de lejos es producto seguro)
MODEL_VERSION = 1


def lab_u8(img: np.ndarray, downscale: int) -> np.ndarray:
    """Lab de 8 bits a resolución reducida, con el mismo suavizado que el resto de la segmentación."""
    if downscale > 1:
        img = cv2.resize(img, (img.shape[1] // downscale, img.shape[0] // downscale), interpolation=cv2.INTER_AREA)
    img = cv2.GaussianBlur(img, (0, 0), 1.0)
    return cv2.cvtColor(img, cv2.COLOR_BGR2LAB)


def bin_index(lab: np.ndarray) -> np.ndarray:
    l = lab[..., 0].astype(np.int32) >> Q_L
    return (l * N_AB + (lab[..., 1] >> Q_AB)) * N_AB + (lab[..., 2] >> Q_AB)


def accumulate(counts: np.ndarray, lab: np.ndarray, brightness_aug: float) -> None:
    counts += np.bincount(bin_index(lab).ravel(), minlength=N_BINS)
    if brightness_aug > 0:
        for f in (1 - brightness_aug, 1 + brightness_aug):
            v = lab.copy()
            v[..., 0] = np.clip(lab[..., 0].astype(np.float32) * f, 0, 255).astype(np.uint8)
            counts += np.bincount(bin_index(v).ravel(), minlength=N_BINS)


def build_lut(counts: np.ndarray, l_weight: float, min_count_frac: float, chunk: int = 2048) -> np.ndarray:
    """Distancia de cada color (centro de su celda) al color de banda visto más cercano."""
    total = float(counts.sum())
    occ = np.nonzero(counts >= max(2.0, min_count_frac * total))[0]
    if len(occ) == 0:
        raise ValueError("No hay colores de banda suficientes para entrenar")
    gl, ga, gb = np.meshgrid(np.arange(N_L), np.arange(N_AB), np.arange(N_AB), indexing="ij")
    cen = np.stack([(gl.ravel() + 0.5) * (1 << Q_L) * l_weight,
                    (ga.ravel() + 0.5) * (1 << Q_AB), (gb.ravel() + 0.5) * (1 << Q_AB)], 1).astype(np.float32)
    oc = cen[occ]
    oc2 = (oc * oc).sum(1)[None]
    lut = np.empty(N_BINS, np.float32)
    for i in range(0, N_BINS, chunk):
        c = cen[i:i + chunk]
        d2 = (c * c).sum(1)[:, None] - 2.0 * (c @ oc.T) + oc2
        lut[i:i + chunk] = np.sqrt(np.maximum(d2.min(1), 0.0))
    lut[occ] = 0.0
    return np.minimum(lut, MAX_DIST)


@dataclass
class BeltColorModel:
    counts: np.ndarray                 # histograma (N_BINS,) int64
    meta: dict = field(default_factory=dict)
    lut: np.ndarray | None = None

    def ensure_lut(self) -> np.ndarray:
        if self.lut is None:
            self.lut = build_lut(self.counts, self.meta["l_weight"], self.meta["min_count_frac"])
        return self.lut

    @property
    def threshold(self) -> float:
        return float(self.meta["threshold"])

    def distance(self, lab: np.ndarray) -> np.ndarray:
        return self.ensure_lut()[bin_index(lab)]

    def save(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp.npz")
        np.savez_compressed(tmp, counts=self.counts.astype(np.int64), lut=self.ensure_lut().astype(np.float16),
                            meta=np.frombuffer(json.dumps(self.meta).encode("utf-8"), np.uint8))
        tmp.replace(path)

    @classmethod
    def load(cls, path: Path) -> "BeltColorModel | None":
        if not path.is_file():
            return None
        with np.load(path) as z:
            meta = json.loads(bytes(z["meta"]).decode("utf-8"))
            if meta.get("version") != MODEL_VERSION:
                return None
            return cls(z["counts"].astype(np.int64), meta, z["lut"].astype(np.float32))


def split(n: int) -> tuple[list[int], list[int]]:
    """Índices de entrenamiento y de validación (uno de cada VAL_EVERY; con menos de 4 cuadros, ninguno)."""
    if n < VAL_EVERY:
        return list(range(n)), []
    val = [i for i in range(n) if i % VAL_EVERY == VAL_EVERY - 1]
    return [i for i in range(n) if i not in val], val


def movement(frames: list[np.ndarray]) -> float:
    """Mayor diferencia media de gris respecto del primer cuadro (0-255). Banda quieta ~ ruido (< 3)."""
    g = [cv2.cvtColor(cv2.resize(f, (160, 120), interpolation=cv2.INTER_AREA), cv2.COLOR_BGR2GRAY).astype(np.float32)
         for f in frames]
    return max((float(np.abs(x - g[0]).mean()) for x in g[1:]), default=0.0)


def train_belt_model(frames: list[np.ndarray], seg_cfg, mask_fn, segment_fn) -> BeltColorModel:
    """Entrena con `frames` (BGR, banda vacía) y elige el umbral con los cuadros reservados.

    mask_fn(dist, thr, shape) -> máscara binaria a resolución completa (la misma limpieza que en vivo);
    segment_fn(mask, shape) -> detecciones (con los mismos filtros de área que en vivo)."""
    t0 = time.perf_counter()
    if len(frames) < 2:
        raise ValueError("Se necesitan al menos 2 cuadros de la banda vacía")
    d = seg_cfg.downscale
    labs = [lab_u8(f, d) for f in frames]
    tr, va = split(len(frames))
    counts = np.zeros(N_BINS, np.int64)
    for i in tr:
        accumulate(counts, labs[i], seg_cfg.trained_brightness_aug)
    meta = {"version": MODEL_VERSION, "l_weight": seg_cfg.trained_l_weight,
            "min_count_frac": seg_cfg.trained_min_count_frac, "brightness_aug": seg_cfg.trained_brightness_aug,
            "downscale": d, "n_frames": len(frames), "n_train": len(tr), "n_val": len(va),
            "frame_shape": list(frames[0].shape[:2])}
    model = BeltColorModel(counts, meta)
    model.ensure_lut()
    meta["n_colors"] = int((counts >= max(2.0, seg_cfg.trained_min_count_frac * counts.sum())).sum())

    # Umbral: el menor con el que NINGÚN cuadro reservado da un producto fantasma ni manchas > 0,2 %
    check = va or tr
    dists = [model.distance(labs[i]) for i in check]
    allv = np.concatenate([x.ravel() for x in dists])
    meta["val_p999"] = round(float(np.percentile(allv, 99.9)), 2)
    meta["val_max"] = round(float(allv.max()), 2)
    base = None
    for t in np.arange(max(2.0, round(meta["val_p999"] * 2) / 2), MAX_DIST, 0.5):
        ok = True
        for i, dist in zip(check, dists):
            m = mask_fn(dist, float(t), frames[i].shape[:2])
            if (m > 0).mean() > 0.002 or segment_fn(m, frames[i].shape[:2]):
                ok = False
                break
        if ok:
            base = float(t)
            break
    if base is None:
        raise ValueError("Ni con el umbral máximo la banda vacía queda limpia: ¿había un objeto sobre la banda?")
    thr = round(base + seg_cfg.trained_margin, 2)
    meta["threshold_base"] = base
    meta["threshold"] = thr
    # Resultado con el umbral final en los cuadros reservados
    fg = [float((mask_fn(dist, thr, frames[i].shape[:2]) > 0).mean()) for i, dist in zip(check, dists)]
    meta["val_false_fg_pct"] = round(100 * max(fg), 4)
    meta["validated_on"] = "reservados" if va else "entrenamiento (pocos cuadros: sin validación independiente)"
    meta["movement"] = round(movement(frames), 2)
    meta["train_s"] = round(time.perf_counter() - t0, 2)
    t1 = time.perf_counter()
    for _ in range(10):
        model.distance(lab_u8(frames[0], d))
    meta["ms_per_frame"] = round((time.perf_counter() - t1) * 100, 2)
    meta["created_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
    return model
