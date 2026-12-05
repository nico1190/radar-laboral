"""Configuración del Radar Laboral automático.

Todo lo que se puede querer ajustar sin tocar la lógica vive acá:
perfil, búsquedas, fuentes RSS, topes por corrida y modelos de Gemini.
"""

# Planilla destino (se puede pisar con la variable de entorno SHEET_ID).
SHEET_ID_DEFECTO = "1HLk3Xn0ba7teO4n6_WFCOCNQy9oeCXlbu9WLQH6cpag"

ZONA_HORARIA = "America/Montevideo"

# Modelos en orden de preferencia. Se prueba el siguiente si uno falla o se
# queda sin cuota. A diciembre de 2026 la búsqueda con Google ("grounding")
# sin costo solo está disponible en la familia 2.5; con facturación activa se
# puede poner un modelo más nuevo adelante usando la variable GEMINI_MODELS
# (lista separada por comas) sin tocar código.
MODELOS_DEFECTO = ["gemini-2.5-flash", "gemini-2.5-flash-lite"]

# Pausa entre llamadas a Gemini (segundos) para no chocar con el límite por minuto.
PAUSA_ENTRE_LLAMADAS = 8

# Tope de filas nuevas por pestaña y por corrida (evita inundar la planilla).
MAX_NUEVAS = {"Ofertas": 12, "Capacitaciones": 8, "NoticiasIA": 8}

# Antigüedad máxima aceptada para noticias (días).
DIAS_NOTICIAS = 7

# Cuántos titulares de RSS se le pasan al modelo para que elija.
MAX_CANDIDATAS_RSS = 45

# ---------------------------------------------------------------------------
# Valores válidos (los mismos que espera la app)
# ---------------------------------------------------------------------------
MODALIDADES = ["Híbrido MVD", "Remoto", "Montevideo", "Pasantía IA"]
ENCAJES = ["Alto", "Medio", "Aprendizaje IA", "Evaluar"]
TIPOS_CAPACITACION = ["Charla", "Webinar", "Curso", "Taller", "Evento"]
COSTOS = ["Gratis", "Beca", "Pago"]
CATEGORIAS_NOTICIA = ["Modelos", "Herramientas BI-IA", "Regulación", "Ecosistema UY-LATAM", "Negocio"]
ESTADO_INICIAL = "Por revisar"

# Encabezados por si hay que crear una pestaña que todavía no existe.
ENCABEZADOS = {
    "Ofertas": ["ID", "Fecha", "Puesto", "Empresa", "Publica / Fuente", "Contacto", "Modalidad",
                "Encaje", "Stack", "Estado", "¿Es para mí?", "Mejoras recomendadas", "URL"],
    "Capacitaciones": ["ID", "FechaEvento", "Titulo", "Organizador", "Tipo", "Modalidad", "Costo",
                       "Estado", "Resumen", "URL"],
    "NoticiasIA": ["ID", "Fecha", "Titular", "Fuente", "Categoria", "Resumen", "PorQueImporta", "URL"],
}

# ---------------------------------------------------------------------------
# Perfil (va como instrucción de sistema en todas las llamadas)
# ---------------------------------------------------------------------------
PERFIL = """Sos el asistente de búsqueda laboral de Nicolás Machín (Montevideo, Uruguay).

PERFIL
- 12 años de experiencia en negocio y personas: Licenciado en Relaciones Laborales (UdelaR) + MBA.
- Perfil técnico: SQL, Power BI, automatización, Python. Cursando un Máster en IA & Machine Learning.
- Roles objetivo: BI / Business Analytics, People Analytics, Data Analyst, Reporting Corporativo,
  Gestión de Proyectos de IA, y pasantías o programas de IA/ML.
- Condiciones: piso de $150.000 UYU nominales (no aplica a pasantías IA/ML). Híbrido en Montevideo o remoto.
- Idioma de trabajo: español.

REGLAS DE REDACCIÓN
- Escribí siempre en español rioplatense, tratándolo de vos (tenés, podés, sumá, llevá), directo y concreto.
- No inventes datos: si algo no surge de lo que encontraste, decí "a confirmar".
- Nunca inventes ni completes URLs: usá solo la URL exacta de la página que encontraste en la búsqueda.
"""

# ---------------------------------------------------------------------------
# Búsquedas de OFERTAS (cada una es una llamada con Google Search)
# ---------------------------------------------------------------------------
BUSQUEDAS_OFERTAS = [
    {
        "nombre": "Portales UY",
        "texto": "Portales de empleo de Uruguay: Buscojobs Uruguay (buscojobs.com.uy), Computrabajo Uruguay "
                 "(uy.computrabajo.com), Gallito Trabajo (trabajo.gallito.com.uy), Indeed Uruguay (uy.indeed.com) "
                 "y SmartTalent (smarttalent.uy). Cargos: analista BI, Business Analytics, Data Analyst, "
                 "analista de reporting, People Analytics, analista de datos, Power BI, en Montevideo.",
    },
    {
        "nombre": "LinkedIn y remoto LATAM",
        "texto": "LinkedIn Jobs (linkedin.com/jobs) para Montevideo/Uruguay y remoto LATAM, GetOnBoard "
                 "(getonbrd.com) y EmpleosTech (empleostech.com). Cargos: BI Analyst, Business Intelligence, "
                 "Data Analyst, People Analytics, HR Analytics, Reporting Analyst, AI Project Manager; "
                 "remotos que acepten candidatos de Uruguay o híbridos en Montevideo.",
    },
    {
        "nombre": "Consultoras y empresas UY",
        "texto": "Páginas de empleo y búsquedas publicadas por consultoras de Uruguay (Advice, Randstad, Manpower, "
                 "CPA Ferrere, PwC, Deloitte, EY, KPMG, Contrata) y por empresas tech / zonas francas de Uruguay "
                 "(PedidosYa, Mercado Libre, dLocal, Itaú, BBVA, Globant, TCS, GeneXus). Cargos: BI, Analytics, "
                 "Data Analyst, Reporting corporativo, People Analytics, gestión de proyectos de datos o IA.",
    },
    {
        "nombre": "Pasantías y proyectos IA",
        "texto": "Pasantías, becas de trabajo, programas trainee y llamados de IA / Machine Learning / ciencia de "
                 "datos, y cargos de gestión de proyectos de IA en Uruguay o remotos en español: Instituto Vidart "
                 "(vidart.uy), ANII (anii.org.uy), FirstJob (firstjob.me), EmpleosTech, GetOnBoard.",
    },
]

# ---------------------------------------------------------------------------
# Búsquedas de CAPACITACIONES
# ---------------------------------------------------------------------------
BUSQUEDAS_CAPACITACIONES = [
    {
        "nombre": "Instituciones UY",
        "texto": "Instituto Vidart, ANII, UTEC, CUTI, Agesic, Facultad de Ingeniería de la Udelar (FING), "
                 "Universidad ORT Uruguay y Universidad de Montevideo (UM): charlas, cursos, talleres, becas y "
                 "eventos sobre inteligencia artificial, datos o BI.",
    },
    {
        "nombre": "Meetups y LATAM",
        "texto": "Meetups y eventos de IA en Montevideo (El Loop / AI Life Hackers en Meetup, eventos en Luma "
                 "con sede Montevideo) y webinars o eventos online de IA, datos y BI para LATAM en español.",
    },
]

# ---------------------------------------------------------------------------
# Noticias: una búsqueda local + feeds RSS internacionales
# ---------------------------------------------------------------------------
BUSQUEDA_NOTICIAS_UY = (
    "Noticias de la última semana sobre inteligencia artificial en Uruguay y la región publicadas en Búsqueda "
    "(busqueda.com.uy), El Observador (elobservador.com.uy), la diaria (ladiaria.com.uy), Montevideo Portal "
    "(montevideo.com.uy), gub.uy (Agesic, Presidencia, ministerios) e Infobae: regulación, estrategia nacional "
    "de IA, inversiones, empresas uruguayas, empleo y formación en IA."
)

# (fuente, URL del feed). Si un feed falla se saltea sin romper la corrida.
FEEDS_RSS = [
    ("TechCrunch", "https://techcrunch.com/category/artificial-intelligence/feed/"),
    ("The Verge", "https://www.theverge.com/rss/ai-artificial-intelligence/index.xml"),
    ("The Decoder", "https://the-decoder.com/feed/"),
    ("Blog de Power BI", "https://community.fabric.microsoft.com/t5/s/rss/board?board.id=fbc_pbiupdatesblog"),
    ("Blog de Microsoft Fabric", "https://community.fabric.microsoft.com/t5/s/rss/board?board.id=fbc_fabricupdatesblogs"),
]
