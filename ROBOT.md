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
4. Poner el delay, encender el descarte automático e iniciar la inspección en vivo.
5. Ajustar el delay con la banda a su velocidad real: si la pinza cierra antes de que llegue el
   producto, subirlo; si llega tarde, bajarlo. Al cambiar la velocidad del brazo o de la banda hay que reajustarlo.

## Reglas

- Solo cuenta el resultado DEFECTO. El producto debe salir por un borde de la imagen; si desaparece en el
  medio (alguien lo retiró), el brazo no va y queda anotado.
- El delay va desde la última imagen del producto hasta que el brazo arranca. Confirmar la salida tarda
  unos 0,5 s; con un delay menor, el brazo sale al confirmarse.
- Con el brazo ocupado al vencer el delay, ese producto queda como "No retirado" y aparece un aviso rojo.
- PARAR (Esc), una alarma, un fallo o perder la conexión apagan el automático, que además arranca siempre apagado.
- Con el automático encendido no se puede mover el robot a mano.
- Peso de la pinza y sensibilidad de colisión (1 a 5) se ajustan en la hoja Robot. El peso se aplica al habilitar;
  la sensibilidad, al guardar y en cada habilitación. No se puede apagar la detección desde aquí.
- El ancho de la pinza solo comprueba que cabe entre los bordes; no cambia su apertura.

Código: `dobot/automatico.py` (delay y turnos), `dobot/control.py`, `robot.py` y `banda.py` (de
`proy_dobot2`), `api/routes_robot.py`, `web/robot.js`. Pruebas: `python -m pytest`.
