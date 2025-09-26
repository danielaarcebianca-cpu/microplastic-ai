# app.py
from fastapi import FastAPI, Query
from fastapi.responses import HTMLResponse, JSONResponse
import requests
import datetime
import math
from typing import Dict, Any, List, Optional

app = FastAPI(title="IA Mundial – Riesgo de Microplásticos")

# =========================
# Utilidades de dominio
# =========================

KEYWORDS_TIPO = {
    "playa": "Playa", "beach": "Playa",
    "río": "Río", "rio": "Río", "river": "Río",
    "isla": "Isla", "island": "Isla",
    "laguna": "Laguna", "lago": "Lago", "lake": "Lago",
    "bahía": "Bahía", "bahia": "Bahía", "bay": "Bahía",
    "estero": "Estero"
}
AGUA_KEYWORDS = {"river", "río", "rio", "beach", "playa", "lake", "lago", "laguna", "bay", "bahía", "bahia", "isla", "island", "estero", "mar", "ocean", "oceano", "océano"}

RECHAZAR_WIKI = {"persona", "futbolista", "actor", "cantante", "escritor", "político", "político", "youtuber", "influencer", "árbitro", "tenista", "jugador", "baloncestista"}
ACEPTAR_WIKI = {"municipio", "ciudad", "localidad", "provincia", "departamento", "distrito",
                "playa", "río", "rio", "isla", "lago", "laguna", "bahía", "parque nacional", "reserva", "cabo", "golfo", "puerto", "estero"}

def inferir_tipo(nombre: str) -> str:
    n = (nombre or "").lower()
    for k, v in KEYWORDS_TIPO.items():
        if k in n:
            return v
    return "Cuerpo de agua"

def estacion_por_mes_y_lat(month: int, lat: float) -> str:
    if abs(lat) < 10:
        return "Lluviosa" if month in [5,6,7,8,9,10,11] else "Seca"
    if lat >= 0:
        return "Lluviosa" if month in [5,6,7,8,9,10] else "Seca"
    else:
        return "Lluviosa" if month in [11,12,1,2,3,4] else "Seca"

def haversine_km(lat1, lon1, lat2, lon2) -> float:
    R = 6371.0
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dphi = math.radians(lat2 - lat1)
    dlmb = math.radians(lon2 - lon1)
    a = math.sin(dphi/2)**2 + math.cos(p1)*math.cos(p2)*math.sin(dlmb/2)**2
    return 2*R*math.asin(math.sqrt(a))

# =========================
# Geocodificación (Nominatim)
# =========================

def geocodificar(nombre_lugar: str) -> Dict[str, Any]:
    """
    Usa Nominatim y elige el mejor candidato:
    - Prioriza nombres con keywords de cuerpos de agua
    - Pondera similitud por nombre
    - Devuelve: name, country, lat, lon, admin, timezone(—)
    """
    url = "https://nominatim.openstreetmap.org/search"
    params = {"q": nombre_lugar, "format": "json", "limit": 5, "addressdetails": 1}
    r = requests.get(url, params=params, headers={"User-Agent": "microplastics-ai"}, timeout=25)
    r.raise_for_status()
    data = r.json()
    if not data:
        raise ValueError("No se encontraron coordenadas para ese lugar.")

    q = nombre_lugar.lower()
    def score_candidate(c: Dict[str, Any]) -> float:
        s = 0.0
        display = c.get("display_name", "").lower()
        cls = c.get("class", "")
        typ = c.get("type", "")
        name = (c.get("namedetails", {}) or {}).get("name", "")
        # cercanía semántica
        if any(k in display for k in AGUA_KEYWORDS): s += 3
        if any(k in q for k in AGUA_KEYWORDS): s += 1.5
        # clase/tipo de OSM
        if cls in ("waterway", "natural", "place"): s += 1.0
        if typ in ("river", "stream", "beach", "bay", "lagoon", "lake", "island", "reservoir", "harbour"): s += 2.0
        # coincidencia de palabras
        for token in q.split():
            if token and token in display: s += 0.4
        # bonus si el país aparece
        country = (c.get("address") or {}).get("country", "")
        if country and country.lower() in display: s += 0.5
        return s

    best = max(data, key=score_candidate)
    addr = best.get("address", {})
    return {
        "name": best.get("display_name"),
        "country": addr.get("country", "—"),
        "lat": float(best["lat"]),
        "lon": float(best["lon"]),
        "admin1": addr.get("state") or addr.get("region"),
        "timezone": "auto"
    }

# =========================
# Clima (Open-Meteo)
# =========================

def clima_actual(lat: float, lon: float, timezone: str = "auto") -> Dict[str, Any]:
    url = "https://api.open-meteo.com/v1/forecast"
    params = {
        "latitude": lat, "longitude": lon,
        "current": "temperature_2m,precipitation,wind_speed_10m",
        "daily": "precipitation_sum",
        "timezone": timezone or "auto",
    }
    r = requests.get(url, params=params, timeout=25)
    r.raise_for_status()
    data = r.json()
    current = data.get("current", {})
    daily = data.get("daily", {})
    precip_day = None
    if daily and daily.get("precipitation_sum"):
        precip_day = daily["precipitation_sum"][0]
    return {
        "temperatura_c": current.get("temperature_2m"),
        "precipitacion_mm": current.get("precipitation"),
        "viento_ms": current.get("wind_speed_10m"),
        "precipitacion_dia_mm": precip_day,
    }

# =========================
# Wikipedia (mejorada)
# =========================

def _wiki_summary(title: str) -> Dict[str, Any]:
    """Devuelve summary REST de Wikipedia en ES; si no hay, intenta EN."""
    for lang in ["es", "en"]:
        url = f"https://{lang}.wikipedia.org/api/rest_v1/page/summary/{title.replace(' ', '_')}"
        try:
            w = requests.get(url, timeout=20)
            if w.status_code == 200:
                js = w.json()
                js["_lang"] = lang
                return js
        except:
            pass
    return {}

def _wiki_search_candidates(query: str, country_hint: Optional[str] = None) -> List[str]:
    """Busca títulos candidatos en ES con sesgo por país en la consulta."""
    q = query
    if country_hint and country_hint.lower() not in q.lower():
        q = f"{query} {country_hint}"
    try:
        url = "https://es.wikipedia.org/w/api.php"
        params = {
            "action": "query",
            "list": "search",
            "srsearch": q,
            "srlimit": 6,
            "format": "json",
        }
        s = requests.get(url, params=params, timeout=20)
        s.raise_for_status()
        js = s.json()
        titles = [hit["title"] for hit in js.get("query", {}).get("search", [])]
        return titles
    except:
        return []

def wikipedia_contexto(nombre_lugar: str, lat: float, lon: float, country: Optional[str]) -> str:
    """
    1) Busca 4–6 títulos candidatos (añade país como pista).
    2) Carga summary REST de cada título.
    3) Filtra personas/ambigüas; prioriza descripciones con palabras de lugares/cuerpos de agua.
    4) Si el summary tiene coords (field 'coordinates'), valida distancia < 200 km.
    5) Devuelve el mejor extracto.
    """
    candidates = _wiki_search_candidates(nombre_lugar, country) or [nombre_lugar]
    best_extract = ""
    best_score = -1.0

    for title in candidates[:6]:
        js = _wiki_summary(title)
        if not js or js.get("type") == "disambiguation":  # descarta páginas ambiguas
            continue

        desc = (js.get("description") or "").lower()
        extract = (js.get("extract") or "").strip()
        if not extract:
            continue

        # filtros anti-personas
        if any(x in desc for x in RECHAZAR_WIKI):
            continue

        # puntaje base por palabras de lugar
        s = 0.0
        if any(x in desc for x in ACEPTAR_WIKI): s += 2.0
        # bonus si menciona en extracto
        if any(x in extract.lower() for x in ACEPTAR_WIKI): s += 1.0

        # distancia si hay coords en summary
        coords = js.get("coordinates") or {}
        if "lat" in coords and "lon" in coords:
            d = haversine_km(lat, lon, coords["lat"], coords["lon"])
            if d <= 50: s += 2.0
            elif d <= 200: s += 1.0
            else: s -= 1.0  # demasiado lejos de las coords pedidas

        # coincidencia de nombre
        ttl_lower = (js.get("title") or "").lower()
        qlower = nombre_lugar.lower()
        for token in qlower.split():
            if token and token in ttl_lower:
                s += 0.3

        if s > best_score:
            best_score = s
            best_extract = extract

    return best_extract[:900]  # recorte por seguridad

# =========================
# Factores y puntaje
# =========================

def detectar_factores(texto: str, tipo: str) -> List[str]:
    t = (texto or "").lower()
    factores = []
    if any(k in t for k in ["urbano", "metropolit", "ciudad", "puerto", "industrial", "refinería", "refineria", "astillero"]):
        factores.append("Zona urbana/industrial")
    if any(k in t for k in ["turismo", "balneario", "hotel", "resort", "playa", "surf", "crucero", "puerto deportivo"]):
        factores.append("Turismo/uso recreativo")
    if any(k in t for k in ["parque nacional", "área protegida", "area protegida", "reserva", "refugio", "conservación", "conservacion"]):
        factores.append("Área protegida")
    if tipo == "Río": factores.append("Río (arrastre de cuenca)")
    if tipo == "Playa": factores.append("Playa (acumulación por corrientes)")
    if tipo == "Isla": factores.append("Isla (exposición por corrientes)")
    if not factores:
        factores.append("Contexto ambiental neutro/indeterminado")
    return factores

def puntuar_riesgo(tipo: str, factores: List[str], clima: Dict[str, Any], lat: float) -> Dict[str, Any]:
    score = 0
    just: List[str] = []
    base_tipo = {"Playa": 6, "Río": 7, "Isla": 5}
    add = base_tipo.get(tipo, 4)
    score += add; just.append(f"Tipo: {tipo} (+{add})")

    if "Zona urbana/industrial" in factores:
        score += 7; just.append("Zona urbana/industrial (+7)")
    if "Turismo/uso recreativo" in factores:
        score += 5; just.append("Turismo/uso recreativo (+5)")
    if "Área protegida" in factores:
        score -= 6; just.append("Área protegida (−6)")
    if "Río (arrastre de cuenca)" in factores:
        score += 3; just.append("Río: arrastre de cuenca (+3)")
    if "Playa (acumulación por corrientes)" in factores:
        score += 2; just.append("Playa: acumulación (+2)")
    if "Isla (exposición por corrientes)" in factores:
        score += 2; just.append("Isla: exposición (+2)")

    temp = clima.get("temperatura_c")
    rain_day = clima.get("precipitacion_dia_mm")
    wind = clima.get("viento_ms")

    if rain_day is not None:
        if rain_day >= 50: score += 6; just.append(f"Lluvia diaria alta ({rain_day} mm) (+6)")
        elif rain_day >= 10: score += 3; just.append(f"Lluvia diaria moderada ({rain_day} mm) (+3)")
    if wind is not None:
        if wind >= 10: score += 3; just.append(f"Viento fuerte ({wind} m/s) (+3)")
        elif wind >= 5: score += 1; just.append(f"Viento moderado ({wind} m/s) (+1)")
    if temp is not None and temp >= 30:
        score += 1; just.append(f"Temperatura alta ({temp} °C) (+1)")

    mes = datetime.datetime.now().month
    season = estacion_por_mes_y_lat(mes, lat)
    if season == "Lluviosa":
        score += 2; just.append("Temporada lluviosa (+2)")

    score = max(1, min(30, score))
    categoria = "Bajo" if score <= 10 else ("Medio" if score <= 20 else "Alto")

    return {"score": score, "categoria": categoria, "justificacion": just, "temporada_estimada": season}

def recomendaciones_por_categoria(cat: str, tipo: str) -> List[str]:
    base = [
        "Reduzca plásticos de un solo uso y gestione bien los residuos.",
        "Participe en limpiezas de playa/ribera cuando sea posible."
    ]
    if cat == "Bajo":
        return base + ["Mantenga prácticas responsables para conservar la calidad del agua."]
    if cat == "Medio":
        extra = [
            "Evite descargas de residuos o vertidos cercanos.",
            "Refuerce señalización y educación ambiental para visitantes."
        ]
        return base + extra
    # Alto
    extra = [
        "Precaución al realizar pesca o actividades turísticas: posible acumulación de microplásticos.",
        "Considere monitoreo más frecuente por autoridades/guardaparques.",
        "Promueva proyectos locales de reducción de fuentes de plástico en la cuenca."
    ]
    # consejos específicos según tipo
    if tipo == "Río":
        extra.append("Revise aportes desde la cuenca (drenajes, tormentas, descargas urbanas).")
    if tipo == "Playa":
        extra.append("Instale/fortalezca puntos de recolección de residuos en accesos a la playa.")
    if tipo == "Isla":
        extra.append("Supervise arribazones de plásticos transportados por corrientes.")
    return base + extra

# =========================
# UI
# =========================

@app.get("/", response_class=HTMLResponse)
def ui():
    return """
<!doctype html>
<html>
<head>
  <meta charset="utf-8"/>
  <meta name="viewport" content="width=device-width, initial-scale=1"/>
  <title>IA Mundial – Riesgo de Microplásticos</title>
  <style>
    :root{
      --bg:#0b1020; --card:#101933; --muted:#9db0d1; --text:#e9f0ff;
      --ok:#22c55e33; --warn:#f59e0b33; --bad:#ef444433; --chip:#1e2a4a;
      --primary:#60a5fa; --border:#243056;
    }
    *{box-sizing:border-box}
    body{font-family:system-ui,-apple-system,Segoe UI,Roboto;background:linear-gradient(180deg,#07122a,#0b1020);color:var(--text);margin:0}
    .wrap{max-width:900px;margin:32px auto;padding:0 16px}
    h1{margin:0 0 8px 0;font-weight:800;letter-spacing:.3px}
    .sub{color:var(--muted);margin:0 0 16px 0}
    .card{background:var(--card);border:1px solid var(--border);border-radius:16px;padding:16px;box-shadow:0 8px 32px rgba(0,0,0,.25);margin-top:16px}
    input{padding:12px 14px;border-radius:12px;border:1px solid var(--border);width:100%;background:#0b1430;color:var(--text)}
    button{padding:12px 16px;border-radius:12px;border:0;background:var(--primary);color:#07122a;cursor:pointer;font-weight:700}
    .row{display:flex;gap:10px;align-items:center}
    .row>div{flex:1}
    .chips{display:flex;gap:8px;flex-wrap:wrap;margin:10px 0}
    .chip{background:var(--chip);border:1px solid var(--border);padding:6px 10px;border-radius:999px;font-size:12px;color:var(--muted)}
    .ok{background:var(--ok);border:1px solid #22c55e55}
    .warn{background:var(--warn);border:1px solid #f59e0b55}
    .bad{background:var(--bad);border:1px solid #ef444455}
    .muted{color:var(--muted)}
    ul{margin:8px 0 0 18px}
    .title{display:flex;gap:8px;align-items:center}
    .tag{padding:4px 8px;border-radius:999px;background:#0f1b3a;border:1px solid var(--border);font-size:12px;color:var(--muted)}
    .recs{background:#10223f;border:1px dashed #31538d}
    .small{font-size:12px}
    .grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(240px,1fr));gap:10px;margin:10px 0}
    .num{font-size:28px;font-weight:800}
    a{color:#93c5fd;text-decoration:none}
    .footer{margin:32px 0;color:var(--muted);font-size:12px;text-align:center}
  </style>
</head>
<body>
  <div class="wrap">
    <h1>IA Mundial – Riesgo de Microplásticos</h1>
    <p class="sub">Escribe un lugar (ej. <em>Playa Manuel Antonio</em>, <em>Río Tárcoles</em>, <em>Miami Beach</em>) y estima el riesgo (1–30), clima y contexto.</p>

    <div class="card">
      <div class="row">
        <div><input id="place" placeholder="Ej: Playa Manuel Antonio"/></div>
        <button id="btn">Predecir</button>
      </div>
      <p class="small muted" id="hint">Consejo: incluye el país si hay ambigüedad (p.ej. “Bahía Drake Costa Rica”).</p>
    </div>

    <div id="out"></div>

    <div class="footer">Fuente de datos: OpenStreetMap (Nominatim), Open-Meteo y Wikipedia.</div>
  </div>

<script>
async function run(){
  const p = document.getElementById('place').value.trim();
  const out = document.getElementById('out');
  if(!p){ alert("Escribe un lugar"); return; }
  out.innerHTML = '<div class="card"><span class="muted">Procesando…</span></div>';
  try{
    const r = await fetch('/predict?place='+encodeURIComponent(p));
    const js = await r.json();
    if(js.error){ out.innerHTML = '<div class="card bad"><b>Error:</b> '+js.error+'</div>'; return; }

    const cat = js.result.categoria;
    const catCls = cat==='Alto'?'bad':(cat==='Medio'?'warn':'ok');

    const climaChips = `
      <div class="chips">
        <span class="chip">Temp: ${js.clima.temperatura_c ?? '—'} °C</span>
        <span class="chip">Lluvia (día): ${js.clima.precipitacion_dia_mm ?? '—'} mm</span>
        <span class="chip">Viento: ${js.clima.viento_ms ?? '—'} m/s</span>
        <span class="chip">Temporada: ${js.result.temporada_estimada}</span>
      </div>`;

    const factores = js.result.justificacion.map(j=>'<li>'+j+'</li>').join('');

    const recs = (js.recomendaciones||[]).map(r=>'<li>'+r+'</li>').join('');

    out.innerHTML = `
      <div class="card">
        <div class="title">
          <h2 style="margin:0">${js.place.name}</h2>
          <span class="tag">${js.place.country||'—'}</span>
        </div>
        <div class="muted">${(js.place.lat).toFixed(4)}, ${(js.place.lon).toFixed(4)} · ${js.tipo}</div>

        <div class="grid">
          <div class="card ${catCls}">
            <div class="small muted">Riesgo estimado</div>
            <div class="num">${js.result.score} / 30</div>
            <div><b>Categoría:</b> ${js.result.categoria}</div>
          </div>
          <div class="card">
            <div class="small muted">Clima</div>
            ${climaChips}
          </div>
        </div>

        <h3 style="margin:8px 0 6px 0">Factores detectados</h3>
        <ul>${factores}</ul>

        ${js.contexto ? `<h3 style="margin:14px 0 6px 0">Contexto (Wikipedia)</h3><p class="muted">${js.contexto}</p>` : ''}

        <div class="card recs" style="margin-top:12px">
          <h3 style="margin:0 0 6px 0">Recomendaciones</h3>
          <ul>${recs}</ul>
          <p class="small muted">Estas recomendaciones son orientativas; el riesgo real puede variar por corrientes, mareas y fuentes locales.</p>
        </div>
      </div>
    `;
  }catch(e){
    out.innerHTML = '<div class="card bad"><b>Error:</b> '+e+'</div>';
  }
}

document.getElementById('btn').addEventListener('click', run);
document.getElementById('place').addEventListener('keydown', (ev)=>{ if(ev.key==='Enter') run(); });
</script>
</body>
</html>
    """

# =========================
# API
# =========================

@app.get("/predict")
def predict(place: str = Query(..., description="Nombre del lugar a evaluar")):
    try:
        # 1) Geocodificación robusta
        geo = geocodificar(place)
        lat, lon = geo["lat"], geo["lon"]

        # 2) Tipo por nombre
        tipo = inferir_tipo(place)

        # 3) Clima
        clima = clima_actual(lat, lon, geo.get("timezone"))

        # 4) Wikipedia mejorada (sesgo por país/coords + filtros)
        ctx = wikipedia_contexto(place, lat, lon, geo.get("country"))

        # 5) Factores & puntaje
        factores = detectar_factores(ctx, tipo)
        puntaje = puntuar_riesgo(tipo, factores, clima, lat)

        # 6) Recomendaciones según categoría y tipo
        recs = recomendaciones_por_categoria(puntaje["categoria"], tipo)

        return JSONResponse({
            "place": geo,
            "tipo": tipo,
            "clima": clima,
            "contexto": ctx,
            "result": puntaje,
            "recomendaciones": recs
        })
    except Exception as e:
        return JSONResponse({"error": str(e)}, status_code=400)
