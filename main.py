
import os
from datetime import datetime, timezone
from contextlib import asynccontextmanager
from fastapi import FastAPI, Header, HTTPException, Query
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel, Field
from pymongo import MongoClient, DESCENDING
from pymongo.errors import DuplicateKeyError, PyMongoError
from bson import ObjectId
from bson.errors import InvalidId
from dotenv import load_dotenv
load_dotenv()

MONGO_URI = os.getenv("MONGO_URI")
API_KEY = os.getenv("API_KEY")

if not MONGO_URI:
    raise RuntimeError("Falta configurar MONGO_URI")

if not API_KEY:
    raise RuntimeError("Falta configurar API_KEY")

client = MongoClient(MONGO_URI, serverSelectionTimeoutMS=10000)
db = client["wheels_alpes_nosql"]
resenas = db["resenas"]
calificaciones = db["calificaciones"]

@asynccontextmanager
async def lifespan(app: FastAPI):
    client.admin.command("ping")
    yield
    client.close()

app = FastAPI(
    title="Wheels Alpes API",
    description="API para gestionar resenas y calificaciones",
    version="1.0.0",
    lifespan=lifespan
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=False,
    allow_methods=["*"],
    allow_headers=["*"]
)


def verificar_api_key(x_api_key: str):
    if x_api_key != API_KEY:
        raise HTTPException(401, "API Key invalida")


def convertir_valores(datos):
    resultado = {}

    for campo, valor in datos.items():
        if isinstance(valor, datetime):
            resultado[campo] = valor.isoformat()
        elif isinstance(valor, ObjectId):
            resultado[campo] = str(valor)
        elif isinstance(valor, dict):
            resultado[campo] = convertir_valores(valor)
        else:
            resultado[campo] = valor

    return resultado


def convertir_documento(documento):
    documento["_id"] = str(documento["_id"])
    return convertir_valores(documento)


def obtener_resena(id_resena):
    try:
        documento = resenas.find_one({"_id": ObjectId(id_resena)})
    except (InvalidId, TypeError):
        raise HTTPException(400, "Identificador invalido")

    if documento is None:
        raise HTTPException(404, "Resena no encontrada")

    return documento

class ResenaIn(BaseModel):
    id_viaje: int
    documento_pasajero: int
    documento_conductor: int
    calificacion: int = Field(ge=1, le=5)
    comentario: str = Field(min_length=1)

class ResenaUpdate(BaseModel):
    calificacion: int = Field(ge=1, le=5)
    comentario: str = Field(min_length=1)

class RespuestaIn(BaseModel):
    texto: str = Field(min_length=1)

class CalificacionIn(BaseModel):
    id_viaje: int
    documento_conductor: int
    documento_pasajero: int
    puntuacion: int = Field(ge=1, le=5)
    comentario: str | None = None


@app.get("/")
def inicio():
    return {
        "estado": "API funcionando correctamente",
        "proyecto": "Wheels Alpes",
        "base_datos": "wheels_alpes_nosql"
    }

@app.get("/health")
def health():
    try:
        client.admin.command("ping")
        return {"estado": "conexion MongoDB correcta"}
    except PyMongoError:
        raise HTTPException(503, "No se pudo conectar con MongoDB")

@app.post("/resenas", status_code=201)
def crear_resena(datos: ResenaIn, x_api_key: str = Header(...)):
    verificar_api_key(x_api_key)

    fecha = datetime.now(timezone.utc)

    documento = {
        "id_viaje": datos.id_viaje,
        "documento_pasajero": datos.documento_pasajero,
        "documento_conductor": datos.documento_conductor,
        "fecha_creacion": fecha,
        "fecha_actualizacion": fecha,
        "calificacion": datos.calificacion,
        "comentario": datos.comentario,
        "estado": "publicada",
        "eliminacion": None,
        "respuesta_conductor": None,
        "votos_utilidad": 0
    }

    try:
        resultado = resenas.insert_one(documento)
    except DuplicateKeyError:
        raise HTTPException(409, "El pasajero ya ha creado una resena para este viaje")
    except PyMongoError as error:
        raise HTTPException(400, str(error))

    return {
        "mensaje": "Resena creada correctamente",
        "id": str(resultado.inserted_id)
    }

@app.put("/resenas/{id_resena}")
def editar_resena(
    id_resena: str,
    datos: ResenaUpdate,
    documento_pasajero: int,
    x_api_key: str = Header(...)
):
    verificar_api_key(x_api_key)
    documento = obtener_resena(id_resena)

    if documento["documento_pasajero"] != documento_pasajero:
        raise HTTPException(403, "No puedes editar esta resena")

    if documento["estado"] == "eliminada":
        raise HTTPException(400, "La resena fue eliminada")

    resultado = resenas.update_one(
        {"_id": documento["_id"]},
        {
            "$set": {
                "calificacion": datos.calificacion,
                "comentario": datos.comentario,
                "fecha_actualizacion": datetime.now(timezone.utc)
            }
        }
    )

    return {
        "mensaje": "Resena actualizada correctamente",
        "modificados": resultado.modified_count
    }


@app.delete("/resenas/{id_resena}")
def eliminar_resena(
    id_resena: str,
    documento_pasajero: int,
    x_api_key: str = Header(...)
):
    verificar_api_key(x_api_key)
    documento = obtener_resena(id_resena)

    if documento["documento_pasajero"] != documento_pasajero:
        raise HTTPException(403, "No puedes eliminar esta resena")

    if documento["estado"] == "eliminada":
        raise HTTPException(400, "La resena ya fue eliminada")

    fecha = datetime.now(timezone.utc)

    resenas.update_one(
        {"_id": documento["_id"]},
        {
            "$set": {
                "estado": "eliminada",
                "fecha_actualizacion": fecha,
                "eliminacion": {
                    "fecha": fecha,
                    "eliminado_por": "pasajero"
                }
            }
        }
    )

    return {"mensaje": "Resena eliminada correctamente"}


@app.get("/conductores/{documento_conductor}/resenas")
def consultar_resenas(
    documento_conductor: int,
    orden: str = Query("fecha", pattern="^(fecha|utilidad)$"),
    pagina: int = Query(1, ge=1),
    por_pagina: int = Query(10, ge=1, le=100)
):
    campo = "fecha_creacion" if orden == "fecha" else "votos_utilidad"

    filtro = {
        "documento_conductor": documento_conductor,
        "estado": {"$in": ["publicada", "destacada"]}
    }

    cursor = (
        resenas.find(filtro)
        .sort(campo, DESCENDING)
        .skip((pagina - 1) * por_pagina)
        .limit(por_pagina)
    )

    return {
        "total": resenas.count_documents(filtro),
        "pagina": pagina,
        "resenas": [convertir_documento(d) for d in cursor]
    }


@app.get("/pasajeros/{documento_pasajero}/historial")
def historial_pasajero(
    documento_pasajero: int,
    x_api_key: str = Header(...)
):
    verificar_api_key(x_api_key)

    cursor = resenas.find({
        "documento_pasajero": documento_pasajero
    }).sort("fecha_creacion", DESCENDING)

    return [convertir_documento(d) for d in cursor]


@app.post("/calificaciones", status_code=201)
def crear_calificacion(
    datos: CalificacionIn,
    x_api_key: str = Header(...)
):
    verificar_api_key(x_api_key)

    documento = {
        "id_viaje": datos.id_viaje,
        "documento_conductor": datos.documento_conductor,
        "documento_pasajero": datos.documento_pasajero,
        "fecha": datetime.now(timezone.utc),
        "puntuacion": datos.puntuacion,
        "comentario": datos.comentario
    }

    try:
        resultado = calificaciones.insert_one(documento)
    except DuplicateKeyError:
        raise HTTPException(409, "El conductor ya califico a este pasajero en este viaje")
    except PyMongoError as error:
        raise HTTPException(400, str(error))

    return {
        "mensaje": "Calificacion creada correctamente",
        "id": str(resultado.inserted_id)
    }


@app.put("/resenas/{id_resena}/respuesta")
def responder_resena(
    id_resena: str,
    datos: RespuestaIn,
    documento_conductor: int,
    x_api_key: str = Header(...)
):
    verificar_api_key(x_api_key)
    documento = obtener_resena(id_resena)

    if documento["documento_conductor"] != documento_conductor:
        raise HTTPException(403, "No puedes responder esta resena")

    if documento["estado"] == "eliminada":
        raise HTTPException(400, "La resena fue eliminada")

    resenas.update_one(
        {"_id": documento["_id"]},
        {
            "$set": {
                "respuesta_conductor": {
                    "texto": datos.texto,
                    "fecha": datetime.now(timezone.utc)
                }
            }
        }
    )

    return {"mensaje": "Respuesta guardada correctamente"}

@app.delete("/resenas/{id_resena}/moderacion")
def moderar_resena(
    id_resena: str,
    documento_conductor: int,
    motivo: str,
    x_api_key: str = Header(...)
):
    verificar_api_key(x_api_key)
    documento = obtener_resena(id_resena)

    if documento["documento_conductor"] != documento_conductor:
        raise HTTPException(403, "No puedes moderar esta resena")

    fecha = datetime.now(timezone.utc)

    resenas.update_one(
        {"_id": documento["_id"]},
        {
            "$set": {
                "estado": "eliminada",
                "fecha_actualizacion": fecha,
                "eliminacion": {
                    "fecha": fecha,
                    "eliminado_por": "conductor",
                    "motivo": motivo
                }
            }
        }
    )

    return {"mensaje": "Resena retirada del perfil publico"}

@app.get("/conductores/{documento_conductor}/historial")
def historial_conductor(
    documento_conductor: int,
    orden: str = Query("fecha", pattern="^(fecha|calificacion)$"),
    x_api_key: str = Header(...)
):
    verificar_api_key(x_api_key)

    campo = "fecha_creacion" if orden == "fecha" else "calificacion"

    cursor = (
        resenas.find({"documento_conductor": documento_conductor})
        .sort(campo, DESCENDING)
    )

    return [convertir_documento(d) for d in cursor]

@app.get("/pasajeros/{documento_pasajero}/calificaciones")
def consultar_calificaciones(
    documento_pasajero: int,
    x_api_key: str = Header(...)
):
    verificar_api_key(x_api_key)

    cursor = calificaciones.find({
        "documento_pasajero": documento_pasajero
    }).sort("fecha", DESCENDING)

    return [convertir_documento(d) for d in cursor]


@app.get("/resenas/ranking")
def resenas_para_ranking(
    fecha_inicio: str,
    fecha_fin: str,
    x_api_key: str = Header(...)
):
    verificar_api_key(x_api_key)

    try:
        inicio = datetime.strptime(
            fecha_inicio, "%Y-%m-%d"
        ).replace(tzinfo=timezone.utc)

        fin = datetime.strptime(
            fecha_fin, "%Y-%m-%d"
        ).replace(tzinfo=timezone.utc)

        if fin < inicio:
            raise HTTPException(
                400, "La fecha final debe ser posterior a la inicial"
            )

        from datetime import timedelta
        fin_exclusivo = fin + timedelta(days=1)

    except ValueError:
        raise HTTPException(
            400, "Usa el formato de fecha YYYY-MM-DD"
        )

    filtro = {
        "estado": {"$in": ["publicada", "destacada"]},
        "fecha_creacion": {
            "$gte": inicio,
            "$lt": fin_exclusivo
        }
    }

    cursor = resenas.find(
        filtro,
        {
            "_id": 1,
            "respuesta_conductor": 1,
            "id_viaje": 1,
            "documento_conductor": 1,
            "calificacion": 1,
            "fecha_creacion": 1
        }
    ).sort("fecha_creacion", DESCENDING)

    return {
        "total": resenas.count_documents(filtro),
        "resenas": [
            convertir_documento(d) for d in cursor
        ]
    }

@app.get("/conductores/{documento_conductor}/evolucion")
def evolucion_reputacion(
    documento_conductor: int,
    anio: int = Query(..., ge=2020, le=2100),
    x_api_key: str = Header(...)
):
    verificar_api_key(x_api_key)

    inicio = datetime(anio, 1, 1, tzinfo=timezone.utc)
    fin = datetime(anio + 1, 1, 1, tzinfo=timezone.utc)

    pipeline = [
        {
            "$match": {
                "documento_conductor": {
                "$in": [documento_conductor, str(documento_conductor)]},
                "estado": {"$in": ["publicada", "destacada"]},
                "fecha_creacion": {
                    "$gte": inicio,
                    "$lt": fin
                }
            }
        },
        {
            "$group": {
                "_id": {
                    "$month": "$fecha_creacion"
                },
                "promedio": {"$avg": "$calificacion"},
                "total_resenas": {"$sum": 1}
            }
        }
    ]

    resultados = list(resenas.aggregate(pipeline))

    promedios = {}

    for resultado in resultados:
        mes = resultado["_id"]
        promedios[mes] = {
            "promedio": round(resultado["promedio"], 2),
            "total_resenas": resultado["total_resenas"]
        }

    meses = []

    for mes in range(1, 13):
        dato = promedios.get(mes)

        meses.append({
            "mes": mes,
            "nombre_mes": [
                "Enero", "Febrero", "Marzo", "Abril",
                "Mayo", "Junio", "Julio", "Agosto",
                "Septiembre", "Octubre", "Noviembre",
                "Diciembre"
            ][mes - 1],
            "promedio": dato["promedio"] if dato else None,
            "total_resenas": dato["total_resenas"] if dato else 0
        })

    return {
        "documento_conductor": documento_conductor,
        "anio": anio,
        "meses": meses
    }

@app.get("/conductores/{documento_conductor}/estadisticas")
def estadisticas_conductor(
    documento_conductor: int,
    x_api_key: str = Header(...)
):
    verificar_api_key(x_api_key)

    filtro_base = {
        "documento_conductor": {
            "$in": [documento_conductor, str(documento_conductor)]
        }
    }

    filtro_publicadas = {
        **filtro_base,
        "estado": {"$in": ["publicada", "destacada"]}
    }

    filtro_eliminadas = {
        **filtro_base,
        "estado": "eliminada"
    }

    total = resenas.count_documents(filtro_base)

    publicadas = resenas.count_documents(filtro_publicadas)

    eliminadas = resenas.count_documents(filtro_eliminadas)

    respondidas = resenas.count_documents({
        **filtro_publicadas,
        "respuesta_conductor": {"$ne": None}
    })

    resultado = list(resenas.aggregate([
        {"$match": filtro_publicadas},
        {
            "$group": {
                "_id": None,
                "promedio_calificacion": {
                    "$avg": "$calificacion"
                }
            }
        }
    ]))

    promedio = (
        round(resultado[0]["promedio_calificacion"], 2)
        if resultado else None
    )

    porcentaje = (
        round((respondidas / publicadas) * 100, 2)
        if publicadas > 0 else 0
    )

    return {
        "documento_conductor": documento_conductor,
        "total_resenas": total,
        "resenas_publicadas": publicadas,
        "resenas_eliminadas": eliminadas,
        "promedio_calificacion": promedio,
        "resenas_respondidas": respondidas,
        "porcentaje_respuestas": porcentaje
    }
    
@app.get("/estadisticas")
def estadisticas(x_api_key: str = Header(...)):
    verificar_api_key(x_api_key)

    return {
        "total_resenas": resenas.count_documents({}),
        "resenas_publicadas": resenas.count_documents({"estado": "publicada"}),
        "resenas_eliminadas": resenas.count_documents({"estado": "eliminada"}),
        "total_calificaciones": calificaciones.count_documents({})
    }
    
class ComparativoIn(BaseModel):
    documentos: list[int] = Field(min_length=1)


@app.post("/conductores/comparativo")
def comparativo_conductores(
    datos: ComparativoIn,
    x_api_key: str = Header(...)
):
    verificar_api_key(x_api_key)

    # Se aceptan int y str porque algunos documentos pudieron guardarse como texto
    ids = datos.documentos + [str(d) for d in datos.documentos]

    pipeline = [
        {"$match": {
            "documento_conductor": {"$in": ids},
            "estado": {"$in": ["publicada", "destacada"]}
        }},
        {"$group": {
            "_id": {"$toString": "$documento_conductor"},
            "promedio": {"$avg": "$calificacion"},
            "total_resenas": {"$sum": 1},
            "respondidas": {"$sum": {
                "$cond": [
                    {"$eq": [{"$type": "$respuesta_conductor"}, "object"]}, 1, 0
                ]
            }}
        }},
        {"$addFields": {
            "porcentaje_respuestas": {
                "$round": [
                    {"$multiply": [
                        {"$divide": ["$respondidas", "$total_resenas"]}, 100
                    ]}, 2
                ]
            }
        }},
        {"$sort": {"promedio": -1}}
    ]

    stats = {r["_id"]: r for r in resenas.aggregate(pipeline)}

    # Promedio zonal ponderado por número de reseñas
    suma = sum(r["promedio"] * r["total_resenas"] for r in stats.values())
    total = sum(r["total_resenas"] for r in stats.values())
    promedio_zonal = round(suma / total, 2) if total else None

    conductores = []
    for doc in datos.documentos:
        r = stats.get(str(doc))
        promedio = round(r["promedio"], 2) if r else None
        conductores.append({
            "documento_conductor": doc,
            "promedio": promedio,
            "total_resenas": r["total_resenas"] if r else 0,
            "porcentaje_respuestas": r["porcentaje_respuestas"] if r else 0,
            "bajo_promedio_zonal": (
                promedio is not None and promedio_zonal is not None
                and promedio < promedio_zonal
            )
        })

    conductores.sort(key=lambda c: (c["promedio"] is None, -(c["promedio"] or 0)))

    return {"promedio_zonal": promedio_zonal, "conductores": conductores}
