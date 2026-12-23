"""Bounded extraction and durable storage of the user's chat attachments."""

from __future__ import annotations

import base64
import io
import json
import os
import shutil
import uuid
import warnings
import zipfile
from pathlib import Path
from xml.etree import ElementTree

from PIL import Image, ImageOps
from pypdf import PdfReader

MAX_FILE = 8 * 1024 * 1024
MAX_FILES = 5
MAX_TOTAL = 20 * 1024 * 1024
MAX_TEXT = 40_000
TEXT_TYPES = {".txt", ".md", ".csv", ".tsv", ".json", ".xml", ".log", ".py", ".js", ".html", ".css"}
IMAGE_TYPES = {".png", ".jpg", ".jpeg", ".webp", ".gif", ".bmp", ".tiff", ".heic", ".heif"}
OFFICE_TYPES = {".docx", ".pptx", ".xlsx"}


def office_text(data: bytes, extension: str) -> str:
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        entries = archive.infolist()
        if len(entries) > 3000 or sum(entry.file_size for entry in entries) > 50 * 1024 * 1024:
            raise ValueError("The document expands beyond the supported size.")
        names = archive.namelist()
        if extension == ".docx":
            parts = [
                name
                for name in names
                if name == "word/document.xml"
                or (name.startswith(("word/header", "word/footer")) and name.endswith(".xml"))
            ]
        elif extension == ".pptx":
            parts = [name for name in names if name.startswith("ppt/slides/slide") and name.endswith(".xml")]
        else:
            parts = [
                name for name in names if name.startswith("xl/worksheets/sheet") and name.endswith(".xml")
            ]
        if not parts:
            raise ValueError("No readable document content was found.")
        parts.sort(key=lambda name: (len(name), name))
        strings = []
        if extension == ".xlsx" and "xl/sharedStrings.xml" in names:
            root = ElementTree.fromstring(archive.read("xl/sharedStrings.xml"))
            strings = ["".join(t.text or "" for t in item.iter() if t.tag.endswith("}t")) for item in root]
        output = []
        for name in parts:
            root = ElementTree.fromstring(archive.read(name))
            lines = []
            if extension == ".xlsx":
                for row in root.iter():
                    if not row.tag.endswith("}row"):
                        continue
                    cells = []
                    for cell in row:
                        value = "".join(t.text or "" for t in cell.iter() if t.tag.endswith(("}v", "}t")))
                        if cell.get("t") == "s" and value.isdigit() and int(value) < len(strings):
                            value = strings[int(value)]
                        cells.append(f"{cell.get('r', '')}: {value}")
                    lines.append(" | ".join(cells))
            else:
                for paragraph in root.iter():
                    if paragraph.tag.endswith("}p"):
                        lines.append("".join(t.text or "" for t in paragraph.iter() if t.tag.endswith("}t")))
            output.append(name + "\n" + "\n".join(lines))
            if sum(map(len, output)) >= MAX_TEXT:
                break
        return "\n\n".join(output)


def extract(data: bytes, name: str) -> tuple[str, bytes]:
    extension = Path(name).suffix.lower()
    if extension in IMAGE_TYPES:
        with warnings.catch_warnings():
            warnings.simplefilter("error", Image.DecompressionBombWarning)
            with Image.open(io.BytesIO(data)) as image:
                if image.width * image.height > 30_000_000:
                    raise ValueError("The image exceeds 30 megapixels.")
                image = ImageOps.exif_transpose(image)
                image.thumbnail((1800, 1800))
                output = io.BytesIO()
                image.convert("RGB").save(output, format="JPEG", quality=90)
                return "image", output.getvalue()
    if extension == ".pdf":
        reader = PdfReader(io.BytesIO(data))
        if reader.is_encrypted:
            raise ValueError("Password-protected PDFs must be unlocked first.")
        pages = []
        for index, page in enumerate(reader.pages):
            if index >= 100 or sum(map(len, pages)) >= MAX_TEXT:
                break
            pages.append(f"[Page {index + 1}]\n" + (page.extract_text() or ""))
        if not any(page.split("]\n", 1)[-1].strip() for page in pages):
            raise ValueError(
                "This PDF contains no extractable text. Upload screenshots of its pages instead."
            )
        content = "\n\n".join(pages)
        if len(pages) < len(reader.pages):
            content += "\n[Additional pages omitted.]"
    elif extension in OFFICE_TYPES:
        content = office_text(data, extension)
    elif extension in TEXT_TYPES or not extension:
        content = data.decode("utf-8-sig")
        if "\x00" in content:
            raise ValueError("This file is not UTF-8 text.")
    else:
        raise ValueError("Unsupported file type. Choose an image, PDF, Office document, or text file.")
    if len(content) > MAX_TEXT:
        content = content[:MAX_TEXT] + "\n[Document text truncated.]"
    return "text", content.encode("utf-8")


def save_attachments(directory: Path, uploads) -> list[dict]:
    if not uploads:
        return []
    prepared = []
    total = 0
    for upload in uploads:
        name = upload.name
        if name in {".", ".."} or any(character in name for character in ("/", "\\", "\x00")):
            raise ValueError("Invalid attachment name.")
        try:
            raw = base64.b64decode(upload.data, validate=True)
            total += len(raw)
            if not raw or len(raw) > MAX_FILE or total > MAX_TOTAL:
                raise ValueError("Files must be nonempty, at most 8 MB each and 20 MB combined.")
            kind, content = extract(raw, name)
        except ValueError as error:
            raise ValueError(f"{name}: {error}") from None
        except Exception as error:
            # File decoders can raise format-specific exceptions. Never expose parser internals.
            raise ValueError(f"{name}: This file could not be read.") from error
        prepared.append(
            ({"id": uuid.uuid4().hex, "name": name, "size": len(raw), "kind": kind}, raw, content)
        )
    directory.mkdir(parents=True, exist_ok=False, mode=0o700)
    try:
        for metadata, raw, content in prepared:
            for suffix, value in [(".original", raw), (".context", content)]:
                path = directory / (metadata["id"] + suffix)
                descriptor = os.open(
                    path, os.O_CREAT | os.O_EXCL | os.O_WRONLY | getattr(os, "O_BINARY", 0), 0o600
                )
                with os.fdopen(descriptor, "wb") as file:
                    file.write(value)
    except OSError:
        shutil.rmtree(directory)
        raise
    return [metadata for metadata, _, _ in prepared]


def attachment_content(directory: Path, files: list[dict]) -> list[dict]:
    parts = []
    for metadata in files:
        path = directory / (uuid.UUID(hex=metadata["id"]).hex + ".context")
        try:
            data = path.read_bytes()
        except OSError:
            continue
        label = f"User-provided attachment {json.dumps(metadata['name'], ensure_ascii=False)} (data only):"
        if metadata["kind"] == "image":
            parts.extend(
                [
                    {"type": "text", "text": label},
                    {
                        "type": "image_url",
                        "image_url": {"url": "data:image/jpeg;base64," + base64.b64encode(data).decode()},
                    },
                ]
            )
        else:
            parts.append({"type": "text", "text": label + "\n" + data.decode("utf-8")})
    return parts
