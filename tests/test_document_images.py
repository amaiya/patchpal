"""Tests for reading documents with images (read_file include_images / pages)."""

import io
import json
import tempfile
from pathlib import Path

import pytest
from PIL import Image

from patchpal.tools.document_images import MULTIMODAL_PREFIX, parse_page_spec
from patchpal.tools.image_handler import ImageHandler


@pytest.fixture
def temp_repo(monkeypatch):
    """Temporary repository with permission prompts disabled."""
    with tempfile.TemporaryDirectory() as tmpdir:
        tmpdir_path = Path(tmpdir).resolve()
        monkeypatch.setattr("patchpal.tools.common.REPO_ROOT", tmpdir_path)
        monkeypatch.setenv("PATCHPAL_REQUIRE_PERMISSION", "false")
        monkeypatch.delenv("PATCHPAL_BLOCK_IMAGES", raising=False)
        monkeypatch.delenv("PATCHPAL_MAX_DOC_IMAGES", raising=False)

        import patchpal.tools.common
        from patchpal.tools import reset_operation_counter

        patchpal.tools.common._permission_manager = None
        reset_operation_counter()
        yield tmpdir_path


@pytest.fixture
def pypdf_only(monkeypatch):
    """Force the pypdf backend, even if PyMuPDF or pypdfium2 is installed."""
    import patchpal.tools.common

    monkeypatch.setattr(patchpal.tools.common, "PYMUPDF_AVAILABLE", False)
    monkeypatch.setattr(patchpal.tools.common, "PYPDFIUM2_AVAILABLE", False)


@pytest.fixture
def pdfium_only(monkeypatch):
    """Force the pypdfium2 backend (skips if pypdfium2 isn't installed)."""
    import patchpal.tools.common

    if not patchpal.tools.common.PYPDFIUM2_AVAILABLE:
        pytest.skip("pypdfium2 not installed")
    monkeypatch.setattr(patchpal.tools.common, "PYMUPDF_AVAILABLE", False)


def _vector_pdf(path: Path) -> None:
    """Write a one-page PDF with text and a vector-drawn rectangle (no raster images)."""
    from pypdf import PdfWriter
    from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject

    writer = PdfWriter()
    page = writer.add_blank_page(width=400, height=400)
    font = DictionaryObject(
        {
            NameObject("/Type"): NameObject("/Font"),
            NameObject("/Subtype"): NameObject("/Type1"),
            NameObject("/BaseFont"): NameObject("/Helvetica"),
        }
    )
    page[NameObject("/Resources")] = DictionaryObject(
        {NameObject("/Font"): DictionaryObject({NameObject("/F1"): font})}
    )
    stream = DecodedStreamObject()
    stream.set_data(
        b"BT /F1 18 Tf 40 350 Td (Vector chart page) Tj ET\n0 0 1 rg 50 50 250 250 re f\n"
    )
    page.replace_contents(stream)
    with open(path, "wb") as f:
        writer.write(f)


def _png(color: str, size=(300, 200)) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", size, color).save(buf, format="PNG")
    return buf.getvalue()


def _image_pdf(path: Path, colors) -> None:
    """Write a PDF with one full-page image per page (like a scanned document)."""
    pages = [Image.new("RGB", (300, 200), c) for c in colors]
    pages[0].save(path, format="PDF", save_all=True, append_images=pages[1:])


def _parse(result: str):
    assert result.startswith(MULTIMODAL_PREFIX), result[:200]
    return json.loads(result[len(MULTIMODAL_PREFIX) :])


# ---------------------------------------------------------------------------
# Page selection
# ---------------------------------------------------------------------------


def test_parse_page_spec():
    assert parse_page_spec(None, 5) is None
    assert parse_page_spec("", 5) is None
    assert parse_page_spec("3", 5) == [3]
    assert parse_page_spec("1-3", 5) == [1, 2, 3]
    assert parse_page_spec("2, 4-5, 2", 5) == [2, 4, 5]
    assert parse_page_spec("4-", 5) == [4, 5]
    assert parse_page_spec("3-9", 5) == [3, 4, 5]  # End is clamped


@pytest.mark.parametrize("spec", ["0", "6", "x", "3-1", "1-a"])
def test_parse_page_spec_invalid(spec):
    with pytest.raises(ValueError):
        parse_page_spec(spec, 5)


# ---------------------------------------------------------------------------
# PDF
# ---------------------------------------------------------------------------


def test_pdf_text_read_notes_omitted_images(temp_repo, pypdf_only):
    """A plain read says which pages have images and how to view them."""
    from patchpal.tools import read_file

    _image_pdf(temp_repo / "scan.pdf", ["red", "blue"])
    content = read_file("scan.pdf")
    assert not content.startswith(MULTIMODAL_PREFIX)
    assert "images or figures on pages 1, 2 are not included" in content
    assert "include_images=true" in content
    assert "pages='1-2'" in content


def test_pdf_include_images_pypdf(temp_repo, pypdf_only):
    from patchpal.tools import read_file

    _image_pdf(temp_repo / "scan.pdf", ["red", "blue", "green"])
    payload = _parse(read_file("scan.pdf", include_images=True, pages="2-3"))
    assert [img["label"] for img in payload["images"]] == ["page 2, image 1", "page 3, image 1"]
    assert all(img["mime"] in ("image/jpeg", "image/png") for img in payload["images"])
    assert "--- Page 2 ---" in payload["text"]
    assert "--- Page 1 ---" not in payload["text"]


def test_pdf_include_images_string_bool(temp_repo, pypdf_only):
    """LLMs sometimes send booleans as strings."""
    from patchpal.tools import read_file

    _image_pdf(temp_repo / "scan.pdf", ["red"])
    assert read_file("scan.pdf", include_images="true").startswith(MULTIMODAL_PREFIX)
    assert not read_file("scan.pdf", include_images="false").startswith(MULTIMODAL_PREFIX)


def test_pdf_image_limit(temp_repo, pypdf_only, monkeypatch):
    from patchpal.tools import read_file

    monkeypatch.setenv("PATCHPAL_MAX_DOC_IMAGES", "2")
    _image_pdf(temp_repo / "scan.pdf", ["red", "blue", "green", "yellow"])
    payload = _parse(read_file("scan.pdf", include_images=True))
    assert len(payload["images"]) == 2
    assert "Images on pages 3, 4 were not included" in payload["text"]
    assert "pages='3-4'" in payload["text"]


def test_pdf_duplicate_images_dropped(temp_repo, pypdf_only):
    """The same image on every page (e.g. a logo) is returned once."""
    from patchpal.tools import read_file

    _image_pdf(temp_repo / "scan.pdf", ["red", "red", "red"])
    payload = _parse(read_file("scan.pdf", include_images=True))
    assert len(payload["images"]) == 1


def test_pdf_tiny_images_ignored(temp_repo, pypdf_only):
    """Icons and bullets are not treated as content."""
    from patchpal.tools import read_file

    Image.new("RGB", (20, 20), "red").save(temp_repo / "icon.pdf", format="PDF")
    content = read_file("icon.pdf")
    assert "not included in the text" not in content
    result = read_file("icon.pdf", include_images=True)
    assert not result.startswith(MULTIMODAL_PREFIX)
    assert "No images found" in result


def test_pdf_pages_text_only(temp_repo, pypdf_only):
    """pages without include_images returns just those pages' text."""
    from patchpal.tools import read_file

    fixtures = Path(__file__).parent / "fixtures"
    (temp_repo / "sample.pdf").write_bytes((fixtures / "sample.pdf").read_bytes())
    content = read_file("sample.pdf", pages="2")
    assert "Page two text" in content
    assert "--- Page 2 ---" in content
    assert "--- Page 1 ---" not in content


def test_pdf_block_images(temp_repo, pypdf_only, monkeypatch):
    from patchpal.tools import read_file

    monkeypatch.setenv("PATCHPAL_BLOCK_IMAGES", "true")
    _image_pdf(temp_repo / "scan.pdf", ["red"])
    result = read_file("scan.pdf", include_images=True)
    assert not result.startswith(MULTIMODAL_PREFIX)
    assert "PATCHPAL_BLOCK_IMAGES=true" in result
    # No hint to request images that would be blocked anyway
    assert "not included in the text" not in read_file("scan.pdf")


def test_pdf_pymupdf_renders_pages(temp_repo):
    """With PyMuPDF, requested pages are rendered whole (captures vector graphics too)."""
    pymupdf = pytest.importorskip("pymupdf")
    import patchpal.tools.common

    if not patchpal.tools.common.PYMUPDF_AVAILABLE:
        pytest.skip("PyMuPDF not installed")
    from patchpal.tools import read_file

    doc = pymupdf.open()
    page = doc.new_page()
    page.insert_text((50, 50), "Vector chart page")
    page.draw_rect(pymupdf.Rect(50, 100, 300, 300), color=(1, 0, 0), fill=(0, 0, 1))
    doc.save(str(temp_repo / "chart.pdf"))
    doc.close()

    payload = _parse(read_file("chart.pdf", include_images=True, pages="1"))
    assert [img["label"] for img in payload["images"]] == ["page 1 (rendered)"]
    assert "Vector chart page" in payload["text"]


def test_pdf_pdfium_text(temp_repo, pdfium_only):
    from patchpal.tools import read_file
    from patchpal.tools.common import extract_text_from_pdf, pdf_backend

    assert pdf_backend() == "pdfium"
    fixtures = Path(__file__).parent / "fixtures"
    data = (fixtures / "sample.pdf").read_bytes()
    text = extract_text_from_pdf(data)
    assert "Hello from PDF" in text and "Page two text" in text
    assert "\r" not in text

    (temp_repo / "sample.pdf").write_bytes(data)
    content = read_file("sample.pdf", pages="2")
    assert "Page two text" in content and "Hello from PDF" not in content


def test_pdf_pdfium_renders_vector_pages(temp_repo, pdfium_only):
    """pypdfium2 renders whole pages, so vector-only charts are visible."""
    from patchpal.tools import read_file

    _vector_pdf(temp_repo / "chart.pdf")
    # No raster images, so a plain read has no image note...
    assert "not included in the text" not in read_file("chart.pdf")
    # ...but asking for the page renders it
    payload = _parse(read_file("chart.pdf", include_images=True, pages="1"))
    assert [img["label"] for img in payload["images"]] == ["page 1 (rendered)"]
    assert "Vector chart page" in payload["text"]
    assert "vector graphics" not in payload["text"]  # No pypdf limitation note


def test_pdf_pdfium_detects_embedded_images(temp_repo, pdfium_only):
    from patchpal.tools import read_file

    _image_pdf(temp_repo / "scan.pdf", ["red", "blue", "green"])
    assert "images or figures on pages 1, 2, 3 are not included" in read_file("scan.pdf")
    payload = _parse(read_file("scan.pdf", include_images=True))
    assert [img["label"] for img in payload["images"]] == [
        "page 1 (rendered)",
        "page 2 (rendered)",
        "page 3 (rendered)",
    ]


def _shapes_pdf(path: Path) -> None:
    """Pages: bar chart, Word-style table (thin rectangles), small vector logo, plain text."""
    from pypdf import PdfWriter
    from pypdf.generic import DecodedStreamObject

    bars = b"".join(b"0 0 1 rg %d 100 40 %d re f\n" % (80 + 60 * i, 50 * (i + 1)) for i in range(4))
    table = b"".join(
        b"0 0 0 rg 50 %d 500 0.75 re f\n50 %d 0.75 20 re f\n" % (500 - 20 * r, 500 - 20 * r)
        for r in range(15)
    )
    logo = b"".join(b"1 0 0 rg %d 750 8 8 re f\n" % (20 + 10 * i) for i in range(4))
    writer = PdfWriter()
    for data in (bars, table, logo, b""):
        page = writer.add_blank_page(width=612, height=792)
        stream = DecodedStreamObject()
        stream.set_data(data)
        page.replace_contents(stream)
    with open(path, "wb") as f:
        writer.write(f)


@pytest.fixture(params=["pymupdf", "pdfium"])
def renderer(request, monkeypatch):
    """Run with each PDF renderer that's installed."""
    import patchpal.tools.common

    if request.param == "pymupdf" and not patchpal.tools.common.PYMUPDF_AVAILABLE:
        pytest.skip("PyMuPDF not installed")
    if request.param == "pdfium":
        if not patchpal.tools.common.PYPDFIUM2_AVAILABLE:
            pytest.skip("pypdfium2 not installed")
        monkeypatch.setattr(patchpal.tools.common, "PYMUPDF_AVAILABLE", False)
    return request.param


def test_pdf_vector_figures_detected(temp_repo, renderer):
    """Charts drawn as vector graphics are found; tables, small logos and text are not."""
    from patchpal.tools import read_file

    _shapes_pdf(temp_repo / "shapes.pdf")
    # Only the bar chart page is listed in the plain read note...
    assert "images or figures on page 1 are not included" in read_file("shapes.pdf")
    # ...and rendered when images are requested without pages
    payload = _parse(read_file("shapes.pdf", include_images=True))
    assert [img["label"] for img in payload["images"]] == ["page 1 (rendered)"]
    assert "chosen automatically" in payload["text"]


def test_pdf_explicit_pages_no_auto_hint(temp_repo, renderer):
    from patchpal.tools import read_file

    _shapes_pdf(temp_repo / "shapes.pdf")
    payload = _parse(read_file("shapes.pdf", include_images=True, pages="2"))
    assert [img["label"] for img in payload["images"]] == ["page 2 (rendered)"]
    assert "chosen automatically" not in payload["text"]


def test_pdf_pypdf_ignores_vector_figures(temp_repo, pypdf_only):
    """pypdf can't render, so vector-only pages aren't offered as images."""
    from patchpal.tools import read_file

    _shapes_pdf(temp_repo / "shapes.pdf")
    assert "not included in the text" not in read_file("shapes.pdf")
    result = read_file("shapes.pdf", include_images=True)
    assert "No images found" in result
    assert "patchpal[pdfium]" in result


def test_pdf_pypdf_vector_note(temp_repo, pypdf_only):
    """Without a renderer, the result says vector graphics are missing and how to fix it."""
    from patchpal.tools import read_file

    _vector_pdf(temp_repo / "chart.pdf")
    result = read_file("chart.pdf", include_images=True, pages="1")
    assert "patchpal[pdfium]" in result


def test_pages_rejected_for_text_files(temp_repo):
    from patchpal.tools import read_file

    (temp_repo / "notes.txt").write_text("hello")
    with pytest.raises(ValueError, match="only apply to PDF, DOCX and PPTX"):
        read_file("notes.txt", pages="1")


# ---------------------------------------------------------------------------
# DOCX / PPTX
# ---------------------------------------------------------------------------


def test_docx_images(temp_repo):
    docx = pytest.importorskip("docx")
    from patchpal.tools import read_file

    doc = docx.Document()
    doc.add_paragraph("Docx body")
    doc.add_picture(io.BytesIO(_png("red")))
    doc.save(str(temp_repo / "t.docx"))

    content = read_file("t.docx")
    assert "Docx body" in content
    assert "1 image(s) not included" in content

    payload = _parse(read_file("t.docx", include_images=True))
    assert "Docx body" in payload["text"]
    assert len(payload["images"]) == 1


def test_pptx_images_per_slide(temp_repo):
    pptx = pytest.importorskip("pptx")
    from pptx.util import Inches

    from patchpal.tools import read_file

    prs = pptx.Presentation()
    s1 = prs.slides.add_slide(prs.slide_layouts[5])
    s1.shapes.title.text = "Slide A"
    s2 = prs.slides.add_slide(prs.slide_layouts[5])
    s2.shapes.title.text = "Slide B"
    s2.shapes.add_picture(io.BytesIO(_png("red")), Inches(1), Inches(2))
    prs.save(str(temp_repo / "t.pptx"))

    assert "images or figures on slide 2 are not included" in read_file("t.pptx")

    payload = _parse(read_file("t.pptx", include_images=True))
    assert [img["label"] for img in payload["images"]] == ["slide 2, image 1"]

    result = read_file("t.pptx", include_images=True, pages="1")
    assert not result.startswith(MULTIMODAL_PREFIX)
    assert "Slide A" in result and "Slide B" not in result


def test_pptx_text_includes_tables_groups_and_chart_titles(temp_repo):
    """Text in tables, (nested) groups and chart titles is extracted, in both read paths."""
    pptx = pytest.importorskip("pptx")
    from pptx.chart.data import CategoryChartData
    from pptx.enum.chart import XL_CHART_TYPE
    from pptx.util import Inches

    from patchpal.tools import read_file

    prs = pptx.Presentation()
    slide = prs.slides.add_slide(prs.slide_layouts[5])
    slide.shapes.title.text = "Quarterly results"
    table = slide.shapes.add_table(2, 2, Inches(0.5), Inches(1.5), Inches(4), Inches(1)).table
    table.cell(0, 0).text, table.cell(0, 1).text = "Region", "Sales"
    table.cell(1, 0).text, table.cell(1, 1).text = "East", "42"
    outer = slide.shapes.add_group_shape()
    inner = outer.shapes.add_group_shape()
    inner.shapes.add_textbox(Inches(5), Inches(1.5), Inches(3), Inches(1)).text = "Nested note"
    data = CategoryChartData()
    data.categories = ["Q1", "Q2"]
    data.add_series("Sales", (1, 2))
    chart = slide.shapes.add_chart(
        XL_CHART_TYPE.COLUMN_CLUSTERED, Inches(0.5), Inches(3), Inches(4), Inches(3), data
    ).chart
    chart.has_title = True
    chart.chart_title.text_frame.text = "Revenue by quarter"
    prs.save(str(temp_repo / "t.pptx"))

    for result in (read_file("t.pptx"), read_file("t.pptx", pages="1")):
        assert "Quarterly results" in result
        assert "Region | Sales\nEast | 42" in result
        assert "Nested note" in result
        assert "[Chart: Revenue by quarter]" in result


# ---------------------------------------------------------------------------
# ImageHandler
# ---------------------------------------------------------------------------


IMAGES = [
    {"mime": "image/png", "data": "AAAA", "label": "page 1"},
    {"mime": "image/jpeg", "data": "BBBB", "label": "page 2"},
]


def _multimodal(text="doc text", images=IMAGES) -> str:
    return MULTIMODAL_PREFIX + json.dumps({"text": text, "images": images})


def test_parse_multimodal_data():
    text, images = ImageHandler.parse_multimodal_data(_multimodal())
    assert text == "doc text"
    assert len(images) == 2
    assert ImageHandler.parse_multimodal_data("plain text") is None
    assert ImageHandler.parse_multimodal_data(MULTIMODAL_PREFIX + "{not json") is None


def test_multimodal_tool_result_anthropic():
    handler = ImageHandler("anthropic/claude-sonnet-4-5")
    messages = []
    handler.add_multimodal_tool_result(messages, "call_1", "read_file", "doc text", IMAGES)

    assert len(messages) == 1
    msg = messages[0]
    assert msg["role"] == "tool" and msg["tool_call_id"] == "call_1"
    types = [block["type"] for block in msg["content"]]
    assert types == ["text", "image_url", "image_url"]
    assert "[Images attached below, in order: 1) page 1; 2) page 2]" in msg["content"][0]["text"]
    assert msg["content"][1]["image_url"]["url"] == "data:image/png;base64,AAAA"
    assert ImageHandler.should_skip_pruning(msg["content"])


def test_multimodal_tool_result_openai():
    handler = ImageHandler("openai/gpt-4o")
    messages = []
    handler.add_multimodal_tool_result(messages, "call_1", "read_file", "doc text", IMAGES)

    assert isinstance(messages[0]["content"], str)
    assert "2 image(s) attached in the next message" in messages[0]["content"]
    assert "page 1; page 2" in messages[0]["content"]

    handler.inject_pending_images(messages)
    urls = [b["image_url"]["url"] for b in messages[1]["content"] if b["type"] == "image_url"]
    assert urls == ["data:image/png;base64,AAAA", "data:image/jpeg;base64,BBBB"]


def test_multimodal_tool_result_openai_pending_limit():
    handler = ImageHandler("openai/gpt-4o")
    handler.max_pending_images = 1
    messages = []
    handler.add_multimodal_tool_result(messages, "call_1", "read_file", "doc text", IMAGES)
    assert "1 image(s) not attached" in messages[0]["content"]
    assert len(handler._pending_images) == 1


def test_multimodal_text_only():
    text = ImageHandler.multimodal_text_only(_multimodal())
    assert "2 image(s) omitted" in text
    assert text.endswith("doc text")
    assert ImageHandler.multimodal_text_only("plain") is None


# ---------------------------------------------------------------------------
# Agent integration
# ---------------------------------------------------------------------------


def _response(content, tool_calls=None):
    from unittest.mock import Mock

    resp = Mock()
    resp.choices = [Mock()]
    msg = resp.choices[0].message
    msg.content = content
    msg.tool_calls = tool_calls
    msg.reasoning_content = None
    msg.reasoning = None
    msg.reasoning_text = None
    msg.thinking_blocks = None
    usage = Mock()
    usage.prompt_tokens = 10
    usage.completion_tokens = 5
    usage.cache_creation_input_tokens = None
    usage.cache_read_input_tokens = None
    usage.prompt_tokens_details = None
    resp.usage = usage
    return resp


@pytest.mark.parametrize("model_id", ["anthropic/claude-sonnet-4-5", "openai/gpt-4o"])
def test_agent_sends_document_images(tmp_path, monkeypatch, pypdf_only, model_id):
    """Images from read_file(include_images=True) reach the model for both provider styles."""
    from unittest.mock import Mock, patch

    monkeypatch.setenv("PATCHPAL_STREAM_OUTPUT", "false")
    monkeypatch.setenv("PATCHPAL_ENABLE_MCP", "false")
    monkeypatch.setenv("PATCHPAL_BLOCK_IMAGES", "false")
    monkeypatch.setenv("PATCHPAL_REQUIRE_PERMISSION", "false")
    monkeypatch.setattr("patchpal.tools.common.MEMORY_FILE", tmp_path / "none" / "MEMORY.md")
    monkeypatch.chdir(tmp_path)

    pdf_path = tmp_path / "scan.pdf"
    _image_pdf(pdf_path, ["red", "blue"])

    tool_call = Mock()
    tool_call.id = "call_doc"
    tool_call.function.name = "read_file"
    tool_call.function.arguments = json.dumps({"path": str(pdf_path), "include_images": True})

    responses = [_response("Reading.", [tool_call]), _response("Two colored pages.")]
    captured = []

    def fake_completion(**kwargs):
        captured.append(kwargs["messages"])
        return responses[len(captured) - 1]

    from patchpal.agent.function_calling import PatchPalAgent

    with patch("litellm.completion", side_effect=fake_completion):
        agent = PatchPalAgent(model_id=model_id)
        agent.run(f"Describe {pdf_path}")

    second_call = captured[1]
    tool_msg = next(m for m in second_call if m.get("role") == "tool")
    images = [
        part
        for m in second_call
        if isinstance(m.get("content"), list)
        for part in m["content"]
        if part.get("type") == "image_url"
    ]
    assert len(images) == 2
    assert all(p["image_url"]["url"].startswith("data:image/") for p in images)
    # The raw MULTIMODAL_DATA payload never reaches the model as text
    tool_text = json.dumps(tool_msg["content"])
    assert MULTIMODAL_PREFIX not in tool_text


# --- Non-image attachments (e.g. PDFs from read_pdf_native) ---

PDF = [{"mime": "application/pdf", "data": "JVBERi0=", "label": "doc.pdf", "filename": "doc.pdf"}]


def test_openai_pdf_attachment_uses_file_block():
    """OpenAI rejects PDFs as image_url; they're injected as a file block instead."""
    handler = ImageHandler("openai/gpt-4o")
    messages = []
    handler.add_multimodal_tool_result(
        messages, "c1", "read_pdf_native", "doc text", PDF + IMAGES[:1]
    )
    handler.inject_pending_images(messages)
    injected = messages[-1]["content"]
    assert injected[0]["text"] == "Here are the attachment(s) from the tool result:"
    assert injected[1] == {
        "type": "file",
        "file": {"file_data": "data:application/pdf;base64,JVBERi0=", "filename": "doc.pdf"},
    }
    assert injected[2]["type"] == "image_url"  # Images are unchanged


def test_openai_attachment_default_filename():
    handler = ImageHandler("openai/gpt-4o")
    messages = []
    handler.add_multimodal_tool_result(
        messages, "c1", "t", "x", [{"mime": "application/pdf", "data": "JVBERi0="}]
    )
    handler.inject_pending_images(messages)
    assert messages[-1]["content"][1]["file"]["filename"] == "document.pdf"


def test_file_blocks_blocked_and_counted(monkeypatch):
    from patchpal.context import TokenEstimator

    msg = {
        "role": "user",
        "content": [
            {"type": "text", "text": "hi"},
            {"type": "file", "file": {"file_data": "data:application/pdf;base64,JVBERi0="}},
        ],
    }
    # Counted like an image, not as 0 (or as the size of its base64)
    estimator = TokenEstimator("anthropic/claude-sonnet-4-5")
    text_only = {"role": "user", "content": [{"type": "text", "text": "hi"}]}
    assert (
        estimator.estimate_message_tokens(msg) - estimator.estimate_message_tokens(text_only)
        == 1200
    )
    # PATCHPAL_BLOCK_IMAGES also blocks attached documents
    monkeypatch.setenv("PATCHPAL_BLOCK_IMAGES", "true")
    [filtered] = ImageHandler.filter_images_if_blocked([msg])
    assert [b["type"] for b in filtered["content"]] == ["text", "text"]
    assert "blocked" in filtered["content"][1]["text"]


def test_read_file_downscales_oversized_image(temp_repo):
    """A tall full-page screenshot must be shrunk below provider limits (8000px)."""
    import base64

    from patchpal.tools import read_file
    from patchpal.tools.document_images import MAX_IMAGE_DIM

    Image.new("RGB", (1280, 9000), "white").save(temp_repo / "tall.png")
    _, mime, b64 = read_file("tall.png").split(":", 2)
    img = Image.open(io.BytesIO(base64.b64decode(b64)))
    assert mime == "image/jpeg"
    assert max(img.size) <= MAX_IMAGE_DIM


def test_read_file_keeps_small_image_unchanged(temp_repo):
    """Images within limits (including tiny ones) are sent as the original bytes."""
    import base64

    from patchpal.tools import read_file

    path = temp_repo / "small.png"
    Image.new("RGB", (16, 16), "red").save(path)
    _, mime, b64 = read_file("small.png").split(":", 2)
    assert mime == "image/png"
    assert base64.b64decode(b64) == path.read_bytes()
