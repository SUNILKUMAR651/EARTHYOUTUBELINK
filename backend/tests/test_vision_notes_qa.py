import sys
from pathlib import Path

from pypdf import PdfReader

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.config import Settings
from app.schemas.video_schema import OutputModeEnum
from app.services.notes_storage_service import NotesStorageService
from app.services.pdf_generation_service import PDFGenerationService
from app.services.vision_notes_service import VisionNotesService


def _make_settings(tmp_path: Path) -> Settings:
    return Settings(
        upload_dir=str(tmp_path / "uploads"),
        output_dir=str(tmp_path / "outputs"),
        prepared_dir=str(tmp_path / "outputs" / "prepared"),
        frame_storage_path=str(tmp_path / "frames"),
        ocr_storage_path=str(tmp_path / "ocr"),
        notes_storage_path=str(tmp_path / "outputs" / "notes"),
        fonts_cache_path=str(tmp_path / "assets" / "fonts"),
        notes_min_free_disk_mb=1,
    )


def test_vision_json_cleaning_merging_and_text_only_qa_pdf(tmp_path: Path) -> None:
    settings = _make_settings(tmp_path)
    raw = VisionNotesService._extract_json_object(
        '```json\n{"slide_type":"question","question_number":1,"question_hindi":"सुमन की एक महीने की आय...","options":["(a) 20%"]}\n```'
    )
    assert raw["slide_type"] == "question"

    preview_item = VisionNotesService._clean_item(
        {
            "slide_type": "question",
            "question_number": 1,
            "question_hindi": "सुमन की एक महीने की आय, मीरा की आय का पांच-सातवां (Five-sevenths) हिस्सा है।",
            "question_english": "Suman's earnings in a month are five-sevenths of Meera's.",
            "options": ["(a) 20%", "(b) 37.5%", "(c) 35.5%", "(d) 25%"],
            "marked_answer": "",
            "teacher_solution_steps": [],
            "exam_tag": "RRB JE 20/02/2026 (Shift-02)",
        }
    )
    preview_item.update({"source_frame_id": "f_01", "image_url": "/x/1", "timestamp_seconds": 20.0, "formatted_timestamp": "00:20.000"})

    solved_item = VisionNotesService._clean_item(
        {
            "slide_type": "question",
            "question_number": 1,
            "question_hindi": "सुमन की एक महीने की आय, मीरा की आय का पांच-सातवां (Five-sevenths) हिस्सा है। अगले महीने, मीरा की आय, सुमन की पिछले महीने की आय का पांच-आठवां हिस्सा हो जाती है। मीरा की वर्तमान आय, सुमन की वर्तमान आय से कितने प्रतिशत कम है?",
            "question_english": "Suman's earnings in a month are five-sevenths of Meera's. In the next month, Meera's earnings become five-eighths of Suman's previous month earnings. By what percent are Meera's current earnings less than Suman's current earnings?",
            "options": ["(a) 20%", "(b) 37.5%", "(c) 35.5%", "(d) 25%"],
            "marked_answer": "(b) 37.5%",
            "teacher_solution_steps": [
                {"step": "Meera = 56", "formula": "LCM of 7 & 8 = 56"},
                {"step": "Suman = 56 × 5/7 = 40", "formula": "5/7 of Meera"},
                {"step": "Meera' = 40 × 5/8 = 25", "formula": "5/8 of Suman"},
                {"step": "% less = (15 / 40) × 100% = 37.5%", "formula": "% = Diff / Base × 100%"},
            ],
            "formulas_used": ["% less = (Difference / Base) × 100%"],
            "board_analysis": ["Always assume base as LCM of denominators (7 & 8 → 56) to avoid fractions."],
            "exam_tag": "RRB JE 20/02/2026 (Shift-02)",
        }
    )
    solved_item.update({"source_frame_id": "f_02", "image_url": "/x/2", "timestamp_seconds": 150.0, "formatted_timestamp": "02:30.000"})

    merged = VisionNotesService._merge_question_entries(preview_item, solved_item)
    assert len(merged["teacher_solution_steps"]) == 4
    assert merged["marked_answer"] == "(b) 37.5%"

    title_item = VisionNotesService._clean_item(
        {"slide_type": "title", "concept_heading": "प्रतिशतता · PERCENTAGE"}
    )
    notes_item = VisionNotesService._clean_item(
        {
            "slide_type": "notes",
            "concept_heading": "Important Ratio & Percentage Rules (Board Notes)",
            "concept_lines": [
                "• Successive percentage change reduces base step-by-step.",
                "• Marked Price vs Cost Price links profit% and discount% directly.",
            ],
            "formulas_used": ["MP / CP = (100 + P%) / (100 - D%)"],
            "board_analysis": ["Shortcut saves 40 seconds in exam calculations."],
        }
    )
    q2_item = VisionNotesService._clean_item(
        {
            "slide_type": "question",
            "question_number": 2,
            "question_hindi": "दो उम्मीदवारों के बीच एक चुनाव में, 86% पंजीकृत मतदाताओं ने मतदान किया और 6% मत अवैध पाए गए।",
            "question_english": "In an election between two candidates, 86% of the registered voters cast their votes and 6% of the votes polled were found invalid.",
            "options": ["(a) 1562400", "(b) 1562500", "(c) 1562800", "(d) 1562200"],
            "marked_answer": "(b) 1562500",
            "teacher_solution_steps": [
                {"step": "(x × 86/100 × 94/100) × 16/100 = 202100", "formula": "Valid = Polled × 94%; Diff = 58% - 42%"},
                {"step": "x = 1562500", "formula": "Registered Voters"},
            ],
            "exam_tag": "RRB JE 19/02/2026 (Shift-02)",
        }
    )

    doc = VisionNotesService.entries_to_reconstructed_notes(
        entries=[title_item, notes_item, merged, q2_item],
        video_id="aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa",
        project_id="proj-vision-test",
        project_title="RRB NTPC 2026 Maths Sample",
        subject="Mathematics",
        source_type="file",
        source_attribution="sample_lecture.mp4",
        extraction_run_id="ext_v",
        ocr_run_id="ocr_v",
        source_content_version="ver_v1",
        total_input_frames=10,
    )
    item = PDFGenerationService(settings).generate_pdf(doc, output_mode=OutputModeEnum.BOARD_EXACT)
    pdf_path = NotesStorageService(settings).pdf_file_path(doc.video_id, item.pdf_job_id, OutputModeEnum.BOARD_EXACT.value, create=False)
    assert pdf_path.is_file()
    assert item.hindi_text_detected is True
    assert item.quality_gate_passed is True
    assert item.page_count in (1, 2)

    reader = PdfReader(str(pdf_path))
    # Board Exact Vision Q&A PDF must be pure text (zero embedded board images!)
    for page in reader.pages:
        assert len(page.images) == 0
    full_text = "\n".join(p.extract_text() or "" for p in reader.pages)
    assert "Question 1" in full_text
    assert "Question 2" in full_text
    assert "Suman's earnings in a month" in full_text
    assert "Meera = 56" in full_text
    assert "Final Answer: (b) 37.5%" in full_text
    assert "Solution (Teacher's Board Steps)" in full_text
    assert "(Formula / Rule Used)" in full_text
    assert "(LCM of 7 & 8 = 56)" in full_text
    assert "(% = Diff / Base × 100%)" in full_text
    assert "MP / CP = (100 + P%) / (100 - D%)" in full_text
    assert "1562500" in full_text
