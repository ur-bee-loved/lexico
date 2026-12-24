from __future__ import annotations

import email.policy
import html
import threading
from email.parser import BytesParser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlencode, urlparse

from . import ocr, query, render
from .text import LANGS

MODE_LABELS = {"desconstruir": "Desconstruir", "adjetivo": "Adjetivo", "sinonimo": "Sinônimos", "formas": "Outras formas"}
MAX_UPLOAD = 12 * 1024 * 1024

SCRIPT = """<script>
document.getElementById("foto").addEventListener("submit", async (ev) => {
  const form = ev.target, file = form.foto.files[0];
  if (!file || !window.createImageBitmap) return;
  ev.preventDefault();
  const button = form.querySelector("button");
  button.disabled = true;
  button.textContent = "Lendo… (pode levar um minuto)";
  try {
    const img = await createImageBitmap(file, {imageOrientation: "from-image"});
    const scale = Math.min(1, 2000 / Math.max(img.width, img.height));
    const canvas = document.createElement("canvas");
    canvas.width = Math.round(img.width * scale);
    canvas.height = Math.round(img.height * scale);
    canvas.getContext("2d").drawImage(img, 0, 0, canvas.width, canvas.height);
    const blob = await new Promise((done) => canvas.toBlob(done, "image/jpeg", 0.9));
    const data = new FormData(form);
    data.set("foto", blob, "foto.jpg");
    const res = await fetch(form.action, {method: "POST", body: data});
    document.open();
    document.write(await res.text());
    document.close();
  } catch (err) {
    form.submit();
  }
});
</script>"""

PAGE = """<!doctype html>
<html lang="pt">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Léxico</title>
<style>
:root {{ --bg: #fbfaf7; --fg: #1d1d1b; --muted: #6b6a66; --line: #d9d6cf; --accent: #2f5d8a; }}
@media (prefers-color-scheme: dark) {{
  :root {{ --bg: #161615; --fg: #e9e7e2; --muted: #9c9a94; --line: #3a3936; --accent: #8db4dc; }}
}}
* {{ box-sizing: border-box; }}
body {{ margin: 0; background: var(--bg); color: var(--fg); font: 16px/1.5 system-ui, sans-serif; }}
main {{ max-width: 46rem; margin: 0 auto; padding: 1.5rem 1rem 3rem; }}
h1 {{ font-size: 1.25rem; margin: 0 0 1rem; }}
form {{ display: flex; flex-wrap: wrap; gap: .5rem; margin-bottom: 1.25rem; }}
input, select, button {{ font: inherit; color: inherit; background: transparent; border: 1px solid var(--line);
  border-radius: 6px; padding: .45rem .6rem; }}
input[name=w] {{ flex: 1 1 12rem; min-width: 0; }}
button {{ border-color: var(--accent); color: var(--accent); cursor: pointer; }}
pre {{ white-space: pre-wrap; word-break: break-word; border-top: 1px solid var(--line); padding-top: 1rem;
  font: 15px/1.6 ui-monospace, SFMono-Regular, Menlo, monospace; }}
.msg, .unknown {{ color: var(--muted); }}
input[type=file] {{ flex: 1 1 12rem; min-width: 0; }}
.words {{ line-height: 2; }}
.words a, .words span {{ margin-right: .7rem; }}
a {{ color: var(--accent); }}
</style>
</head>
<body><main>
<h1>Léxico</h1>
<form method="get" action="/">
<input name="w" value="{word}" placeholder="palavra" autofocus autocomplete="off" autocapitalize="off">
<select name="m">{modes}</select>
<select name="l">{langs}</select>
<button type="submit">Consultar</button>
</form>
<form method="post" action="/foto" enctype="multipart/form-data" id="foto">
<input type="file" name="foto" accept="image/*" capture="environment" required>
<select name="m">{modes}</select>
<select name="l">{langs}</select>
<button type="submit">Ler foto</button>
</form>
{result}
</main>
{script}
</body></html>
"""


def options(values, labels, selected) -> str:
    return "".join(
        f'<option value="{html.escape(v)}"{" selected" if v == selected else ""}>{html.escape(labels.get(v, v))}</option>'
        for v in values
    )


def parse_multipart(ctype: str, body: bytes) -> dict[str, bytes]:
    head = b"Content-Type: " + ctype.encode("latin-1") + b"\r\n\r\n"
    msg = BytesParser(policy=email.policy.HTTP).parsebytes(head + body)
    if not msg.is_multipart():
        return {}
    fields = {}
    for part in msg.iter_parts():
        name = part.get_param("name", header="content-disposition")
        if name:
            fields[name] = part.get_payload(decode=True) or b""
    return fields


def make_handler(db):
    lock = threading.Lock()
    ocr_lock = threading.Lock()

    def in_base(word: str, lang: str | None) -> bool:
        langs = query.languages_of(db, word)
        return lang in langs if lang else bool(langs)

    def foto_result(text: str, mode: str, lang: str | None) -> str:
        found = ocr.words(text)
        with lock:
            known = {w for w in found if in_base(w, lang)}
        items = []
        for w in found:
            if w in known:
                href = "/?" + urlencode({"w": w, "m": mode, **({"l": lang} if lang else {})})
                items.append(f'<a href="{html.escape(href)}">{html.escape(w)}</a>')
            else:
                items.append(f'<span class="unknown">{html.escape(w)}</span>')
        words = " ".join(items) if items else '<span class="msg">Nenhuma palavra reconhecida na foto.</span>'
        try:
            source = f"Fonte: OCR por Tesseract {ocr.version()} de foto enviada; texto não verificado."
        except ocr.OcrError:
            source = "Fonte: OCR por Tesseract de foto enviada; texto não verificado."
        return (
            '<p class="msg">Texto lido por OCR, não verificado. Palavras em cinza não estão na base '
            "(muitas vezes são erros de leitura).</p>\n"
            f"<pre>{html.escape(text.strip())}</pre>\n"
            f'<p class="words">{words}</p>\n'
            f'<p class="msg">{html.escape(source)}</p>'
        )

    def page(word: str, mode: str, lang: str | None, result: str) -> str:
        return PAGE.format(
            word=html.escape(word),
            modes=options(render.MODES, MODE_LABELS, mode),
            langs=options(("",) + LANGS, {"": "língua: automática"}, lang or ""),
            result=result,
            script=SCRIPT,
        )

    def answer(mode: str, word: str, lang: str | None) -> tuple[int, str]:
        with lock:
            try:
                return 200, render.run(db, mode, word, lang)
            except render.Ambiguous as exc:
                return 300, str(exc)
            except render.NotFound as exc:
                return 404, str(exc)

    class Handler(BaseHTTPRequestHandler):
        server_version = "lexico"

        def log_message(self, fmt, *args):
            pass

        def send(self, status: int, body: str, ctype: str):
            data = body.encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", f"{ctype}; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self):
            url = urlparse(self.path)
            q = {k: v[0] for k, v in parse_qs(url.query).items()}
            word = q.get("w", "").strip()[:80]
            mode = q.get("m", "desconstruir")
            mode = mode if mode in render.MODES else "desconstruir"
            lang = q.get("l") if q.get("l") in LANGS else None

            if url.path == "/txt":
                if not word:
                    return self.send(400, "use /txt?w=palavra&m=desconstruir&l=pt\n", "text/plain")
                status, text = answer(mode, word, lang)
                return self.send(200 if status == 300 else status, text + "\n", "text/plain")
            if url.path != "/":
                return self.send(404, "não encontrado\n", "text/plain")

            result = ""
            if word:
                status, text = answer(mode, word, lang)
                cls = "" if status == 200 else ' class="msg"'
                result = f"<pre{cls}>{html.escape(text)}</pre>"
            self.send(200, page(word, mode, lang, result), "text/html")

        def do_POST(self):
            if urlparse(self.path).path != "/foto":
                return self.send(404, "não encontrado\n", "text/plain")
            try:
                length = int(self.headers.get("Content-Length") or 0)
            except ValueError:
                length = 0
            if length > MAX_UPLOAD:
                self.close_connection = True
                return self.send(413, f"foto grande demais (máximo {MAX_UPLOAD // 2**20} MB)\n", "text/plain")
            ctype = self.headers.get("Content-Type", "")
            if length <= 0 or not ctype.startswith("multipart/form-data"):
                return self.send(400, "envie a foto pelo formulário (multipart/form-data)\n", "text/plain")
            fields = parse_multipart(ctype, self.rfile.read(length))
            mode = fields.get("m", b"").decode("utf-8", "replace")
            mode = mode if mode in render.MODES else "desconstruir"
            lang = fields.get("l", b"").decode("utf-8", "replace")
            lang = lang if lang in LANGS else None
            image = fields.get("foto")
            if not image:
                return self.send(400, page("", mode, lang, '<p class="msg">Nenhuma foto recebida.</p>'), "text/html")
            try:
                with ocr_lock:
                    text = ocr.read_text(image, lang)
            except ocr.OcrError as exc:
                return self.send(500, page("", mode, lang, f'<p class="msg">{html.escape(str(exc))}</p>'), "text/html")
            self.send(200, page("", mode, lang, foto_result(text, mode, lang)), "text/html")

    return Handler


def serve(db, host: str, port: int):
    httpd = ThreadingHTTPServer((host, port), make_handler(db))
    print(f"lexico: http://{host}:{port}/")
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        httpd.server_close()
