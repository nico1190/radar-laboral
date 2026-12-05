"""Pruebas sin internet ni credenciales: python -m unittest radar.test_local -v

Simulan Gemini, la web y la planilla para comprobar deduplicación, verificación
de URLs, valores válidos y que solo se agregan filas nuevas.
"""

import json
import os
import tempfile
import unittest
from datetime import timedelta
from unittest import mock

from radar import actualizar as a
from radar import config as cfg

OFERTAS = [
    ["ID", "Fecha", "Puesto", "Empresa", "Publica / Fuente", "Contacto", "Modalidad", "Encaje", "Stack", "Estado",
     "¿Es para mí?", "Mejoras recomendadas", "URL"],
    ["italmundo-278463", "2026-11-18", "Analista Sr. de Analytics de Negocio", "Italmundo", "Buscojobs Uruguay", "",
     "Híbrido MVD", "Alto", "Power BI", "Postulado", "", "",
     "https://www.buscojobs.com.uy/analista-sr-de-analytics-de-negocio-en-montevideo-ID-278463"],
]
CAPS = [cfg.ENCABEZADOS["Capacitaciones"], ["cap-009", "2026-12-10", "Charla vieja", "CUTI", "Charla", "Online",
                                            "Gratis", "Por revisar", "", "https://cuti.org.uy/eventos/vieja"]]
# Columnas en otro orden a propósito: la app y el script las leen por encabezado.
NOTS = [["ID", "Titular", "Fecha", "Fuente", "Categoria", "Resumen", "PorQueImporta", "URL"],
        ["not-009", "Algo viejo", "2026-12-01", "The Verge", "Modelos", "", "", "https://www.theverge.com/vieja"]]


class PlanillaFalsa:
    email = "bot@test"

    def __init__(self):
        self.tabs = {"Ofertas": [list(f) for f in OFERTAS], "Capacitaciones": [list(f) for f in CAPS],
                     "NoticiasIA": [list(f) for f in NOTS]}
        self.escrituras = []

    def leer(self, tab):
        return [list(f) for f in self.tabs[tab]]

    def fechas_son_fecha(self, tab, col):
        return False

    def agregar(self, tab, filas, como_fecha):
        self.escrituras.append((tab, filas))
        self.tabs[tab].extend(filas)


PAGINAS = {
    "https://www.buscojobs.com.uy/analista-bi-en-montevideo-ID-300001": (200, "Analista BI Power BI Acme Montevideo"),
    "https://uy.computrabajo.com/ofertas/people-analytics-lead-XYZ": (200, "People Analytics Lead en Beta SA"),
    "https://inventada.example.com/empleo/data-analyst-999": (404, ""),
    "https://www.linkedin.com/jobs/view/reporting-analyst-at-gamma-4012345678": (999, ""),
    "https://www.linkedin.com/jobs/view/bi-lead-at-delta-4099999999": (999, ""),
    "https://anii.org.uy/eventos/taller-ia-2027": (200, "Taller de IA aplicada ANII inscripciones"),
    "https://www.elobservador.com.uy/nota/uruguay-estrategia-ia-2026": (200, "Uruguay presenta estrategia nacional"),
}


def descargar_falso(self, url):
    status, texto = PAGINAS.get(url.split("?utm_")[0], (0, ""))
    return status, url, a.clave_texto(texto)


class GeminiFalso:
    ultimo_modelo = "falso"
    llamadas = 0

    def __init__(self, hoy):
        self.hoy = hoy

    def generar(self, prompt, buscar=False, json_puro=False):
        self.llamadas += 1
        if "ofertas laborales" in prompt:
            items = [
                # nueva y real
                {"puesto": "Analista BI", "empresa": "Acme", "modalidad": "hibrido", "encaje": "ALTO",
                 "url": "https://www.buscojobs.com.uy/analista-bi-en-montevideo-ID-300001?utm_source=x"},
                # ya está en la planilla (misma URL con otra forma)
                {"puesto": "Analista Senior Analytics", "empresa": "Italmundo SA",
                 "url": "http://buscojobs.com.uy/analista-sr-de-analytics-de-negocio-en-montevideo-ID-278463/"},
                # mismo puesto + empresa que ya está, con otra URL
                {"puesto": "Analista Sr. de Analytics de Negocio", "empresa": "Italmundo",
                 "url": "https://uy.computrabajo.com/ofertas/people-analytics-lead-XYZ"},
                # URL inventada (404)
                {"puesto": "Data Analyst", "empresa": "Fantasma", "url": "https://inventada.example.com/empleo/data-analyst-999"},
                # LinkedIn bloquea robots, pero Google la citó como fuente -> vale
                {"puesto": "Reporting Analyst", "empresa": "Gamma", "modalidad": "Remoto", "encaje": "raro",
                 "url": "https://www.linkedin.com/jobs/view/reporting-analyst-at-gamma-4012345678"},
                # LinkedIn bloquea y NO fue citada -> se descarta
                {"puesto": "BI Lead", "empresa": "Delta", "url": "https://www.linkedin.com/jobs/view/bi-lead-at-delta-4099999999"},
                # portada de un sitio
                {"puesto": "Trainee IA", "empresa": "Vidart", "url": "https://vidart.uy/"},
            ]
            fuentes = [{"uri": "https://uy.linkedin.com/jobs/view/4012345678", "titulo": "linkedin.com"}]
            return {"texto": "```json\n" + json.dumps(items, ensure_ascii=False) + "\n```", "fuentes": fuentes, "soportes": []}
        if "capacitaciones" in prompt:
            futuro = (self.hoy + timedelta(days=20)).isoformat()
            pasado = (self.hoy - timedelta(days=3)).isoformat()
            items = [
                {"titulo": "Taller de IA aplicada", "fecha_evento": futuro, "organizador": "ANII", "tipo": "taller",
                 "costo": "no sé", "resumen": "Va el jueves.", "url": "https://anii.org.uy/eventos/taller-ia-2027"},
                {"titulo": "Evento pasado", "fecha_evento": pasado, "organizador": "ANII",
                 "url": "https://anii.org.uy/eventos/taller-ia-2027"},
            ]
            return {"texto": json.dumps(items), "fuentes": [], "soportes": []}
        if "QUÉ BUSCAR" in prompt:
            items = [{"titular": "Uruguay presenta su estrategia nacional de IA", "fecha": self.hoy.isoformat(),
                      "fuente": "El Observador", "categoria": "Regulacion", "resumen": "r", "por_que_importa": "p",
                      "url": "https://www.elobservador.com.uy/nota/uruguay-estrategia-ia-2026"}]
            return {"texto": "Acá va:\n" + json.dumps(items), "fuentes": [], "soportes": []}
        if "TITULARES" in prompt:
            assert json_puro
            return {"texto": json.dumps([{"n": 1, "titular": "Nuevo modelo", "categoria": "Modelos", "resumen": "r",
                                          "por_que_importa": "p"}, {"n": 99, "titular": "fuera de rango"}]),
                    "fuentes": [], "soportes": []}
        raise AssertionError("prompt inesperado")


class Unidades(unittest.TestCase):
    def test_normalizar_url(self):
        n = a.normalizar_url
        self.assertEqual(n("https://www.Buscojobs.com.uy/aviso-ID-1/?utm_source=a&gclid=1#x"), n("http://buscojobs.com.uy/aviso-id-1"))
        self.assertEqual(n("https://uy.linkedin.com/jobs/view/analista-at-x-4012345678?trk=a"), n("https://www.linkedin.com/jobs/view/4012345678/"))
        self.assertNotEqual(n("https://uy.indeed.com/viewjob?jk=abc"), n("https://uy.indeed.com/viewjob?jk=def"))
        self.assertEqual(n(""), "")

    def test_extraer_json(self):
        self.assertEqual(a.extraer_json('Mirá:\n```json\n[{"a": 1}]\n```\nListo'), [{"a": 1}])
        self.assertEqual(a.extraer_json('{"items": [{"a": 2}]}'), [{"a": 2}])
        self.assertEqual(a.extraer_json("no hay nada"), [])
        self.assertEqual(a.extraer_json("[]"), [])

    def test_valores_validos(self):
        self.assertEqual(a.normalizar_modalidad("hibrido"), "Híbrido MVD")
        self.assertEqual(a.normalizar_modalidad("100% remote / remoto"), "Remoto")
        self.assertEqual(a.normalizar_modalidad("", "Pasantía en Machine Learning"), "Pasantía IA")
        self.assertEqual(a.normalizar_modalidad("presencial"), "Montevideo")
        self.assertEqual(a.elegir("aprendizaje ia", cfg.ENCAJES, "Evaluar"), "Aprendizaje IA")
        self.assertEqual(a.elegir("???", cfg.ENCAJES, "Evaluar"), "Evaluar")

    def test_fecha_iso(self):
        self.assertEqual(a.fecha_iso("2026-12-5"), "2026-12-05")
        self.assertEqual(a.fecha_iso("05/12/2026"), "2026-12-05")
        self.assertIsNone(a.fecha_iso("2026-13-40"))
        self.assertIsNone(a.fecha_iso("pronto"))

    def test_plan_b_por_soportes(self):
        texto = '[{"puesto": "Analista BI", "url": "x"}, {"puesto": "Líder People Analytics", "url": "y"}]'
        ini2 = texto.encode().find("Líder".encode())
        resp = {"texto": texto, "soportes": [{"inicio": 3, "fin": 20, "indices": [0]},
                                             {"inicio": ini2, "fin": ini2 + 10, "indices": [1, 5]}]}
        self.assertEqual(a.candidatas_por_item(resp, ["https://a/1", "https://b/2"], ["Analista BI", "Líder People Analytics"]),
                         [["https://a/1"], ["https://b/2"]])


class CorridaCompleta(unittest.TestCase):
    def correr(self, planilla, argv=()):
        feed = [{"fuente": "TechCrunch", "titulo": "New model", "url": "https://techcrunch.com/2026/12/04/new-model/",
                 "fecha": a.hoy().isoformat(), "extracto": ""},
                {"fuente": "The Verge", "titulo": "Vieja", "url": "https://theverge.com/vieja/", "fecha": a.hoy().isoformat(),
                 "extracto": ""}]
        with tempfile.TemporaryDirectory() as tmp, \
                mock.patch.dict(os.environ, {"GEMINI_API_KEY": "k", "GOOGLE_SERVICE_ACCOUNT_JSON": "{}"}), \
                mock.patch.object(a, "Planilla", lambda *_: planilla), \
                mock.patch.object(a, "Gemini", lambda *_: GeminiFalso(a.hoy())), \
                mock.patch.object(a.Verificador, "descargar", descargar_falso), \
                mock.patch.object(a.Verificador, "resolver", lambda self, u: u), \
                mock.patch.object(a, "leer_feeds", lambda v: [dict(x) for x in feed]), \
                mock.patch.object(a, "ESTADO_PATH", a.Path(tmp) / "estado.json"), \
                mock.patch.object(cfg, "PAUSA_ENTRE_LLAMADAS", 0), \
                mock.patch.object(cfg, "BUSQUEDAS_OFERTAS", cfg.BUSQUEDAS_OFERTAS[:1]), \
                mock.patch.object(cfg, "BUSQUEDAS_CAPACITACIONES", cfg.BUSQUEDAS_CAPACITACIONES[:1]):
            return a.main(list(argv))

    def test_agrega_solo_lo_nuevo_y_real(self):
        p = PlanillaFalsa()
        self.assertEqual(self.correr(p), 0)
        escrito = dict(p.escrituras)

        of = escrito["Ofertas"]
        self.assertEqual([f[2] for f in of], ["Analista BI", "Reporting Analyst"])
        self.assertTrue(all(len(f) == 13 and f[9] == "Por revisar" and f[1] == a.hoy().isoformat() for f in of))
        self.assertEqual([(f[6], f[7]) for f in of], [("Híbrido MVD", "Alto"), ("Remoto", "Evaluar")])
        self.assertEqual(p.tabs["Ofertas"][:2], OFERTAS)  # lo existente quedó intacto (incluido su Estado)

        cap = escrito["Capacitaciones"]
        self.assertEqual(len(cap), 1)
        self.assertEqual((cap[0][0], cap[0][4], cap[0][6]), ("cap-010", "Taller", "Pago"))
        self.assertIn("Costo a confirmar", cap[0][8])

        no = escrito["NoticiasIA"]
        self.assertEqual([f[0] for f in no], ["not-010", "not-011"])
        self.assertEqual(no[0][4], "Regulación")
        self.assertEqual(no[1][1], "Nuevo modelo")                    # Titular está en la columna 1 en esta planilla
        self.assertEqual(no[1][7], "https://techcrunch.com/2026/12/04/new-model/")

    def test_segunda_corrida_no_duplica(self):
        p = PlanillaFalsa()
        self.correr(p)
        antes = {t: len(f) for t, f in p.tabs.items()}
        p.escrituras.clear()
        self.assertEqual(self.correr(p), 0)
        self.assertEqual(p.escrituras, [])
        self.assertEqual({t: len(f) for t, f in p.tabs.items()}, antes)

    def test_dry_run_no_escribe(self):
        p = PlanillaFalsa()
        self.assertEqual(self.correr(p, ["--dry-run"]), 0)
        self.assertEqual(p.escrituras, [])

    def test_estructura_rota_no_escribe(self):
        p = PlanillaFalsa()
        p.tabs["Ofertas"][0] = p.tabs["Ofertas"][0][:10]
        self.assertEqual(self.correr(p, ["--solo", "Ofertas"]), 1)
        self.assertEqual(p.escrituras, [])


if __name__ == "__main__":
    unittest.main()
