#!/usr/bin/env python3
"""Vigilante de noticias deportivas.

Lee feeds RSS/Atom, puntua los titulares con reglas simples (sin IA, no gasta
tokens), agrupa los que hablan de lo mismo y avisa al movil solo cuando:
  - la noticia llega al umbral de importancia, y
  - la cuentan al menos N medios distintos (verificacion cruzada).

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
    """Devuelve lista de dicts {titulo, enlace, fecha, medio} de un RSS o Atom."""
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
    return [i for i in items if i["titulo"]]


def descargar(url):
    req = urllib.request.Request(url, headers=UA)
    with urllib.request.urlopen(req, timeout=15) as r:
        return r.read()


def puntuar(titulo, reglas):
    t = " " + normalizar(titulo) + " "
    puntos = 0
    for tabla in (reglas["palabras"], reglas["palabras_que_restan"]):
        for palabra, valor in tabla.items():
            if re.search(r"\b" + re.escape(normalizar(palabra).strip()), t):
                puntos += valor
    return puntos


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


def borrador(titular):
    return ("Crea un cartel vertical 9:16 de noticia deportiva, estilo TimeToTennis: "
            "fondo oscuro con colores intensos, tipografia grande y llamativa, "
            "foto realista de los protagonistas, logo TimeToTennis abajo. "
            "Titular principal: " + titular)


def enviar(topic, titulo, mensaje, enlace):
    cuerpo = json.dumps({"topic": topic, "title": titulo, "message": mensaje,
                         "click": enlace or None, "priority": 4, "tags": ["tennis"]}).encode()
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
        e["dia"], e["enviadas_hoy"] = hoy, 0
    limite = (datetime.now(timezone.utc) - timedelta(days=3)).isoformat()
    e["vistos"] = {k: v for k, v in e["vistos"].items() if v >= limite}
    return e


def main():
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    sin_enviar = "--sin-enviar" in sys.argv
    fuentes = json.load(open(args[0], encoding="utf-8"))["fuentes"]
    reglas = json.load(open(args[1], encoding="utf-8"))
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

    estado = cargar_estado(ruta_estado, ahora_madrid.date().isoformat())
    candidatas = []
    for g in agrupar(items):
        medios = sorted({i["medio"] for i in g["items"]})
        puntos = max(puntuar(i["titulo"], reglas) for i in g["items"]) + min(len(medios) - 1, 3)
        if len(medios) >= reglas["minimo_medios"] and puntos >= reglas["umbral"]:
            candidatas.append((puntos, g, medios))
    candidatas.sort(key=lambda c: -c[0])

    enviados = 0
    for puntos, g, medios in candidatas:
        k = clave(g)
        if k in estado["vistos"]:
            continue
        if estado["enviadas_hoy"] >= reglas["maximo_avisos_al_dia"]:
            print("Limite diario de avisos alcanzado.")
            break
        mejor = max(g["items"], key=lambda i: puntuar(i["titulo"], reglas))
        mensaje = (f"Confirmada por: {', '.join(medios)}  (puntos: {puntos})\n\n"
                   f"Prompt para ChatGPT:\n{borrador(mejor['titulo'])}")
        print(f"AVISO [{puntos}] {mejor['titulo']}  <- {', '.join(medios)}")
        if sin_enviar or not topic:
            print("   (no envio: falta NTFY_TOPIC o modo --sin-enviar)")
        else:
            enviar(topic, mejor["titulo"], mensaje, mejor["enlace"])
        estado["vistos"][k] = ahora.isoformat()
        estado["enviadas_hoy"] += 1
        enviados += 1

    if enviados:
        with open(ruta_estado, "w", encoding="utf-8") as f:
            json.dump(estado, f, ensure_ascii=False, indent=1)
    print(f"Avisos esta ejecucion: {enviados}")
    if fallos == len(fuentes):
        sys.exit("Ninguna fuente respondio")


if __name__ == "__main__":
    main()
