"""Page selection and embedded image extraction for documents (PDF, DOCX, PPTX).

Text extraction drops images, so charts, diagrams and scanned pages are lost. This module
lets read_file return selected pages and their images so vision models can see them:

- PDF: with PyMuPDF or pypdfium2 (both optional) pages are rendered whole, which also captures
  vector charts. Otherwise embedded raster images are extracted with pypdf (a core dependency).
- PPTX: picture shapes per slide (slides are treated as pages).
- DOCX: files under word/media/ (DOCX has no fixed pages, so all images are returned).

Images are downscaled and re-encoded with Pillow, tiny images (icons, bullets) are skipped,
duplicates (e.g. a logo on every page) are dropped, and the count is capped by
PATCHPAL_MAX_DOC_IMAGES. Results with images use the MULTIMODAL_DATA format, which the
agent turns into multimodal content (see ImageHandler.parse_multimodal_data).
"""

import base64
import hashlib
import io
import json
import re
import zipfile
from typing import Any, Dict, List, Optional, Tuple

from patchpal.config import config
from patchpal.tools import common

MULTIMODAL_PREFIX = "MULTIMODAL_DATA:"

# Longest side of returned images (Anthropic's recommended maximum; others resize anyway)
MAX_IMAGE_DIM = 1568
# Images smaller than this on either side are icons/bullets/rules, not content
MIN_IMAGE_DIM = 64
# How many page numbers to list in notes before abbreviating
MAX_PAGES_LISTED = 10


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def parse_page_spec(spec: Optional[str], total: int, unit: str = "page") -> Optional[List[int]]:
    """Parse a page selection like "3", "1-3" or "2,5,7-9" into 1-indexed page numbers.

    Args:
        spec: Page selection string (None or empty means all pages)
        total: Number of pages in the document
        unit: Word used in error messages ("page" or "slide")

    Returns:
        Sorted-as-given, de-duplicated page numbers, or None if spec is empty

    Raises:
        ValueError: If the spec is malformed or out of range
    """
    if spec is None or not str(spec).strip():
        return None

    pages: List[int] = []
    for part in str(spec).replace(" ", "").split(","):
        if not part:
            continue
        try:
            if "-" in part:
                start_str, end_str = part.split("-", 1)
                start = int(start_str) if start_str else 1
                end = int(end_str) if end_str else total
            else:
                start = end = int(part)
        except ValueError:
            raise ValueError(
                f"Invalid pages value {spec!r}. Use a {unit} number or range, "
                f"e.g. '3', '1-3' or '2,5,7-9'."
            )
        if start < 1 or end < start or start > total:
            raise ValueError(
                f"{unit.capitalize()} range {part!r} is out of range "
                f"(document has {total} {unit}s)."
            )
        for n in range(start, min(end, total) + 1):
            if n not in pages:
                pages.append(n)
    return pages or None


def _format_page_list(pages: List[int], unit: str) -> str:
    """Format page numbers for a note ("page 3", "pages 2, 5"), abbreviating long lists."""
    shown = ", ".join(str(p) for p in pages[:MAX_PAGES_LISTED])
    if len(pages) > MAX_PAGES_LISTED:
        shown += f", ... ({len(pages)} total)"
    return f"{unit}{'s' if len(pages) > 1 else ''} {shown}"


def _compact_page_spec(pages: List[int]) -> str:
    """Turn [1, 2, 3, 5] into "1-3,5"."""
    parts = []
    i = 0
    while i < len(pages):
        j = i
        while j + 1 < len(pages) and pages[j + 1] == pages[j] + 1:
            j += 1
        parts.append(str(pages[i]) if i == j else f"{pages[i]}-{pages[j]}")
        i = j + 1
    return ",".join(parts)


def encode_image(image: Any, min_dim: int = MIN_IMAGE_DIM) -> Optional[Tuple[str, str]]:
    """Downscale and re-encode an image for a vision model.

    Args:
        image: Raw image bytes or a PIL Image
        min_dim: Images whose shorter side is below this are skipped (returns None)

    Returns:
        (mime_type, base64_data), or None if the image is too small or can't be decoded
    """
    try:
        from PIL import Image

        img = image if isinstance(image, Image.Image) else Image.open(io.BytesIO(image))
        img.load()
    except Exception:
        return None  # Unsupported format (e.g. EMF/WMF, JBIG2) or corrupt data

    if min(img.size) < min_dim:
        return None

    img.thumbnail((MAX_IMAGE_DIM, MAX_IMAGE_DIM))
    has_alpha = img.mode in ("RGBA", "LA") or (img.mode == "P" and "transparency" in img.info)
    buf = io.BytesIO()
    try:
        if has_alpha:
            img.convert("RGBA").save(buf, format="PNG", optimize=True)
            mime = "image/png"
        else:
            img.convert("RGB").save(buf, format="JPEG", quality=85)
            mime = "image/jpeg"
    except Exception:
        return None
    return mime, base64.b64encode(buf.getvalue()).decode("ascii")


class _ImageCollector:
    """Collects encoded images, dropping duplicates and enforcing the per-call limit."""

    def __init__(self, limit: int):
        self.limit = max(0, limit)
        self.images: List[Dict[str, str]] = []
        self.skipped_pages: List[int] = []  # Pages with images beyond the limit
        self._seen: set = set()

    @property
    def full(self) -> bool:
        return len(self.images) >= self.limit

    def skip(self, page: Optional[int]) -> None:
        """Record a page whose images weren't included because the limit was reached."""
        if page is not None and page not in self.skipped_pages:
            self.skipped_pages.append(page)

    def add(self, image: Any, label: str, page: Optional[int] = None) -> None:
        if self.full:
            self.skip(page)
            return
        encoded = encode_image(image)
        if encoded is None:
            return
        mime, data = encoded
        digest = hashlib.sha1(data.encode("ascii")).hexdigest()
        if digest in self._seen:
            return
        self._seen.add(digest)
        self.images.append({"mime": mime, "data": data, "label": label})


# ---------------------------------------------------------------------------
# PDF
# ---------------------------------------------------------------------------


def _pypdf_image_sizes(page: Any) -> List[Tuple[int, int]]:
    """List (width, height) of image XObjects on a pypdf page without decoding them."""
    sizes: List[Tuple[int, int]] = []

    def walk(resources: Any, depth: int) -> None:
        if resources is None or depth > 3:
            return
        resources = resources.get_object()
        xobjects = resources.get("/XObject")
        if xobjects is None:
            return
        xobjects = xobjects.get_object()
        for name in xobjects:
            obj = xobjects[name].get_object()
            subtype = obj.get("/Subtype")
            if subtype == "/Image":
                sizes.append((int(obj.get("/Width", 0)), int(obj.get("/Height", 0))))
            elif subtype == "/Form":
                walk(obj.get("/Resources"), depth + 1)

    walk(page.get("/Resources"), 0)
    return sizes


def _open_pdf(content: bytes, source: str) -> Tuple[str, Any]:
    """Open a PDF with the preferred installed library. Returns (backend, document)."""
    backend = common.pdf_backend()
    try:
        if backend == "pymupdf":
            return backend, common.pymupdf.open(stream=content, filetype="pdf")
        if backend == "pdfium":
            return backend, common.pypdfium2.PdfDocument(content)
        if backend == "pypdf":
            import pypdf

            return backend, pypdf.PdfReader(io.BytesIO(content))
    except Exception as e:
        raise ValueError(f"PDF extraction failed: {e}\nSource: {source}")
    raise ValueError(
        "PDF extraction not available - no PDF library installed\n"
        "Install with: pip install pypdf cryptography"
    )


def _close_pdf(backend: str, doc: Any) -> None:
    if backend in ("pymupdf", "pdfium"):
        doc.close()


def _can_render(backend: str) -> bool:
    """PyMuPDF and PDFium render whole pages; pypdf can only extract embedded images."""
    return backend in ("pymupdf", "pdfium")


def _pdf_pages(backend: str, doc: Any) -> List[Any]:
    return list(doc.pages) if backend == "pypdf" else list(doc)


def _pdfium_image_sizes(page: Any) -> List[Tuple[int, int]]:
    """List pixel (width, height) of image objects on a pypdfium2 page (incl. inside forms)."""
    image_type = common.pypdfium2.raw.FPDF_PAGEOBJ_IMAGE
    sizes = []
    for obj in page.get_objects(filter=[image_type], max_depth=4):
        # Renamed from get_size() (4.8+) to get_px_size() in pypdfium2 5
        get_size = getattr(obj, "get_px_size", None) or obj.get_size
        width, height = get_size()
        sizes.append((int(width), int(height)))
    return sizes


def _pdf_page_has_images(backend: str, page: Any) -> bool:
    """True if the page has at least one image big enough to be content."""
    try:
        if backend == "pymupdf":
            # get_images() entries: (xref, smask, width, height, ...)
            sizes = [(w, h) for _, _, w, h, *_ in page.get_images()]
        elif backend == "pdfium":
            sizes = _pdfium_image_sizes(page)
        else:
            sizes = _pypdf_image_sizes(page)
        return any(w >= MIN_IMAGE_DIM and h >= MIN_IMAGE_DIM for w, h in sizes)
    except Exception:
        return False


# A page has a vector figure (chart, diagram) if it has at least this many shapes that
# aren't lines, covering at least this fraction of the page together. Tuned on real papers
# and matplotlib output: text and table pages have 0-1 such shapes, simple charts 3+.
MIN_FIGURE_SHAPES = 3
MIN_FIGURE_AREA = 0.05
# Shapes thinner than this (points) are rules or borders, e.g. Word draws table borders as
# thin filled rectangles
MAX_LINE_THICKNESS = 2.0


def _vector_shape_boxes(backend: str, page: Any):
    """Yield (x0, y0, x1, y1) of the page's vector shapes that aren't lines or rules."""
    if backend == "pymupdf":
        drawings = page.get_cdrawings() if hasattr(page, "get_cdrawings") else page.get_drawings()
        for drawing in drawings:
            items = drawing.get("items") or []
            # A straight line is one "l" item; rectangles, quads and curves are shapes
            if len(items) < 2 and all(item[0] == "l" for item in items):
                continue
            yield tuple(drawing["rect"])
    else:  # pdfium
        path_type = common.pypdfium2.raw.FPDF_PAGEOBJ_PATH
        for obj in page.get_objects(filter=[path_type], max_depth=4):
            # A straight line is 2 segments (move-to, line-to)
            if common.pypdfium2.raw.FPDFPath_CountSegments(obj.raw) <= 2:
                continue
            # Renamed from get_pos() to get_bounds() in pypdfium2 5; both return
            # (left, bottom, right, top)
            get_bounds = getattr(obj, "get_bounds", None) or obj.get_pos
            yield tuple(get_bounds())


def _pdf_page_has_vector_figure(backend: str, page: Any) -> bool:
    """True if the page seems to have a chart or diagram drawn as vector graphics.

    These have no embedded image, so only renderers (PyMuPDF, pypdfium2) can show them.
    """
    if not _can_render(backend):
        return False
    try:
        if backend == "pymupdf":
            page_w, page_h = page.rect.width, page.rect.height
        else:
            page_w, page_h = page.get_size()
        page_area = (page_w * page_h) or 1

        count = 0
        x0 = y0 = float("inf")
        x1 = y1 = float("-inf")
        for left, bottom, right, top in _vector_shape_boxes(backend, page):
            w, h = abs(right - left), abs(top - bottom)
            if min(w, h) < MAX_LINE_THICKNESS:
                continue
            count += 1
            x0, y0 = min(x0, left, right), min(y0, bottom, top)
            x1, y1 = max(x1, left, right), max(y1, bottom, top)
            if count >= MIN_FIGURE_SHAPES and (x1 - x0) * (y1 - y0) >= MIN_FIGURE_AREA * page_area:
                return True  # Stop early: pages with figures can have thousands of shapes
        return False
    except Exception:
        return False


def _pdf_page_has_figure(backend: str, page: Any) -> bool:
    """True if the page has an embedded image or a vector figure."""
    return _pdf_page_has_images(backend, page) or _pdf_page_has_vector_figure(backend, page)


def _pdf_page_text(backend: str, page: Any) -> str:
    if backend == "pymupdf":
        return page.get_text()
    if backend == "pdfium":
        return common.pdfium_page_text(page)
    return page.extract_text() or ""


def _pdf_render_page(backend: str, page: Any) -> Any:
    """Render a whole PDF page (PNG bytes or a PIL image), or None on failure."""
    try:
        if backend == "pymupdf":
            longest = max(page.rect.width, page.rect.height) or 1
            zoom = min(2.0, MAX_IMAGE_DIM / longest)
            pix = page.get_pixmap(matrix=common.pymupdf.Matrix(zoom, zoom))
            return pix.tobytes("png")
        width, height = page.get_size()
        zoom = min(2.0, MAX_IMAGE_DIM / (max(width, height) or 1))
        return page.render(scale=zoom).to_pil()
    except Exception:
        return None


def _read_pdf(
    content: bytes, source: str, include_images: bool, pages: Optional[str]
) -> Tuple[str, List[Dict[str, str]], List[str]]:
    backend, doc = _open_pdf(content, source)
    notes: List[str] = []
    collector = _ImageCollector(config.MAX_DOC_IMAGES)
    try:
        all_pages = _pdf_pages(backend, doc)
        selected = parse_page_spec(pages, len(all_pages))
        text_pages = selected or list(range(1, len(all_pages) + 1))

        text_parts = []
        for n in text_pages:
            text_parts.append(f"\n--- Page {n} ---\n{_pdf_page_text(backend, all_pages[n - 1])}")
        text = "\n".join(text_parts).lstrip("\n")

        if include_images:
            if selected:
                image_pages = selected
            else:
                image_pages = [
                    n for n in text_pages if _pdf_page_has_figure(backend, all_pages[n - 1])
                ]
            for n in image_pages:
                page = all_pages[n - 1]
                if _can_render(backend):
                    if collector.full:
                        collector.skip(n)
                        continue
                    rendered = _pdf_render_page(backend, page)
                    if rendered:
                        collector.add(rendered, f"page {n} (rendered)", page=n)
                else:
                    if not _pdf_page_has_images(backend, page):
                        continue
                    try:
                        page_images = list(page.images)
                    except Exception:
                        page_images = []
                    for k, img in enumerate(page_images, 1):
                        try:
                            pil = img.image
                        except Exception:
                            pil = None
                        collector.add(
                            pil if pil is not None else img.data, f"page {n}, image {k}", page=n
                        )
            if backend == "pypdf":
                notes.append(
                    "Only embedded raster images are included. To also see charts drawn as "
                    'vector graphics, install pypdfium2 (pip install "patchpal[pdfium]") so '
                    "whole pages are rendered."
                )
            elif not selected:
                notes.append(
                    "Pages with images or figures were chosen automatically. If a figure "
                    "is missing, call read_file again with pages='N' to render that page."
                )
    except ValueError:
        raise
    except Exception as e:
        raise ValueError(f"PDF extraction failed: {e}\nSource: {source}")
    finally:
        _close_pdf(backend, doc)

    if collector.skipped_pages:
        notes.append(_limit_note(collector.skipped_pages, "page"))
    return text, collector.images, notes


def pdf_pages_with_images(content: bytes) -> List[int]:
    """Return 1-indexed numbers of PDF pages with content-sized images or vector figures."""
    backend, doc = _open_pdf(content, "document")
    try:
        return [
            n
            for n, page in enumerate(_pdf_pages(backend, doc), 1)
            if _pdf_page_has_figure(backend, page)
        ]
    finally:
        _close_pdf(backend, doc)


# ---------------------------------------------------------------------------
# PPTX
# ---------------------------------------------------------------------------


def _pptx_picture_blobs(shapes: Any) -> List[bytes]:
    """Collect picture blobs from slide shapes, including pictures inside groups."""
    blobs = []
    for shape in shapes:
        if hasattr(shape, "shapes"):  # Group shape
            blobs.extend(_pptx_picture_blobs(shape.shapes))
            continue
        try:
            blobs.append(shape.image.blob)
        except Exception:
            pass  # Not a picture
    return blobs


def _read_pptx(
    content: bytes, source: str, include_images: bool, pages: Optional[str]
) -> Tuple[str, List[Dict[str, str]], List[str]]:
    if not common.PYTHON_PPTX_AVAILABLE:
        raise ValueError(
            "PPTX extraction not available - python-pptx not installed\n"
            "Install with: pip install python-pptx"
        )
    try:
        prs = common.pptx.Presentation(io.BytesIO(content))
        slides = list(prs.slides)
    except Exception as e:
        raise ValueError(f"PPTX extraction failed: {e}\nSource: {source}")

    selected = parse_page_spec(pages, len(slides), unit="slide")
    slide_nums = selected or list(range(1, len(slides) + 1))
    collector = _ImageCollector(config.MAX_DOC_IMAGES)

    text_parts = []
    for n in slide_nums:
        slide = slides[n - 1]
        text_parts.append(f"\n--- Slide {n} ---")
        text_parts.extend(common.pptx_shape_texts(slide.shapes))
        if include_images:
            for k, blob in enumerate(_pptx_picture_blobs(slide.shapes), 1):
                collector.add(blob, f"slide {n}, image {k}", page=n)

    notes = [_limit_note(collector.skipped_pages, "slide")] if collector.skipped_pages else []
    return "\n".join(text_parts), collector.images, notes


def pptx_slides_with_images(content: bytes) -> List[int]:
    """Return 1-indexed numbers of slides that contain pictures."""
    prs = common.pptx.Presentation(io.BytesIO(content))
    return [n for n, slide in enumerate(prs.slides, 1) if _pptx_picture_blobs(slide.shapes)]


# ---------------------------------------------------------------------------
# DOCX
# ---------------------------------------------------------------------------


def _docx_media_names(content: bytes) -> List[str]:
    """Names of media files in a DOCX, in natural order (image1, image2, ..., image10)."""
    with zipfile.ZipFile(io.BytesIO(content)) as zf:
        names = [n for n in zf.namelist() if n.startswith("word/media/") and not n.endswith("/")]

    def natural_key(name: str) -> List[Any]:
        return [int(t) if t.isdigit() else t for t in re.split(r"(\d+)", name)]

    return sorted(names, key=natural_key)


def _read_docx(
    content: bytes, source: str, include_images: bool, pages: Optional[str]
) -> Tuple[str, List[Dict[str, str]], List[str]]:
    text = common.extract_text_from_docx(content, source=source)
    notes = []
    if pages:
        notes.append("pages is ignored for DOCX files, which have no fixed pages.")

    collector = _ImageCollector(config.MAX_DOC_IMAGES)
    if include_images:
        try:
            names = _docx_media_names(content)
            with zipfile.ZipFile(io.BytesIO(content)) as zf:
                for k, name in enumerate(names, 1):
                    if collector.full:
                        notes.append(
                            f"{len(names) - k + 1} more image(s) not included "
                            f"(limit PATCHPAL_MAX_DOC_IMAGES={config.MAX_DOC_IMAGES})."
                        )
                        break
                    collector.add(zf.read(name), f"image {k}")
        except zipfile.BadZipFile:
            notes.append("Images could not be read (not a DOCX zip archive).")
    return text, collector.images, notes


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------


def _limit_note(skipped: List[int], unit: str) -> str:
    return (
        f"Images on {_format_page_list(skipped, unit)} were not included "
        f"(limit PATCHPAL_MAX_DOC_IMAGES={config.MAX_DOC_IMAGES}). "
        f"Call read_file again with pages='{_compact_page_spec(skipped[: config.MAX_DOC_IMAGES])}' "
        f"to see them."
    )


_READERS = {"pdf": _read_pdf, "pptx": _read_pptx, "docx": _read_docx}


def read_document(
    content: bytes, kind: str, source: str, include_images: bool, pages: Optional[str]
) -> str:
    """Read selected pages of a document, optionally with its images.

    Args:
        content: Document bytes
        kind: "pdf", "pptx" or "docx"
        source: Path, for error messages and hints
        include_images: Whether to return images for vision models
        pages: Page/slide selection ("3", "1-3", "2,5,7-9"); None for all

    Returns:
        Plain text if there are no images, otherwise a MULTIMODAL_DATA string
    """
    notes: List[str] = []
    if include_images and config.BLOCK_IMAGES:
        include_images = False
        notes.append("Images not included: PATCHPAL_BLOCK_IMAGES=true.")

    text, images, reader_notes = _READERS[kind](content, source, include_images, pages)
    notes.extend(reader_notes)
    if include_images and not images:
        notes.append("No images found in the selected pages.")

    if notes:
        text = "\n".join(f"[Note: {n}]" for n in notes) + "\n\n" + text

    if not images:
        return text
    return MULTIMODAL_PREFIX + json.dumps({"text": text, "images": images})


def images_omitted_note(content: bytes, kind: str, path: str) -> str:
    """Return a note for plain text reads saying which pages have images that were left out.

    Never raises: if the document can't be scanned, returns an empty string.
    """
    if config.BLOCK_IMAGES:
        return ""
    try:
        if kind == "pdf":
            found, unit = pdf_pages_with_images(content), "page"
        elif kind == "pptx":
            found, unit = pptx_slides_with_images(content), "slide"
        elif kind == "docx":
            count = len(_docx_media_names(content))
            if not count:
                return ""
            return (
                f"[Note: this document contains {count} image(s) not included in the text. "
                f"To view them, call read_file(path={path!r}, include_images=true).]\n\n"
            )
        else:
            return ""
    except Exception:
        return ""

    if not found:
        return ""
    return (
        f"[Note: images or figures on {_format_page_list(found, unit)} are not included in the text. "
        f"To view them, call read_file(path={path!r}, include_images=true, "
        f"pages='{_compact_page_spec(found[: config.MAX_DOC_IMAGES])}').]\n\n"
    )
