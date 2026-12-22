"""Send PDFs to the model as native documents, the way opencode does.

read_file extracts a PDF's text and, with include_images=true, renders selected pages.
This tool instead sends the PDF file itself, and the provider processes it. Claude, for
example, turns every page into an image and also extracts its text, so it sees layout,
figures, charts and scans exactly as they are. The cost is roughly 3,000-4,500 tokens per
page with Claude, for every page sent (Gemini charges much less).

Requirements:
- A model that accepts PDF input according to LiteLLM's model info
  (litellm.supports_pdf_input), like opencode's check against models.dev. For example
  Claude (direct or Bedrock), OpenAI GPT-4o/4.1, Gemini and Bedrock Nova. Other models get
  an error telling the model to use read_file instead.
- The function-calling agent (the default). ReAct mode has no image support.

Safeguards (PatchPal estimates a PDF as one image, ~1,200 tokens, so context accounting
can't see its real size):
- Refuses if the native PDFs in the conversation would take more than 20% of the context
  window (compaction triggers at 80% of the estimate), and suggests a page range that fits.
  That's about 50 pages with a 1M-token context and 10 pages with 200K. Pruning and
  compaction remove old PDFs and free the budget again.
- PDFs up to 20 MB, the same limit as opencode. There's no separate page limit: the
  context budget always stops long PDFs first (Anthropic allows 600 pages per request,
  100 when the context window is under 1M).
- With OpenAI models, PatchPal attaches the PDF in a user message after the tool result.
  Pruning doesn't touch user messages, so the budget is only freed by compaction.
- Same path checks and permission prompts as read_file.

Install: copy this file to ~/.patchpal/tools/ (all projects) or <repo>/.patchpal/tools/.
"""

import base64
import inspect
import io
from typing import Dict, Iterator, Optional, Tuple

from patchpal.config import config
from patchpal.tools.common import _check_path, _operation_limiter, require_permission_for_read

PDF_MIME = "application/pdf"
# Same as opencode's MAX_MEDIA_INGEST_BYTES
MAX_PDF_BYTES = 20 * 1024 * 1024
# Anthropic: typically 1,500-3,000 text tokens plus up to 1,568 image tokens per page.
# OpenAI is similar, Gemini much lower. Errs high on purpose: it's used for the budget
TOKENS_PER_PAGE = 4_000
# PatchPal compacts at 80% of its estimate, so tokens it can't see must stay under 20%
MAX_CONTEXT_SHARE = 0.2
PDF_DATA_URL = f"data:{PDF_MIME};base64,"
# Page counts of PDFs this tool attached, keyed by a cheap fingerprint of their base64
_page_counts: Dict[Tuple[int, str, str], int] = {}


def _current_agent():
    """Find the PatchPalAgent that called this tool (tools run in the agent's thread)."""
    from patchpal.agent.function_calling import PatchPalAgent

    frame = inspect.currentframe()
    try:
        while frame is not None:
            candidate = frame.f_locals.get("self")
            if isinstance(candidate, PatchPalAgent):
                return candidate
            frame = frame.f_back
    finally:
        del frame
    return None


def _supports_native_pdf(model_id: str) -> bool:
    """True if LiteLLM's model info says the model accepts PDF input."""
    try:
        import litellm

        return bool(litellm.supports_pdf_input(model=model_id))
    except Exception:
        return False  # Unknown model


def _fingerprint(b64: str) -> Tuple[int, str, str]:
    return (len(b64), b64[:64], b64[-64:])


def _pdf_attachments(agent) -> Iterator[str]:
    """Yield the base64 data of every PDF still attached anywhere in the conversation.

    Claude, Gemini and Bedrock get it inside the tool result (as image_url); OpenAI gets it
    in a user message after the tool result (as a file block).
    """
    for msg in agent.messages:
        content = msg.get("content")
        if not isinstance(content, list):
            continue
        for block in content:
            if not isinstance(block, dict):
                continue
            if block.get("type") == "image_url":
                url = str((block.get("image_url") or {}).get("url", ""))
            elif block.get("type") == "file":
                url = str((block.get("file") or {}).get("file_data", ""))
            else:
                continue
            if url.startswith(PDF_DATA_URL):
                yield url[len(PDF_DATA_URL) :]


def _pages_in_conversation(agent) -> int:
    """Pages of native PDFs still attached in the conversation (pruning and compaction
    remove them, which frees the budget)."""
    import pypdf

    total = 0
    for b64 in _pdf_attachments(agent):
        key = _fingerprint(b64)
        if key not in _page_counts:
            # Attached outside this tool (or before a restart): count it once
            try:
                reader = pypdf.PdfReader(io.BytesIO(base64.b64decode(b64)))
                _page_counts[key] = len(reader.pages)
            except Exception:
                _page_counts[key] = 0
        total += _page_counts[key]
    return total


@require_permission_for_read(
    "read_pdf_native",
    get_description=lambda path, *_, **__: f"   Read PDF (native): {path}",
    get_pattern=lambda path, *_, **__: path,
)
def read_pdf_native(path: str, pages: Optional[str] = None) -> str:
    """Send a PDF to the model as a native document, processed by the provider.

    With Claude, every page is seen as an image plus its text. Best for layout, figures,
    charts, tables and scanned pages, but costs about 3,000-4,500 tokens per page. Only
    works with models that accept PDF input. For text only, other models, or very long
    PDFs, use read_file instead.

    Args:
        path: Path to the PDF file
        pages: Pages to send, e.g. "3", "1-10" or "2,5,7-9". Default: all pages
    """
    import pypdf

    from patchpal.tools.document_images import MULTIMODAL_PREFIX, parse_page_spec

    _operation_limiter.check_limit(f"read_pdf_native({path})")
    # Validate first: sensitive files and repo restrictions are blocked (and logged) the
    # same way as read_file, whatever else is wrong with the call
    file_path = _check_path(path)

    agent = _current_agent()
    if agent is None:
        return "ERROR: read_pdf_native only works with the function-calling agent. Use read_file."
    if not _supports_native_pdf(agent.model_id):
        return (
            f"ERROR: Cannot read {path} natively: the current model ({agent.model_id}) "
            f"doesn't support PDF input. Use read_file(path, include_images=true) instead."
        )
    if config.BLOCK_IMAGES:
        return (
            "ERROR: images and documents are blocked (PATCHPAL_BLOCK_IMAGES=true). Use read_file."
        )

    if file_path.stat().st_size > MAX_PDF_BYTES:
        return (
            f"ERROR: {path} is larger than {MAX_PDF_BYTES // (1024 * 1024)} MB. "
            f"Use read_file, or split the PDF."
        )
    data = file_path.read_bytes()
    if not data.startswith(b"%PDF-"):
        return f"ERROR: {path} is not a PDF file. Use read_file."

    try:
        reader = pypdf.PdfReader(io.BytesIO(data))
        encrypted = reader.is_encrypted
        if encrypted and not reader.decrypt(""):
            return f"ERROR: {path} is password-protected."
        total = len(reader.pages)
        selected = parse_page_spec(pages, total) or list(range(1, total + 1))
    except ValueError as e:
        return f"ERROR: {e}"
    except Exception as e:
        return f"ERROR: could not read {path} as a PDF: {e}"

    count = len(selected)

    # Keep native PDFs (which PatchPal can't measure) to a share of the context window
    budget_pages = int(agent.context_manager.context_limit * MAX_CONTEXT_SHARE / TOKENS_PER_PAGE)
    available = budget_pages - _pages_in_conversation(agent)
    if count > available:
        first = selected[0]
        hint = (
            f"Use pages='{first}-{first + available - 1}'. Later pages can be sent once older "
            f"PDFs have been pruned or compacted; use read_file for them meanwhile."
            if available > 0
            else "Older PDFs must be pruned or compacted first; use read_file meanwhile."
        )
        return (
            f"ERROR: sending {count} pages (~{count * TOKENS_PER_PAGE:,} tokens) would put more "
            f"than {MAX_CONTEXT_SHARE:.0%} of the context window into native PDFs "
            f"(room for {max(available, 0)} more pages). {hint}"
        )

    # Send only the selected pages, and a decrypted copy if the file was encrypted
    if encrypted or count != total:
        writer = pypdf.PdfWriter()
        for n in selected:
            writer.add_page(reader.pages[n - 1])
        buf = io.BytesIO()
        writer.write(buf)
        data = buf.getvalue()

    page_desc = f"pages {pages}" if pages else f"all {total} pages"
    text = f"{file_path.name} ({page_desc}) is attached as a native PDF document."
    try:
        from patchpal.tools.audit import log_action_result

        log_action_result(
            tool_name="read_pdf_native",
            description=f"Sent native PDF: {path}",
            success=True,
            context={"path": str(path), "pages": count, "bytes": len(data)},
        )
    except Exception:
        pass  # Don't fail if audit logging fails

    import json

    b64 = base64.b64encode(data).decode("ascii")
    _page_counts[_fingerprint(b64)] = count
    image = {
        "mime": PDF_MIME,
        "data": b64,
        "label": f"{file_path.name} ({page_desc})",
        "filename": file_path.name,
    }
    return MULTIMODAL_PREFIX + json.dumps({"text": text, "images": [image]})
