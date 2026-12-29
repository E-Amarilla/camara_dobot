"""API del robot (hoja "Robot"). Solo responde a este equipo: la interfaz no tiene contraseña y desde
el resto de la red nadie debe poder mover el brazo.
"""
from __future__ import annotations

from fastapi import APIRouter, Depends, FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from dobot.banda import NOMBRES
from dobot.control import VELOCIDADES, Rechazado
from dobot.robot import ErrorRobot

LOCALES = {"127.0.0.1", "::1"}
NOMBRES_LOCALES = {"127.0.0.1", "localhost", "::1"}


class Movimiento(BaseModel):
    eje: str
    sentido: int
    paso: float


class Recorrido(BaseModel):
    velocidad: int


class Pinza(BaseModel):
    ancho: float


class Ajustes(BaseModel):
    peso_kg: float
    sensibilidad: int | None


class Parametros(BaseModel):
    velocidad: int


class Banda(BaseModel):
    frenar_s: float


def solo_este_equipo(request: Request) -> None:
    # el nombre del host se comprueba para que una web ajena no llegue hasta aquí por DNS
    if (request.client is None or request.client.host not in LOCALES
            or request.url.hostname not in NOMBRES_LOCALES):
        raise HTTPException(403, "El robot solo se maneja desde el equipo donde corre el programa, "
                                 "abriendo http://127.0.0.1:8000")
    # una web ajena abierta en el navegador no puede añadir esta cabecera
    if request.method != "GET" and request.headers.get("x-dobot") != "1":
        raise HTTPException(403, "Petición no permitida")


def install(app: FastAPI, S) -> None:
    @app.exception_handler(Rechazado)
    async def rechazado(_, e):
        return JSONResponse({"detail": str(e)}, 409)

    @app.exception_handler(ErrorRobot)
    async def error_robot(_, e):
        return JSONResponse({"detail": str(e)}, 502)

    r = APIRouter(prefix="/api/robot", dependencies=[Depends(solo_este_equipo)])

    def con_robot(accion):
        try:
            return accion()
        except OSError as e:
            raise HTTPException(503, f"Sin conexión con el robot: {e}")

    def manual(accion):
        """Orden a mano: con el automático encendido movería el brazo de su sitio de espera."""
        if S().auto.activo:
            raise Rechazado("Apaga antes el descarte automático")
        return con_robot(accion) or {}

    @r.get("/opciones")
    def opciones():
        return {"nombres": NOMBRES, "velocidades": VELOCIDADES,
                "ajustes": S().robot.ajustes()}

    @r.get("/estado")
    def estado():
        return con_robot(S().robot.estado)

    def auto():
        return {**S().auto.estado(), "banda": S().banda.estado()}

    # ---- descarte automático ----
    @r.get("/auto")
    def auto_estado():
        return auto()

    @r.put("/auto")
    def auto_configurar(p: Parametros):
        S().auto.configurar(p.velocidad)
        return auto()

    @r.post("/auto/activar")
    def auto_activar():
        con_robot(S().auto.activar)
        return auto()

    @r.post("/auto/apagar")
    def auto_apagar():
        S().auto.apagar()
        return auto()

    # ---- siempre disponibles ----
    @r.post("/parar")
    def parar():
        try:
            con_robot(S().auto.parar)      # primero el brazo; la banda se frena aunque esto falle
        finally:
            con_robot(S().banda.parar)
        return {}

    @r.get("/banda")
    def banda_estado():
        return S().banda.estado()

    @r.put("/banda")
    def banda_configurar(b: Banda):
        S().banda.configurar(b.frenar_s)
        return S().banda.estado()

    @r.post("/banda/encender")
    def banda_encender():
        con_robot(S().banda.encender)
        return S().banda.estado()

    @r.post("/banda/apagar")
    def banda_apagar():
        con_robot(S().banda.apagar)
        return S().banda.estado()

    @r.post("/deshabilitar")
    def deshabilitar():
        S().auto.apagar("se deshabilitó el robot")
        con_robot(S().robot.deshabilitar)
        return {}

    # ---- a mano ----
    @r.post("/habilitar")
    def habilitar():
        return manual(S().robot.habilitar)

    @r.post("/alarma/desactivar")
    def desactivar_alarma():
        return manual(S().robot.desactivar_alarma)

    @r.post("/cabezal")
    def cabezal():
        return manual(S().robot.posicionar_cabezal)

    @r.post("/buscar")
    def buscar(b: Recorrido):
        return manual(lambda: {"segundos": S().robot.buscar(b.velocidad)})

    @r.post("/ciclo")
    def ciclo(b: Recorrido):
        return manual(lambda: {"segundos": S().robot.ciclo(b.velocidad)})

    @r.post("/descartar")
    def descartar(b: Recorrido):
        return manual(lambda: {"segundos": S().robot.descartar(b.velocidad)})

    @r.post("/espera")
    def espera(b: Recorrido):
        return manual(lambda: {"segundos": S().robot.buscar(b.velocidad, bajar=False)})

    @r.post("/retirar")
    def retirar(b: Recorrido):
        return manual(lambda: {"segundos": S().robot.retirar(b.velocidad)})

    @r.post("/pinza")
    def pinza(b: Pinza):
        manual(lambda: S().robot.fijar_ancho(b.ancho))
        return S().robot.ajustes()

    @r.post("/ajustes")
    def ajustes(a: Ajustes):
        manual(lambda: S().robot.ajustar(a.peso_kg, a.sensibilidad))
        return S().robot.ajustes()

    @r.post("/pinza/abrir")
    def abrir_pinza():
        return manual(lambda: S().robot.pinza(False))

    @r.post("/pinza/cerrar")
    def cerrar_pinza():
        return manual(lambda: S().robot.pinza(True))

    @r.post("/mover")
    def mover(m: Movimiento):
        return manual(lambda: S().robot.mover(m.eje, m.sentido, m.paso))

    @r.post("/puntos/{numero}")
    def grabar(numero: int):
        return manual(lambda: S().robot.grabar(numero - 1))

    @r.post("/borrar-puntos")
    def borrar():
        return manual(S().robot.borrar_puntos)

    app.include_router(r)
