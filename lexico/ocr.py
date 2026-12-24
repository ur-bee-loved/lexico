from __future__ import annotations

import os
import re
import subprocess
import tempfile
from functools import cache

from .text import LANGS

TESSERACT = "tesseract"
TESS_LANG = {"pt": "por", "es": "spa", "de": "deu", "fr": "fra", "en": "eng"}
TIMEOUT = 180

HYPHEN_BREAK = re.compile(r"(\w)-[ \t]*\n[ \t]*(\w)")
WORD = re.compile(r"[^\W\d_]+(?:-[^\W\d_]+)*")


class OcrError(Exception):
    pass


def _run(args: list[str], timeout: int = 30) -> str:
    try:
        out = subprocess.run([TESSERACT, *args], capture_output=True, timeout=timeout, check=False)
    except FileNotFoundError:
        raise OcrError("Tesseract não está instalado (sudo apt install tesseract-ocr tesseract-ocr-por).") from None
    except subprocess.TimeoutExpired:
        raise OcrError(f"O OCR passou de {timeout} s e foi interrompido; tente uma foto menor ou recortada.") from None
    if out.returncode != 0:
        detail = out.stderr.decode("utf-8", "replace").strip().splitlines()
        raise OcrError(f"Tesseract falhou: {detail[-1] if detail else out.returncode}")
    return out.stdout.decode("utf-8", "replace")


@cache
def installed_langs() -> tuple[str, ...]:
    lines = _run(["--list-langs"]).splitlines()[1:]
    have = {x.strip() for x in lines}
    return tuple(code for code in LANGS if TESS_LANG[code] in have)


@cache
def version() -> str:
    first = _run(["--version"]).splitlines()
    return first[0].split()[-1] if first else "?"


def tess_langs(lang: str | None) -> str:
    if lang:
        if lang not in installed_langs():
            raise OcrError(f"Falta o modelo do Tesseract para {lang} (pacote tesseract-ocr-{TESS_LANG[lang]}).")
        return TESS_LANG[lang]
    codes = installed_langs()
    if not codes:
        raise OcrError("Nenhum modelo do Tesseract para as línguas do lexico está instalado.")
    return "+".join(TESS_LANG[c] for c in codes)


def read_text(image: bytes, lang: str | None = None) -> str:
    langs = tess_langs(lang)
    fd, path = tempfile.mkstemp(prefix="lexico-foto-")
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(image)
        return _run([path, "stdout", "-l", langs], timeout=TIMEOUT)
    finally:
        os.unlink(path)


def words(text: str) -> list[str]:
    joined = HYPHEN_BREAK.sub(r"\1\2", text)
    seen: dict[str, str] = {}
    for w in WORD.findall(joined):
        seen.setdefault(w.lower(), w)
    return list(seen.values())
