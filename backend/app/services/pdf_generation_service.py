import io
import os
import re
import tempfile
import time
import unicodedata
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

import cv2
import fpdf
import numpy as np
import pypdf
from fastapi import HTTPException, status
from fontTools.ttLib import TTCollection
from PIL import Image

from app.config import Settings
from app.utils.devanagari_utils import contains_devanagari
from app.schemas.notes_schema import (
    ContentProvenanceEnum,
    NoteBlockTypeEnum,
    NotesJobStageEnum,
    PDFHistoryItemSchema,
    ReconstructedBoardBlockSchema,
    ReconstructedNotesResponse,
)
from app.schemas.video_schema import OutputModeEnum
from app.services.board_composite_service import BoardCompositeService
from app.services.frame_storage_service import FrameStorageService
from app.services.notes_storage_service import NotesStorageService
from app.services.ocr_storage_service import OCRStorageService

# Windows standard Unicode fonts covering Devanagari + Latin + Mathematical symbols
_NIRMALA_TTC_CANDIDATES = [
    Path(r"C:\Windows\Fonts\Nirmala.ttc"),
    Path(r"C:\Windows\Fonts\nirmala.ttc"),
]
_SYMBOL_FONT_CANDIDATES = [
    Path(r"C:\Windows\Fonts\seguisym.ttf"),
    Path(r"C:\Windows\Fonts\cambria.ttc"),
]
_FALLBACK_REGULAR_CANDIDATES = [
    Path(r"C:\Windows\Fonts\mangal.ttf"),
    Path(r"C:\Windows\Fonts\segoeui.ttf"),
    Path(r"C:\Windows\Fonts\arial.ttf"),
    Path("/usr/share/fonts/truetype/noto/NotoSansDevanagari-Regular.ttf"),
    Path("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"),
]

_MODE_LABELS = {
    OutputModeEnum.BOARD_EXACT: "Board Exact Notes",
    OutputModeEnum.ORIGINAL_SNAPSHOT: "Original Board Snapshots",
    OutputModeEnum.HYBRID: "Hybrid Lecture Notes",
}

_STUDENT_BLOCK_LABELS = {
    NoteBlockTypeEnum.HEADING: "Section",
    NoteBlockTypeEnum.DEFINITION: "Definition",
    NoteBlockTypeEnum.QUESTION: "Question",
    NoteBlockTypeEnum.MCQ_OPTIONS: "Options",
    NoteBlockTypeEnum.SOLUTION: "Solution",
    NoteBlockTypeEnum.FORMULA: "Formula",
    NoteBlockTypeEnum.EXAMPLE: "Example",
    NoteBlockTypeEnum.MATHEMATICAL_EQUATION: "Equation",
    NoteBlockTypeEnum.HANDWRITTEN_CALCULATION: "Board Solution",
    NoteBlockTypeEnum.DIAGRAM: "Diagram",
    NoteBlockTypeEnum.GRAPH: "Graph",
    NoteBlockTypeEnum.TABLE: "Table",
    NoteBlockTypeEnum.BOARD_SNAPSHOT: "Board Snapshot",
    NoteBlockTypeEnum.PARAGRAPH: "Notes",
    NoteBlockTypeEnum.UNRESOLVED_CONTENT: "Unresolved Board Content",
}


class _BoardVerseFPDF(fpdf.FPDF):
    """Custom A4 FPDF subclass with clean running header/footer separate from board text."""

    def __init__(self, doc_title: str, mode_label: str, source_label: str) -> None:
        super().__init__(orientation="P", unit="mm", format="A4")
        self._doc_title = doc_title
        self._mode_label = mode_label
        self._source_label = source_label
        self._has_font_ready = False

    def header(self) -> None:
        if self.page_no() == 1 or not self._has_font_ready:
            return
        self.set_font("BVBody", "", 8)
        self.set_text_color(100, 116, 139)
        header_txt = f"{self._doc_title[:56]}  ·  {self._mode_label}"
        if contains_devanagari(header_txt):
            self.set_text_shaping(True, script="deva", language="hin", direction="ltr")
        else:
            self.set_text_shaping(True, direction="ltr")
        self.cell(0, 5, header_txt, align="L", new_x="LMARGIN", new_y="NEXT")
        self.set_draw_color(226, 232, 240)
        self.line(self.l_margin, self.get_y() + 0.5, self.w - self.r_margin, self.get_y() + 0.5)
        self.ln(2.5)

    def footer(self) -> None:
        if not self._has_font_ready:
            return
        self.set_y(-12)
        self.set_draw_color(226, 232, 240)
        self.line(self.l_margin, self.get_y(), self.w - self.r_margin, self.get_y())
        self.set_font("BVBody", "", 8)
        self.set_text_color(100, 116, 139)
        footer_left = f"BoardVerse AI · Source: {self._source_label[:48]}" if self._source_label else "BoardVerse AI"
        if contains_devanagari(footer_left):
            self.set_text_shaping(True, script="deva", language="hin", direction="ltr")
        else:
            self.set_text_shaping(True, direction="ltr")
        self.cell(120, 6, footer_left, align="L")
        self.set_text_shaping(True, direction="ltr")
        self.cell(0, 6, f"Page {self.page_no()} of {{nb}}", align="R")


class PDFGenerationService:
    """
    Professional A4 student-ready PDF generation engine supporting Hindi Devanagari shaping
    (HarfBuzz), English + Unicode math rendering, clean unclipped board views, and
    Board Exact / Original Snapshot / Hybrid modes.
    """

    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self.frame_storage = FrameStorageService(settings)
        self.ocr_storage = OCRStorageService(settings)
        self.notes_storage = NotesStorageService(settings)

    def _ensure_local_fonts(self) -> tuple[Path, Path | None, Path | None]:
        """
        Prepare cached standalone TTF font files from local Windows/OS Unicode fonts once
        so PDF rendering requires zero network font downloads and supports Devanagari shaping.
        """
        fonts_dir = self.settings.fonts_path
        reg_ttf = fonts_dir / "NirmalaUI-Regular.ttf"
        bold_ttf = fonts_dir / "NirmalaUI-Bold.ttf"
        sym_ttf: Path | None = None

        if not reg_ttf.is_file():
            for ttc_path in _NIRMALA_TTC_CANDIDATES:
                if ttc_path.is_file():
                    try:
                        ttc = TTCollection(str(ttc_path))
                        if len(ttc.fonts) >= 1:
                            ttc.fonts[0].save(str(reg_ttf))
                        if len(ttc.fonts) >= 2:
                            ttc.fonts[1].save(str(bold_ttf))
                        break
                    except Exception:
                        pass

        if not reg_ttf.is_file():
            for cand in _FALLBACK_REGULAR_CANDIDATES:
                if cand.is_file():
                    reg_ttf = cand
                    break

        if not reg_ttf.is_file():
            raise RuntimeError(
                "No suitable local Unicode/Devanagari TrueType font found on system for PDF generation."
            )

        for sym_cand in _SYMBOL_FONT_CANDIDATES:
            if sym_cand.is_file() and sym_cand.suffix.lower() == ".ttf":
                sym_ttf = sym_cand
                break

        return reg_ttf, (bold_ttf if bold_ttf.is_file() else None), sym_ttf

    @staticmethod
    def _trim_static_bottom_toolbar(rgb: Image.Image) -> Image.Image:
        """
        Safely trim a bright smartboard/player bottom control toolbar strip from a dark
        board crop without touching actual board writing above it.
        """
        w, h = rgb.size
        if h < 120 or w < 120:
            return rgb
        arr = np.asarray(rgb.convert("L"))
        interior_med = float(np.median(arr[int(h * 0.25) : int(h * 0.75), :]))
        if interior_med >= 115.0:
            # Only trim bright bottom smartboard docks on dark boards where contrast is clear
            return rgb
        row_p75 = np.percentile(arr, 75, axis=1)
        row_mean = np.mean(arr, axis=1)
        scan_start = max(int(h * 0.88), h - 38)
        cut_y = h
        for y in range(h - 1, scan_start, -1):
            # Smartboard toolbar pill/strip has bright white/gray fill spanning much of bottom edge
            if float(row_p75[y]) >= 175.0 or float(row_mean[y]) >= 120.0:
                cut_y = y
            else:
                if cut_y < h and (h - cut_y) >= 4:
                    break
        if 4 <= (h - cut_y) <= 38 and cut_y >= int(h * 0.88):
            return rgb.crop((0, 0, w, max(16, cut_y - 2)))
        return rgb

    def _resolve_block_image_bytes(
        self,
        video_id: str,
        extraction_run_id: str,
        ocr_run_id: str,
        blk: ReconstructedBoardBlockSchema,
        prefer_board_snapshot: bool = False,
    ) -> tuple[bytes, int, int, str] | None:
        """
        Resolve safe local image bytes, always preferring full unclipped clean board_region
        (with promotional banner & bottom toolbar excluded) whenever equation_crop is clipped
        or when building board snapshots / question context.
        Returns (png_or_jpeg_bytes, width, height, caption_tag) or None.
        """
        rdir_frame = self.frame_storage.run_dir(video_id, extraction_run_id, create=False)

        def _sanitize_rgb(rgb: Image.Image) -> Image.Image:
            try:
                raw_bgr = cv2.cvtColor(np.array(rgb), cv2.COLOR_RGB2BGR)
                clean_bgr = BoardCompositeService().sanitize_board_image_for_pdf(raw_bgr)
                if clean_bgr is not None and clean_bgr.size > 0:
                    return Image.fromarray(cv2.cvtColor(clean_bgr, cv2.COLOR_BGR2RGB))
            except Exception:
                pass
            return rgb

        def _read_original_cropped() -> tuple[bytes, int, int, str] | None:
            try:
                clean_p = self.notes_storage.clean_board_path(video_id, blk.source_frame_id)
                if clean_p.is_file() and clean_p.stat().st_size > 0:
                    with Image.open(clean_p) as im:
                        return clean_p.read_bytes(), im.width, im.height, "Board Snapshot"
            except Exception:
                pass
            for ext in ("png", "jpg"):
                orig = (rdir_frame / "originals" / f"{blk.source_frame_id}.{ext}").resolve()
                if rdir_frame.resolve() in orig.parents and orig.is_file():
                    try:
                        with Image.open(orig) as im:
                            rgb = im.convert("RGB")
                            if blk.board_region is not None:
                                br = blk.board_region
                                x1 = max(0, min(rgb.width - 1, br.x))
                                y1 = max(0, min(rgb.height - 1, br.y))
                                x2 = max(x1 + 1, min(rgb.width, br.x + br.width))
                                y2 = max(y1 + 1, min(rgb.height, br.y + br.height))
                                if (x2 - x1) >= rgb.width * 0.25 and (y2 - y1) >= rgb.height * 0.25:
                                    rgb = rgb.crop((x1, y1, x2, y2))
                            rgb = self._trim_static_bottom_toolbar(rgb)
                            if rgb.width > 1080:
                                rgb = rgb.resize(
                                    (1080, max(1, int(round(rgb.height * 1080 / rgb.width)))),
                                    Image.Resampling.LANCZOS,
                                )
                            rgb = _sanitize_rgb(rgb)
                            buf = io.BytesIO()
                            rgb.save(buf, format="JPEG", quality=84, optimize=False)
                            return buf.getvalue(), rgb.width, rgb.height, "Board Snapshot"
                    except Exception:
                        return None
            return None

        if prefer_board_snapshot or blk.image_ref_type == "original_frame" or blk.block_type in {
            NoteBlockTypeEnum.QUESTION,
            NoteBlockTypeEnum.MCQ_OPTIONS,
            NoteBlockTypeEnum.BOARD_SNAPSHOT,
        } or blk.erasure_preserved:
            res_orig = _read_original_cropped()
            if res_orig:
                return res_orig

        if blk.image_ref_type == "equation_crop":
            try:
                clean_p = self.notes_storage.clean_board_path(video_id, blk.source_frame_id)
                if clean_p.is_file() and clean_p.stat().st_size > 0:
                    res_orig = _read_original_cropped()
                    if res_orig:
                        return res_orig
                p = self.ocr_storage.resolve_aux_image_path(video_id, blk.source_frame_id, "equations", ocr_run_id)
                with Image.open(p) as im:
                    ew, eh = im.size
                br = blk.board_region
                is_clipped = bool(
                    br is not None
                    and br.width > 0
                    and br.height > 0
                    and (ew < br.width * 0.78 or eh < br.height * 0.42)
                )
                if is_clipped:
                    res_orig = _read_original_cropped()
                    if res_orig:
                        return res_orig
                return p.read_bytes(), ew, eh, "Board Calculation"
            except Exception:
                pass

        if blk.image_ref_type == "processed_board":
            try:
                p = self.ocr_storage.resolve_processed_image_path(video_id, blk.source_frame_id, ocr_run_id)
                with Image.open(p) as im:
                    rgb = _sanitize_rgb(im.convert("RGB"))
                    if rgb.width > 1080:
                        rgb = rgb.resize(
                            (1080, max(1, int(round(rgb.height * 1080 / rgb.width)))),
                            Image.Resampling.LANCZOS,
                        )
                    buf = io.BytesIO()
                    rgb.save(buf, format="JPEG", quality=84, optimize=False)
                    return buf.getvalue(), rgb.width, rgb.height, "Board View"
            except Exception:
                pass

        res_orig = _read_original_cropped()
        if res_orig:
            return res_orig

        for subdir, label in (("equations", "Board Calculation"), ("processed", "Board View")):
            try:
                p = self.ocr_storage.resolve_aux_image_path(video_id, blk.source_frame_id, subdir, ocr_run_id)
                with Image.open(p) as im:
                    return p.read_bytes(), im.width, im.height, label
            except Exception:
                continue

        return None

    @staticmethod
    def _is_duplicate_visual_bytes(prev_bytes: bytes | None, cur_bytes: bytes) -> bool:
        """Detect visually unchanged consecutive board snapshots using crisp stroke-preserving comparison."""
        if not prev_bytes:
            return False
        try:
            a = cv2.imdecode(np.frombuffer(prev_bytes, dtype=np.uint8), cv2.IMREAD_GRAYSCALE)
            b = cv2.imdecode(np.frombuffer(cur_bytes, dtype=np.uint8), cv2.IMREAD_GRAYSCALE)
            if a is None or b is None or a.size == 0 or b.size == 0:
                return False
            sa = cv2.GaussianBlur(cv2.resize(a, (240, 135), interpolation=cv2.INTER_AREA), (3, 3), 0)
            sb = cv2.GaussianBlur(cv2.resize(b, (240, 135), interpolation=cv2.INTER_AREA), (3, 3), 0)
            diff = cv2.absdiff(sa, sb)
            changed_px = int(np.count_nonzero(diff > 24))
            mean_diff = float(np.mean(diff))
            return changed_px < 12 and mean_diff < 2.5
        except Exception:
            return False

    @staticmethod
    def _validate_pdf_quality(
        pdf_path: Path,
        notes: ReconstructedNotesResponse,
        output_mode: OutputModeEnum,
        exported_images: list[bytes],
    ) -> tuple[bool, list[str]]:
        """
        Pre-download PDF quality gate validating completeness, zero blank pages,
        clean-board teacher-free quality, and searchable Unicode presence.
        """
        warnings: list[str] = []
        try:
            reader = pypdf.PdfReader(str(pdf_path))
        except Exception as exc:
            return False, [f"PDF readability check failed: {exc}"]

        if len(reader.pages) == 0:
            return False, ["Generated PDF contains zero pages."]

        page_texts: list[str] = []
        for p_idx, page in enumerate(reader.pages, start=1):
            ptxt = (page.extract_text() or "").strip()
            page_texts.append(ptxt)
            res = page.get("/Resources")
            has_img = bool(res and res.get("/XObject"))
            # Ignore pure header/footer boilerplate when checking for blank trailing pages
            meaningful_lines = [
                ln for ln in ptxt.splitlines()
                if ln.strip() and not ln.strip().startswith("BoardVerse AI") and not ln.strip().startswith("Page ")
            ]
            if not meaningful_lines and not has_img:
                warnings.append(f"Page {p_idx} appears blank.")

        full_text = "\n".join(page_texts)

        if output_mode in {OutputModeEnum.HYBRID, OutputModeEnum.BOARD_EXACT}:
            for blk in notes.blocks:
                if blk.block_type == NoteBlockTypeEnum.QUESTION:
                    first_line = next((ln.strip() for ln in (blk.text_content or "").splitlines() if ln.strip()), "")
                    q_num_m = re.match(r"^(?:Q\.?\s*)?(\d+)[.)]", first_line, re.IGNORECASE)
                    if q_num_m and f"{q_num_m.group(1)}." not in full_text and f"Question {q_num_m.group(1)}" not in full_text:
                        warnings.append(f"Question {q_num_m.group(1)} missing from rendered PDF text.")
                elif blk.block_type == NoteBlockTypeEnum.MCQ_OPTIONS:
                    for opt_m in re.finditer(r"^\s*\(([a-eA-E])\)", blk.text_content or "", flags=re.MULTILINE):
                        tok = f"({opt_m.group(1).lower()})"
                        if tok not in full_text.lower():
                            warnings.append(f"MCQ option {tok} missing from rendered PDF text.")

        comp_checker = BoardCompositeService()
        for img_idx, raw_b in enumerate(exported_images, start=1):
            try:
                bgr = cv2.imdecode(np.frombuffer(raw_b, dtype=np.uint8), cv2.IMREAD_COLOR)
                if bgr is None or bgr.size == 0:
                    continue
                h, w = bgr.shape[:2]
                yc = cv2.cvtColor(bgr, cv2.COLOR_BGR2YCrCb)
                skin = (yc[:, :, 1] >= 133) & (yc[:, :, 1] <= 178) & (yc[:, :, 2] >= 77) & (yc[:, :, 2] <= 130)
                skin_solid = cv2.morphologyEx(skin.astype(np.uint8) * 255, cv2.MORPH_OPEN, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (7, 7)))
                skin_ratio = float(np.count_nonzero(skin_solid)) / float(max(1, h * w))
                if skin_ratio >= 0.015:
                    warnings.append(f"Board image #{img_idx} has residual skin/teacher region ({skin_ratio:.1%}).")
                pip_m, _ = comp_checker.detect_pip_overlay_mask(bgr, [bgr])
                if int(np.count_nonzero(pip_m)) > int(h * w * 0.015):
                    warnings.append(f"Board image #{img_idx} still contains a corner webcam overlay.")
            except Exception:
                continue

        if output_mode == OutputModeEnum.ORIGINAL_SNAPSHOT and len(exported_images) == 0:
            warnings.append("Original Snapshot PDF contains zero board images.")

        return len(warnings) == 0, warnings

    @staticmethod
    def _sanitize_text_for_pdf(text: str) -> str:
        cleaned = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]", "", text or "")
        return unicodedata.normalize("NFC", cleaned).strip()

    @staticmethod
    def _apply_shaping_for_text(pdf: _BoardVerseFPDF, text: str) -> None:
        """
        Explicitly set HarfBuzz script='deva' whenever Devanagari characters are present.
        Prevents HarfBuzz from guessing 'latn' on English-first strings such as
        '(a) 50 days/दिन' and failing to visually reorder pre-base short-i matra.
        """
        if contains_devanagari(text):
            pdf.set_text_shaping(True, script="deva", language="hin", direction="ltr")
        else:
            pdf.set_text_shaping(True, direction="ltr")

    def _estimate_text_height_mm(self, pdf: _BoardVerseFPDF, text: str, width_mm: float, line_h: float) -> float:
        if not text:
            return 0.0
        self._apply_shaping_for_text(pdf, text)
        lines = pdf.multi_cell(width_mm, line_h, text, dry_run=True, output="LINES")
        return max(line_h, len(lines) * line_h)

    def _render_wrapped_text(
        self,
        pdf: _BoardVerseFPDF,
        width_mm: float,
        line_h: float,
        text: str,
        x_mm: float | None = None,
    ) -> None:
        """
        Render wrapped text cleanly while preserving exact Unicode ActualText for
        Devanagari lines so copy/search and PDF extractors never split ligature clusters.
        """
        if not text:
            return
        self._apply_shaping_for_text(pdf, text)
        if not contains_devanagari(text):
            if x_mm is not None:
                pdf.set_x(x_mm)
            pdf.multi_cell(width_mm, line_h, text)
            return

        wrapped_lines = pdf.multi_cell(width_mm, line_h, text, dry_run=True, output="LINES")
        for wline in wrapped_lines:
            if pdf.get_y() + line_h > pdf.page_break_trigger:
                pdf.add_page()
            self._apply_shaping_for_text(pdf, text)
            if x_mm is not None:
                pdf.set_x(x_mm)
            if not wline:
                pdf.ln(line_h)
                continue
            hex_u = "FEFF" + wline.encode("utf-16-be").hex().upper()
            pdf._out(f"/Span <</ActualText <{hex_u}>>> BDC")
            pdf.cell(width_mm, line_h, wline, new_x="LMARGIN", new_y="NEXT")
            pdf._out("EMC")

    @staticmethod
    def _patch_pdf_tounicode_empty_cids(pdf_path: Path) -> None:
        """
        Patch secondary unmapped HarfBuzz glyph CIDs inside Adobe-Identity-UCS ToUnicode
        CMaps to empty Unicode (<>) so extractors never emit raw unmapped CID bytes alongside
        Devanagari ligatures and ActualText spans.
        """
        reader = pypdf.PdfReader(str(pdf_path))
        writer = pypdf.PdfWriter(clone_from=reader)
        patched_any = False
        seen_ids: set[int] = set()

        for page in writer.pages:
            res = page.get("/Resources")
            if not res:
                continue
            fonts = res.get("/Font")
            if not fonts:
                continue
            fonts_dict = fonts.get_object()
            for font_ref in fonts_dict.values():
                font_obj = font_ref.get_object()
                tu_ref = font_obj.get("/ToUnicode")
                if tu_ref is None:
                    continue
                obj_key = getattr(tu_ref, "indirect_reference", None)
                uid = id(tu_ref.get_object()) if obj_key is None else (obj_key.generation, obj_key.idnum)
                if uid in seen_ids:
                    continue
                seen_ids.add(uid)
                tu_obj = tu_ref.get_object()
                raw_data = tu_obj.get_data()
                if b"Adobe-Identity-UCS" not in raw_data or b"beginbfchar" not in raw_data:
                    continue
                cmap_text = raw_data.decode("latin1")
                mapped_cids: set[int] = set()
                for m in re.finditer(r"beginbfchar\s*(.*?)\s*endbfchar", cmap_text, flags=re.S):
                    for cm in re.finditer(r"<([0-9A-Fa-f]+)>\s*<([0-9A-Fa-f]*)>", m.group(1)):
                        mapped_cids.add(int(cm.group(1), 16))
                for m in re.finditer(r"beginbfrange\s*(.*?)\s*endbfrange", cmap_text, flags=re.S):
                    for rm in re.finditer(r"<([0-9A-Fa-f]+)>\s*<([0-9A-Fa-f]+)>\s*", m.group(1)):
                        lo, hi = int(rm.group(1), 16), int(rm.group(2), 16)
                        mapped_cids.update(range(lo, hi + 1))
                if not mapped_cids:
                    continue
                max_cid = max(mapped_cids)
                # Also check DescendantFonts /W width array so trailing unmapped secondary HarfBuzz CIDs > max(ToUnicode) are covered
                desc_fonts = font_obj.get("/DescendantFonts")
                if desc_fonts:
                    for df_ref in desc_fonts:
                        df_obj = df_ref.get_object()
                        w_arr = df_obj.get("/W")
                        if w_arr:
                            w_vals = w_arr.get_object() if hasattr(w_arr, "get_object") else w_arr
                            wi = 0
                            while wi + 1 < len(w_vals):
                                c_start = int(w_vals[wi])
                                nxt_w = w_vals[wi + 1].get_object() if hasattr(w_vals[wi + 1], "get_object") else w_vals[wi + 1]
                                if isinstance(nxt_w, list):
                                    max_cid = max(max_cid, c_start + len(nxt_w) - 1)
                                    wi += 2
                                elif wi + 2 < len(w_vals):
                                    c_end = int(nxt_w)
                                    max_cid = max(max_cid, c_end)
                                    wi += 3
                                else:
                                    break
                missing_cids = [c for c in range(1, max_cid + 1) if c not in mapped_cids]
                if not missing_cids:
                    continue
                extra_blocks: list[str] = []
                for start in range(0, len(missing_cids), 100):
                    chunk = missing_cids[start : start + 100]
                    entries = "\n".join(f"<{c:04X}> <>" for c in chunk)
                    extra_blocks.append(f"{len(chunk)} beginbfchar\n{entries}\nendbfchar")
                insert_pos = cmap_text.rfind("endcmap")
                if insert_pos == -1:
                    continue
                new_cmap = (
                    cmap_text[:insert_pos]
                    + "\n".join(extra_blocks)
                    + "\n"
                    + cmap_text[insert_pos:]
                )
                tu_obj.set_data(new_cmap.encode("latin1"))
                patched_any = True

        if patched_any:
            patched_tmp = pdf_path.with_name(f"{pdf_path.name}.patched.tmp")
            with patched_tmp.open("wb") as fh:
                writer.write(fh)
            os.replace(patched_tmp, pdf_path)

    def _render_image_fitted(
        self,
        pdf: _BoardVerseFPDF,
        img_bytes: bytes,
        img_w_px: int,
        img_h_px: int,
        caption: str | None = None,
        max_width_mm: float = 176.0,
        max_height_mm: float = 96.0,
    ) -> None:
        if img_w_px <= 0 or img_h_px <= 0:
            return
        aspect = img_h_px / float(img_w_px)
        target_w = min(max_width_mm, max_height_mm / max(aspect, 0.08))
        target_h = target_w * aspect
        if target_h > max_height_mm:
            target_h = max_height_mm
            target_w = target_h / aspect

        cap_h = 5.5 if caption else 1.5
        needed_h = target_h + cap_h + 4.0
        if pdf.get_y() + needed_h > pdf.page_break_trigger:
            pdf.add_page()

        x_pos = pdf.l_margin + max(0.0, (max_width_mm - target_w) / 2.0)
        y_pos = pdf.get_y() + 1.0
        pdf.set_draw_color(203, 213, 225)
        pdf.rect(x_pos - 0.8, y_pos - 0.8, target_w + 1.6, target_h + 1.6)

        with tempfile.NamedTemporaryFile(suffix=".jpg" if img_bytes[:2] == b"\xff\xd8" else ".png", delete=False) as tf:
            tf.write(img_bytes)
            tmp_img_path = tf.name
        try:
            pdf.image(tmp_img_path, x=x_pos, y=y_pos, w=target_w, h=target_h)
        finally:
            try:
                os.unlink(tmp_img_path)
            except OSError:
                pass

        pdf.set_y(y_pos + target_h + 2.0)
        if caption:
            pdf.set_font("BVBody", "", 8)
            pdf.set_text_color(100, 116, 139)
            pdf.cell(0, 4, caption, align="C", new_x="LMARGIN", new_y="NEXT")
            pdf.ln(1.5)
        else:
            pdf.ln(1.0)

    def generate_pdf(
        self,
        notes: ReconstructedNotesResponse,
        output_mode: OutputModeEnum,
        pdf_job_id: str | None = None,
        include_timestamps: bool = True,
    ) -> PDFHistoryItemSchema:
        if not notes or not notes.blocks:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail="Video content and OCR results are required before PDF generation.",
            )

        self.notes_storage.check_disk_space()
        started = time.monotonic()
        job_id = pdf_job_id or uuid4().hex[:12]

        video_id = notes.video_id
        project_id = notes.project_id
        reg_ttf, bold_ttf, sym_ttf = self._ensure_local_fonts()
        mode_label = _MODE_LABELS[output_mode]
        doc_title = self._sanitize_text_for_pdf(notes.project_title or "Lecture Notes")
        src_part = self._sanitize_text_for_pdf(notes.source_attribution or video_id)
        subj_raw = notes.subject or ""

        pdf = _BoardVerseFPDF(doc_title=doc_title, mode_label=mode_label, source_label=src_part)
        pdf.set_margins(14, 13, 14)
        pdf.set_auto_page_break(auto=True, margin=13)
        pdf.alias_nb_pages()

        pdf.add_font("BVBody", "", str(reg_ttf))
        pdf.add_font("BVBody", "B", str(bold_ttf or reg_ttf))
        if sym_ttf is not None:
            pdf.add_font("BVSym", "", str(sym_ttf))
            pdf.set_fallback_fonts(["BVSym"])
        pdf.set_text_shaping(True)
        pdf._has_font_ready = True

        pdf.add_page()
        printable_w = pdf.w - pdf.l_margin - pdf.r_margin

        # --- Clean Student-Ready Cover Header ---
        pdf.set_fill_color(15, 23, 42)
        pdf.rect(pdf.l_margin, pdf.get_y(), printable_w, 20, style="F")
        pdf.set_xy(pdf.l_margin + 5, pdf.get_y() + 3.5)
        pdf.set_font("BVBody", "B", 14.5)
        pdf.set_text_color(248, 250, 252)
        cover_title = f"BoardVerse AI — {doc_title[:58]}"
        self._apply_shaping_for_text(pdf, cover_title)
        if contains_devanagari(cover_title):
            hex_u = "FEFF" + cover_title.encode("utf-16-be").hex().upper()
            pdf._out(f"/Span <</ActualText <{hex_u}>>> BDC")
            pdf.cell(0, 6.5, cover_title, new_x="LMARGIN", new_y="NEXT")
            pdf._out("EMC")
        else:
            pdf.cell(0, 6.5, cover_title, new_x="LMARGIN", new_y="NEXT")

        pdf.set_x(pdf.l_margin + 5)
        pdf.set_font("BVBody", "", 9.2)
        pdf.set_text_color(203, 213, 225)
        subj_part = f"Subject: {subj_raw}  ·  " if subj_raw else ""
        cover_sub = f"{subj_part}{mode_label}  ·  Source: {src_part[:48]}"
        self._apply_shaping_for_text(pdf, cover_sub)
        if contains_devanagari(cover_sub):
            hex_s = "FEFF" + cover_sub.encode("utf-16-be").hex().upper()
            pdf._out(f"/Span <</ActualText <{hex_s}>>> BDC")
            pdf.cell(0, 5.2, cover_sub, new_x="LMARGIN", new_y="NEXT")
            pdf._out("EMC")
        else:
            pdf.cell(0, 5.2, cover_sub, new_x="LMARGIN", new_y="NEXT")
        pdf.set_y(pdf.get_y() + 5.0)

        hindi_detected = False
        ext_run = notes.summary.extraction_run_id
        ocr_run = notes.summary.ocr_run_id
        exported_images: list[bytes] = []

        # --- Mode 2: Original Snapshot Book ---
        if output_mode == OutputModeEnum.ORIGINAL_SNAPSHOT:
            seen_snapshot_frames: set[str] = set()
            snapshot_blocks: list[ReconstructedBoardBlockSchema] = []
            # Map whether each Question/Heading is followed by a fuller solved board in the same board section
            has_later_section_board: set[int] = set()
            for q_idx, q_blk in enumerate(notes.blocks):
                if q_blk.block_type not in {NoteBlockTypeEnum.QUESTION, NoteBlockTypeEnum.HEADING}:
                    continue
                for nxt_idx in range(q_idx + 1, len(notes.blocks)):
                    nb = notes.blocks[nxt_idx]
                    if nb.block_type == NoteBlockTypeEnum.QUESTION:
                        break
                    if nb.block_type in {
                        NoteBlockTypeEnum.HANDWRITTEN_CALCULATION,
                        NoteBlockTypeEnum.BOARD_SNAPSHOT,
                        NoteBlockTypeEnum.DIAGRAM,
                        NoteBlockTypeEnum.GRAPH,
                    } and nb.source_frame_id != q_blk.source_frame_id:
                        has_later_section_board.add(q_idx)
                        break

            for b_idx, blk in enumerate(notes.blocks):
                if blk.is_manually_added:
                    continue
                if blk.source_frame_id in seen_snapshot_frames:
                    continue
                if (
                    b_idx in has_later_section_board
                    and blk.manual_correction_status != "corrected"
                ):
                    continue
                if (
                    blk.block_type in {
                        NoteBlockTypeEnum.QUESTION,
                        NoteBlockTypeEnum.HEADING,
                        NoteBlockTypeEnum.HANDWRITTEN_CALCULATION,
                        NoteBlockTypeEnum.BOARD_SNAPSHOT,
                        NoteBlockTypeEnum.DIAGRAM,
                        NoteBlockTypeEnum.GRAPH,
                        NoteBlockTypeEnum.UNRESOLVED_CONTENT,
                    }
                    or blk.erasure_preserved
                    or blk.manual_correction_status == "corrected"
                    or blk.image_url is not None
                ):
                    seen_snapshot_frames.add(blk.source_frame_id)
                    snapshot_blocks.append(blk)

            if not snapshot_blocks:
                snapshot_blocks = notes.blocks[: min(30, len(notes.blocks))]

            prev_snap_bytes: bytes | None = None
            snap_out_num = 0
            for blk in snapshot_blocks:
                resolved = self._resolve_block_image_bytes(
                    notes.video_id, ext_run, ocr_run, blk, prefer_board_snapshot=True
                )
                if not resolved:
                    continue
                img_bytes, iw, ih, _ = resolved
                if self._is_duplicate_visual_bytes(prev_snap_bytes, img_bytes):
                    continue
                prev_snap_bytes = img_bytes
                exported_images.append(img_bytes)
                snap_out_num += 1
                if re.search(r"[\u0900-\u097F]", blk.text_content):
                    hindi_detected = True

                cap = f"Board Snapshot {snap_out_num}"
                corr_txt = ""

                # Fit 2 full-width 16:9 boards per A4 page cleanly
                self._render_image_fitted(
                    pdf,
                    img_bytes,
                    iw,
                    ih,
                    caption=cap,
                    max_width_mm=printable_w,
                    max_height_mm=106.0,
                )
                if corr_txt:
                    pdf.set_font("BVBody", "", 9.5)
                    pdf.set_text_color(30, 41, 59)
                    est_h = self._estimate_text_height_mm(pdf, corr_txt, printable_w - 4, 4.8)
                    if pdf.get_y() + est_h + 3 > pdf.page_break_trigger:
                        pdf.add_page()
                    self._render_wrapped_text(pdf, printable_w - 4, 4.8, corr_txt, x_mm=pdf.l_margin + 2)
                    pdf.ln(2.5)
                else:
                    pdf.ln(2.0)
        else:
            # --- Mode 1 (Board Exact) and Mode 3 (Hybrid) ---
            rendered_image_frames: set[str] = set()
            n_blocks = len(notes.blocks)
            prev_hyb_bytes: bytes | None = None
            shown_sol_banner_for_q = False
            pending_marked_answer: str | None = None
            question_sol_step = 0

            def _flush_marked_answer() -> None:
                nonlocal pending_marked_answer
                if not pending_marked_answer:
                    return
                ans_line = f"Final Answer (Marked on Board): {pending_marked_answer}"
                if pdf.get_y() + 9 > pdf.page_break_trigger:
                    pdf.add_page()
                pdf.set_fill_color(236, 253, 245)
                pdf.set_draw_color(167, 243, 208)
                pdf.rect(pdf.l_margin + 2.0, pdf.get_y(), printable_w - 4.0, 6.2, style="FD")
                pdf.set_font("BVBody", "B", 9.4)
                pdf.set_text_color(6, 95, 70)
                pdf.set_xy(pdf.l_margin + 4.5, pdf.get_y() + 0.9)
                self._apply_shaping_for_text(pdf, ans_line)
                if contains_devanagari(ans_line):
                    hex_a = "FEFF" + ans_line.encode("utf-16-be").hex().upper()
                    pdf._out(f"/Span <</ActualText <{hex_a}>>> BDC")
                    pdf.cell(0, 4.6, ans_line, new_x="LMARGIN", new_y="NEXT")
                    pdf._out("EMC")
                else:
                    pdf.cell(0, 4.6, ans_line, new_x="LMARGIN", new_y="NEXT")
                pdf.ln(2.5)
                pending_marked_answer = None

            for idx, blk in enumerate(notes.blocks):
                txt = self._sanitize_text_for_pdf(blk.text_content)
                if re.search(r"[\u0900-\u097F]", txt):
                    hindi_detected = True

                is_question = blk.block_type == NoteBlockTypeEnum.QUESTION
                is_heading = blk.block_type in {
                    NoteBlockTypeEnum.HEADING,
                    NoteBlockTypeEnum.DEFINITION,
                    NoteBlockTypeEnum.EXAMPLE,
                }
                is_mcq = blk.block_type == NoteBlockTypeEnum.MCQ_OPTIONS
                is_math = blk.block_type in {
                    NoteBlockTypeEnum.MATHEMATICAL_EQUATION,
                    NoteBlockTypeEnum.HANDWRITTEN_CALCULATION,
                    NoteBlockTypeEnum.FORMULA,
                    NoteBlockTypeEnum.SOLUTION,
                }
                is_unresolved = blk.content_provenance == ContentProvenanceEnum.UNRESOLVED_CONTENT or blk.block_type == NoteBlockTypeEnum.UNRESOLVED_CONTENT

                if is_question or is_heading:
                    _flush_marked_answer()
                    shown_sol_banner_for_q = False
                    question_sol_step = 0
                    prev_hyb_bytes = None

                if is_mcq and blk.mcq_metadata and blk.mcq_metadata.visible_marked_answer:
                    ans_val = str(blk.mcq_metadata.visible_marked_answer).strip()
                    matching_opt = next(
                        (ln.strip() for ln in txt.splitlines() if ln.strip().lower().startswith(ans_val.lower())),
                        ans_val,
                    )
                    pending_marked_answer = matching_opt

                should_render_image = False
                if output_mode == OutputModeEnum.HYBRID:
                    should_render_image = bool(
                        (blk.image_url or blk.fallback_image_url)
                        and blk.source_frame_id not in rendered_image_frames
                        and (
                            blk.content_provenance in {ContentProvenanceEnum.BOARD_IMAGE_FALLBACK, ContentProvenanceEnum.UNRESOLVED_CONTENT}
                            or blk.image_ref_type in {"equation_crop", "original_frame"}
                            or blk.block_type in {NoteBlockTypeEnum.DIAGRAM, NoteBlockTypeEnum.GRAPH, NoteBlockTypeEnum.BOARD_SNAPSHOT, NoteBlockTypeEnum.HANDWRITTEN_CALCULATION, NoteBlockTypeEnum.SOLUTION}
                            or not txt
                        )
                    )
                elif output_mode == OutputModeEnum.BOARD_EXACT:
                    should_render_image = bool(
                        (blk.image_url or blk.fallback_image_url)
                        and blk.source_frame_id not in rendered_image_frames
                        and (
                            not txt
                            or blk.content_provenance in {ContentProvenanceEnum.BOARD_IMAGE_FALLBACK, ContentProvenanceEnum.UNRESOLVED_CONTENT}
                            or blk.block_type in {NoteBlockTypeEnum.DIAGRAM, NoteBlockTypeEnum.GRAPH, NoteBlockTypeEnum.BOARD_SNAPSHOT}
                        )
                    )

                img_payload = None
                if should_render_image:
                    img_payload = self._resolve_block_image_bytes(
                        notes.video_id, ext_run, ocr_run, blk, prefer_board_snapshot=False
                    )
                    if img_payload and self._is_duplicate_visual_bytes(prev_hyb_bytes, img_payload[0]):
                        img_payload = None

                fallback_notice = ""
                if not txt and is_unresolved:
                    fallback_notice = "Board text could not be recognized reliably; refer to the original board image below."
                elif not txt and img_payload and output_mode == OutputModeEnum.BOARD_EXACT:
                    fallback_notice = "Board content preserved directly from the lecture board."

                if not txt and not img_payload and not fallback_notice:
                    continue

                # Estimate whole block height (+ lookahead to MCQ options if this is a Question)
                font_size = 11.2 if is_question or is_heading else 10.2
                line_h = 5.6 if is_question or is_heading else 5.0
                pdf.set_font("BVBody", "B" if (is_question or is_heading) else "", font_size)
                text_h = self._estimate_text_height_mm(pdf, txt, printable_w - 4, line_h) if txt else 0.0
                notice_h = 5.0 if fallback_notice else 0.0

                img_est_h = 0.0
                if img_payload:
                    _, iw, ih, _ = img_payload
                    aspect = ih / max(1, iw)
                    tw = min(printable_w - 4, 56.0 / max(aspect, 0.08))
                    img_est_h = min(56.0, tw * aspect) + 8.0

                lookahead_h = 0.0
                if is_question and idx + 1 < n_blocks:
                    nxt = notes.blocks[idx + 1]
                    if nxt.block_type == NoteBlockTypeEnum.MCQ_OPTIONS:
                        next_txt = self._sanitize_text_for_pdf(nxt.text_content)
                        if next_txt:
                            pdf.set_font("BVBody", "", 10.0)
                            lookahead_h += self._estimate_text_height_mm(pdf, next_txt, printable_w - 10, 4.9) + 5.0
                        if idx + 2 < n_blocks and not img_payload:
                            nxt2 = notes.blocks[idx + 2]
                            if nxt2.block_type in {
                                NoteBlockTypeEnum.HANDWRITTEN_CALCULATION,
                                NoteBlockTypeEnum.BOARD_SNAPSHOT,
                                NoteBlockTypeEnum.MATHEMATICAL_EQUATION,
                                NoteBlockTypeEnum.SOLUTION,
                                NoteBlockTypeEnum.DIAGRAM,
                            } and (nxt2.image_url or nxt2.fallback_image_url):
                                nxt_img2 = self._resolve_block_image_bytes(
                                    notes.video_id, ext_run, ocr_run, nxt2, prefer_board_snapshot=False
                                )
                                if nxt_img2:
                                    _, niw2, nih2, _ = nxt_img2
                                    nasp2 = nih2 / max(1, niw2)
                                    ntw2 = min(printable_w - 2.0, 56.0 / max(nasp2, 0.08))
                                    nxt_notice_pad = 5.5 if (output_mode == OutputModeEnum.BOARD_EXACT and not (nxt2.text_content or "").strip()) else 0.0
                                    lookahead_h += min(56.0, ntw2 * nasp2) + 12.0 + nxt_notice_pad
                    elif nxt.block_type in {
                        NoteBlockTypeEnum.HANDWRITTEN_CALCULATION,
                        NoteBlockTypeEnum.BOARD_SNAPSHOT,
                        NoteBlockTypeEnum.MATHEMATICAL_EQUATION,
                        NoteBlockTypeEnum.SOLUTION,
                        NoteBlockTypeEnum.DIAGRAM,
                    } and (nxt.image_url or nxt.fallback_image_url) and not img_payload:
                        nxt_img = self._resolve_block_image_bytes(
                            notes.video_id, ext_run, ocr_run, nxt, prefer_board_snapshot=False
                        )
                        if nxt_img:
                            _, niw, nih, _ = nxt_img
                            nasp = nih / max(1, niw)
                            ntw = min(printable_w - 2.0, 56.0 / max(nasp, 0.08))
                            nxt_notice_pad = 5.5 if (output_mode == OutputModeEnum.BOARD_EXACT and not (nxt.text_content or "").strip()) else 0.0
                            lookahead_h += min(56.0, ntw * nasp) + 12.0 + nxt_notice_pad

                header_h = 6.5 if (is_question or is_heading or fallback_notice) else 0.0
                pair_pad = 14.0 if lookahead_h > 0 else 7.0
                total_block_h = header_h + text_h + notice_h + img_est_h + lookahead_h + pair_pad
                if total_block_h < 225 and pdf.get_y() + total_block_h > pdf.page_break_trigger:
                    pdf.add_page()
                elif pdf.get_y() + 24 > pdf.page_break_trigger:
                    pdf.add_page()

                # Clean student heading strip for Questions / Teacher's Board Solution
                if is_question:
                    if idx > 0:
                        pdf.ln(1.5)
                    q_num_m = re.match(r"^(?:Q(?:uestion)?\.?\s*)?(\d+)\s*[.)]", txt, re.IGNORECASE)
                    q_badge = f"Question {q_num_m.group(1)}" if q_num_m else "Question"
                    pdf.set_draw_color(203, 213, 225)
                    pdf.set_fill_color(241, 245, 249)
                    pdf.rect(pdf.l_margin, pdf.get_y(), printable_w, 5.8, style="F")
                    pdf.set_font("BVBody", "B", 8.8)
                    pdf.set_text_color(30, 41, 59)
                    pdf.set_xy(pdf.l_margin + 2.5, pdf.get_y() + 0.7)
                    pdf.cell(0, 4.4, q_badge, new_x="LMARGIN", new_y="NEXT")
                    pdf.ln(1.2)
                elif is_heading:
                    pdf.set_font("BVBody", "B", 11.5)
                    pdf.set_text_color(30, 41, 59)

                if (is_math or (img_payload and blk.block_type in {NoteBlockTypeEnum.HANDWRITTEN_CALCULATION, NoteBlockTypeEnum.SOLUTION})) and not shown_sol_banner_for_q:
                    shown_sol_banner_for_q = True
                    pdf.set_font("BVBody", "B", 9.0)
                    pdf.set_text_color(30, 64, 175)
                    pdf.set_x(pdf.l_margin + 2.0)
                    pdf.cell(0, 4.8, "Teacher's Board Solution", new_x="LMARGIN", new_y="NEXT")
                    pdf.ln(0.6)

                # Block Body Text
                if txt:
                    if is_question or is_heading:
                        pdf.set_font("BVBody", "B", 11.0)
                        pdf.set_text_color(15, 23, 42)
                    elif is_math:
                        pdf.set_font("BVBody", "", 10.2)
                        pdf.set_text_color(30, 58, 138)
                    elif is_mcq:
                        pdf.set_font("BVBody", "", 10.0)
                        pdf.set_text_color(30, 41, 59)
                    else:
                        pdf.set_font("BVBody", "", 10.0)
                        pdf.set_text_color(30, 41, 59)

                    indent = 6.0 if is_mcq else 2.0
                    self._render_wrapped_text(
                        pdf,
                        printable_w - indent - 2.0,
                        line_h,
                        txt,
                        x_mm=pdf.l_margin + indent,
                    )
                    pdf.ln(1.2)

                if fallback_notice:
                    pdf.set_font("BVBody", "", 8.5)
                    pdf.set_text_color(100, 116, 139)
                    self._render_wrapped_text(
                        pdf,
                        printable_w - 4.0,
                        4.4,
                        fallback_notice,
                        x_mm=pdf.l_margin + 2.0,
                    )
                    pdf.ln(0.8)

                if img_payload:
                    img_bytes, iw, ih, cap_label = img_payload
                    prev_hyb_bytes = img_bytes
                    exported_images.append(img_bytes)
                    rendered_image_frames.add(blk.source_frame_id)
                    if is_math:
                        question_sol_step += 1
                        cap = "Board solution" if question_sol_step == 1 else f"Board solution · Step {question_sol_step}"
                    else:
                        cap = "Board Snapshot" if cap_label == "Board Snapshot" else None
                    self._render_image_fitted(
                        pdf,
                        img_bytes,
                        iw,
                        ih,
                        caption=cap,
                        max_width_mm=printable_w - 2.0,
                        max_height_mm=56.0,
                    )

                pdf.ln(1.5)

            _flush_marked_answer()

        out_path = self.notes_storage.pdf_file_path(
            video_id, job_id, output_mode.value, create=True
        )
        tmp_out = out_path.with_name(f"{out_path.name}.{uuid4().hex[:8]}.tmp")
        pdf.output(str(tmp_out))
        self._patch_pdf_tounicode_empty_cids(tmp_out)
        os.replace(tmp_out, out_path)

        page_count = self.notes_storage.validate_pdf_integrity(out_path)
        quality_ok, quality_warnings = self._validate_pdf_quality(
            out_path, notes, output_mode, exported_images
        )
        size_bytes = out_path.stat().st_size
        duration = round(time.monotonic() - started, 3)

        final_status = (
            NotesJobStageEnum.REVIEW_REQUIRED
            if (notes.review_required_blocks > 0 or not quality_ok)
            else NotesJobStageEnum.COMPLETED
        )
        api_prefix = self.settings.api_v1_prefix
        item = PDFHistoryItemSchema(
            pdf_job_id=job_id,
            video_id=video_id,
            project_id=project_id,
            output_mode=output_mode,
            source_content_version=notes.summary.source_content_version,
            reconstruction_version=notes.summary.reconstruction_version,
            page_count=page_count,
            file_size_bytes=size_bytes,
            total_blocks=notes.total_blocks,
            review_required_blocks=notes.review_required_blocks,
            manual_correction_blocks=notes.summary.manual_correction_blocks,
            math_equation_blocks=notes.summary.math_equation_blocks,
            hindi_text_detected=hindi_detected,
            pdf_engine="fpdf2+uharfbuzz",
            status=final_status,
            is_outdated=False,
            stale_reason=None,
            created_at=datetime.now(timezone.utc),
            generation_duration_seconds=duration,
            preview_url=f"{api_prefix}/notes/{video_id}/pdf/preview?pdf_id={job_id}",
            download_url=f"{api_prefix}/notes/{video_id}/pdf/download?pdf_id={job_id}",
            quality_gate_passed=quality_ok,
            quality_warnings=quality_warnings,
        )
        self.notes_storage.append_pdf_history(item)
        return item
