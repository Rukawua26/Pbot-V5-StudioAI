"""Contrato mecanico entre `dashboard/static/index.html` y la app FastAPI (S8).

El dashboard se sirve como archivo estatico (S9), asi que el JS del cliente
nombra las rutas por texto. Cuando una llamada apunta a una ruta que solo
existe en el backend, el panel queda vacio sin error visible: el fetch falla y
el `.catch` lo esconde. Estos tests convierten ese silencio en un fallo que
nombra la ruta ofensora.

Reglas fijadas (spec dashboard-operational-view):
- S8: toda ruta que el cliente llama existe entre las rutas registradas por la
  app FastAPI. Las rutas se leen del propio objeto `app`, no de una lista.
- S2: el modo se deriva del snapshot; ninguna etiqueta "SHADOW" fija se pinta
  como si fuera un modo.
- S2-S7: la vista operativa existe y consume los campos que el snapshot ya
  expone (`sl_protected_by`, `clock_offset_minutes`, `recovery_gap*`).
- Split (S9): el codigo operativo vive en `dashboard/static/operational.js` y
  sus estilos en `operational.css`; `index.html` solo lo referencia y conserva
  el marcado de la seccion.
- Solo marcado: el CSS heredado vive en `dashboard.css` y el JS heredado en
  `dashboard-core.js` / `dashboard-app.js`; `index.html` no lleva `<style>` ni
  scripts inline largos, y el orden de carga (cascada y globals) queda fijado.
"""

import os
import re
import unittest
from pathlib import Path
from unittest.mock import patch

from starlette.routing import Mount

os.environ.setdefault("SNIPER_API_KEY", "test-key-for-tests")
os.environ.setdefault("SNIPER_CONTROL_API_KEY", "test-control-key-for-tests")

# Importing the API must not initialize a production database in tests.
with patch("tools.intelligence.storage.ensure_intelligence_tables"):
    from tools import dashboard_api_server as api

REPO_ROOT = Path(__file__).resolve().parents[1]
STATIC_DIR = REPO_ROOT / "dashboard" / "static"
INDEX_HTML = STATIC_DIR / "index.html"
OPERATIONAL_JS = STATIC_DIR / "operational.js"
OPERATIONAL_CSS = STATIC_DIR / "operational.css"

# `index.html` es solo marcado (921 lineas tras extraer CSS y JS; tenia 7209
# antes de la primera extraccion). El tope deja holgura para marcado nuevo, pero
# re-inlinear cualquier bloque de codigo heredado lo supera y debe fallar.
INDEX_MAX_LINES = 950

# Un script inline mas largo que esto es codigo, no configuracion de arranque.
# El unico inline permitido es el de tema/errores del <head> (10 lineas): debe
# ejecutarse antes del primer pintado y no depende de ningun global posterior.
MAX_INLINE_SCRIPT_LINES = 20
_INLINE_STYLE_RE = re.compile(r"<style\b", re.IGNORECASE)
_INLINE_SCRIPT_RE = re.compile(
    r"<script\b(?P<attrs>[^>]*)>(?P<body>.*?)</script>", re.DOTALL | re.IGNORECASE
)
_SRC_ATTR_RE = re.compile(r"\bsrc\s*=", re.IGNORECASE)

# Orden de carga que preserva cascada y globals: `dashboard.css` antes de
# `operational.css`; `dashboard-core.js` define `API`, `esc` y `fmtTs` que usa
# `operational.js`, y `dashboard-app.js` usa lo de ambos.
_EXPECTED_STYLESHEET_ORDER = ["/static/dashboard.css", "/static/operational.css"]
_EXPECTED_SCRIPT_ORDER = [
    "/static/dashboard-core.js",
    "/static/operational.js",
    "/static/dashboard-app.js",
]
_LOCAL_SCRIPT_TAG_RE = re.compile(
    r"<script\b[^>]*?\bsrc\s*=\s*['\"]/static/[^'\"]*['\"][^>]*>", re.IGNORECASE
)

# Llamadas del cliente cuyo primer argumento es la URL. `controlRequest` es el
# envoltorio del propio index.html: tambien termina en un `fetch`.
_CALL_RE = re.compile(r"\b(?:fetch|controlRequest)\s*\(")
_PATH_LITERAL_RE = re.compile(r"""(['"])([^'"]*)\1""")
_DYNAMIC_SEGMENT = "{dynamic}"

# Etiquetas de modo fijas prohibidas. Se aceptan solo dos usos:
# derivadas del flag por trade (`is_shadow`) o el resaltado de logs, que colorea
# tokens del texto registrado y no pinta un modo.
_LOG_TOKENIZER_RE = re.compile(r"\\b\(SHADOW\|REAL\|PAPER\)")
_SHADOW_RE = re.compile(r"\bSHADOW\b")

_OPERATIONAL_SECTION_RE = re.compile(
    r"<section[^>]*id=\"operational-view\"[^>]*>.*?</section>", re.DOTALL
)

# Assets locales: solo `/static/...` se sirven desde `dashboard/static`. Las
# referencias CDN (`https://...`) son absolutas y nunca se resuelven en disco.
_LOCAL_ASSET_RE = re.compile(
    r"""<link\b[^>]*?\bhref\s*=\s*(['\"])(/static/[^'\"]*)\1"""
    r"""|<script\b[^>]*?\bsrc\s*=\s*(['\"])(/static/[^'\"]*)\3""",
    re.IGNORECASE,
)
_FETCH_STATE_RE = re.compile(r"function fetchState\(\)\s*\{.*?\n        \}", re.DOTALL)
_OPERATIONAL_REQUIRED_FIELDS = (
    "sl_protected_by",
    "clock_offset_minutes",
    "recovery_gap",
)

# La linea de tiempo del artboard 03 dibuja todas las posiciones contra UNA
# ventana compartida de 24 h (`opSharedWindow`), con su eje de horas
# (`op-axis`) y barras posicionadas por hora de apertura (`opTimelineBar`). Sin
# esos tres simbolos cada fila vuelve a su barra proporcional aislada y deja de
# verse que dos posiciones vivieron el mismo apagon.
_SHARED_WINDOW_MARKERS = (
    "op-axis",
    "function opSharedWindow(",
    "function opTimelineBar(",
)

# S6: `risk_usd` no vive en el trade (se calcula transitoriamente al entrar y
# se descarta), asi que la vista lo DERIVA de la distancia al stop en precio
# (`entry_price` - `sl`) por la cantidad base (`amount`), y lo expresa como % del
# `balance` del snapshot. El guard fija la derivacion, no el formato: si alguien
# sustituye el calculo por un valor fijo, el riesgo deja de corresponder a la
# posicion que se muestra y miente sin ruido.
_RISK_USD_FN_RE = re.compile(
    r"function opRiskUsd\([^)]*\)\s*\{(?P<body>.*?)\n        \}", re.DOTALL
)
_RISK_PCT_FN_RE = re.compile(
    r"function opRiskPctOfBalance\([^)]*\)\s*\{(?P<body>.*?)\n        \}", re.DOTALL
)
_POSITION_ROW_FN_RE = re.compile(
    r"function opPositionHtml\((?P<params>[^)]*)\)\s*\{(?P<body>.*?)\n        \}",
    re.DOTALL,
)
_LITERAL_DECIMAL_RE = re.compile(r"(?<![\w.$])\d+\.\d+")

# Codigo muerto retirado de `index.html`: funciones que pintaban paneles sin
# marcado que los alimentara (`terminalOverviewData` nunca se asignaba, los
# canvas/inputs/modal no existian) y las cinco pestanas sin boton en la tab
# bar. Si alguno de estos nombres reaparece, se esta reintroduciendo codigo que
# ningun elemento del DOM puede activar: el fallo vuelve a ser silencioso.
_DELETED_DEAD_DASHBOARD_SYMBOLS = (
    "setCandleTimeframe",
    "changeTerminalSymbol",
    "clearTerminalSearch",
    "renderTerminalUI",
    "handleTerminalSearch",
    "fetchConsensus",
    "renderConsensus",
    "renderTerminalBlottersWithSort",
    "renderBlotterTables",
    "renderADXGauge",
    "renderTreemapHeatmap",
    "renderLatencySection",
    "renderCumulativePnlChart",
    "highlightOhlcData",
    "drawCandlestickCanvas",
    "setupCanvasInteractions",
    "setPriceAlert",
    "renderPriceAlertsUI",
    "pollPriceAlerts",
    "fetchBlocked",
    "fetchExecStats",
    "fetchEquity",
    "fetchIntelligence",
    "fetchRegimes",
    "fetchCorrelation",
    "renderCorrelationMatrix",
    "openCorrelationLightbox",
    "fetchPostmortem",
    "triggerCorrelationModal",
)


def _first_argument(source, start):
    """Primer argumento de la llamada, respetando comillas y anidamiento."""
    depth = 0
    quote = None
    index = start
    while index < len(source):
        char = source[index]
        if quote:
            if char == "\\":
                index += 2
                continue
            if char == quote:
                quote = None
        elif char in "\"'`":
            quote = char
        elif char in "([{":
            depth += 1
        elif char in ")]}":
            if depth == 0:
                return source[start:index]
            depth -= 1
        elif char == "," and depth == 0:
            return source[start:index]
        index += 1
    raise AssertionError(f"llamada sin cierre en el offset {start}")


def _client_paths(source):
    """Rutas que el cliente llama, con su linea: [(ruta, linea), ...]."""
    found = []
    for call in _CALL_RE.finditer(source):
        argument = _first_argument(source, call.end())
        for literal in _PATH_LITERAL_RE.finditer(argument):
            raw = literal.group(2)
            if raw.startswith("/api/"):
                path = raw
            elif raw.startswith("/") and "API" in argument:
                path = "/api/v1" + raw
            else:
                continue
            path = re.split(r"[?#]", path, maxsplit=1)[0]
            if path.endswith("/"):
                # Segmento concatenado en runtime: se compara como comodin.
                path += _DYNAMIC_SEGMENT
            line = source.count("\n", 0, call.start()) + 1
            found.append((path, line))
    return found


def _template_matches(client_path, template):
    """Una ruta de plantilla (`/a/{id}`, `/a/{x:path}`) cubre la del cliente."""
    client_segments = [s for s in client_path.split("/") if s]
    template_segments = [s for s in template.split("/") if s]
    if len(client_segments) != len(template_segments):
        if not (template_segments and template_segments[-1].endswith(":path}")):
            return False
        return len(client_segments) >= len(template_segments) and all(
            _segment_matches(client_segment, template_segment)
            for client_segment, template_segment in zip(
                client_segments, template_segments[:-1]
            )
        )
    return all(
        _segment_matches(client_segment, template_segment)
        for client_segment, template_segment in zip(client_segments, template_segments)
    )


def _segment_matches(client_segment, template_segment):
    if template_segment.startswith("{") and template_segment.endswith("}"):
        return client_segment.strip() != ""
    return client_segment == template_segment


def _local_assets(source):
    """Assets locales de `index.html`: [(url, linea), ...]."""
    found = []
    for match in _LOCAL_ASSET_RE.finditer(source):
        found.append(
            (
                match.group(2) or match.group(4),
                source.count("\n", 0, match.start()) + 1,
            )
        )
    return found


def _inline_script_sizes(source):
    """Lineas de cada `<script>` sin `src`: [(linea_de_apertura, n_lineas), ...]."""
    sizes = []
    for match in _INLINE_SCRIPT_RE.finditer(source):
        if _SRC_ATTR_RE.search(match.group("attrs")):
            continue
        body = match.group("body").strip("\n")
        sizes.append((source.count("\n", 0, match.start()) + 1, len(body.splitlines())))
    return sizes


def _read_optional(path):
    """Contenido del asset, o cadena vacia si aun no existe (fallo explicito)."""
    if not path.exists():
        return ""
    return path.read_text(encoding="utf-8")


def _registered_routes():
    paths = set()
    for route in api.app.routes:
        path = getattr(route, "path", None)
        if isinstance(path, str) and path.startswith("/api/"):
            paths.add(path)
    return paths


class DashboardClientContractTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.source = INDEX_HTML.read_text(encoding="utf-8")
        cls.operational_source = _read_optional(OPERATIONAL_JS)
        # Todo JS local que carga index.html: el contrato de rutas debe cubrirlo
        # entero, no solo `index.html` ni solo `operational.js`.
        cls.js_sources = {
            url[len("/static/") :]: _read_optional(STATIC_DIR / url[len("/static/") :])
            for url, _ in _local_assets(cls.source)
            if url.endswith(".js")
        }
        cls.sources = {"index.html": cls.source, **cls.js_sources}
        cls.client_calls = [
            (name, path, line)
            for name, source in cls.sources.items()
            for path, line in _client_paths(source)
        ]
        cls.routes = _registered_routes()

    def test_client_paths_are_extracted(self):
        # Un extractor roto haria pasar el test de abajo por vacio. Se fijan las
        # rutas del control surface que siguen vivas (estado, comandos, logs,
        # historial, cockpit y cierre/breakeven por posicion), no un conteo: tras
        # borrar los fetchers de paneles inalcanzables el cliente ya no llama a
        # `/blocked`, `/trade-stats`, `/equity`, `/consensus` ni `/intelligence/*`.
        called = {path for _, path, _ in self.client_calls}
        required = {
            "/api/v1/command",
            "/api/v1/logs",
            "/api/v1/state",
            "/api/v1/trade/breakeven",
            "/api/v1/trade/close",
            "/api/v1/trades",
            "/api/v1/ttf_candles/{dynamic}",
        }
        missing = sorted(required - called)
        self.assertEqual(
            missing,
            [],
            f"rutas del control surface no detectadas: {missing} "
            f"(detectadas: {sorted(called)})",
        )

    def test_every_client_path_exists_in_the_fastapi_app(self):
        dead = []
        for name, path, line in self.client_calls:
            if any(_template_matches(path, route) for route in self.routes):
                continue
            dead.append(f"{name}:{line}: {path}")
        self.assertEqual(
            dead,
            [],
            "El cliente llama rutas que la app FastAPI no registra "
            "(no existen en el backend FastAPI). Corrige o elimina la llamada:\n"
            + "\n".join(dead),
        )

    def test_no_hardcoded_shadow_mode_label(self):
        offenders = []
        for name, source in self.sources.items():
            for number, line in enumerate(source.splitlines(), 1):
                if not _SHADOW_RE.search(line):
                    continue
                if "is_shadow" in line:
                    continue
                if _LOG_TOKENIZER_RE.search(line):
                    continue
                offenders.append(f"{name}:{number}: {line.strip()}")
        self.assertEqual(
            offenders,
            [],
            "SHADOW es un flag por trade, nunca un modo fijo: derivarlo de "
            "`is_shadow` o del snapshot.\n" + "\n".join(offenders),
        )

    def test_operational_pane_exists_and_consumes_operational_fields(self):
        # El marcado sigue inline: es estructura pequena, no codigo.
        section = _OPERATIONAL_SECTION_RE.search(self.source)
        self.assertIsNotNone(
            section,
            'Falta la vista operativa: <section id="operational-view">',
        )
        self.assertTrue(
            self.operational_source,
            "Falta dashboard/static/operational.js: el bloque de la vista "
            "operativa (VISTA OPERATIVA S2-S7), el unico lugar que puede pintar "
            "proteccion, tiempo observado y hueco, debe vivir fuera de index.html",
        )
        self.assertIn(
            "function renderOperationalView",
            self.operational_source,
            "La vista operativa no define renderOperationalView en operational.js",
        )
        missing = [
            field
            for field in _OPERATIONAL_REQUIRED_FIELDS
            if field not in self.operational_source
        ]
        self.assertEqual(
            missing,
            [],
            "La vista operativa no consume estos campos del snapshot: "
            + ", ".join(missing),
        )
        fetch_state = _FETCH_STATE_RE.search("\n".join(self.js_sources.values()))
        self.assertIsNotNone(fetch_state, "No se encontro fetchState en el cliente")
        self.assertIn(
            "renderOperationalView(",
            fetch_state.group(0),
            "fetchState no pinta la vista operativa: el panel quedaria congelado",
        )

    def test_local_static_assets_resolve_to_files(self):
        refs = _local_assets(self.source)
        urls = [url for url, _ in refs]
        for asset in (
            "/static/dashboard.css",
            "/static/dashboard-core.js",
            "/static/dashboard-app.js",
        ):
            self.assertIn(
                asset,
                urls,
                f"index.html no carga {asset}: el CSS/JS heredado debe vivir "
                "fuera de index.html, que es solo marcado",
            )
        self.assertIn(
            "/static/operational.js",
            urls,
            "index.html no carga /static/operational.js: el bloque operativo "
            "debe estar fuera del script inline",
        )
        self.assertIn(
            "/static/operational.css",
            urls,
            "index.html no carga /static/operational.css: los estilos "
            "operativos deben estar fuera del <style> inline",
        )
        missing = []
        for url, line in refs:
            target = STATIC_DIR / url[len("/static/") :]
            if not target.is_file():
                missing.append(
                    f"index.html:{line}: {url} -> "
                    f"{target.relative_to(REPO_ROOT)} no existe"
                )
        self.assertEqual(
            missing,
            [],
            "index.html referencia assets locales inexistentes: el mount "
            "estatico serviria un 404 silencioso.\n" + "\n".join(missing),
        )

    def test_external_cdn_assets_are_exempt(self):
        for marker in (
            "cdn.tailwindcss.com",
            "cdn.jsdelivr.net",
            "fonts.googleapis.com",
        ):
            self.assertIn(marker, self.source, f"Falta la referencia CDN {marker}")
        # El resolver solo considera `/static/...`: una URL absoluta nunca
        # exige un archivo local.
        self.assertEqual(
            [
                url
                for url, _ in _local_assets(self.source)
                if not url.startswith("/static/")
            ],
            [],
        )

    def test_operational_code_is_not_inline(self):
        others = {
            name: source
            for name, source in self.sources.items()
            if name != "operational.js"
        }
        for symbol in ("renderOperationalView", "fetchOperationalCloses"):
            copies = [
                name
                for name, source in others.items()
                if f"function {symbol}" in source
            ]
            self.assertEqual(
                copies,
                [],
                f"{symbol} sigue definido en {copies}: el bloque operativo se "
                "esta copiando en vez de moverse a operational.js",
            )
            self.assertIn(
                f"function {symbol}",
                self.operational_source,
                f"{symbol} no esta definido en dashboard/static/operational.js",
            )

    def test_operational_rows_share_one_24h_window(self):
        self.assertTrue(
            self.operational_source,
            "Falta dashboard/static/operational.js: no hay donde vivir la linea "
            "de tiempo compartida",
        )
        missing = [
            marker
            for marker in _SHARED_WINDOW_MARKERS
            if marker not in self.operational_source
        ]
        self.assertEqual(
            missing,
            [],
            "La vista operativa perdio la ventana compartida de 24 h del "
            "artboard 03: falta " + ", ".join(missing) + ". Con barras "
            "independientes por fila no se puede ver que dos posiciones "
            "vivieron el mismo hueco de observacion.",
        )

    def test_position_risk_derives_from_amount_and_stop_distance(self):
        usd_fn = _RISK_USD_FN_RE.search(self.operational_source)
        self.assertIsNotNone(
            usd_fn,
            "Falta `function opRiskUsd(...)` en operational.js: S6 exige el "
            "riesgo en USD por posicion, derivado de la distancia al stop y la "
            "cantidad base.",
        )
        usd_body = usd_fn.group("body")
        missing = [
            field for field in ("entry_price", "sl", "amount") if field not in usd_body
        ]
        self.assertEqual(
            missing,
            [],
            "opRiskUsd no lee estos campos del trade: "
            + ", ".join(missing)
            + ". Con una entrada parcial el riesgo se calcularia de la nada.",
        )
        self.assertIn(
            "*",
            usd_body,
            "opRiskUsd no multiplica la distancia al stop por la cantidad: el "
            "resultado no seria un riesgo en USD.",
        )
        self.assertEqual(
            _LITERAL_DECIMAL_RE.findall(usd_body),
            [],
            "opRiskUsd contiene numeros literales: el riesgo debe derivarse de "
            "los datos del trade, nunca de un valor fijo.",
        )

        pct_fn = _RISK_PCT_FN_RE.search(self.operational_source)
        self.assertIsNotNone(
            pct_fn,
            "Falta `function opRiskPctOfBalance(...)`: S6 exige el riesgo como "
            "porcentaje del balance, y sin balance debe quedar como SIN DATO en "
            "vez de dividir por cero.",
        )
        pct_body = pct_fn.group("body")
        self.assertIn(
            "balance",
            pct_body,
            "opRiskPctOfBalance no usa el balance: no puede ser un porcentaje.",
        )
        self.assertIn(
            "opRiskUsd",
            pct_body,
            "opRiskPctOfBalance no parte del riesgo en USD: el porcentaje y el "
            "USD mostrados podrian no hablar del mismo monto.",
        )

        row_fn = _POSITION_ROW_FN_RE.search(self.operational_source)
        self.assertIsNotNone(row_fn, "Falta `function opPositionHtml(...)`")
        self.assertIn(
            "balance",
            row_fn.group("params"),
            "opPositionHtml no recibe el balance del snapshot: el riesgo no "
            "puede expresarse como porcentaje del capital.",
        )
        self.assertIn(
            "opRiskLine(",
            row_fn.group("body"),
            "La fila de posicion no pinta el riesgo (opRiskLine): S6 pide riesgo "
            "en USD, riesgo en % del balance y distancia al stop junto al pnl.",
        )

    def test_index_html_shrank_after_split(self):
        lines = len(self.source.splitlines())
        self.assertLessEqual(
            lines,
            INDEX_MAX_LINES,
            f"index.html tiene {lines} lineas (limite {INDEX_MAX_LINES}): "
            "codigo heredado volvio a inlinearse en vez de vivir en "
            "dashboard/static/*.css|js",
        )

    def test_index_html_is_markup_only(self):
        styles = [
            f"index.html:{self.source.count(chr(10), 0, match.start()) + 1}: <style>"
            for match in _INLINE_STYLE_RE.finditer(self.source)
        ]
        self.assertEqual(
            styles,
            [],
            "index.html no debe llevar <style> inline: el CSS vive en "
            "dashboard/static/dashboard.css y operational.css (el orden de "
            "carga fija la cascada):\n" + "\n".join(styles),
        )
        long_scripts = [
            f"index.html:{line}: script inline de {size} lineas"
            for line, size in _inline_script_sizes(self.source)
            if size > MAX_INLINE_SCRIPT_LINES
        ]
        self.assertEqual(
            long_scripts,
            [],
            f"index.html no debe llevar scripts inline de mas de "
            f"{MAX_INLINE_SCRIPT_LINES} lineas: el JS vive en "
            "dashboard/static/*.js:\n" + "\n".join(long_scripts),
        )

    def test_asset_load_order_preserves_cascade_and_globals(self):
        urls = [url for url, _ in _local_assets(self.source)]
        self.assertEqual(
            [url for url in urls if url.endswith(".css")],
            _EXPECTED_STYLESHEET_ORDER,
            "dashboard.css debe cargar antes que operational.css: invertirlo "
            "cambia la cascada",
        )
        self.assertEqual(
            [url for url in urls if url.endswith(".js")],
            _EXPECTED_SCRIPT_ORDER,
            "operational.js usa API/esc/fmtTs de dashboard-core.js y "
            "dashboard-app.js usa lo de ambos: el orden de carga es contrato",
        )
        deferred = [
            tag
            for tag in _LOCAL_SCRIPT_TAG_RE.findall(self.source)
            if re.search(r"\b(?:defer|async)\b|type\s*=\s*['\"]module['\"]", tag, re.I)
        ]
        self.assertEqual(
            deferred,
            [],
            "Los scripts locales deben ser bloqueantes (sin defer, async ni "
            "type=module): ejecutan en orden de documento",
        )

    def test_deleted_dead_dashboard_code_stays_out(self):
        # Una sola asercion con la lista completa: un nombre que vuelve aparece
        # con su linea en el mensaje de fallo.
        present = [
            f"{source_name}:{number}: {name}"
            for name in _DELETED_DEAD_DASHBOARD_SYMBOLS
            for source_name, source in self.sources.items()
            for number, line in enumerate(source.splitlines(), 1)
            if re.search(r"\b" + name + r"\b", line)
        ]
        self.assertEqual(
            present,
            [],
            "Codigo muerto del dashboard reintroducido: estas funciones pintaban "
            "paneles sin marcado que los alimentara (canvas, inputs y modal "
            "inexistentes, `terminalOverviewData` nunca asignado) o pestanas sin "
            "boton en la tab bar. Borralas o demuestra el marcado que las activa:\n"
            + "\n".join(present),
        )

    def test_static_mount_does_not_shadow_root(self):
        mounts = [route for route in api.app.routes if isinstance(route, Mount)]
        self.assertEqual(
            [route.path for route in mounts],
            ["/static"],
            "Falta el mount /static que sirve operational.css/js, o hay un "
            "mount que puede tapar la raiz",
        )
        root_routes = [
            route for route in api.app.routes if getattr(route, "path", None) == "/"
        ]
        self.assertEqual(
            [route.name for route in root_routes],
            ["index"],
            "GET / dejo de estar registrada: los assets externos quedarian sin "
            "montar o la raiz tapada",
        )


if __name__ == "__main__":
    unittest.main()
