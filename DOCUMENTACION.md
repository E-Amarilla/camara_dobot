# Documentación del sistema de inspección visual

Sistema de inspección de calidad para mortadelas empaquetadas que pasan por una banda transportadora.
Una cámara USB toma la imagen. El programa separa cada producto de la banda, lo sigue mientras cruza el
cuadro, lo identifica (SKU), busca defectos con un modelo de anomalías entrenado solo con productos sanos y
lo cuenta **una sola vez**. Todo corre en el equipo local (sin nube) y se opera desde una interfaz web.

---

## 1. Tecnologías

| Área | Tecnología | Para qué se usa |
|---|---|---|
| Lenguaje | **Python 3.13** (entorno `.venv`) | Todo el motor y el servidor |
| Visión por computadora | **OpenCV** (`opencv-python`) | Captura de la cámara, color Lab, máscaras, contornos, rectángulos rotados, recortes, video |
| Cálculo numérico | **NumPy** | Imágenes como matrices, histogramas, tablas de búsqueda |
| Red neuronal | **PyTorch + torchvision** (CUDA 12.6) | Red `wide_resnet50_2` preentrenada en ImageNet: extrae características para PatchCore y para identificar el SKU |
| Detección de anomalías | **PatchCore** (implementación propia sobre PyTorch) | Aprende cómo es un producto sano y puntúa lo que se aparta de eso |
| Servidor web / API | **FastAPI** + **Uvicorn** | API REST, WebSocket de métricas, video en vivo (MJPEG) |
| Validación de configuración | **Pydantic** + **PyYAML** | Lee `config/system.yaml` y valida cada parámetro |
| Base de datos | **SQLite** (modo WAL) con **SQLAlchemy** | SKU, muestras, versiones de modelo, sesiones e inspecciones |
| Interfaz | **HTML + CSS + JavaScript puro** (`web/`) | Sin frameworks ni dependencias externas |
| Cámaras | `cv2_enumerate_cameras` | Busca la webcam por nombre o VID:PID, no por índice |
| Sistema | `psutil`, `nvidia-smi` | Uso de CPU/memoria, prioridad del proceso, estado y potencia de la GPU |
| Pruebas | **pytest** + `httpx` | Pruebas automáticas, incluido entrenamiento real y conteo en vivo |
| Carga de archivos | `python-multipart` | Subida de imágenes y videos desde la interfaz |

Las versiones exactas están fijadas en `requirements.txt`.

**Hardware actual:**
- **Cámara:** webcam USB "USB2.0 PC CAMERA" (18EC:3399). Da como máximo 640×480 a 30 FPS y no permite fijar la exposición ni el foco a mano.
- **GPU:** NVIDIA GTX 1050 de 3 GB. Si no hay GPU, el programa sigue funcionando en CPU, más lento.

---

## 2. Estructura del proyecto

```
proy_camara/
├── api/                  Servidor FastAPI
│   ├── app.py            Rutas de cámara, calibración, banda, vivo, métricas
│   ├── routes_data.py    Rutas de SKU, muestras, entrenamiento, pruebas, registros
│   └── state.py          Estado de la aplicación (crea y conecta todos los componentes)
├── inspection/           Motor de inspección (independiente de la web)
│   ├── capture/          Cámara: interfaz FrameSource, webcam/video OpenCV, hilo de captura, grabación
│   ├── vision/           Segmentación, modelo de banda, ajuste del rectángulo, recorte, calidad
│   ├── anomaly/          Extractor de características, PatchCore, defectos sintéticos
│   ├── training/         Entrenamiento por SKU y entrenamiento de la banda vacía
│   ├── engine/           Identificación de SKU + puntaje, seguimiento, motor en vivo, registro de modelos
│   ├── storage/          Base SQLite y rutas de archivos
│   ├── core/             Configuración, métricas, monitor de GPU
│   └── datasets.py       Manejo de muestras por SKU
├── web/                  Interfaz (index.html, app.js, style.css)
├── tools/                run_server, list_cameras, bench_inference, soak_test
├── tests/                Pruebas automáticas
├── config/system.yaml    Configuración del sistema
└── data/                 Datos generados (base, imágenes, modelos, calibración, grabaciones)
```

---

## 3. Cómo trabaja, paso a paso

### 3.1 Captura de imagen (`inspection/capture`)
- Un **hilo dedicado** lee la cámara sin parar y guarda **solo el cuadro más reciente**. Así no se acumulan
  cuadros viejos ni se atrasa el video.
- Si la cámara falla, se reconecta sola, esperando cada vez un poco más entre intentos.
- Toda cámara implementa la interfaz `FrameSource`. Para sumar una cámara industrial (USB3 Vision o el SDK de
  un fabricante) basta con una clase nueva. También se puede usar un archivo de video en lugar de la cámara,
  para probar.

### 3.2 Separar el producto de la banda (`inspection/vision/segment.py`)
No hay un detector entrenado con etiquetas. Cada píxel se compara con el color esperado de la banda en el
espacio **Lab**, que separa el brillo del color. Hay tres modos:

| Modo | Cómo funciona | Cuándo usarlo |
|---|---|---|
| **Entrenada** (recomendado) | Modelo aprendido con varios segundos de banda vacía en marcha | Banda modular con agujeros (la actual) |
| Con agujeros (`belt_colors`) | k-means de colores sobre **una** foto de la banda | Método anterior |
| Lisa (`reference`) | Compara píxel a píxel con la foto de la banda vacía | Solo bandas lisas |

Después del umbral se limpia la máscara: se quitan puntos sueltos y se rellenan los huecos, por ejemplo una
etiqueta blanca dentro del envase. Luego se extraen los contornos.

#### Entrenamiento de la banda vacía (`vision/belt_model.py`, `training/belt.py`)
1. Desde la interfaz se graban unos 8 s de la banda **vacía y en marcha**, a 5 cuadros por segundo.
2. Con todos los píxeles se arma un **histograma de colores Lab**. También se suman copias con el brillo
   ±8 %, porque la webcam cambia la exposición sola. Los colores muy raros (polvo, una mano que pasó) se descartan.
3. Se calcula una **tabla de búsqueda**: para cada color posible, qué tan lejos está del color de banda más
   cercano. En vivo, cada píxel es una sola lectura de esa tabla: unos **1,6 ms por cuadro**, contra unos 14 ms
   del k-means.
4. **Umbral automático:** uno de cada 4 cuadros se reserva y no se usa para aprender. El umbral elegido es el
   menor con el que esos cuadros no muestran ningún "producto fantasma", más un margen.
5. «Agregar sesión» suma cuadros con otra luz. El panel muestra cuadros usados, movimiento de la banda,
   umbral, falso producto en banda vacía y costo por cuadro, y avisa si la banda estaba quieta.

### 3.3 Normalización del producto (`inspection/vision/pipeline.py`, `fit.py`)
Es un **único camino** que se usa para muestras, entrenamiento, pruebas y vivo, así el modelo siempre ve
recortes hechos de la misma forma.
1. **Ajuste del rectángulo del SKU:** al entrenar se mide el tamaño típico del producto. En cada imagen se
   busca dónde cae ese rectángulo de tamaño fijo, así una mano o una sombra pegada no deforman el recorte.
2. **Controles con motivo**: si el producto no se puede juzgar, se marca "no inspeccionado" con su motivo,
   nunca se da por bueno:
   - `borde`: el producto está incompleto en el cuadro.
   - `forma`: es un fragmento o algo lo tapa.
   - `desenfoque`.
   - `sin_cuadros`.
   - `obstruido`: la anomalía está justo donde una mano toca el producto.
3. **Recorte normalizado:** el rectángulo rotado se lleva a una imagen fija de 448×192 con el lado largo horizontal.
4. **Corrección fotométrica:** el brillo y el color se corrigen contra la banda vacía de referencia.
5. **Control de tamaño:** si el área o el largo son menores que los del SKU es defecto `tamaño` (un pedazo
   faltante). Si es más largo, es defecto `excedente`.
6. **Calidad del cuadro:** nitidez, cobertura, centrado y velocidad del producto.

### 3.4 Detección de defectos con PatchCore (`inspection/anomaly`)
- **Se entrena solo con productos sanos.** No hacen falta fotos de defectos reales, porque no las hay.
- **Extractor de características** (`features.py`): la red `wide_resnet50_2` preentrenada en ImageNet. Se
  usan sus capas intermedias (layer2 + layer3) para describir cada zona pequeña (parche) del recorte.
- **Banco de memoria:** guarda los parches de las imágenes sanas. Para que quepa se reduce a unos 15 000
  parches representativos (coreset greedy k-center).
- **Inferencia:** cada parche del producto se compara con el parche sano más parecido del banco. La distancia
  forma un **mapa de anomalía** (el mapa de calor). El **puntaje** del producto es el máximo de ese mapa.
- **Umbral por SKU:** el percentil 99 de los puntajes de sanas que el modelo no vio (validación cruzada), más
  un margen configurable. Se puede fijar a mano desde la interfaz.
- Al entrenar también se agregan las imágenes giradas 180°, porque el producto puede entrar al revés.
- **Defectos sintéticos** (corte, agujero, explosión, etiqueta tapada): solo sirven para comprobar que el
  modelo es sensible. Siempre se muestran rotulados como sintéticos y no cuentan como precisión real.

### 3.5 Identificación del SKU (`inspection/engine/analyzer.py`)
- Cada recorte tiene un descriptor global (promedio de layer3). Se compara por similitud coseno con los de
  entrenamiento de cada SKU.
- Si no se parece lo suficiente a ningún SKU, se declara **desconocido**. Nunca se compara un producto con el
  modelo de otro SKU.
- **Modo fijo:** el operador indica qué SKU corre en la línea. Si el producto no coincide, la decisión es
  `wrong_sku` (rechazo).

### 3.6 Seguimiento y conteo en vivo (`inspection/engine/tracker.py`, `live.py`)
- **Tres hilos independientes**:
  - captura;
  - seguimiento y conteo, en todos los cuadros (unos 10 ms cada uno);
  - inferencia de la red, con una cola de tamaño limitado.

  La red nunca frena el seguimiento. Si lo frenara, el producto "saltaría" entre cuadros y se contaría dos veces.
- **Seguimiento propio:** asocia los productos de un cuadro al siguiente por solapamiento (IoU) y distancia
  entre centros, con predicción de velocidad. Es una versión simplificada de ByteTrack, **sin YOLO**: como los
  productos van separados, la segmentación alcanza. Un producto perdido unos cuadros se mantiene un tiempo
  antes de cerrarse.
- **Disparo por software:** de cada producto se juntan los mejores cuadros. Se analizan en cuanto llegan, y la
  decisión se toma **una sola vez** por producto. Cada cuadro tiene su puntaje y, por defecto, se decide con
  el promedio; también se puede usar la mediana o el máximo.
- **Conteo:** hay tres formas:
  - al cruzar una **línea virtual**, la más segura;
  - al salir del cuadro;
  - modo «en vivo», apenas el producto juntó N cuadros completos.

  Cada producto genera un único registro, con su cuadro completo, el recorte y el mapa de calor.

### 3.7 Almacenamiento (`inspection/storage`)
- **SQLite en modo WAL** (`data/db/inspection.sqlite`), con estas tablas:
  - `skus`;
  - `samples` (muestras sanas o defectuosas, de entrenamiento o de prueba);
  - `model_versions`;
  - `sessions`;
  - `inspections`.
- Las imágenes se guardan en disco, bajo `data/`, y la base guarda solo su ruta relativa.
- **Versionado:** cada entrenamiento crea una versión nueva del modelo del SKU. Nunca se pisa el modelo de
  otro SKU, y al entrenar todos los recortes se regeneran desde las imágenes originales.

### 3.8 Servidor e interfaz (`api/`, `web/`)
FastAPI sirve la API, el video en vivo como MJPEG y un WebSocket con métricas: FPS, latencias, CPU, GPU y
contadores. Secciones de la interfaz:
1. **Cámara y calibración:**
   - vista de máscara;
   - entrenamiento de la banda vacía;
   - escala en mm/px;
   - línea de conteo;
   - grabación de video.
2. **Productos y entrenamiento:**
   - alta de SKU;
   - fotos con la webcam, subida de imágenes o cuadros de un video;
   - entrenamiento y umbral ajustable.
3. **Probar con imágenes:** decisión, puntaje y mapa de anomalía.
4. **Inspección en vivo:** seguimiento, conteo y decisiones.
5. **Registros:** el operador revisa cada resultado (conforme o con defecto). Se exporta a CSV, y un recorte
   se puede agregar a las muestras de entrenamiento.
6. **Métricas y validación:** precisión, recall, falso rechazo, identificación de SKU y exactitud de conteo,
   **medidas** con las revisiones del operador.

---

## 4. Configuración

- `config/system.yaml`: configuración base, que abarca:
  - cámara;
  - segmentación;
  - normalización;
  - anomalías;
  - seguimiento;
  - vivo;
  - rendimiento.
- `data/settings.json`: lo que se ajusta desde la interfaz (Calibración). Tiene prioridad sobre el YAML.
- Base de datos: el umbral, el margen y la versión activa de cada SKU.
- Todo se valida con Pydantic: un valor fuera de rango se rechaza con un mensaje claro.

---

## 5. Uso

```powershell
# Instalación
py -3.13 -m venv .venv
.venv\Scripts\python -m pip install torch==2.14.1 torchvision==0.29.1 --index-url https://download.pytorch.org/whl/cu126
.venv\Scripts\python -m pip install -r requirements.txt

# Ejecutar (interfaz en http://<ip-del-equipo>:8000)
.venv\Scripts\python -m tools.run_server
.venv\Scripts\python -m tools.run_server --video data\recordings\archivo.mp4   # sin cámara

# Herramientas
.venv\Scripts\python -m tools.list_cameras --backend dshow   # cámaras disponibles y FPS real
.venv\Scripts\python -m tools.bench_inference                # ms por producto en la GPU
.venv\Scripts\python -m pytest                               # pruebas (~2-5 min)
```

**Puesta en marcha recomendada:**
1. Entrenar la banda vacía.
2. Medir la escala.
3. Dar de alta el SKU.
4. Cargar fotos sanas sobre la banda real.
5. Entrenar el SKU.
6. Probar.
7. Inspeccionar en vivo.
8. Revisar los registros para medir la precisión.

---

## 6. Puntos importantes y límites

- **Seguridad:** no hay login ni PIN. Usar solo en la red local y **nunca exponerlo a Internet**.
- **Resolución:** la cámara da 640×480, alrededor de 0,5 a 0,8 mm por píxel. Sirve para roturas y
  explosiones grandes. Los cortes de menos de 3–4 mm pueden no detectarse; para eso hace falta una cámara de
  mayor resolución y con exposición manual.
- **Sin defectos reales:** el modelo aprende solo de productos sanos. El recall real se podrá medir recién
  cuando se carguen defectos reales.
- **Banda:** la banda actual es azul modular con agujeros. Las fotos de muestra del SKU 1 se tomaron sobre una
  superficie blanca, así que conviene cargar muestras sobre la banda real.
- **Validación pendiente:** el conteo en vivo se validó con video sintético (3 productos, 3 contados, 0
  perdidos) y con pocos cuadros reales. Falta validarlo con video real de la banda.
- **GPU:** la notebook puede limitar la GPU por energía (se midió a 10 W y 139 MHz) o por temperatura. Entonces
  el análisis pasa de unos 130 ms a más de 1 s por cuadro. Se corrige en el equipo (cargador, modo
  rendimiento), no en el programa; la interfaz lo avisa.
- **Campo visual:** el producto ocupa el 87 % del ancho del cuadro y queda completo solo unos pocos cuadros.
  Subir la cámara reduce los "no inspeccionado" por `borde`.
- **Regla general:** el programa prefiere decir "no inspeccionado" antes que aprobar un producto que no pudo
  ver bien. Toda cifra de precisión que muestra está medida, no estimada.
