# Descarte automático con el DOBOT CR10A

Copia de `proy_camara` con una hoja más, **Robot**. Arrancar con `INICIAR.bat` y abrir
http://127.0.0.1:8000 **en este mismo equipo**: desde el resto de la red se ven las cámaras, pero no se
puede tocar el robot. Usa el Python instalado en `..\proy_camara\.venv`.

## Puesta en marcha (con la parada de emergencia a mano y la zona despejada)

1. Cerrar la app anterior del Dobot (puerto 8020): el robot admite un solo programa conectado.
   Robot en modo TCP y este equipo en la WiFi del robot.
2. Hoja Robot: Habilitar, Posicionar cabezal si hace falta, revisar las posiciones (se copiaron las de
   `proy_dobot2`; se guardan en `data/robot/banda.json`) e **Ir encima (espera)**.
3. Probar "Tomar y descartar" a mano, a 50 mm/s y sin producto.
4. Encender la banda y comprobar que anda y frena. Poner el tiempo de la banda (hoja 6), encender el descarte automático e iniciar la inspección en vivo.
5. Ajustar «Frenar a los» con la banda a su velocidad real, para que el producto quede quieto justo en la posición 7:
   si se pasa, bajarlo; si no llega, subirlo. Al cambiar la velocidad de la banda hay que reajustarlo.

## Reglas

- Solo cuenta el resultado DEFECTO. El producto debe salir por un borde de la imagen; si desaparece en el
  medio (alguien lo retiró), el brazo no va y queda anotado.
- **Un solo tiempo:** la banda se frena X s después del último cuadro con el producto entero, y el brazo sale en ese
  momento, cuando el robot confirma el freno. El brazo no tiene delay propio. Sin la banda encendida desde el programa, no va.
- Si al frenarse la banda el brazo está descartando otro producto, la banda espera frenada y el brazo sale al quedar libre.
- Banda: salida 2 del robot, **1 en marcha y 0 frenada**. Se enciende y apaga en la hoja Robot. Con ella y el
  descarte automático encendidos, cada DEFECTO la frena X s después de la última imagen con
  el producto entero dentro del cuadro y vuelve a arrancar
  sola cuando el brazo sube con el producto, antes de descartarlo (hoja 6, Banda; se guarda en `data/robot/marcha.json`).
- Si el freno llega más de 1,25 s tarde, el brazo no va, la banda arranca y el producto queda "No retirado" con un aviso
  rojo. Si pasan 15 s frenada sin que el brazo lo tome, aparece otro aviso.
- Si el producto desaparece de la imagen con la banda frenada, o se apaga el automático o la inspección, queda frenada.
- Si el brazo falla o hay una alarma con la banda frenada, queda frenada hasta encenderla a mano. PARAR también la
  frena, y al cerrar el programa queda en 0.
- Con la banda frenada por un producto, el tiempo de los demás no corre.
- PARAR (Esc), una alarma, un fallo o perder la conexión apagan el automático, que además arranca siempre apagado.
- Con el automático encendido no se puede mover el robot a mano.
- Peso de la pinza y sensibilidad de colisión (1 a 5) se ajustan en la hoja 6, Banda. El peso se aplica al habilitar;
  la sensibilidad, al guardar y en cada habilitación. No se puede apagar la detección desde aquí.
- El ancho de la pinza solo comprueba que cabe entre los bordes; no cambia su apertura.

Código: `dobot/automatico.py` (turnos del brazo), `dobot/marcha.py` (banda), `dobot/control.py`, `robot.py` y `banda.py` (de
`proy_dobot2`), `api/routes_robot.py`, `web/robot.js`. Pruebas: `python -m pytest`.
