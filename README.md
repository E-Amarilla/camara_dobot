# Sistema de inspección de calidad — mortadelas empaquetadas

Motor de inspección visual local (sin servicios en la nube) para productos sobre banda transportadora.
Todo se opera desde la interfaz web: calibrar, cargar referencias, entrenar, probar, inspeccionar en vivo,
revisar resultados y ver métricas medidas.

## Instalación

```powershell
py -3.13 -m venv venv
venv\Scripts\python -m pip install torch==2.14.1 torchvision==0.29.1 --index-url https://download.pytorch.org/whl/cu126
venv\Scripts\python -m pip install -r requirements.txt
```

## Uso

```powershell
venv\Scripts\python -m tools.run_server            
# interfaz en http://<ip-del-equipo>:8000
venv\Scripts\python -m tools.run_server --video data\recordings\archivo.mp4   
# sin cámara: reproduce un video
venv\Scripts\python -m tools.list_cameras --backend dshow                     
# cámaras y FPS real
venv\Scripts\python -m pytest                       
# tests (incluye entrenamiento real y conteo en vivo, ~2 min)
venv\Scripts\python -m pytest -m "not slow"         
# tests rápidos
```

Sin login ni PIN (decisión del 2026-12-22): **usar solo en la red local, nunca expuesto a Internet.**

## Flujo en la interfaz

1. **Cámara y calibración** — vista "Máscara" para ajustar la separación producto/banda, captura de la banda
   vacía de referencia, escala en mm/px (con un producto de largo conocido), línea de conteo, grabación de video.
2. **Productos y entrenamiento** — alta de SKU; por SKU: sacar fotos con la webcam (botón o barra espaciadora),
   subir imágenes o extraer cuadros de un video, marcar sano/defectuoso y entrenamiento/prueba.
   "Entrenar después de cada carga" reentrena automáticamente; si no, botón "Entrenar ahora".
   El resultado muestra cada muestra frente al umbral; el umbral se arrastra y las tasas se recalculan.
3. **Probar con imágenes** — imágenes sueltas o una foto de la cámara: decisión, puntaje, mapa de anomalía.
4. **Inspección en vivo** — seguimiento, análisis en varios cuadros por producto y conteo único por línea virtual.
- **Registros** — un registro por producto; revisión del operador (conforme / con defecto), exportar CSV,
  agregar un recorte a las referencias del SKU.
- **Métricas y validación** — precisión, recall y falso rechazo medidos con las revisiones; histograma de
  puntaje/umbral; exactitud de identificación de SKU con imágenes de prueba; exactitud de conteo frente a un
  conteo manual.

## Qué se mide y qué no

- **Umbral**: cuantil 99 % de los puntajes de imágenes sanas *fuera de muestra* (validación cruzada) × (1 + margen).
- **Falso rechazo (prueba)**: imágenes sanas que el modelo nunca vio. Si salen del mismo video que el
  entrenamiento, la interfaz advierte que puede ser optimista.
- **Recall real**: solo con defectos reales cargados. Los defectos *sintéticos* (corte, agujero, explosión,
  etiqueta tapada) solo verifican sensibilidad y se muestran rotulados como sintéticos.
- El conteo en vivo está validado con un video sintético (3 productos cruzando, 3 contados, 0 perdidos);
  falta validarlo con video real de la banda.

## Procesamiento de imagen (versión 2)

Un único camino (`inspection/vision/pipeline.py`) para muestras, entrenamiento, pruebas e inspección en vivo:

1. **Segmentación** contra la banda vacía. Modo recomendado para la banda modular: **Entrenada**
   (Calibración › Entrenamiento de la banda vacía, `inspection/vision/belt_model.py`). Se graban unos segundos
   de la banda vacía en marcha; se aprende una tabla de colores de banda (histograma Lab con ±8 % de brillo) y
   el umbral se mide en uno de cada 4 cuadros, que se reservan para eso: es el menor umbral sin productos
   fantasma, más un margen. «Agregar sesión» suma cuadros con otra luz.
   En vivo cuesta una lectura de tabla por píxel (~1,6 ms por cuadro, contra ~14 ms del k-means de una foto).
   Medido el 2026-12-28 con 5 cuadros reales: distancia de la banda p99,9 = 4,0 contra p5 = 13,3 en la caja; con
   el k-means, banda 20,9 contra caja 25,7 (p1). Son pocos cuadros: es una señal, no una medida de precisión.
2. **Ajuste del rectángulo del SKU** (`fit.py`): al entrenar se mide el tamaño típico del producto (mediana de
   sus fotos sanas) y en cada imagen se busca dónde cae ese rectángulo de tamaño fijo. Así una mano o una
   sombra pegada no deforman el recorte ni bloquean la inspección. Lo que queda fuera del rectángulo se marca
   como zona de contacto.
3. **Controles con motivo explícito**: `borde` (producto incompleto en el cuadro), `forma` (fragmento o
   producto tapado: el rectángulo no queda cubierto), `desenfoque`, `sin_cuadros`, `obstruido` (la anomalía
   está justo donde una mano u objeto toca el producto: no se juzga, nunca se da por bueno).
4. **Recorte normalizado** y **corrección fotométrica** contra la banda vacía (la webcam ajusta exposición y
   balance de blancos sola; no se pueden fijar).
5. **Control de tamaño** (por SKU): al entrenar se guarda el área y el largo medianos de las sanas y cuánto
   varían, por medida. Límites = lo más extremo visto en las sanas ± tolerancia (Calibración › Segmentación):
   área o largo por debajo -> defecto `tamaño` (faltante, 5 % por defecto); largo por encima -> defecto
   `excedente` (3 % por defecto; sólo el largo, porque mano y sombra agrandan área y ancho). Medido en planta:
   el área de sanas varía hasta 13 % con el mismo largo (zona clara del envase), por eso cada medida tiene
   su propio rango. Los modelos entrenados antes no tienen la referencia: reentrenar.
   Validado sólo con imágenes sintéticas.
6. **Calidad del cuadro**: nitidez, cobertura, relleno, centrado. En vivo se juntan los mejores cuadros de
   cada producto (disparo por software) y se decide una vez: al cruzar la línea, al salir del cuadro o —modo «En vivo, sin línea»— apenas el
   producto juntó N cuadros completos (por defecto 3). En ese modo un producto cuyo seguimiento se corta y
   se retoma puede contarse dos veces: la línea es más segura para el conteo.

Al entrenar, **todos los recortes se regeneran desde las imágenes originales** con este procesamiento.
Las muestras sin original (recortes de versiones anteriores) no se usan; el resultado del entrenamiento lo
informa. Los registros nuevos guardan el cuadro completo, así "agregar al dataset" queda regenerable.

**Límite físico medido**: el producto ocupa ~555 de 640 píxeles de ancho (87 %). Si avanza a lo largo,
está completo en el cuadro sólo unos 85 píxeles de recorrido: a velocidad de mano eso son 1–3 cuadros
utilizables. Subir la cámara para que ocupe como mucho el 60 % del ancho es lo que más reduce los
"no inspeccionado" por `borde` (a costa de algo de resolución por milímetro).

## Arquitectura

- `inspection/capture` — `FrameSource` (interfaz), webcam OpenCV y reproductor de video, hilo de captura con
  buffer de un frame y reconexión. Una cámara industrial se integra implementando `FrameSource`.
- `inspection/vision` — segmentación sobre banda blanca (Lab), ajuste del rectángulo del SKU, recorte
  normalizado, corrección fotométrica y motivos (`pipeline.py`).
- `inspection/anomaly` — PatchCore (wide_resnet50_2, ImageNet) y defectos sintéticos de verificación.
- `inspection/training` — entrenamiento por SKU en segundo plano, una versión nueva por entrenamiento.
- `inspection/engine` — identificación de SKU + puntaje (`analyzer`), tracking, motor en vivo.
  En vivo hay tres hilos: captura, seguimiento/conteo (todos los frames) e inferencia (cola acotada), para que
  la red nunca frene el seguimiento.
- `inspection/storage` — SQLite (WAL) + imágenes en `data/`.
- `api/` (FastAPI) y `web/` (interfaz sin dependencias externas).

## Cámara actual (medido 2026-12-22)

"USB2.0 PC CAMERA" (18EC:3399): **640×480 máx. a 30 FPS**, sin exposición ni foco manual. Se selecciona por
nombre/VID:PID (el índice cambia entre backends). A 50 cm, ~0,8 mm/píxel estimado: suficiente para roturas y
explosiones grandes; cortes finos (< 3–4 mm) deberán medirse.

## Configuración

`config/system.yaml` (sistema). Lo ajustado desde Calibración se guarda en `data/settings.json`. Umbral y margen
por SKU se guardan en la base de datos.

## Rendimiento del equipo

- `performance` en `config/system.yaml`: cuDNN benchmark (recorte de tamaño fijo), prioridad alta del proceso,
  lote de inferencia en vivo = todos los cuadros de un producto en una pasada, precalentamiento de cada tamaño
  de lote al iniciar el vivo. El preprocesamiento sube los recortes a la GPU en uint8 (resultado idéntico).
- **Análisis anticipado** (2026-12-23): en vivo, cada cuadro se analiza apenas entra al pool, mientras el
  producto pasa; los cuadros de una decisión tienen prioridad y los que salieron del pool se descartan sin
  analizar. Se decide con los mismos cuadros que antes. Medido con el video sintético (GPU): latencia hasta
  la decisión 379 -> 136-178 ms (línea), 309 -> 192-241 ms (vivo N=3), 420 -> 69-113 ms (vivo N=10).
- Banco de memoria: 15000 parches (v27). Lote de inferencia en vivo: 5 (-6 % por cuadro frente a 2).
  119 recortes reales: diferencia máxima de puntaje 2e-6, ninguna decisión distinta.
- La GPU de la notebook se frena por TEMPERATURA tras unos minutos de carga continua (77 °C,
  sw_thermal_slowdown, 1366 -> 265-500 MHz). Para comparar tiempos, alternar las versiones en el mismo proceso.
- `python -m tools.bench_inference` mide ms por producto según lote y cuDNN, con el modelo activo y recortes
  reales. Ocupa la GPU: no correrlo con la inspección en vivo en marcha.
- **Medido 2026-12-23:** la GPU de la notebook quedó limitada a 10 W (P8, 139 MHz bajo carga, máximo 1911 MHz)
  y el análisis pasó de ~130 ms a >1 s por cuadro. La interfaz en vivo lo avisa (lee `nvidia-smi`). Se corrige
  en el equipo, no en el programa: cargador conectado, Windows en «Mejor rendimiento», modo rendimiento del
  fabricante, Panel de control de NVIDIA › «Preferir rendimiento máximo», buena ventilación.

