"""Geometría de la banda: 6 puntos que la cruzan de lado a lado y la posición del producto.
El punto 8 (descarte) está aparte: no interviene en los límites de la banda.

      2                      5
    ┌───┐                  ┌───┐
  1 │   │ 3      7       4 │   │ 6
    │   └────producto──────┘   │

Todas las posiciones son de la brida (mm, base del robot), grabadas con la misma orientación.
"""
import math

NOMBRES = (
    "Margen externo (borde exterior)",
    "Margen superior (altura del borde)",
    "Margen interno (borde interno)",
    "Margen interno fin",
    "Margen superior fin (altura del borde)",
    "Margen externo fin (borde exterior)",
    "Posición del producto",
    "Posición de descarte",
)
PRODUCTO = 6               # índice del punto 7
DESCARTE = 7               # índice del punto 8
DE_BANDA = 7               # los puntos 1 a 7 describen la banda
SOBRE_BORDE_MM = 50.0      # altura libre sobre el borde más alto
HOLGURA_MM = 5.0           # entre la pinza abierta y cada borde interno
BAJO_PLANO_MM = 2.0        # lo que el producto puede quedar bajo los bordes internos
ORDEN_MM = 2.0             # tolerancia al comprobar el orden de los puntos
DESVIO_MAX_MM = 20.0       # lo que un punto puede salirse de la línea que cruza la banda


class ErrorBanda(Exception):
    """Con estas posiciones no se puede buscar el producto."""


def altura_segura(puntos):
    return max(p[2] for p in puntos[:DE_BANDA] if p) + SOBRE_BORDE_MM


def _cruzar(puntos):
    """Función (x, y) -> (avance, desvío) en mm, del lado 1-2-3 al lado 4-5-6."""
    a = [sum(p[i] for p in puntos[0:3]) / 3 for i in (0, 1)]
    b = [sum(p[i] for p in puntos[3:6]) / 3 for i in (0, 1)]
    largo = math.dist(a, b)
    if largo < 1:
        raise ErrorBanda("Los dos lados de la banda están en el mismo sitio")
    ux, uy = (b[0] - a[0]) / largo, (b[1] - a[1]) / largo
    return lambda x, y: ((x - a[0]) * ux + (y - a[1]) * uy, (y - a[1]) * ux - (x - a[0]) * uy)


def fuera_de_la_banda(puntos, x, y, ancho_pinza):
    """True si la pinza está a un lado de la banda, más allá de los bordes exteriores."""
    if None in puntos[:6] or not ancho_pinza:
        return False
    cruzar = _cruzar(puntos)
    margen = ancho_pinza / 2 + HOLGURA_MM
    bordes = [cruzar(*p[:2])[0] for p in puntos[:6]]
    avance = cruzar(x, y)[0]
    return avance < min(bordes) - margen or avance > max(bordes) + margen


def ancho_maximo(puntos):
    """Pinza más ancha que cabe donde está el producto, o None si aún no se puede calcular."""
    if None in puntos[:DE_BANDA]:
        return None
    try:
        cruzar = _cruzar(puntos)
    except ErrorBanda:
        return None
    interno, interno_fin, producto = (cruzar(*puntos[i][:2])[0] for i in (2, 3, PRODUCTO))
    return max(0.0, 2 * (min(producto - interno, interno_fin - producto) - HOLGURA_MM))


def comprobar(puntos, ancho_pinza):
    """Lanza ErrorBanda si no es seguro bajar al producto."""
    puntos = puntos[:DE_BANDA]
    faltan = [str(i + 1) for i, p in enumerate(puntos) if p is None]
    if faltan:
        raise ErrorBanda("Faltan posiciones por grabar: " + ", ".join(faltan))
    if not ancho_pinza:
        raise ErrorBanda("Falta indicar el ancho de la pinza abierta")

    cruzar = _cruzar(puntos)
    cruce = [cruzar(*p[:2])[0] for p in puntos]
    desvio = [abs(cruzar(*p[:2])[1]) for p in puntos[:6]]

    if any(cruce[i + 1] < cruce[i] - ORDEN_MM for i in range(5)) or cruce[3] <= cruce[2]:
        raise ErrorBanda("Los puntos 1 a 6 no van en orden de un lado al otro de la banda")
    if max(desvio) > DESVIO_MAX_MM:
        raise ErrorBanda(f"El punto {desvio.index(max(desvio)) + 1} se sale {max(desvio):.0f} mm "
                         "de la línea que cruza la banda: grábalos en línea recta")
    for borde, interno in ((1, 2), (4, 3)):
        if puntos[borde][2] < puntos[interno][2]:
            raise ErrorBanda(f"El punto {borde + 1} (borde superior) está más bajo que el {interno + 1}")

    izquierda, derecha = cruce[PRODUCTO] - cruce[2], cruce[3] - cruce[PRODUCTO]
    if min(izquierda, derecha) <= 0:
        raise ErrorBanda("El producto no está entre los bordes internos")
    libre = min(izquierda, derecha) - ancho_pinza / 2
    if libre < HOLGURA_MM:
        raise ErrorBanda(f"La pinza abierta no cabe: quedan {libre:.0f} mm hasta el borde interno "
                         f"y hacen falta {HOLGURA_MM:.0f}")
    t = izquierda / (izquierda + derecha)
    plano = puntos[2][2] + t * (puntos[3][2] - puntos[2][2])
    if puntos[PRODUCTO][2] < plano - BAJO_PLANO_MM:
        raise ErrorBanda(f"El producto está {plano - puntos[PRODUCTO][2]:.1f} mm por debajo "
                         "del plano de los bordes internos")
