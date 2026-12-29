"""Entrenamiento de la banda vacía desde la interfaz: graba, entrena, valida e instala el modelo.

Corre en un hilo propio (no bloquea la captura ni el vivo). El modelo nuevo reemplaza al anterior de una
sola vez, ya con su tabla calculada. Los cuadros quedan en data/calibration/belt_frames (a la resolución
de la segmentación) para poder agregar sesiones con otra luz y reentrenar con todo.
"""
from __future__ import annotations

import logging
import threading
import time
from pathlib import Path

import cv2
import numpy as np

from inspection.storage import read_image, write_image
from inspection.vision.belt_model import BeltColorModel, train_belt_model

log = logging.getLogger(__name__)


class BeltTrainer:
    def __init__(self, cfg, paths, buffer, segmenter, on_installed=None) -> None:
        self.cfg = cfg
        self.paths = paths
        self.buffer = buffer
        self.segmenter = segmenter
        self.on_installed = on_installed
        self._lock = threading.Lock()
        self._thread: threading.Thread | None = None
        self._status: dict = {"state": "idle"}

    def status(self) -> dict:
        with self._lock:
            return dict(self._status)

    def _set(self, **kw) -> None:
        with self._lock:
            self._status.update(kw)

    @property
    def running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def start(self, seconds: float | None = None, append: bool = False) -> None:
        if self.running:
            raise RuntimeError("Ya hay un entrenamiento de banda en curso")
        sc = self.cfg.segmentation
        seconds = float(seconds or sc.trained_seconds)
        with self._lock:
            self._status = {"state": "recording", "progress": 0.0, "seconds": seconds, "append": append,
                            "started_at": time.time()}
        self._thread = threading.Thread(target=self._run, args=(seconds, append), name="belt-train", daemon=True)
        self._thread.start()

    # ---------------- pasos ----------------
    def _record(self, seconds: float) -> tuple[list[np.ndarray], int | None]:
        sc = self.cfg.segmentation
        period = 1.0 / sc.trained_fps
        frames, with_objects, last = [], 0, -1
        # aviso de banda no vacía sólo si la segmentación vigente ya está calibrada para esta banda
        # (sin referencia, en una banda con agujeros la grilla misma da fantasmas)
        check = self.segmenter.effective_mode in ("trained", "belt_colors")
        t0 = time.monotonic()
        next_t = t0
        while (now := time.monotonic()) - t0 < seconds:
            f = self.buffer.wait_newer(last, timeout=2.0)
            if f is None:
                raise RuntimeError("La cámara dejó de entregar imágenes durante la grabación")
            last = f.index
            if now < next_t:
                continue
            next_t += period
            frames.append(f.image.copy())
            if check and self.segmenter.segment(f.image):
                with_objects += 1
            self._set(progress=round(min(1.0, (now - t0) / seconds), 3), frames=len(frames))
        return frames, (with_objects if check else None)

    def _stored_frames(self) -> list[Path]:
        d = self.paths.belt_frames
        return sorted(d.glob("*.png")) if d.is_dir() else []

    def _run(self, seconds: float, append: bool) -> None:
        sc = self.cfg.segmentation
        try:
            new, with_objects = self._record(seconds)
            self._set(state="training", progress=1.0)
            d = sc.downscale
            small = [cv2.resize(f, (f.shape[1] // d, f.shape[0] // d), interpolation=cv2.INTER_AREA) for f in new]
            old_paths = self._stored_frames() if append else []
            old = [img for p in old_paths if (img := read_image(p)) is not None and img.shape == small[0].shape]
            pool = (old + small)[-sc.trained_max_frames:]
            # Se entrena a resolución de segmentación: los cuadros ya están reducidos -> downscale 1
            cfg1 = sc.model_copy(update={"downscale": 1})
            from inspection.vision.segment import BeltSegmenter
            helper = BeltSegmenter(cfg1)
            shape_full = new[0].shape[:2]

            def mask_fn(dist, thr, shape):
                return helper.mask_from_distance(dist, thr, max(1, sc.trained_morph_kernel // d), shape)

            def segment_fn(m, shape):
                # filtros de área en fracción del cuadro: iguales a cualquier resolución
                return helper.segment_mask(m, shape)

            model = train_belt_model(pool, cfg1, mask_fn, segment_fn)
            model.meta.update(downscale=d, frame_shape=list(shape_full), sessions_appended=append,
                              new_frames=len(new), frames_with_objects=with_objects,
                              warnings=self._warnings(model.meta, with_objects, len(new)))
            # guardar: cuadros, modelo y una referencia (mediana de la sesión, para la corrección fotométrica)
            fd = self.paths.belt_frames
            fd.mkdir(parents=True, exist_ok=True)
            if not append:
                for p in self._stored_frames():
                    p.unlink(missing_ok=True)
            stamp = time.strftime("%Y%m%d_%H%M%S")
            for i, img in enumerate(small):
                write_image(fd / f"{stamp}_{i:03d}.png", img)
            keep = self._stored_frames()
            for p in keep[:max(0, len(keep) - sc.trained_max_frames)]:
                p.unlink(missing_ok=True)
            model.save(self.paths.belt_model)
            ref = np.median(np.stack(new[::max(1, len(new) // 15)]), axis=0).astype(np.uint8)
            write_image(self.paths.belt_reference, ref)
            self.segmenter.set_reference(ref)
            self.segmenter.set_belt_model(model)
            if self.on_installed:
                self.on_installed(model)
            self._set(state="done", report=model.meta)
            log.info("Banda entrenada: %s", model.meta)
        except Exception as exc:  # noqa: BLE001
            log.exception("Entrenamiento de banda")
            self._set(state="error", error=str(exc))

    @staticmethod
    def _warnings(meta: dict, with_objects: int | None, n_new: int) -> list[str]:
        w = []
        if meta["movement"] < 3.0:
            w.append("La banda parece quieta: el modelo vio una sola posición de la grilla. Grabe con la banda en marcha.")
        if with_objects is not None and with_objects > max(1, n_new // 10):
            w.append(f"La segmentación anterior vio objetos en {with_objects} de {n_new} cuadros: "
                     "confirme que la banda estaba vacía (lo que haya pasado se aprendió como banda).")
        if meta["n_val"] == 0:
            w.append("Muy pocos cuadros: el umbral no se validó con cuadros independientes.")
        return w


def load_belt_model(path: Path) -> BeltColorModel | None:
    try:
        return BeltColorModel.load(path)
    except Exception:  # noqa: BLE001
        log.exception("No se pudo leer el modelo de banda %s", path)
        return None
