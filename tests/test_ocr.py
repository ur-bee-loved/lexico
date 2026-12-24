import http.client
import threading
import urllib.request
from http.server import ThreadingHTTPServer
from urllib.error import HTTPError
from urllib.parse import urlparse

import pytest

from lexico import ocr, web

FAKE_TESSERACT = """#!/bin/sh
case "$1" in
  --list-langs) printf 'List of available languages (2):\\neng\\npor\\n' ;;
  --version) echo 'tesseract 9.9.9' ;;
  *) cat "$1" ;;
esac
"""


@pytest.fixture()
def fake_tesseract(tmp_path, monkeypatch):
    exe = tmp_path / "tesseract"
    exe.write_text(FAKE_TESSERACT)
    exe.chmod(0o755)
    monkeypatch.setattr(ocr, "TESSERACT", str(exe))
    ocr.installed_langs.cache_clear()
    ocr.version.cache_clear()
    yield exe
    ocr.installed_langs.cache_clear()
    ocr.version.cache_clear()


@pytest.fixture()
def server(db):
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), web.make_handler(db))
    t = threading.Thread(target=httpd.serve_forever, daemon=True)
    t.start()
    yield f"http://127.0.0.1:{httpd.server_address[1]}"
    httpd.shutdown()
    httpd.server_close()


BOUNDARY = "lexicoTestBoundary"


def multipart(fields: dict[str, bytes]) -> bytes:
    out = b""
    for name, value in fields.items():
        filename = '; filename="foto.jpg"' if name == "foto" else ""
        out += f'--{BOUNDARY}\r\nContent-Disposition: form-data; name="{name}"{filename}\r\n\r\n'.encode()
        out += value + b"\r\n"
    return out + f"--{BOUNDARY}--\r\n".encode()


def post(url: str, body: bytes, ctype: str = f"multipart/form-data; boundary={BOUNDARY}"):
    req = urllib.request.Request(url, data=body, headers={"Content-Type": ctype})
    with urllib.request.urlopen(req) as r:
        return r.status, r.read().decode("utf-8")


def test_words_rules():
    text = "A som-\nbrinha da avó, o guarda-chuva de 1999; a Sombrinha.\n"
    assert ocr.words(text) == ["A", "sombrinha", "da", "avó", "o", "guarda-chuva", "de"]


def test_read_text_runs_tesseract_and_removes_the_file(fake_tesseract, tmp_path, monkeypatch):
    tmp = tmp_path / "tmp"
    tmp.mkdir()
    monkeypatch.setattr(ocr.tempfile, "tempdir", str(tmp))
    assert ocr.read_text(b"sombrinha e anjo", "pt") == "sombrinha e anjo"
    assert list(tmp.iterdir()) == []
    assert ocr.tess_langs(None) == "por+eng"
    assert ocr.version() == "9.9.9"


def test_missing_model_and_missing_tesseract(fake_tesseract, monkeypatch):
    with pytest.raises(ocr.OcrError, match="tesseract-ocr-deu"):
        ocr.read_text(b"x", "de")
    monkeypatch.setattr(ocr, "TESSERACT", "/nonexistent/tesseract")
    ocr.installed_langs.cache_clear()
    with pytest.raises(ocr.OcrError, match="não está instalado"):
        ocr.read_text(b"x", "pt")


def test_parse_multipart_keeps_binary_data():
    image = bytes(range(256)) * 4
    fields = web.parse_multipart(f"multipart/form-data; boundary={BOUNDARY}", multipart({"foto": image, "l": b"pt"}))
    assert fields["foto"] == image and fields["l"] == b"pt"


def test_web_foto_links_known_words(fake_tesseract, server):
    image = b"sombrinha xyzzyq <b>anjo</b>"
    status, body = post(server + "/foto", multipart({"foto": image, "m": b"formas", "l": b"pt"}))
    assert status == 200
    assert '<a href="/?w=sombrinha&amp;m=formas&amp;l=pt">sombrinha</a>' in body
    assert '<a href="/?w=anjo&amp;m=formas&amp;l=pt">anjo</a>' in body
    assert '<span class="unknown">xyzzyq</span>' in body
    assert "<b>anjo" not in body and "&lt;b&gt;anjo" in body
    assert "Fonte: OCR por Tesseract 9.9.9 de foto enviada; texto não verificado." in body


def test_web_foto_errors(fake_tesseract, server, monkeypatch):
    with pytest.raises(HTTPError) as exc:
        post(server + "/foto", b"w=anjo", "application/x-www-form-urlencoded")
    assert exc.value.code == 400

    u = urlparse(server)
    conn = http.client.HTTPConnection(u.hostname, u.port)
    conn.putrequest("POST", "/foto")
    conn.putheader("Content-Type", f"multipart/form-data; boundary={BOUNDARY}")
    conn.putheader("Content-Length", str(web.MAX_UPLOAD + 1))
    conn.endheaders()
    assert conn.getresponse().status == 413
    conn.close()

    monkeypatch.setattr(ocr, "TESSERACT", "/nonexistent/tesseract")
    ocr.installed_langs.cache_clear()
    with pytest.raises(HTTPError) as exc:
        post(server + "/foto", multipart({"foto": b"x", "l": b"pt"}))
    assert exc.value.code == 500
    assert "não está instalado" in exc.value.read().decode("utf-8")
