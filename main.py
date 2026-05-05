import os
import json
from datetime import datetime
from typing import Optional, List
from fastapi import FastAPI, HTTPException, Depends, Header, UploadFile, File
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel
import httpx

# ── Configuración ────────────────────────────────────────────
SUPABASE_URL = os.getenv("SUPABASE_URL", "https://vxajvaixytltzecnwuzb.supabase.co")
SUPABASE_KEY = os.getenv("SUPABASE_KEY", "eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9.eyJpc3MiOiJzdXBhYmFzZSIsInJlZiI6InZ4YWp2YWl4eXRsdHplY253dXpiIiwicm9sZSI6ImFub24iLCJpYXQiOjE3Nzc5NTMxMzksImV4cCI6MjA5MzUyOTEzOX0.YWR_IxG4GCa58Y96IXFya_ZFJLnv7E8jIDqM4DMpduM")
ADMIN_KEY    = os.getenv("ADMIN_KEY", "clave-secreta-admin")  # cámbiala en Railway
GEMINI_KEY   = os.getenv("GEMINI_KEY", "")

app = FastAPI(title="Career Compass API")

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)

# ── Helper: llamadas a Supabase ──────────────────────────────

def sb_headers():
    return {
        "apikey": SUPABASE_KEY,
        "Authorization": f"Bearer {SUPABASE_KEY}",
        "Content-Type": "application/json",
        "Prefer": "return=representation",
    }

async def sb_select(tabla: str, filtros: dict = None) -> list:
    url = f"{SUPABASE_URL}/rest/v1/{tabla}"
    params = {}
    if filtros:
        for k, v in filtros.items():
            params[k] = f"eq.{v}"
    async with httpx.AsyncClient() as client:
        r = await client.get(url, headers=sb_headers(), params=params)
    r.raise_for_status()
    return r.json()

async def sb_insert(tabla: str, data: dict | list) -> list:
    url = f"{SUPABASE_URL}/rest/v1/{tabla}"
    async with httpx.AsyncClient() as client:
        r = await client.post(url, headers=sb_headers(), json=data)
    r.raise_for_status()
    return r.json()

async def sb_update(tabla: str, match: dict, data: dict) -> list:
    url = f"{SUPABASE_URL}/rest/v1/{tabla}"
    params = {k: f"eq.{v}" for k, v in match.items()}
    async with httpx.AsyncClient() as client:
        r = await client.patch(url, headers=sb_headers(), params=params, json=data)
    r.raise_for_status()
    return r.json()

# ── Seguridad ────────────────────────────────────────────────

def verify_admin(x_admin_key: str = Header(default="")):
    if x_admin_key != ADMIN_KEY:
        raise HTTPException(status_code=401, detail="Admin key inválida.")
    return True

# ── Modelos ──────────────────────────────────────────────────

class RecopilarRequest(BaseModel):
    prompt: str
    fuentes: List[str] = ["LinkedIn"]

# ── Endpoints públicos ───────────────────────────────────────

@app.get("/")
def root():
    return {"status": "ok", "mensaje": "Career Compass API corriendo"}

@app.get("/observaciones")
async def get_observaciones():
    """Devuelve todas las observaciones aprobadas para el mapa y dashboard."""
    rows = await sb_select("observaciones", {"estado": "aprobado"})
    return rows

# ── Endpoints admin: Dashboard ───────────────────────────────

@app.get("/admin/kpis")
async def get_kpis(admin: bool = Depends(verify_admin)):
    """KPIs generales para el dashboard."""
    todas = await sb_select("observaciones")
    total = len(todas)
    aprobadas = sum(1 for r in todas if r.get("estado") == "aprobado")
    pendientes = sum(1 for r in todas if r.get("estado") == "pendiente")
    fuentes = list({r.get("fuente") for r in todas if r.get("fuente")})
    return {
        "total": total,
        "aprobadas": aprobadas,
        "pendientes": pendientes,
        "fuentes": fuentes,
        "paises": list({r.get("pais_cobertura") for r in todas if r.get("pais_cobertura")}),
    }

# ── Endpoints admin: Calidad ─────────────────────────────────

@app.get("/admin/calidad")
async def get_calidad(admin: bool = Depends(verify_admin)):
    """Métricas de calidad por fuente."""
    rows = await sb_select("observaciones")
    resumen = {}
    for r in rows:
        f = r.get("fuente", "Desconocida")
        if f not in resumen:
            resumen[f] = {"fuente": f, "total": 0, "con_salario": 0, "con_sector": 0, "con_competencia": 0}
        resumen[f]["total"] += 1
        if r.get("salario_min_cop"):
            resumen[f]["con_salario"] += 1
        if r.get("sector"):
            resumen[f]["con_sector"] += 1
        if r.get("competencia"):
            resumen[f]["con_competencia"] += 1

    result = []
    for v in resumen.values():
        t = v["total"] or 1
        pct_sal = round(v["con_salario"] / t, 2)
        calidad = "Alta" if pct_sal > 0.8 else "Media" if pct_sal >= 0.5 else "Baja"
        result.append({
            "fuente": v["fuente"],
            "total": v["total"],
            "pct_coords": 0,
            "pct_skill": round(v["con_competencia"] / t, 2),
            "pct_ciudad": round(v["con_sector"] / t, 2),
            "calidad_general": calidad,
        })
    return result

# ── Endpoints admin: Archivos / Auditoría ────────────────────

@app.get("/admin/archivos")
async def get_archivos(admin: bool = Depends(verify_admin)):
    rows = await sb_select("archivos")
    return rows

@app.get("/admin/auditoria/{archivo_id}")
async def get_auditoria(archivo_id: int, admin: bool = Depends(verify_admin)):
    rows = await sb_select("auditoria", {"archivo_id": archivo_id})
    return rows

# ── Endpoints admin: Subida de PDF/CSV ───────────────────────

@app.post("/admin/upload")
async def upload_file(file: UploadFile = File(...), admin: bool = Depends(verify_admin)):
    """
    Recibe un PDF o CSV, extrae observaciones y las guarda como pendientes.
    """
    contenido = await file.read()
    nombre = file.filename or "archivo"
    extension = nombre.rsplit(".", 1)[-1].lower()

    # Registrar archivo
    archivo = await sb_insert("archivos", {
        "nombre": nombre,
        "tipo": extension,
        "estado": "procesando",
        "created_at": datetime.utcnow().isoformat(),
    })
    archivo_id = archivo[0]["id"] if archivo else None

    observaciones = []

    if extension == "csv":
        import io
        import csv
        texto = contenido.decode("utf-8", errors="ignore")
        reader = csv.DictReader(io.StringIO(texto))
        for fila in reader:
            obs = _fila_a_observacion(fila, nombre, archivo_id)
            if obs:
                observaciones.append(obs)

    elif extension == "pdf":
        observaciones = await _extraer_pdf_con_gemini(contenido, nombre, archivo_id)

    else:
        raise HTTPException(status_code=400, detail="Solo se aceptan archivos PDF o CSV.")

    if observaciones:
        await sb_insert("observaciones", observaciones)

    # Actualizar estado del archivo
    if archivo_id:
        await sb_update("archivos", {"id": archivo_id}, {
            "estado": "procesado",
            "total_observaciones": len(observaciones),
            "updated_at": datetime.utcnow().isoformat(),
        })
        await sb_insert("auditoria", {
            "archivo_id": archivo_id,
            "accion": "upload_procesado",
            "estado_anterior": "procesando",
            "estado_nuevo": "procesado",
            "timestamp": datetime.utcnow().isoformat(),
        })

    return {
        "ok": True,
        "archivo": nombre,
        "observaciones_extraidas": len(observaciones),
        "mensaje": f"{len(observaciones)} observaciones guardadas como pendientes.",
    }


def _fila_a_observacion(fila: dict, fuente: str, archivo_id) -> dict | None:
    """Convierte una fila de CSV al formato de la tabla observaciones."""
    def safe_int(v):
        try: return int(float(str(v).replace(",", "").strip()))
        except: return None
    def safe_float(v):
        try: return float(str(v).replace(",", "").strip())
        except: return None

    return {
        "competencia":        fila.get("competencia") or fila.get("Competencia"),
        "tipo_competencia":   fila.get("tipo_competencia"),
        "tendencia":          fila.get("tendencia"),
        "pais_cobertura":     fila.get("pais_cobertura"),
        "nivel_geo":          fila.get("nivel_geo"),
        "sector":             fila.get("sector"),
        "demanda_pct":        safe_float(fila.get("demanda_pct")),
        "salario_min_cop":    safe_int(fila.get("salario_min_cop")),
        "salario_max_cop":    safe_int(fila.get("salario_max_cop")),
        "experiencia_años":   safe_float(fila.get("experiencia_años")),
        "año_reporte":        safe_int(fila.get("año_reporte")),
        "fuente":             fila.get("fuente") or fuente,
        "archivo_id":         archivo_id,
        "año_extraccion":     safe_int(fila.get("año_extraccion")),
        "pagina":             safe_int(fila.get("pagina")),
        "url_fuente":         fila.get("url_fuente"),
        "programa_academico": fila.get("programa_academico"),
        "estado":             "pendiente",
        "created_at":         datetime.utcnow().isoformat(),
        "updated_at":         datetime.utcnow().isoformat(),
    }


async def _extraer_pdf_con_gemini(contenido: bytes, nombre: str, archivo_id) -> list:
    """Extrae datos de un PDF usando Gemini."""
    if not GEMINI_KEY:
        return []

    import base64
    pdf_b64 = base64.b64encode(contenido).decode()

    prompt = """
Analiza este PDF de ofertas de trabajo y extrae observaciones laborales.
Devuelve ÚNICAMENTE un JSON válido, sin texto adicional ni bloques markdown:

{
  "observaciones": [
    {
      "competencia": "nombre del skill o competencia",
      "tipo_competencia": "técnica|blanda|certificación",
      "tendencia": "creciente|estable|decreciente",
      "pais_cobertura": "Colombia",
      "nivel_geo": "nacional|regional|ciudad",
      "sector": "sector económico",
      "demanda_pct": 0.0,
      "salario_min_cop": 0,
      "salario_max_cop": 0,
      "experiencia_años": 0.0,
      "año_reporte": 2024,
      "fuente": "nombre de la fuente",
      "pagina": 1,
      "url_fuente": "",
      "programa_academico": ""
    }
  ]
}

Extrae todos los datos que puedas del PDF. Si un campo no está disponible, usa null.
"""

    async with httpx.AsyncClient(timeout=60) as client:
        r = await client.post(
            f"https://generativelanguage.googleapis.com/v1beta/models/gemini-1.5-flash:generateContent?key={GEMINI_KEY}",
            json={
                "contents": [{
                    "parts": [
                        {"text": prompt},
                        {"inline_data": {"mime_type": "application/pdf", "data": pdf_b64}},
                    ]
                }]
            }
        )

    if r.status_code != 200:
        return []

    raw = r.json()["candidates"][0]["content"]["parts"][0]["text"].strip()
    if raw.startswith("```"):
        raw = raw.split("```")[1]
        if raw.startswith("json"):
            raw = raw[4:]
        raw = raw.strip()

    try:
        data = json.loads(raw)
        obs_list = data.get("observaciones", [])
    except Exception:
        return []

    ahora = datetime.utcnow().isoformat()
    result = []
    for obs in obs_list:
        obs["archivo_id"] = archivo_id
        obs["estado"] = "pendiente"
        obs["created_at"] = ahora
        obs["updated_at"] = ahora
        result.append(obs)
    return result

# ── Endpoints admin: Pendientes ──────────────────────────────

@app.get("/admin/pendientes")
async def listar_pendientes(admin: bool = Depends(verify_admin)):
    rows = await sb_select("observaciones", {"estado": "pendiente"})
    return rows


@app.post("/admin/pendientes/aprobar-todos")
async def aprobar_todos(admin: bool = Depends(verify_admin)):
    pendientes = await sb_select("observaciones", {"estado": "pendiente"})
    if not pendientes:
        return {"ok": True, "aprobados": 0}
    await sb_update("observaciones", {"estado": "pendiente"}, {
        "estado": "aprobado",
        "updated_at": datetime.utcnow().isoformat(),
    })
    return {"ok": True, "aprobados": len(pendientes)}


@app.post("/admin/pendientes/{obs_id}/aprobar")
async def aprobar_pendiente(obs_id: int, admin: bool = Depends(verify_admin)):
    await sb_update("observaciones", {"id": obs_id}, {
        "estado": "aprobado",
        "updated_at": datetime.utcnow().isoformat(),
    })
    return {"ok": True, "id": obs_id, "estado": "aprobado"}


@app.post("/admin/pendientes/{obs_id}/descartar")
async def descartar_pendiente(obs_id: int, admin: bool = Depends(verify_admin)):
    await sb_update("observaciones", {"id": obs_id}, {
        "estado": "descartado",
        "updated_at": datetime.utcnow().isoformat(),
    })
    return {"ok": True, "id": obs_id, "estado": "descartado"}

# ── Endpoints admin: Recopilación con IA ────────────────────

@app.post("/admin/recopilar")
async def recopilar(body: RecopilarRequest, admin: bool = Depends(verify_admin)):
    if not GEMINI_KEY:
        raise HTTPException(status_code=503, detail="GEMINI_KEY no configurada.")

    fuentes_str = ", ".join(body.fuentes)
    prompt = f"""
Eres un experto en mercado laboral colombiano.
Genera observaciones de demanda laboral basadas en: {body.prompt}
Fuentes a simular: {fuentes_str}

Devuelve ÚNICAMENTE un JSON válido sin texto adicional:

{{
  "observaciones": [
    {{
      "competencia": "nombre del skill",
      "tipo_competencia": "técnica|blanda|certificación",
      "tendencia": "creciente|estable|decreciente",
      "pais_cobertura": "Colombia",
      "nivel_geo": "nacional",
      "sector": "sector",
      "demanda_pct": 0.0,
      "salario_min_cop": 0,
      "salario_max_cop": 0,
      "experiencia_años": 0.0,
      "año_reporte": 2024,
      "fuente": "fuente",
      "pagina": null,
      "url_fuente": "",
      "programa_academico": ""
    }}
  ]
}}

Genera entre 5 y 15 observaciones coherentes y realistas.
"""

    async with httpx.AsyncClient(timeout=60) as client:
        r = await client.post(
            f"https://generativelanguage.googleapis.com/v1beta/models/gemini-1.5-flash:generateContent?key={GEMINI_KEY}",
            json={"contents": [{"parts": [{"text": prompt}]}]}
        )

    if r.status_code != 200:
        raise HTTPException(status_code=502, detail="Error al llamar a Gemini.")

    raw = r.json()["candidates"][0]["content"]["parts"][0]["text"].strip()
    if raw.startswith("```"):
        raw = raw.split("```")[1]
        if raw.startswith("json"):
            raw = raw[4:]
        raw = raw.strip()

    try:
        obs_list = json.loads(raw).get("observaciones", [])
    except Exception:
        raise HTTPException(status_code=502, detail="Gemini devolvió respuesta inválida.")

    ahora = datetime.utcnow().isoformat()
    for obs in obs_list:
        obs["estado"] = "pendiente"
        obs["created_at"] = ahora
        obs["updated_at"] = ahora

    if obs_list:
        await sb_insert("observaciones", obs_list)

    return {
        "ok": True,
        "insertadas": len(obs_list),
        "mensaje": f"{len(obs_list)} observaciones generadas y guardadas como pendientes.",
    }

# ── Configuración Gemini (guardar key) ───────────────────────

class GeminiConfig(BaseModel):
    api_key: str

@app.post("/admin/config/gemini")
async def set_gemini(body: GeminiConfig, admin: bool = Depends(verify_admin)):
    global GEMINI_KEY
    GEMINI_KEY = body.api_key
    return {"ok": True}

@app.get("/admin/config/gemini")
async def get_gemini(admin: bool = Depends(verify_admin)):
    return {"configurada": bool(GEMINI_KEY)}
