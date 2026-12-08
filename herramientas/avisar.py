import json, os, sys, urllib.request
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from vigilante_noticias import enviar
texto, hecho, ruta = sys.argv[1], sys.argv[2], sys.argv[3]
titulo, _, msg = texto.partition("|")
topic = os.environ["NTFY_TOPIC"].strip()
enviar(topic, titulo, msg or titulo, None, 5, ("white_check_mark",))
if hecho:
    e = json.load(open(ruta, encoding="utf-8"))
    for c in e.get("cola", []):
        if c["id"] == hecho:
            c["estado"] = "hecho"
    json.dump(e, open(ruta, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    print("marcada", hecho)
