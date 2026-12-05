# Radar Laboral automático: activación (una sola vez)

## Qué hace

Todos los días a las 07:23 (hora de Montevideo) GitHub Actions corre `radar/actualizar.py`, que:

1. Lee las tres pestañas del Sheet (`Ofertas`, `Capacitaciones`, `NoticiasIA`).
2. Busca novedades con Gemini + Google Search (ofertas, capacitaciones, noticias de Uruguay) y con los RSS de TechCrunch, The Verge, The Decoder y los blogs de Power BI / Fabric.
3. Verifica cada URL antes de aceptarla (ver "Garantías").
4. Descarta lo que ya está (por `ID`, por URL normalizada y por título).
5. Agrega **solo filas nuevas al final** de cada pestaña. Nunca edita ni borra filas.

La app de GitHub Pages no necesita nada más: ya lee el Sheet en vivo, así que las filas nuevas aparecen solas.

## Archivos a subir al repo `nico1190/radar-laboral`

| Archivo | Qué es |
|---|---|
| `.github/workflows/radar.yml` | Programación diaria (cron) |
| `radar/actualizar.py` | El robot |
| `radar/config.py` | Perfil, búsquedas, fuentes RSS y topes (lo único que hay que tocar para ajustar) |
| `radar/__init__.py` | Vacío (necesario) |
| `radar/test_local.py` | Pruebas sin internet: `python -m unittest radar.test_local` |
| `requirements.txt` | Dependencias |
| `.gitignore` | Ignora `.venv/` y cachés |
| `index.html` | Reemplaza al actual. Único cambio: `filteredJobs()` ordena las ofertas por fecha, más nuevas arriba |

El workflow tiene que quedar en la rama por defecto (`main`); si no, el cron no corre.

## Pasos únicos

### 1. Clave de Gemini
1. Entrar a <https://aistudio.google.com/apikey> con la cuenta de Google y crear una API key.
2. Guardarla para el paso 4. No hace falta activar facturación.

### 2. Cuenta de servicio para escribir en el Sheet
1. En <https://console.cloud.google.com/> elegir el proyecto que creó AI Studio (o crear uno).
2. **APIs y servicios → Biblioteca → "Google Sheets API" → Habilitar.**
3. **IAM y administración → Cuentas de servicio → Crear cuenta de servicio** (nombre: `radar-laboral`; sin roles).
4. Entrar a la cuenta creada → **Claves → Agregar clave → Crear clave nueva → JSON**. Se descarga un archivo `.json`.
5. Copiar el mail de la cuenta (termina en `...iam.gserviceaccount.com`).

### 3. Darle permiso sobre la planilla
Abrir el Sheet → **Compartir** → pegar ese mail → rol **Editor** → Enviar (sin notificar).

### 4. Secretos en GitHub
Repo → **Settings → Secrets and variables → Actions → New repository secret**, dos veces:

| Nombre | Valor |
|---|---|
| `GEMINI_API_KEY` | la clave del paso 1 |
| `GOOGLE_SERVICE_ACCOUNT_JSON` | el contenido completo del `.json` del paso 2 |

### 5. Confirmar que Actions está habilitado
Pestaña **Actions** del repo: si aparece un cartel para habilitar workflows, aceptarlo. Desde ahí corre solo.

Opcional, para no esperar al día siguiente: **Actions → Radar automático → Run workflow**. Con la casilla "Probar sin escribir" marcada muestra lo que agregaría sin tocar la planilla.

## Garantías

- **Sin URLs inventadas.** Una fila entra solo si su URL (a) fue devuelta por Google Search como fuente de esa búsqueda, o (b) responde 200 y la página menciona el título, o (c) viene del RSS del medio. Portadas de sitios, páginas 404 y avisos que redirigen a la home se descartan. Cada descarte queda en el log con su motivo.
- **Sin duplicados.** Se compara contra todo lo que ya hay: `ID`, URL normalizada (ignora `www`, `http/https`, barra final, `utm_*` y demás tracking; en LinkedIn compara por número de aviso) y puesto + empresa.
- **Sin pisar nada.** La única escritura es un "append". Tu columna `Estado` y cualquier edición manual quedan intactas.
- **Sin romper la app.** `Modalidad`, `Encaje`, `Tipo`, `Costo` y `Categoria` se fuerzan a los valores válidos; fechas en `YYYY-MM-DD`; `Estado` = `Por revisar`. `Ofertas` se escribe por posición (13 columnas) y las otras dos por encabezado. Si una pestaña no tiene la estructura esperada, no se escribe en ella.
- **Para siempre.** El workflow no usa ninguna action externa (nada que quede obsoleto) y deja un registro en `data/estado.json` al menos una vez por semana, lo que evita que GitHub apague el cron por 60 días sin actividad. Si una corrida falla entera, GitHub te manda un mail.

## Límites que conviene saber

- **Cuota gratis.** Cada corrida hace unas 8 llamadas a Gemini. La búsqueda con Google sin costo hoy solo existe en los modelos 2.5 (por eso son los de por defecto). Si Google los retira, alcanza con crear la variable de repo `GEMINI_MODELS` (Settings → Variables) con otro modelo; los más nuevos piden facturación activa para buscar.
- **Privacidad.** En el plan gratis de Gemini, Google puede usar los prompts para mejorar sus productos; el prompt incluye el perfil profesional que está en `config.py`.
- **LinkedIn e Indeed** bloquean robots: sus avisos solo entran cuando Google los cita como fuente.
- **Volumen.** Tope por corrida: 12 ofertas, 8 capacitaciones, 8 noticias (`MAX_NUEVAS` en `config.py`). Habrá días con cero filas nuevas; es lo esperado.
- **Horario.** GitHub puede demorar el cron varios minutos. Para cambiarlo, editar la línea `cron` del workflow (va en UTC).
