"""Radar Laboral automático.

Busca ofertas, capacitaciones y noticias de IA nuevas, las deduplica contra lo
que ya hay en el Google Sheet y agrega SOLO filas nuevas al final de cada
pestaña. Nunca modifica ni borra filas existentes (solo usa "append").

Uso:
    python -m radar.actualizar              # corrida real
    python -m radar.actualizar --dry-run    # busca y muestra, no escribe nada
    python -m radar.actualizar --solo Ofertas NoticiasIA

Variables de entorno:
    GEMINI_API_KEY                clave de Google AI Studio (obligatoria)
    GOOGLE_SERVICE_ACCOUNT_JSON   JSON de la cuenta de servicio (obligatoria salvo en --dry-run)
    SHEET_ID                      opcional, pisa el ID de config.py
    GEMINI_MODELS                 opcional, lista separada por comas
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import io
import json
import os
import re
import sys
import time
import unicodedata
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta
from pathlib import Path
from urllib.parse import parse_qsl, quote, unquote, urlencode, urlsplit
from zoneinfo import ZoneInfo

import requests

from . import config as cfg

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) "
      "Chrome/131.0 Safari/537.36")
ESTADO_PATH = Path("data/estado.json")


def log(msg: str) -> None:
    print(msg, flush=True)


# =============================================================================
# Texto, fechas y URLs
# =============================================================================
def hoy() -> date:
    return datetime.now(ZoneInfo(cfg.ZONA_HORARIA)).date()


def sin_tildes(s: str) -> str:
    return "".join(c for c in unicodedata.normalize("NFD", str(s or "")) if unicodedata.category(c) != "Mn")


def clave_texto(s: str) -> str:
    """Minúsculas, sin tildes y solo letras/números: para comparar textos."""
    return re.sub(r"[^a-z0-9]", "", sin_tildes(s).lower())


def slug(s: str, largo: int = 24) -> str:
    base = re.sub(r"[^a-z0-9]+", "-", sin_tildes(s).lower()).strip("-")
    return base[:largo].strip("-") or "item"


def limpiar(s, largo: int = 600) -> str:
    """Texto en una sola línea, sin espacios repetidos y con largo acotado."""
    s = re.sub(r"\s+", " ", str(s or "")).strip()
    s = re.sub(r"\s*\[\d+(?:,\s*\d+)*\]", "", s)  # marcas de cita tipo [1], [2, 3]
    return s[:largo].rstrip()


def fecha_iso(valor) -> str | None:
    """Devuelve YYYY-MM-DD si el valor es una fecha reconocible."""
    s = str(valor or "").strip()
    m = re.match(r"^(\d{4})-(\d{1,2})-(\d{1,2})", s)
    if m:
        a, me, d = m.groups()
    else:
        m = re.match(r"^(\d{1,2})[/\-.](\d{1,2})[/\-.](\d{4})", s)
        if not m:
            return None
        d, me, a = m.groups()
    try:
        return date(int(a), int(me), int(d)).isoformat()
    except ValueError:
        return None


_PARAMS_RUIDO = {
    "gclid", "fbclid", "msclkid", "mc_cid", "mc_eid", "igshid", "ref", "refid", "ref_src", "trk",
    "trackingid", "position", "pagenum", "originalsubdomain", "si", "cmpid", "spm", "share", "feature",
}


def normalizar_url(url: str) -> str:
    """Clave canónica de una URL para deduplicar.

    Ignora http/https, www., mayúsculas, barra final, fragmentos (#...) y
    parámetros de tracking (utm_*, gclid, etc.).
    """
    url = str(url or "").strip()
    if not url:
        return ""
    if not re.match(r"^https?://", url, re.I):
        url = "https://" + url
    try:
        p = urlsplit(url)
    except ValueError:
        return ""
    host = (p.hostname or "").lower()
    host = re.sub(r"^(www|m|mobile)\.", "", host)
    path = unquote(p.path or "").lower()
    if host.endswith("linkedin.com"):
        host = "linkedin.com"  # uy.linkedin.com == www.linkedin.com
        m = re.search(r"/jobs/view/(?:.*?-)?(\d{6,})", path)
        if m:
            return f"linkedin.com/jobs/view/{m.group(1)}"
    path = re.sub(r"/+", "/", path).rstrip("/")
    params = [(k.lower(), v) for k, v in parse_qsl(p.query, keep_blank_values=False)
              if not k.lower().startswith("utm_") and k.lower() not in _PARAMS_RUIDO]
    query = urlencode(sorted(params))
    return host + path + ("?" + query if query else "")


def es_portada(url: str) -> bool:
    """True si la URL es la home de un sitio (no sirve como link a un aviso puntual)."""
    try:
        p = urlsplit(url)
    except ValueError:
        return True
    return p.path.strip("/") == "" and not p.query


def dominio(url: str) -> str:
    try:
        return re.sub(r"^(www|m)\.", "", (urlsplit(url).hostname or "").lower())
    except ValueError:
        return ""


_VACIAS = {"para", "con", "los", "las", "del", "una", "uno", "por", "que", "sus", "the", "and", "for",
           "with", "senior", "junior", "analista", "analyst", "uruguay", "montevideo", "sr", "jr", "ssr"}


def palabras_clave(*textos: str) -> list[str]:
    """Palabras distintivas (>= 4 letras) para chequear que una página habla de lo que decimos."""
    vistas, salida = set(), []
    for t in textos:
        for w in re.findall(r"[a-z0-9]{4,}", sin_tildes(t).lower()):
            if w not in _VACIAS and w not in vistas:
                vistas.add(w)
                salida.append(w)
    return salida


def extraer_json(texto: str):
    """Saca la lista JSON de una respuesta del modelo (tolera ```json ... ``` y texto alrededor)."""
    if not texto:
        return []
    m = re.search(r"```(?:json)?\s*(.*?)```", texto, re.S)
    candidatos = [m.group(1)] if m else []
    i, j = texto.find("["), texto.rfind("]")
    if i != -1 and j > i:
        candidatos.append(texto[i:j + 1])
    candidatos.append(texto)
    for c in candidatos:
        try:
            data = json.loads(c.strip())
        except (json.JSONDecodeError, ValueError):
            continue
        if isinstance(data, dict):
            for v in data.values():
                if isinstance(v, list):
                    data = v
                    break
            else:
                data = [data]
        if isinstance(data, list):
            return [x for x in data if isinstance(x, dict)]
    return []


def elegir(valor, validos: list[str], defecto: str) -> str:
    """Devuelve el valor de la lista de válidos que coincide (sin importar tildes/mayúsculas)."""
    k = clave_texto(valor)
    for v in validos:
        if clave_texto(v) == k:
            return v
    return defecto


def normalizar_modalidad(valor, puesto: str = "") -> str:
    k = clave_texto(valor)
    for v in cfg.MODALIDADES:
        if clave_texto(v) == k:
            return v
    if "pasant" in k or "intern" in k or "pasant" in clave_texto(puesto) or "intern" in clave_texto(puesto):
        return "Pasantía IA"
    if "remot" in k or "teletrab" in k:
        return "Remoto"
    if "hibrid" in k or "hybrid" in k:
        return "Híbrido MVD"
    return "Montevideo"


# =============================================================================
# Gemini (REST directo: sin SDK, así no se rompe con cambios de librería)
# =============================================================================
class ErrorGemini(Exception):
    pass


class Gemini:
    BASE = "https://generativelanguage.googleapis.com/v1beta/models/{modelo}:generateContent"

    def __init__(self, api_key: str, modelos: list[str]):
        self.api_key = api_key
        self.modelos = list(modelos)
        self.llamadas = 0
        self.ultimo_modelo = ""
        self._ultima = 0.0

    def generar(self, prompt: str, buscar: bool = False, json_puro: bool = False) -> dict:
        """Devuelve {"texto", "fuentes": [{"uri","titulo"}], "soportes": [...]}.

        buscar=True activa Google Search (grounding). json_puro=True pide salida JSON
        (no se combina con búsqueda porque los modelos 2.5 no lo admiten).
        """
        cuerpo = {
            "systemInstruction": {"parts": [{"text": cfg.PERFIL}]},
            "contents": [{"role": "user", "parts": [{"text": prompt}]}],
            "generationConfig": {"temperature": 0.2},
        }
        if buscar:
            cuerpo["tools"] = [{"google_search": {}}]
        elif json_puro:
            cuerpo["generationConfig"]["responseMimeType"] = "application/json"

        errores = []
        for modelo in list(self.modelos):
            for intento in range(3):
                espera = cfg.PAUSA_ENTRE_LLAMADAS - (time.time() - self._ultima)
                if espera > 0:
                    time.sleep(espera)
                self._ultima = time.time()
                self.llamadas += 1
                try:
                    r = requests.post(self.BASE.format(modelo=modelo), json=cuerpo, timeout=180,
                                      headers={"x-goog-api-key": self.api_key})
                except requests.RequestException as e:
                    errores.append(f"{modelo}: red ({type(e).__name__})")
                    time.sleep(5 * (intento + 1))
                    continue
                if r.status_code == 200:
                    salida = self._leer(r.json())
                    if salida["texto"]:
                        self.ultimo_modelo = modelo
                        return salida
                    errores.append(f"{modelo}: respuesta vacía")
                    break
                detalle = self._detalle_error(r)
                errores.append(f"{modelo}: HTTP {r.status_code} {detalle}")
                if r.status_code in (500, 502, 503, 504):
                    time.sleep(10 * (intento + 1))
                    continue
                if r.status_code == 429 and intento == 0:
                    seg = self._retry_delay(r)
                    if seg is not None and seg <= 65:
                        time.sleep(seg + 2)
                        continue
                if r.status_code in (400, 401, 403) and "api key" in detalle.lower():
                    raise ErrorGemini("La GEMINI_API_KEY no es válida o no tiene permisos: " + detalle)
                break  # 400/404/429 sin espera corta: probar el modelo siguiente
        raise ErrorGemini(" | ".join(errores[-4:]) or "sin respuesta")

    @staticmethod
    def _detalle_error(r) -> str:
        try:
            return str(r.json().get("error", {}).get("message", ""))[:200]
        except ValueError:
            return r.text[:200]

    @staticmethod
    def _retry_delay(r) -> float | None:
        try:
            for d in r.json().get("error", {}).get("details", []):
                if "retryDelay" in d:
                    return float(str(d["retryDelay"]).rstrip("s"))
        except (ValueError, AttributeError):
            pass
        return None

    @staticmethod
    def _leer(data: dict) -> dict:
        cands = data.get("candidates") or [{}]
        c = cands[0]
        partes = (c.get("content") or {}).get("parts") or []
        texto = "".join(p.get("text", "") for p in partes if not p.get("thought"))
        gm = c.get("groundingMetadata") or {}
        fuentes = [{"uri": (ch.get("web") or {}).get("uri", ""), "titulo": (ch.get("web") or {}).get("title", "")}
                   for ch in gm.get("groundingChunks") or []]
        soportes = []
        for s in gm.get("groundingSupports") or []:
            seg = s.get("segment") or {}
            soportes.append({"inicio": int(seg.get("startIndex") or 0), "fin": int(seg.get("endIndex") or 0),
                             "indices": list(s.get("groundingChunkIndices") or [])})
        return {"texto": texto, "fuentes": fuentes, "soportes": soportes}


# =============================================================================
# Verificación de URLs (la regla de oro: ninguna URL inventada llega al Sheet)
# =============================================================================
class Verificador:
    """Acepta una URL solo si es real.

    Una URL pasa si (a) Google Search la devolvió como fuente de esa búsqueda y el
    sitio no dice que ya no existe, o (b) responde 200 y el contenido de la página
    menciona el título / empresa. Todo lo demás se descarta.
    """

    def __init__(self):
        self.s = requests.Session()
        self.s.headers.update({"User-Agent": UA, "Accept-Language": "es-UY,es;q=0.9,en;q=0.6"})
        self._cache: dict[str, tuple] = {}

    def resolver(self, url: str) -> str:
        """Sigue redirecciones (los links de fuentes de Gemini son redirects de Google)."""
        if "vertexaisearch.cloud.google.com" not in url and "grounding-api-redirect" not in url:
            return url
        try:
            r = self.s.get(url, timeout=15, allow_redirects=True, stream=True)
            final = r.url
            r.close()
            return final if "vertexaisearch" not in final else ""
        except requests.RequestException:
            return ""

    def resolver_muchas(self, urls: list[str]) -> list[str]:
        with ThreadPoolExecutor(max_workers=8) as ex:
            return list(ex.map(self.resolver, urls))

    def descargar(self, url: str) -> tuple:
        """(status, url_final, texto_normalizado). status 0 = error de red."""
        if url in self._cache:
            return self._cache[url]
        try:
            r = self.s.get(url, timeout=20, allow_redirects=True, stream=True)
            crudo = b""
            for trozo in r.iter_content(65536):
                crudo += trozo
                if len(crudo) > 600_000:
                    break
            r.close()
            texto = clave_texto(crudo.decode(r.encoding or "utf-8", errors="ignore")) if r.status_code == 200 else ""
            res = (r.status_code, r.url, texto)
        except requests.RequestException:
            res = (0, url, "")
        self._cache[url] = res
        return res

    def verificar(self, url: str, pistas: list[str], citadas: set[str]) -> tuple[bool, str, str]:
        """Devuelve (ok, url_final, motivo)."""
        url = str(url or "").strip()
        if not re.match(r"^https?://", url, re.I):
            return False, url, "no es una URL http(s)"
        url = self.resolver(url)
        if not url:
            return False, url, "redirect de búsqueda que no resuelve"
        if es_portada(url):
            return False, url, "es la portada del sitio, no el aviso"
        citada = normalizar_url(url) in citadas
        status, final, texto = self.descargar(url)
        if status in (404, 410):
            return False, url, f"la página ya no existe (HTTP {status})"
        if status == 200:
            if es_portada(final):
                return False, url, "redirige a la portada (aviso vencido)"
            if citada:
                return True, url, "citada por Google Search"
            # No vino de la búsqueda: solo vale si la página habla de esto mismo
            # (al menos el 60 % de las palabras distintivas del título).
            claves = palabras_clave(pistas[0] if pistas else "") or palabras_clave(*pistas)
            if claves and sum(w in texto for w in claves) / len(claves) >= 0.6:
                return True, url, "responde 200 y el contenido coincide"
            return False, url, "responde 200 pero el contenido no coincide"
        if citada:
            # El sitio bloquea robots (LinkedIn, Indeed...) pero Google la devolvió como resultado real.
            return True, url, f"citada por Google Search (el sitio respondió {status or 'sin conexión'})"
        return False, url, f"no verificable (HTTP {status or 'sin conexión'}) y no citada por la búsqueda"


def candidatas_por_item(resp: dict, resueltas: list[str], titulos: list[str]) -> list[list[str]]:
    """Para cada ítem del JSON, las fuentes que Google asoció a ese tramo de la respuesta.

    Sirve de plan B cuando la URL que escribió el modelo no pasa la verificación.
    Los índices de los soportes son offsets en bytes UTF-8 del texto.
    """
    crudo = resp["texto"].encode("utf-8")
    pos = []
    desde = 0
    for t in titulos:
        p = crudo.find(json.dumps(t, ensure_ascii=False)[1:-1].encode("utf-8"), desde) if t else -1
        pos.append(p)
        if p != -1:
            desde = p + 1
    salida = []
    for i, p in enumerate(pos):
        if p == -1:
            salida.append([])
            continue
        sig = next((q for q in pos[i + 1:] if q != -1), len(crudo))
        urls = []
        for s in resp["soportes"]:
            if p - 40 <= s["inicio"] < sig - 40 or p <= s["fin"] <= sig:
                for idx in s["indices"]:
                    if 0 <= idx < len(resueltas) and resueltas[idx] and resueltas[idx] not in urls:
                        urls.append(resueltas[idx])
        salida.append(urls)
    return salida


# =============================================================================
# Google Sheets
# =============================================================================
class ErrorPlanilla(Exception):
    pass


def _col_letra(i: int) -> str:
    s = ""
    i += 1
    while i:
        i, r = divmod(i - 1, 26)
        s = chr(65 + r) + s
    return s


class Planilla:
    """Lectura + append sobre la API de Sheets con cuenta de servicio."""

    API = "https://sheets.googleapis.com/v4/spreadsheets/"

    def __init__(self, sheet_id: str, credenciales_json: str):
        from google.auth.transport.requests import AuthorizedSession
        from google.oauth2 import service_account

        try:
            info = json.loads(credenciales_json)
        except ValueError as e:
            raise ErrorPlanilla("GOOGLE_SERVICE_ACCOUNT_JSON no es un JSON válido (pegá el archivo completo).") from e
        cred = service_account.Credentials.from_service_account_info(
            info, scopes=["https://www.googleapis.com/auth/spreadsheets"])
        self.email = info.get("client_email", "")
        self.http = AuthorizedSession(cred)
        self.base = self.API + sheet_id

    def _pedir(self, metodo: str, ruta: str, **kw):
        r = self.http.request(metodo, self.base + ruta, timeout=60, **kw)
        if r.status_code == 403:
            if "has not been used" in r.text or "is disabled" in r.text:
                raise ErrorPlanilla("La Google Sheets API no está habilitada en el proyecto de la cuenta de servicio.")
            raise ErrorPlanilla(f"Sin permiso sobre la planilla. Compartila como Editor con {self.email}.")
        if r.status_code == 404:
            raise ErrorPlanilla("No se encontró la planilla: revisá el SHEET_ID.")
        return r

    def leer(self, tab: str) -> list[list[str]]:
        """Todas las filas (como texto). Si la pestaña no existe, la crea con sus encabezados."""
        r = self._pedir("GET", f"/values/{quote(repr_tab(tab))}")
        if r.status_code == 400:  # la pestaña no existe
            self._crear_tab(tab)
            return [cfg.ENCABEZADOS[tab]]
        r.raise_for_status()
        filas = r.json().get("values", [])
        if not filas:
            self._pedir("PUT", f"/values/{quote(repr_tab(tab) + '!A1')}", params={"valueInputOption": "RAW"},
                        json={"values": [cfg.ENCABEZADOS[tab]]}).raise_for_status()
            return [cfg.ENCABEZADOS[tab]]
        return [[str(c) for c in f] for f in filas]

    def _crear_tab(self, tab: str) -> None:
        log(f"  · La pestaña {tab} no existía: se crea con sus encabezados.")
        self._pedir("POST", ":batchUpdate",
                    json={"requests": [{"addSheet": {"properties": {"title": tab}}}]}).raise_for_status()
        self._pedir("PUT", f"/values/{quote(repr_tab(tab) + '!A1')}", params={"valueInputOption": "RAW"},
                    json={"values": [cfg.ENCABEZADOS[tab]]}).raise_for_status()

    def fechas_son_fecha(self, tab: str, col: int) -> bool:
        """True si la columna de fecha guarda fechas "de verdad" (número de serie) y no texto.

        Importa porque gviz (lo que lee la app) vacía las celdas cuyo tipo no coincide
        con el de la mayoría de la columna: hay que escribir en el mismo tipo que ya hay.
        """
        letra = _col_letra(col)
        r = self._pedir("GET", f"/values/{quote(repr_tab(tab) + f'!{letra}2:{letra}300')}",
                        params={"valueRenderOption": "UNFORMATTED_VALUE"})
        if r.status_code != 200:
            return False
        valores = [f[0] for f in r.json().get("values", []) if f]
        return any(isinstance(v, (int, float)) and not isinstance(v, bool) for v in valores)

    def agregar(self, tab: str, filas: list[list[str]], como_fecha: bool) -> None:
        """Agrega filas al final. Es la ÚNICA operación de escritura de datos del script."""
        if como_fecha:  # USER_ENTERED convierte YYYY-MM-DD en fecha; se neutralizan posibles fórmulas
            filas = [[("'" + c) if isinstance(c, str) and c[:1] in "=+-@" else c for c in f] for f in filas]
        r = self._pedir("POST", f"/values/{quote(repr_tab(tab) + '!A1')}:append",
                        params={"valueInputOption": "USER_ENTERED" if como_fecha else "RAW",
                                "insertDataOption": "INSERT_ROWS"},
                        json={"values": filas})
        r.raise_for_status()


def repr_tab(tab: str) -> str:
    return "'" + tab.replace("'", "''") + "'"


class PlanillaSoloLectura:
    """Para --dry-run sin credenciales: lee por el mismo CSV público que usa la app."""

    email = ""

    def __init__(self, sheet_id: str):
        self.url = f"https://docs.google.com/spreadsheets/d/{sheet_id}/gviz/tq"

    def leer(self, tab: str) -> list[list[str]]:
        r = requests.get(self.url, params={"tqx": "out:csv", "headers": "1", "sheet": tab}, timeout=30)
        r.raise_for_status()
        filas = list(csv.reader(io.StringIO(r.content.decode("utf-8"))))
        esperado = clave_texto(cfg.ENCABEZADOS[tab][2])
        if not filas or esperado not in [clave_texto(c) for c in filas[0]]:
            return [cfg.ENCABEZADOS[tab]]  # gviz devuelve la 1.ª pestaña si la pedida no existe
        return filas

    def fechas_son_fecha(self, tab, col):
        return False

    def agregar(self, tab, filas, como_fecha):
        raise ErrorPlanilla("Modo solo lectura")


# =============================================================================
# Índice de lo que ya existe (deduplicación)
# =============================================================================
class Existentes:
    def __init__(self, filas: list[list[str]], tab: str):
        self.tab = tab
        self.encabezado = filas[0] if filas else cfg.ENCABEZADOS[tab]
        self.cols = {clave_texto(h): i for i, h in enumerate(self.encabezado) if clave_texto(h)}
        datos = [f for f in filas[1:] if any(str(c).strip() for c in f)]
        self.n = len(datos)

        def celda(f, i):
            return str(f[i]).strip() if i is not None and i < len(f) else ""

        if tab == "Ofertas":  # la app la lee por posición
            i_id, i_url, i_t1, i_t2 = 0, 12, 2, 3
        else:
            i_id, i_url = self.cols.get("id"), self.cols.get("url")
            i_t1 = self.cols.get("titulo" if tab == "Capacitaciones" else "titular")
            i_t2 = self.cols.get("fechaevento") if tab == "Capacitaciones" else None
        self.ids = {celda(f, i_id).lower() for f in datos} - {""}
        self.urls = {normalizar_url(celda(f, i_url)) for f in datos} - {""}
        self.titulos = {self.clave_titulo(celda(f, i_t1), celda(f, i_t2)) for f in datos} - {"|"}
        self.resumen = [limpiar(celda(f, i_t1) + (" — " + celda(f, i_t2) if tab == "Ofertas" and celda(f, i_t2) else ""), 90)
                        for f in datos][-60:]
        nums = [int(m.group(1)) for f in datos if (m := re.search(r"(\d+)$", celda(f, i_id)))]
        self.max_num = max(nums, default=0)

    @staticmethod
    def clave_titulo(a: str, b: str = "") -> str:
        return clave_texto(a) + "|" + clave_texto(b)

    def repetido(self, url: str, titulo: str, extra: str = "") -> str:
        """Motivo si ya existe ('' si es nuevo)."""
        if normalizar_url(url) in self.urls:
            return "URL ya cargada"
        if self.clave_titulo(titulo, extra) in self.titulos:
            return "mismo título ya cargado"
        return ""

    def registrar(self, id_: str, url: str, titulo: str, extra: str = "") -> None:
        self.ids.add(id_.lower())
        self.urls.add(normalizar_url(url))
        self.titulos.add(self.clave_titulo(titulo, extra))

    def id_secuencial(self, prefijo: str) -> str:
        while True:
            self.max_num += 1
            id_ = f"{prefijo}-{self.max_num:03d}"
            if id_ not in self.ids:
                return id_

    def id_oferta(self, empresa: str, url: str) -> str:
        base = f"{slug(empresa, 22)}-{hashlib.sha1(normalizar_url(url).encode()).hexdigest()[:6]}"
        id_, n = base, 2
        while id_ in self.ids:
            id_, n = f"{base}-{n}", n + 1
        return id_

    def fila(self, valores: dict) -> list[str]:
        """Arma la fila en el orden real de columnas de la pestaña (por encabezado)."""
        fila = [""] * len(self.encabezado)
        for nombre, v in valores.items():
            i = self.cols.get(clave_texto(nombre))
            if i is not None:
                fila[i] = v
        return fila


# =============================================================================
# Búsquedas
# =============================================================================
def _ya_tengo(ex: Existentes) -> str:
    if not ex.resumen:
        return ""
    return "\n\nYA TENGO CARGADO esto (no lo repitas):\n- " + "\n- ".join(ex.resumen)


PROMPT_OFERTAS = """Hoy es {hoy}. Usá Google Search para encontrar ofertas laborales VIGENTES, publicadas en los últimos 14 días, que le sirvan a Nicolás.

DÓNDE BUSCAR: {texto}

CRITERIO: solo roles objetivo del perfil, en Montevideo (híbrido o presencial) o remotos que acepten gente de Uruguay. Descartá avisos vencidos, páginas de listados generales y roles que claramente no llegan al piso salarial (salvo pasantías IA/ML).

Devolvé ÚNICAMENTE una lista JSON (sin texto antes ni después), con hasta 8 objetos y estos campos en este orden:
- "puesto": título del cargo tal como figura en el aviso.
- "empresa": empresa que contrata ("Confidencial" si no se publica).
- "fuente": portal o consultora que publica (ej.: "Buscojobs Uruguay", "LinkedIn Jobs", "Advice").
- "contacto": cómo postularse (ej.: "Postulación directa en Buscojobs", mail o persona si figura).
- "modalidad": uno de {modalidades}.
- "encaje": uno de {encajes}. "Alto" = calza con rol objetivo, seniority y condiciones; "Medio" = calza parcial; "Aprendizaje IA" = pasantía o rol para sumar práctica en IA/ML; "Evaluar" = faltan datos clave.
- "stack": herramientas y requisitos principales, separados por coma.
- "es_para_mi": 1 o 2 frases en rioplatense explicando si le conviene y por qué (hablale de vos).
- "mejoras": 1 o 2 frases en rioplatense con qué ajustar en el CV o la postulación para este aviso puntual.
- "url": URL exacta de la página del aviso individual que encontraste (no un listado, no la portada).

Si no encontrás nada nuevo y confiable, devolvé [].{ya_tengo}"""

PROMPT_CAPACITACIONES = """Hoy es {hoy}. Usá Google Search para encontrar capacitaciones y eventos FUTUROS (con fecha desde hoy y hasta 90 días) sobre IA, datos o BI que le sirvan a Nicolás.

DÓNDE BUSCAR: {texto}

CRITERIO: priorizá Uruguay/Montevideo, LATAM o remoto en español; gratuitas, con beca o claramente relevantes para un perfil Data/BI/IA. Solo actividades con fecha concreta confirmada en la página.

Devolvé ÚNICAMENTE una lista JSON (sin texto antes ni después), con hasta 6 objetos y estos campos en este orden:
- "titulo": nombre de la actividad.
- "fecha_evento": fecha de inicio en formato YYYY-MM-DD.
- "organizador": quién la organiza.
- "tipo": uno de {tipos}.
- "modalidad": "Presencial MVD", "Online" o "Híbrido" (agregá ciudad si no es Montevideo).
- "costo": uno de {costos} ("Beca" si hay becas o cupos gratuitos con postulación).
- "resumen": 2 o 3 frases en rioplatense: día, hora y lugar, de qué va, costo, y por qué le puede servir.
- "url": URL exacta de la página del evento o de inscripción que encontraste.

Si no encontrás nada nuevo y confiable, devolvé [].{ya_tengo}"""

PROMPT_NOTICIAS_UY = """Hoy es {hoy}. Usá Google Search para encontrar noticias de los últimos {dias} días.

QUÉ BUSCAR: {texto}

Devolvé ÚNICAMENTE una lista JSON (sin texto antes ni después), con hasta 5 objetos y estos campos en este orden:
- "titular": titular en español.
- "fecha": fecha de publicación en formato YYYY-MM-DD.
- "fuente": medio que publica.
- "categoria": uno de {categorias}.
- "resumen": 2 frases neutrales con el hecho.
- "por_que_importa": 1 o 2 frases en rioplatense explicando por qué le importa a Nicolás (carrera en BI/IA, mercado uruguayo, herramientas que usa). Hablale de vos.
- "url": URL exacta de la nota que encontraste (no la portada del medio).

Si no encontrás nada nuevo y confiable, devolvé [].{ya_tengo}"""

PROMPT_NOTICIAS_RSS = """Hoy es {hoy}. Abajo hay titulares recientes de medios de tecnología, numerados.

Elegí como máximo {n} que de verdad le importen a Nicolás: lanzamientos de modelos relevantes, novedades de Power BI / Fabric / herramientas de BI con IA, regulación de IA, y movimientos de negocio que cambian el mercado laboral de datos. Dejá afuera rumores, notas de opinión, hardware de consumo y repetidos del mismo hecho.

Devolvé ÚNICAMENTE una lista JSON de objetos con:
- "n": número del titular elegido.
- "titular": titular traducido al español, fiel al original.
- "categoria": uno de {categorias}.
- "resumen": 2 frases neutrales en español con el hecho, usando solo lo que dice el titular y el extracto.
- "por_que_importa": 1 o 2 frases en rioplatense explicando por qué le importa a Nicolás. Hablale de vos.

TITULARES:
{lista}{ya_tengo}"""


def buscar_con_google(gemini: Gemini, verif: Verificador, ex: "Existentes", prompt: str, campo_titulo: str,
                      pistas_extra: str, errores: list[str], nombre: str) -> list[dict]:
    """Corre una búsqueda con grounding y devuelve los ítems cuya URL pasó la verificación."""
    try:
        resp = gemini.generar(prompt, buscar=True)
    except ErrorGemini as e:
        errores.append(f"{nombre}: {e}")
        log(f"  ✗ {nombre}: {e}")
        return []
    items = extraer_json(resp["texto"])
    resueltas = verif.resolver_muchas([f["uri"] for f in resp["fuentes"]])
    citadas = {normalizar_url(u) for u in resueltas if u}
    planb = candidatas_por_item(resp, resueltas, [str(it.get(campo_titulo, "")) for it in items])
    log(f"  · {nombre}: {len(items)} candidatos, {len(citadas)} fuentes citadas por Google")
    aceptados = []
    for it, alternativas in zip(items, planb):
        titulo = limpiar(it.get(campo_titulo), 200)
        if not titulo:
            continue
        if normalizar_url(str(it.get("url", ""))) in ex.urls:
            log(f"    – repetido «{titulo[:60]}»: URL ya cargada")
            continue
        pistas = [titulo, str(it.get(pistas_extra, ""))]
        ok, url, motivo = verif.verificar(str(it.get("url", "")), pistas, citadas)
        if not ok:
            # Plan B: alguna de las fuentes que Google asoció a este ítem, si su contenido coincide.
            for alt in alternativas:
                ok2, url2, motivo2 = verif.verificar(alt, pistas, set())
                if ok2:
                    ok, url, motivo = True, url2, "URL corregida con la fuente citada por Google"
                    break
        if not ok:
            log(f"    – descartado «{titulo[:60]}»: {motivo}")
            continue
        it["url"] = url
        it["_motivo"] = motivo
        aceptados.append(it)
    return aceptados


def procesar_ofertas(gemini, verif, ex: Existentes, errores) -> list[list[str]]:
    filas, f_hoy = [], hoy().isoformat()
    for b in cfg.BUSQUEDAS_OFERTAS:
        if len(filas) >= cfg.MAX_NUEVAS["Ofertas"]:
            break
        prompt = PROMPT_OFERTAS.format(hoy=f_hoy, texto=b["texto"], modalidades=cfg.MODALIDADES,
                                       encajes=cfg.ENCAJES, ya_tengo=_ya_tengo(ex))
        for it in buscar_con_google(gemini, verif, ex, prompt, "puesto", "empresa", errores, "Ofertas · " + b["nombre"]):
            puesto = limpiar(it.get("puesto"), 140)
            empresa = limpiar(it.get("empresa"), 100) or "Confidencial"
            rep = ex.repetido(it["url"], puesto, empresa)
            if rep:
                log(f"    – repetido «{puesto[:60]}»: {rep}")
                continue
            if len(filas) >= cfg.MAX_NUEVAS["Ofertas"]:
                break
            id_ = ex.id_oferta(empresa, it["url"])
            ex.registrar(id_, it["url"], puesto, empresa)
            filas.append([
                id_, f_hoy, puesto, empresa,
                limpiar(it.get("fuente"), 80) or dominio(it["url"]),
                limpiar(it.get("contacto"), 160) or "Postulación en el link",
                normalizar_modalidad(it.get("modalidad"), puesto),
                elegir(it.get("encaje"), cfg.ENCAJES, "Evaluar"),
                limpiar(it.get("stack"), 200),
                cfg.ESTADO_INICIAL,
                limpiar(it.get("es_para_mi"), 500),
                limpiar(it.get("mejoras"), 500),
                it["url"],
            ])
            log(f"    + {id_}: {puesto[:70]} ({it['_motivo']})")
    return filas


def procesar_capacitaciones(gemini, verif, ex: Existentes, errores) -> list[list[str]]:
    filas, d_hoy = [], hoy()
    for b in cfg.BUSQUEDAS_CAPACITACIONES:
        if len(filas) >= cfg.MAX_NUEVAS["Capacitaciones"]:
            break
        prompt = PROMPT_CAPACITACIONES.format(hoy=d_hoy.isoformat(), texto=b["texto"], tipos=cfg.TIPOS_CAPACITACION,
                                              costos=cfg.COSTOS, ya_tengo=_ya_tengo(ex))
        for it in buscar_con_google(gemini, verif, ex, prompt, "titulo", "organizador", errores,
                                    "Capacitaciones · " + b["nombre"]):
            titulo = limpiar(it.get("titulo"), 160)
            fecha = fecha_iso(it.get("fecha_evento"))
            if not fecha or not (d_hoy.isoformat() <= fecha <= (d_hoy + timedelta(days=200)).isoformat()):
                log(f"    – descartado «{titulo[:60]}»: fecha inválida o pasada ({it.get('fecha_evento')})")
                continue
            rep = ex.repetido(it["url"], titulo, fecha)
            if rep:
                log(f"    – repetido «{titulo[:60]}»: {rep}")
                continue
            if len(filas) >= cfg.MAX_NUEVAS["Capacitaciones"]:
                break
            resumen = limpiar(it.get("resumen"), 600)
            costo = elegir(it.get("costo"), cfg.COSTOS, "")
            if not costo:
                costo, resumen = "Pago", (resumen + " Costo a confirmar en el link.").strip()
            id_ = ex.id_secuencial("cap")
            ex.registrar(id_, it["url"], titulo, fecha)
            filas.append(ex.fila({
                "ID": id_, "FechaEvento": fecha, "Titulo": titulo,
                "Organizador": limpiar(it.get("organizador"), 120),
                "Tipo": elegir(it.get("tipo"), cfg.TIPOS_CAPACITACION, "Evento"),
                "Modalidad": limpiar(it.get("modalidad"), 60) or "A confirmar",
                "Costo": costo, "Estado": cfg.ESTADO_INICIAL, "Resumen": resumen, "URL": it["url"],
            }))
            log(f"    + {id_}: {titulo[:70]} ({it['_motivo']})")
    return filas


def leer_feeds(verif: Verificador) -> list[dict]:
    """Titulares recientes de los feeds RSS. Las URLs salen del feed: son reales por construcción."""
    import feedparser

    desde = hoy() - timedelta(days=cfg.DIAS_NOTICIAS)
    items = []
    for fuente, url in cfg.FEEDS_RSS:
        try:
            r = verif.s.get(url, timeout=25)
            r.raise_for_status()
            feed = feedparser.parse(r.content)
        except Exception as e:  # un feed caído no frena la corrida
            log(f"  · RSS {fuente}: no disponible ({type(e).__name__})")
            continue
        n = 0
        for e in feed.entries[:25]:
            t = e.get("published_parsed") or e.get("updated_parsed")
            link = str(e.get("link", "")).strip()
            if not t or not link.startswith("http"):
                continue
            f = date(t.tm_year, t.tm_mon, t.tm_mday)
            if f < desde or f > hoy() + timedelta(days=1):
                continue
            extracto = limpiar(re.sub(r"<[^>]+>", " ", str(e.get("summary", ""))), 280)
            items.append({"fuente": fuente, "titulo": limpiar(e.get("title"), 200), "url": link,
                          "fecha": min(f, hoy()).isoformat(), "extracto": extracto})
            n += 1
        log(f"  · RSS {fuente}: {n} titulares recientes")
    return items


def procesar_noticias(gemini, verif, ex: Existentes, errores) -> list[list[str]]:
    filas, d_hoy = [], hoy()
    tope = cfg.MAX_NUEVAS["NoticiasIA"]

    def agregar(titular, fecha, fuente, categoria, resumen, porque, url, motivo):
        id_ = ex.id_secuencial("not")
        ex.registrar(id_, url, titular)
        filas.append(ex.fila({
            "ID": id_, "Fecha": fecha, "Titular": titular, "Fuente": fuente,
            "Categoria": elegir(categoria, cfg.CATEGORIAS_NOTICIA, "Negocio"),
            "Resumen": limpiar(resumen, 500), "PorQueImporta": limpiar(porque, 500), "URL": url,
        }))
        log(f"    + {id_}: {titular[:70]} ({motivo})")

    # 1) Uruguay / región, con Google Search
    prompt = PROMPT_NOTICIAS_UY.format(hoy=d_hoy.isoformat(), dias=cfg.DIAS_NOTICIAS, texto=cfg.BUSQUEDA_NOTICIAS_UY,
                                       categorias=cfg.CATEGORIAS_NOTICIA, ya_tengo=_ya_tengo(ex))
    for it in buscar_con_google(gemini, verif, ex, prompt, "titular", "fuente", errores, "Noticias · Uruguay y región"):
        titular = limpiar(it.get("titular"), 200)
        fecha = fecha_iso(it.get("fecha")) or d_hoy.isoformat()
        if not ((d_hoy - timedelta(days=cfg.DIAS_NOTICIAS + 3)).isoformat() <= fecha <= d_hoy.isoformat()):
            log(f"    – descartado «{titular[:60]}»: fecha fuera de rango ({fecha})")
            continue
        rep = ex.repetido(it["url"], titular)
        if rep:
            log(f"    – repetido «{titular[:60]}»: {rep}")
            continue
        if len(filas) >= max(1, tope // 2):
            break
        agregar(titular, fecha, limpiar(it.get("fuente"), 80) or dominio(it["url"]), it.get("categoria"),
                it.get("resumen"), it.get("por_que_importa"), it["url"], it["_motivo"])

    # 2) Medios internacionales, desde RSS (el modelo solo elige y redacta; no toca las URLs)
    candidatas = [c for c in leer_feeds(verif) if not ex.repetido(c["url"], c["titulo"])]
    candidatas.sort(key=lambda c: c["fecha"], reverse=True)
    candidatas = candidatas[:cfg.MAX_CANDIDATAS_RSS]
    cupo = tope - len(filas)
    if candidatas and cupo > 0:
        lista = "\n".join(f"{i + 1}. [{c['fuente']} · {c['fecha']}] {c['titulo']} — {c['extracto']}"
                          for i, c in enumerate(candidatas))
        prompt = PROMPT_NOTICIAS_RSS.format(hoy=d_hoy.isoformat(), n=cupo, categorias=cfg.CATEGORIAS_NOTICIA,
                                            lista=lista, ya_tengo=_ya_tengo(ex))
        try:
            elegidas = extraer_json(gemini.generar(prompt, json_puro=True)["texto"])
        except ErrorGemini as e:
            errores.append(f"Noticias · RSS: {e}")
            log(f"  ✗ Noticias · RSS: {e}")
            elegidas = []
        for it in elegidas:
            try:
                n = int(it.get("n"))
                c = candidatas[n - 1]
            except (TypeError, ValueError, IndexError):
                continue
            if n < 1 or len(filas) >= tope:
                continue
            titular = limpiar(it.get("titular"), 200) or c["titulo"]
            if ex.repetido(c["url"], titular):
                continue
            agregar(titular, c["fecha"], c["fuente"], it.get("categoria"), it.get("resumen"),
                    it.get("por_que_importa"), c["url"], "URL tomada del RSS del medio")
    return filas


# =============================================================================
# Orquestación
# =============================================================================
PROCESOS = {"Ofertas": procesar_ofertas, "Capacitaciones": procesar_capacitaciones, "NoticiasIA": procesar_noticias}
COL_FECHA = {"Ofertas": "fecha", "Capacitaciones": "fechaevento", "NoticiasIA": "fecha"}


def validar_estructura(tab: str, ex: Existentes) -> str:
    """Devuelve un mensaje si la pestaña no tiene la forma esperada (y entonces no se escribe)."""
    if tab == "Ofertas":
        if len(ex.encabezado) < 13 or clave_texto(ex.encabezado[0]) != "id" or clave_texto(ex.encabezado[12]) != "url":
            return "la pestaña Ofertas no tiene las 13 columnas esperadas (ID … URL)"
        return ""
    faltan = [h for h in cfg.ENCABEZADOS[tab] if clave_texto(h) not in ex.cols]
    return f"faltan columnas en {tab}: {', '.join(faltan)}" if faltan else ""


def guardar_estado(resumen: dict) -> None:
    """Deja un registro en data/estado.json.

    Solo cambia el archivo si hubo novedades o si pasaron 6+ días: así hay un commit
    periódico que mantiene vivo el cron de GitHub (se apaga tras 60 días sin actividad).
    """
    previo = {}
    try:
        previo = json.loads(ESTADO_PATH.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        pass
    hubo = sum(resumen["agregadas"].values()) > 0
    ultimo = fecha_iso(previo.get("ultimo_registro", "")) or "2000-01-01"
    if not hubo and (hoy() - date.fromisoformat(ultimo)).days < 6:
        return
    historial = ([{"fecha": resumen["fecha"], **resumen["agregadas"]}] + previo.get("historial", []))[:60]
    ESTADO_PATH.parent.mkdir(parents=True, exist_ok=True)
    ESTADO_PATH.write_text(json.dumps({
        "ultimo_registro": resumen["fecha"], "modelo": resumen["modelo"], "agregadas": resumen["agregadas"],
        "totales": resumen["totales"], "errores": resumen["errores"], "historial": historial,
    }, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Radar Laboral automático")
    ap.add_argument("--dry-run", action="store_true", help="busca y muestra, pero no escribe en la planilla")
    ap.add_argument("--solo", nargs="+", choices=list(PROCESOS), help="procesar solo estas pestañas")
    args = ap.parse_args(argv)

    api_key = os.environ.get("GEMINI_API_KEY", "").strip()
    cred = os.environ.get("GOOGLE_SERVICE_ACCOUNT_JSON", "").strip()
    sheet_id = os.environ.get("SHEET_ID", "").strip() or cfg.SHEET_ID_DEFECTO
    modelos = [m.strip() for m in os.environ.get("GEMINI_MODELS", "").split(",") if m.strip()] or cfg.MODELOS_DEFECTO
    if not api_key:
        log("ERROR: falta el secreto GEMINI_API_KEY.")
        return 1
    if not cred and not args.dry_run:
        log("ERROR: falta el secreto GOOGLE_SERVICE_ACCOUNT_JSON.")
        return 1

    try:
        planilla = Planilla(sheet_id, cred) if cred else PlanillaSoloLectura(sheet_id)
    except ErrorPlanilla as e:
        log(f"ERROR: {e}")
        return 1
    gemini, verif = Gemini(api_key, modelos), Verificador()
    errores: list[str] = []
    agregadas, totales, fallo_planilla = {}, {}, False
    log(f"Radar Laboral · {hoy().isoformat()} · modelos: {', '.join(modelos)}" + (" · DRY-RUN" if args.dry_run else ""))

    for tab in (args.solo or list(PROCESOS)):
        log(f"\n== {tab} ==")
        agregadas[tab] = 0
        try:
            ex = Existentes(planilla.leer(tab), tab)
            totales[tab] = ex.n
            problema = validar_estructura(tab, ex)
            if problema:
                raise ErrorPlanilla(problema)
            log(f"  · {ex.n} filas existentes")
            filas = PROCESOS[tab](gemini, verif, ex, errores)
            if filas and not args.dry_run:
                i_fecha = 1 if tab == "Ofertas" else ex.cols[COL_FECHA[tab]]
                planilla.agregar(tab, filas, planilla.fechas_son_fecha(tab, i_fecha))
            agregadas[tab] = len(filas)
            totales[tab] = ex.n + (0 if args.dry_run else len(filas))
            log(f"  → {len(filas)} filas nuevas" + (" (no escritas: dry-run)" if args.dry_run and filas else ""))
            if args.dry_run:
                for f in filas:
                    log("    " + json.dumps(f, ensure_ascii=False))
        except ErrorPlanilla as e:
            fallo_planilla = True
            errores.append(f"{tab}: {e}")
            log(f"  ✗ {e}")
        except requests.RequestException as e:
            fallo_planilla = True
            errores.append(f"{tab}: error de red con Google Sheets ({e})")
            log(f"  ✗ error de red con Google Sheets: {e}")

    resumen = {"fecha": hoy().isoformat(), "modelo": gemini.ultimo_modelo, "agregadas": agregadas,
               "totales": totales, "errores": errores}
    log(f"\nResumen: {json.dumps(agregadas, ensure_ascii=False)} · llamadas a Gemini: {gemini.llamadas}"
        f" · errores: {len(errores)}")
    paso = os.environ.get("GITHUB_STEP_SUMMARY")
    if paso:
        with open(paso, "a", encoding="utf-8") as fh:
            fh.write(f"### Radar Laboral · {resumen['fecha']}\n\n| Pestaña | Nuevas | Total |\n|---|---|---|\n")
            for t, n in agregadas.items():
                fh.write(f"| {t} | {n} | {totales.get(t, '?')} |\n")
            if errores:
                fh.write("\n**Avisos:**\n" + "\n".join(f"- {e}" for e in errores) + "\n")
    if not args.dry_run:
        guardar_estado(resumen)

    # La corrida falla (y GitHub avisa por mail) solo si no funcionó nada:
    # ni una búsqueda respondió o no se pudo leer/escribir la planilla.
    if fallo_planilla or not gemini.ultimo_modelo:
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
