#!/usr/bin/env python3
"""Vigilante de noticias deportivas.

Lee TODOS los titulares de los feeds RSS/Atom (sin IA, no gasta tokens), agrupa
los que hablan de lo mismo y decide la importancia por lo que hace la prensa:
  - cuantos medios distintos cuentan la misma noticia (verificacion cruzada),
  - si abre la portada de algun medio (primeros titulares de su feed),
  - un pequeno extra por palabras importantes (no son obligatorias).
Avisa al movil solo si la noticia llega al umbral y la cuentan N medios o mas.

Uso: python3 -I vigilante_noticias.py fuentes.json reglas.json estado.json [--sin-enviar]
Variable de entorno: NTFY_TOPIC (nombre secreto del canal de avisos en ntfy.sh).
Solo usa la biblioteca estandar de Python.
"""
import hashlib
import json
import os
import re
import sys
import unicodedata
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from zoneinfo import ZoneInfo

MADRID = ZoneInfo("Europe/Madrid")
UA = {"User-Agent": "Mozilla/5.0 (compatible; titotenis-vigilante/1.0)"}
PARADAS = set("""para como pero sobre entre desde hasta tras ante este esta estos estas
del las los una uno unos unas con por que mas sus son han fue ser tiene tienen
the and for with from after over into his her will""".split())


def normalizar(texto):
    t = unicodedata.normalize("NFKD", texto or "")
    t = "".join(c for c in t if not unicodedata.combining(c)).lower()
    return re.sub(r"[^a-z0-9 ]+", " ", t)


def tokens(titulo):
    return {w for w in normalizar(titulo).split() if len(w) >= 4 and w not in PARADAS}


def fecha(texto):
    if not texto:
        return None
    try:
        d = parsedate_to_datetime(texto)
    except (TypeError, ValueError):
        try:
            d = datetime.fromisoformat(texto.replace("Z", "+00:00"))
        except ValueError:
            return None
    return d if d.tzinfo else d.replace(tzinfo=timezone.utc)


def texto_de(el, *nombres):
    for n in nombres:
        x = el.find(n)
        if x is not None and (x.text or "").strip():
            return x.text.strip()
    return ""


def leer_feed(contenido, nombre):
    """Devuelve lista de dicts {titulo, enlace, fecha, medio, pos} de un RSS o Atom."""
    raiz = ET.fromstring(contenido)
    items = []
    for it in raiz.iter("item"):
        titulo = texto_de(it, "title")
        medio = nombre
        fuente = it.find("source")
        if fuente is not None and (fuente.text or "").strip():
            medio = fuente.text.strip()
            sufijo = " - " + medio
            if titulo.endswith(sufijo):
                titulo = titulo[: -len(sufijo)]
        items.append({"titulo": titulo, "enlace": texto_de(it, "link"),
                      "fecha": fecha(texto_de(it, "pubDate", "date")), "medio": medio})
    atom = "{http://www.w3.org/2005/Atom}"
    for it in raiz.iter(atom + "entry"):
        enlace = it.find(atom + "link")
        items.append({"titulo": texto_de(it, atom + "title"),
                      "enlace": enlace.get("href", "") if enlace is not None else "",
                      "fecha": fecha(texto_de(it, atom + "updated", atom + "published")),
                      "medio": nombre})
    items = [i for i in items if i["titulo"]]
    for pos, i in enumerate(items):
        i["pos"] = pos
    return items


def descargar(url):
    req = urllib.request.Request(url, headers=UA)
    with urllib.request.urlopen(req, timeout=15) as r:
        return r.read()


def puntuar(titulo, reglas):
    """Extra por palabras importantes (tope) menos penalizaciones por titulares basura."""
    t = " " + normalizar(titulo) + " "
    extra = resta = 0
    for palabra, valor in reglas["palabras"].items():
        if re.search(r"\b" + re.escape(normalizar(palabra).strip()), t):
            extra += valor
    for palabra, valor in reglas["palabras_que_restan"].items():
        if re.search(r"\b" + re.escape(normalizar(palabra).strip()), t):
            resta += valor
    return min(extra, reglas["tope_palabras"]) + resta


def puntuar_grupo(grupo, reglas):
    medios = sorted({i["medio"] for i in grupo["items"]})
    portada = max((reglas["bonus_portada"] if i["pos"] < reglas["posiciones_portada"] else 0)
                  for i in grupo["items"])
    palabras = max(puntuar(i["titulo"], reglas) for i in grupo["items"])
    return reglas["puntos_por_medio"] * min(len(medios), reglas["tope_medios"]) + portada + palabras, medios


def agrupar(items):
    """Agrupa titulares parecidos (mismas palabras clave) en una misma noticia."""
    grupos = []
    for it in items:
        tk = tokens(it["titulo"])
        it["_tk"] = tk
        for g in grupos:
            comun = len(tk & g["tk"])
            union = len(tk | g["tk"]) or 1
            if comun >= 3 and comun / union >= 0.3:
                g["items"].append(it)
                g["tk"] |= tk
                break
        else:
            grupos.append({"items": [it], "tk": set(tk)})
    return grupos


def clave(grupo):
    base = " ".join(sorted(grupo["tk"]))[:200]
    return hashlib.sha1(base.encode()).hexdigest()[:16]


def elegir_estilo(estilos, estado):
    """Rota estilos: evita los ultimos usados y prefiere los marcados como buenos."""
    usados = estado.setdefault("estilos_usados", [])
    lista = estilos["estilos"]
    rend = estilos.get("rendimiento", {})
    libres = [e for e in lista if e["nombre"] not in usados[-3:]] or lista
    # los que mejor rinden pesan doble
    pool = libres + [e for e in libres if rend.get(e["nombre"], 0) > 0]
    e = pool[int(hashlib.sha1(datetime.now().isoformat().encode()).hexdigest(), 16) % len(pool)]
    usados.append(e["nombre"])
    del usados[:-6]
    return e


def deporte(titulo):
    t = normalizar(titulo)
    for nombre, pals in (("tenis", ["tenis", "alcaraz", "sinner", "djokovic", "nadal", "atp", "wta", "grand slam", "copa davis"]),
                         ("motor", ["f1", "formula 1", "verstappen", "motogp", "marquez", "alonso", "gran premio"]),
                         ("baloncesto", ["nba", "acb", "euroliga", "baloncesto"])):
        if any(p in t for p in pals):
            return nombre
    return "futbol"


def borrador(titular, estilo):
    return (f"Crea un {estilo['texto']}, marca TimeToTennis (logo abajo). "
            "Estructura del texto: frase epica corta arriba y, debajo, un subtitulo con el dato clave "
            "(protagonista = el ganador). Escudos y logos reales de los equipos. "
            "Tema de partida: " + titular + "\n"
            "Si la noticia da para ello, haz 2-4 imagenes del mismo estilo "
            "(portada, dato clave, contexto).\n"
            "Descripcion para TikTok: titulo en mayusculas con emojis, 1-2 frases breves con lo esencial "
            "(solo datos verificados, busca en la web), pregunta final al publico y 6-8 hashtags "
            "(tema, jugador/equipo, competicion, #ParaTi #FYP).")


def enviar(topic, titulo, mensaje, enlace, prioridad=4, etiquetas=("tennis",)):
    cuerpo = json.dumps({"topic": topic, "title": titulo, "message": mensaje, "markdown": True,
                         "click": enlace or None, "priority": prioridad, "tags": list(etiquetas)}).encode()
    req = urllib.request.Request("https://ntfy.sh/", data=cuerpo,
                                 headers={"Content-Type": "application/json", **UA})
    urllib.request.urlopen(req, timeout=15).read()


def cargar_estado(ruta, hoy):
    try:
        with open(ruta, encoding="utf-8") as f:
            e = json.load(f)
    except (OSError, ValueError):
        e = {}
    e.setdefault("vistos", {})
    if e.get("dia") != hoy:
        e["dia"], e["enviadas_hoy"], e["info_hoy"] = hoy, 0, 0
    limite = (datetime.now(timezone.utc) - timedelta(days=3)).isoformat()
    vistos = {}
    for k, v in e["vistos"].items():
        v = v if isinstance(v, dict) else {"t": v, "tk": []}
        if v["t"] >= limite:
            vistos[k] = v
    e["vistos"] = vistos
    return e


def ya_avisada(grupo, estado):
    """True si esta noticia (aunque con otras palabras) ya se aviso hace poco."""
    for k, v in estado["vistos"].items():
        if k == clave(grupo):
            return True
        comun = len(grupo["tk"] & set(v["tk"]))
        if comun >= 3 and comun / (len(v["tk"]) or 1) >= 0.4:
            return True
    return False


def main():
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    sin_enviar = "--sin-enviar" in sys.argv
    forzar = "--forzar" in sys.argv  # prueba: manda la mejor noticia sin mirar umbral ni tope
    fuentes = json.load(open(args[0], encoding="utf-8"))["fuentes"]
    reglas = json.load(open(args[1], encoding="utf-8"))
    estilos = json.load(open(os.path.join(os.path.dirname(os.path.abspath(args[1])),
                                          "estilos.json"), encoding="utf-8"))
    ruta_estado = args[2]
    topic = os.environ.get("NTFY_TOPIC", "").strip()
    ahora = datetime.now(timezone.utc)
    ahora_madrid = ahora.astimezone(MADRID)

    desde, hasta = reglas["horas_silencio"]
    if desde <= ahora_madrid.hour < hasta:
        print("Horas de silencio, no hago nada.")
        return

    items, fallos = [], 0
    for f in fuentes:
        try:
            nuevos = leer_feed(descargar(f["url"]), f["nombre"])
            items += nuevos
            print(f"OK    {f['nombre']}: {len(nuevos)} titulares  {f['url']}")
        except Exception as e:  # una fuente caida no debe parar el resto
            fallos += 1
            print(f"FALLO {f['nombre']}: {type(e).__name__} {e}  {f['url']}")
    limite = ahora - timedelta(hours=reglas["antiguedad_maxima_horas"])
    items = [i for i in items if i["fecha"] is None or i["fecha"] >= limite]
    print(f"{len(items)} titulares recientes de {len(fuentes) - fallos}/{len(fuentes)} fuentes")

    hoy = ahora_madrid.date().isoformat()
    estado = cargar_estado(ruta_estado, hoy)
    candidatas = []
    for g in agrupar(items):
        puntos, medios = puntuar_grupo(g, reglas)
        if any(d in normalizar(i["titulo"]) for i in g["items"] for d in
               (normalizar(x) for x in reglas.get("titulos_descartados", []))):
            continue
        if len(medios) >= reglas["minimo_medios"] and puntos >= (0 if forzar else reglas["umbral"]):
            candidatas.append((puntos, g, medios))
    candidatas.sort(key=lambda c: -c[0])

    try:
        with open(os.path.join(os.path.dirname(os.path.abspath(args[1])), "dias_de_partido.json"), encoding="utf-8") as fp:
            dia_partido = hoy in json.load(fp).get("fechas", [])
    except (OSError, ValueError):
        dia_partido = False
    tope_dia = reglas["maximo_avisos_dia_de_partido"] if dia_partido else reglas["maximo_avisos_al_dia"]
    deportes_hoy = set(estado.get("deportes_hoy", [])) if estado.get("dia") == hoy else set()
    enviados = 0
    for puntos, g, medios in candidatas:
        k = clave(g)
        if ya_avisada(g, estado) and not forzar:
            continue
        if enviados >= (1 if forzar else reglas["maximo_avisos_por_ejecucion"]):
            break
        dep = deporte(min(g["items"], key=lambda i: i["pos"])["titulo"])
        if dia_partido and dep in deportes_hoy and not forzar:
            continue
        if estado["enviadas_hoy"] >= tope_dia and not forzar:
            print("Limite diario de avisos alcanzado.")
            break
        mejor = min(g["items"], key=lambda i: i["pos"])
        estilo = elegir_estilo(estilos, estado)
        mensaje = (f"**IMPORTANTE** - confirmada por: {', '.join(medios)}  (puntos: {puntos})\n"
                   f"Estilo: {estilo['nombre']}\n\n"
                   f"Prompt para ChatGPT:\n{borrador(mejor['titulo'], estilo)}")
        print(f"AVISO [{puntos}] {mejor['titulo']}  <- {', '.join(medios)}")
        if sin_enviar or not topic:
            print("   (no envio: falta NTFY_TOPIC o modo --sin-enviar)")
        else:
            enviar(topic, "\u2b50 " + mejor["titulo"], mensaje, mejor["enlace"], 5, ("star",))
        if not (sin_enviar or not topic or forzar):
            estado["vistos"][k] = {"t": ahora.isoformat(), "tk": sorted(g["tk"])[:12]}
            estado["enviadas_hoy"] += 1
            deportes_hoy.add(dep)
            estado["deportes_hoy"] = sorted(deportes_hoy)
            cola = estado.setdefault("cola", [])
            cola.append({"id": hashlib.sha1(k.encode()).hexdigest()[:10], "t": ahora.isoformat(),
                         "titular": mejor["titulo"], "enlace": mejor["enlace"], "medios": list(medios),
                         "estilo": estilo["nombre"], "prompt": borrador(mejor["titulo"], estilo),
                         "estado": "pendiente"})
            del cola[:-20]
        enviados += 1

    if enviados and not (sin_enviar or not topic or forzar):
        with open(ruta_estado, "w", encoding="utf-8") as f:
            json.dump(estado, f, ensure_ascii=False, indent=1)

    # Nivel informativo: noticias normales (2+ medios) sin post; llegan en silencio y con tope diario
    if not forzar:
        info_min = reglas.get("umbral_informativo", 9)
        tope_info = reglas.get("maximo_informativas_al_dia", 12)
        enviadas_info = estado.get("info_hoy", 0) if estado.get("dia") == hoy else 0
        cand_info = []
        for g in agrupar(items):
            pts, med = puntuar_grupo(g, reglas)
            if len(med) >= reglas["minimo_medios"] and info_min <= pts < reglas["umbral"]:
                cand_info.append((pts, g, med))
        cand_info.sort(key=lambda c: -c[0])
        nuevas_info = 0
        for pts, g, med in cand_info:
            if enviadas_info >= tope_info or nuevas_info >= reglas.get('maximo_informativas_por_ejecucion', 1) or ya_avisada(g, estado):
                continue
            if any(d in normalizar(i["titulo"]) for i in g["items"] for d in
                   (normalizar(x) for x in reglas.get("titulos_descartados", []))):
                continue
            mj = min(g["items"], key=lambda i: i["pos"])
            print(f"INFO [{pts}] {mj['titulo']}")
            if not (sin_enviar or not topic):
                enviar(topic, mj["titulo"], f"Noticia ({', '.join(med)}, puntos {pts})", mj["enlace"], 3, ("newspaper",))
                estado["vistos"][clave(g)] = {"t": ahora.isoformat(), "tk": sorted(g["tk"])[:12]}
                enviadas_info += 1
                nuevas_info += 1
                enviados_info_nuevos = True
        if not (sin_enviar or not topic):
            estado["info_hoy"] = enviadas_info
            estado["dia"] = hoy
            if enviadas_info:
                with open(ruta_estado, "w", encoding="utf-8") as f:
                    json.dump(estado, f, ensure_ascii=False, indent=1)
    print(f"Avisos esta ejecucion: {enviados}")
    if fallos == len(fuentes):
        sys.exit("Ninguna fuente respondio")


if __name__ == "__main__":
    main()
