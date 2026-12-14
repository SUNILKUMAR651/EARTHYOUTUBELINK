import re
from datetime import datetime, timezone
from uuid import uuid4

from fastapi import HTTPException, status

from app.config import Settings
from app.schemas.notes_schema import (
    BoardStateChangeTypeEnum,
    ContentProvenanceEnum,
    CoverageAssociateFrameRequest,
    FrameEvidenceResponse,
    MCQValidationMetadataSchema,
    NoteBlockTypeEnum,
    NotesBlockCreateRequest,
    NotesBlockReorderRequest,
    NotesBlockUpdateRequest,
    NotesBulkVerifyRequest,
    NotesEditorMutationResponse,
    NotesEditorWorkspaceResponse,
    NotesTitleUpdateRequest,
    ReconstructedBoardBlockSchema,
    ReconstructedNotesResponse,
    ReviewProgressSummarySchema,
    ReviewVerificationStatusEnum,
)
from app.services.frame_storage_service import FrameStorageService
from app.services.notes_job_service import NotesJobService
from app.services.notes_storage_service import NotesStorageService, SAFE_ID_PATTERN
from app.services.ocr_storage_service import OCRStorageService
from app.utils.file_utils import validate_video_id

_OPT_LINE_RE = re.compile(r"^\s*(?:\(([a-hA-H1-8])\)|([a-hA-H])[\.\)])\s*(.*)$")
_MARKED_ANS_RE = re.compile(r"(?:Ans(?:wer)?|Correct\s*(?:Option|Ans(?:wer)?))\s*[:=\-]\s*\(?([a-hA-H1-8])\)?", re.IGNORECASE)
_QUESTION_NUM_RE = re.compile(r"^(?:Q\.?\s*|Question\s*|प्रश्न\s*)?(\d{1,3})[\.\):]?\s", re.IGNORECASE)


def derive_verification_status(blk: ReconstructedBoardBlockSchema) -> ReviewVerificationStatusEnum:
    """Resolve explicit or fallback review verification status without auto-verifying uncertain blocks."""
    if blk.verification_status is not None:
        return blk.verification_status
    if blk.manual_correction_status == "corrected":
        return ReviewVerificationStatusEnum.MANUALLY_CORRECTED
    if blk.review_status in {"review_required", "unresolved"} or blk.ocr_confidence < 50.0:
        return ReviewVerificationStatusEnum.LOW_CONFIDENCE
    return ReviewVerificationStatusEnum.PENDING_REVIEW


def sync_legacy_review_status(blk: ReconstructedBoardBlockSchema) -> None:
    """Keep legacy review_status aligned with Phase 8 verification_status."""
    ver = derive_verification_status(blk)
    blk.verification_status = ver
    if ver in {ReviewVerificationStatusEnum.VERIFIED, ReviewVerificationStatusEnum.MANUALLY_CORRECTED}:
        blk.review_status = "approved"
    elif ver == ReviewVerificationStatusEnum.LOW_CONFIDENCE:
        if blk.block_type == NoteBlockTypeEnum.UNRESOLVED_CONTENT:
            blk.review_status = "unresolved"
        else:
            blk.review_status = "review_required"
    else:
        blk.review_status = "review_required"


def compute_review_progress(blocks: list[ReconstructedBoardBlockSchema]) -> ReviewProgressSummarySchema:
    verified = 0
    pending = 0
    corrected = 0
    low_conf = 0
    manual_added = 0
    for blk in blocks:
        ver = derive_verification_status(blk)
        if blk.is_manually_added:
            manual_added += 1
        if ver == ReviewVerificationStatusEnum.VERIFIED:
            verified += 1
        elif ver == ReviewVerificationStatusEnum.MANUALLY_CORRECTED:
            corrected += 1
        elif ver == ReviewVerificationStatusEnum.LOW_CONFIDENCE:
            low_conf += 1
        else:
            pending += 1
    return ReviewProgressSummarySchema(
        total_blocks=len(blocks),
        verified_count=verified,
        pending_review_count=pending,
        manually_corrected_count=corrected,
        low_confidence_count=low_conf,
        manually_added_count=manual_added,
    )


def analyze_mcq_block(
    blk: ReconstructedBoardBlockSchema,
    preceding_question: ReconstructedBoardBlockSchema | None = None,
) -> MCQValidationMetadataSchema:
    """Inspect visible MCQ options dynamically without assuming a fixed 4-option template."""
    options: list[dict[str, str]] = []
    seen_labels: list[str] = []
    for raw_line in (blk.text_content or "").splitlines():
        line = raw_line.strip()
        if not line:
            continue
        m = _OPT_LINE_RE.match(line)
        if m:
            lbl = (m.group(1) or m.group(2) or "").lower()
            opt_txt = (m.group(3) or "").strip()
            options.append({"label": lbl, "text": opt_txt})
            if lbl not in seen_labels:
                seen_labels.append(lbl)

    missing_labels: list[str] = []
    letter_labels = [lbl for lbl in seen_labels if len(lbl) == 1 and "a" <= lbl <= "h"]
    if letter_labels:
        max_ord = ord(max(letter_labels))
        # Check continuous sequence from 'a' up to highest observed option label
        for code in range(ord("a"), max_ord + 1):
            ch = chr(code)
            if ch not in letter_labels:
                missing_labels.append(ch)
        if len(letter_labels) == 1:
            missing_labels.append("b")

    q_num = None
    if preceding_question:
        qm = _QUESTION_NUM_RE.match((preceding_question.text_content or "").strip())
        if qm:
            q_num = qm.group(1)

    marked = blk.mcq_metadata.visible_marked_answer if blk.mcq_metadata else None
    if not marked:
        mm = _MARKED_ANS_RE.search(blk.text_content or "")
        if mm:
            marked = mm.group(1).lower()

    incomplete = len(missing_labels) > 0 or (len(options) < 2)
    warning = None
    if missing_labels:
        miss_fmt = ", ".join(f"({m})" for m in missing_labels)
        warning = f"Incomplete MCQ option sequence: missing {miss_fmt}. Verify against source board."
    elif len(options) == 1:
        warning = "Only one MCQ option extracted. Verify remaining options against source board."

    return MCQValidationMetadataSchema(
        question_number=q_num,
        options=options,
        visible_marked_answer=marked,
        incomplete_sequence=incomplete,
        missing_labels=missing_labels,
        warning=warning,
    )


class NotesEditorService:
    """
    Phase 8 Notes Editor, Source Verification, Review Status, and Coverage Promotion service.
    Atomically persists edits to notes_edits.json + reconstruction.json + projects_store.json
    without altering original video files, frames, or manual OCR corrections.
    """

    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self.notes_storage = NotesStorageService(settings)
        self.frame_storage = FrameStorageService(settings)
        self.ocr_storage = OCRStorageService(settings)
        self.job_service = NotesJobService(settings)

    def _validate_block_id(self, block_id: str) -> str:
        clean = (block_id or "").strip()
        if not SAFE_ID_PATTERN.match(clean):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Invalid block_id format: '{block_id}'.",
            )
        return clean

    def _normalize_doc(self, doc: ReconstructedNotesResponse) -> ReconstructedNotesResponse:
        """Ensure Phase 8 verification_status, mcq_metadata, and summary counters are populated."""
        last_question: ReconstructedBoardBlockSchema | None = None
        for idx, blk in enumerate(doc.blocks, start=1):
            blk.sequence_number = idx
            if blk.original_block_type is None:
                blk.original_block_type = blk.block_type
            blk.verification_status = derive_verification_status(blk)
            if blk.block_type == NoteBlockTypeEnum.QUESTION:
                last_question = blk
            elif blk.block_type == NoteBlockTypeEnum.MCQ_OPTIONS:
                blk.mcq_metadata = analyze_mcq_block(blk, last_question)

        doc.total_blocks = len(doc.blocks)
        doc.review_required_blocks = sum(1 for b in doc.blocks if b.review_status != "approved")
        if doc.blocks:
            doc.summary.average_confidence = round(
                sum(b.ocr_confidence for b in doc.blocks) / len(doc.blocks), 2
            )
        doc.summary.total_blocks = doc.total_blocks
        doc.summary.review_required_blocks = doc.review_required_blocks
        return doc

    def _load_or_require(self, video_id: str) -> tuple[str, ReconstructedNotesResponse]:
        safe_vid = validate_video_id(video_id)
        doc = self.notes_storage.load_reconstruction(safe_vid)
        if not doc:
            self.job_service._validate_prerequisites(safe_vid)
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Reconstructed notes not yet generated for this video. Run Generate Notes first.",
            )
        self._normalize_doc(doc)
        return safe_vid, doc

    def _save_and_sync(
        self,
        safe_vid: str,
        doc: ReconstructedNotesResponse,
        edits: dict,
        message: str,
        target_block: ReconstructedBoardBlockSchema | None = None,
    ) -> NotesEditorMutationResponse:
        edits["updated_at"] = datetime.now(timezone.utc).isoformat()
        edits["revision"] = int(edits.get("revision", 0)) + 1
        self.notes_storage.save_notes_edits(safe_vid, edits)

        live_ver = self.job_service._current_live_content_version(safe_vid) or doc.summary.source_content_version
        doc.summary.source_content_version = live_ver
        self._normalize_doc(doc)
        self.notes_storage.save_reconstruction(doc)

        if "title_override" in edits or "subject_override" in edits:
            self._sync_project_metadata(safe_vid, edits.get("title_override"), edits.get("subject_override"))

        self.job_service._sync_project_notes_fields(safe_vid)
        pdf_st = self.job_service.get_pdf_status(safe_vid)
        doc.is_outdated = False
        progress = compute_review_progress(doc.blocks)
        return NotesEditorMutationResponse(
            video_id=safe_vid,
            block=target_block,
            notes=doc,
            review_progress=progress,
            pdf_outdated=pdf_st.is_outdated,
            message=message,
        )

    def _sync_project_metadata(
        self, video_id: str, title_override: str | None, subject_override: str | None
    ) -> None:
        store_file = self.settings.output_path / "projects_store.json"
        if not store_file.is_file():
            return
        try:
            import json
            raw = json.loads(store_file.read_text(encoding="utf-8"))
            projects = raw.get("projects", [])
            changed = False
            for proj in projects:
                if proj.get("backendVideoId") != video_id:
                    continue
                if title_override is not None:
                    proj["title"] = title_override
                    changed = True
                if subject_override is not None:
                    proj["subject"] = subject_override
                    changed = True
            if changed:
                self.notes_storage.atomic_write_json(store_file, {"projects": projects})
        except Exception:
            pass

    def get_workspace(self, video_id: str) -> NotesEditorWorkspaceResponse:
        safe_vid, doc = self._load_or_require(video_id)
        live_ver = self.job_service._current_live_content_version(safe_vid)
        doc.is_outdated = bool(live_ver and doc.summary.source_content_version != live_ver)
        pdf_st = self.job_service.get_pdf_status(safe_vid)
        return NotesEditorWorkspaceResponse(
            notes=doc,
            review_progress=compute_review_progress(doc.blocks),
            pdf_outdated=pdf_st.is_outdated,
        )

    def update_title(self, video_id: str, req: NotesTitleUpdateRequest) -> NotesEditorMutationResponse:
        safe_vid, doc = self._load_or_require(video_id)
        clean_title = req.project_title.strip()
        if not clean_title:
            raise HTTPException(status_code=400, detail="Lecture title cannot be empty.")

        edits = self.notes_storage.load_notes_edits(safe_vid)
        edits["title_override"] = clean_title
        doc.project_title = clean_title
        if req.subject is not None:
            clean_subj = req.subject.strip() or None
            edits["subject_override"] = clean_subj
            doc.subject = clean_subj

        return self._save_and_sync(safe_vid, doc, edits, "Lecture title saved. Existing PDFs marked outdated.")

    def update_block(
        self, video_id: str, block_id: str, req: NotesBlockUpdateRequest
    ) -> NotesEditorMutationResponse:
        safe_vid, doc = self._load_or_require(video_id)
        safe_bid = self._validate_block_id(block_id)

        blk = next((b for b in doc.blocks if b.block_id == safe_bid), None)
        if not blk:
            raise HTTPException(status_code=404, detail=f"Block '{safe_bid}' was not found.")

        if req.expected_version is not None and blk.version != req.expected_version:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=(
                    f"Block '{safe_bid}' has newer saved changes (version {blk.version} vs expected {req.expected_version}). "
                    "Reload before overwriting."
                ),
            )

        now = datetime.now(timezone.utc)
        edits = self.notes_storage.load_notes_edits(safe_vid)
        orig_map = edits.setdefault("original_texts", {})
        if safe_bid not in orig_map:
            orig_map[safe_bid] = {
                "text_content": blk.text_content,
                "block_type": blk.block_type.value,
                "content_provenance": blk.content_provenance.value,
                "manual_correction_status": blk.manual_correction_status,
                "ocr_confidence": blk.ocr_confidence,
            }
        if not blk.raw_text_snapshot and blk.text_content:
            blk.raw_text_snapshot = blk.text_content
        if blk.original_block_type is None:
            blk.original_block_type = blk.block_type

        text_changed = False
        if req.mcq_options is not None:
            formatted_lines = []
            for opt in req.mcq_options:
                lbl = str(opt.get("label", "")).strip().lower()
                val = str(opt.get("text", "")).strip()
                if lbl:
                    formatted_lines.append(f"({lbl}) {val}".rstrip())
            new_mcq_text = "\n".join(formatted_lines).strip()
            if new_mcq_text != blk.text_content:
                blk.text_content = new_mcq_text
                text_changed = True
            blk.block_type = NoteBlockTypeEnum.MCQ_OPTIONS

        if req.text_content is not None:
            cleaned = req.text_content.rstrip()
            if cleaned != blk.text_content:
                blk.text_content = cleaned
                text_changed = True

        if req.block_type is not None and req.block_type != blk.block_type:
            blk.block_type = req.block_type
            text_changed = True

        if req.correction_note is not None:
            blk.correction_note = req.correction_note.strip() or None

        if req.visible_marked_answer is not None:
            if blk.mcq_metadata is None:
                blk.mcq_metadata = analyze_mcq_block(blk)
            blk.mcq_metadata.visible_marked_answer = req.visible_marked_answer.strip() or None

        if req.verification_status is not None:
            blk.verification_status = req.verification_status
            if req.verification_status == ReviewVerificationStatusEnum.MANUALLY_CORRECTED or text_changed:
                blk.manual_correction_status = "corrected"
                blk.content_provenance = ContentProvenanceEnum.MANUAL_CORRECTION
        elif text_changed:
            blk.manual_correction_status = "corrected"
            blk.content_provenance = ContentProvenanceEnum.MANUAL_CORRECTION
            blk.verification_status = ReviewVerificationStatusEnum.MANUALLY_CORRECTED

        sync_legacy_review_status(blk)
        blk.version += 1
        blk.edited_at = now
        if blk.block_type == NoteBlockTypeEnum.MCQ_OPTIONS:
            prev_q = next((b for b in reversed(doc.blocks) if b.sequence_number < blk.sequence_number and b.block_type == NoteBlockTypeEnum.QUESTION), None)
            meta = analyze_mcq_block(blk, prev_q)
            if req.visible_marked_answer is not None:
                meta.visible_marked_answer = req.visible_marked_answer.strip() or None
            elif blk.mcq_metadata and blk.mcq_metadata.visible_marked_answer:
                meta.visible_marked_answer = blk.mcq_metadata.visible_marked_answer
            blk.mcq_metadata = meta

        overrides = edits.setdefault("block_overrides", {})
        overrides[safe_bid] = {
            "block_type": blk.block_type.value,
            "text_content": blk.text_content,
            "correction_note": blk.correction_note,
            "manual_correction_status": blk.manual_correction_status,
            "verification_status": blk.verification_status.value if blk.verification_status else None,
            "version": blk.version,
            "edited_at": now.isoformat(),
            "visible_marked_answer": blk.mcq_metadata.visible_marked_answer if blk.mcq_metadata else None,
        }

        return self._save_and_sync(
            safe_vid, doc, edits, f"Block {blk.sequence_number} saved cleanly.", target_block=blk
        )

    def restore_block(self, video_id: str, block_id: str) -> NotesEditorMutationResponse:
        safe_vid, doc = self._load_or_require(video_id)
        safe_bid = self._validate_block_id(block_id)

        blk = next((b for b in doc.blocks if b.block_id == safe_bid), None)
        if not blk:
            raise HTTPException(status_code=404, detail=f"Block '{safe_bid}' was not found.")
        if blk.is_manually_added:
            raise HTTPException(
                status_code=400,
                detail="Manually added blocks have no original OCR extraction to restore.",
            )

        edits = self.notes_storage.load_notes_edits(safe_vid)
        orig_entry = edits.get("original_texts", {}).get(safe_bid) or {}
        restored_text = (
            orig_entry.get("text_content")
            if orig_entry.get("text_content") is not None
            else blk.raw_text_snapshot
        )
        blk.text_content = restored_text or ""
        if orig_entry.get("block_type"):
            try:
                blk.block_type = NoteBlockTypeEnum(orig_entry["block_type"])
            except Exception:
                pass
        elif blk.original_block_type is not None:
            blk.block_type = blk.original_block_type
        blk.manual_correction_status = "unmodified"
        blk.correction_note = None
        blk.content_provenance = (
            ContentProvenanceEnum.UNRESOLVED_CONTENT
            if blk.block_type == NoteBlockTypeEnum.UNRESOLVED_CONTENT
            else (
                ContentProvenanceEnum.VALIDATED_OCR
                if blk.text_content
                else ContentProvenanceEnum.BOARD_IMAGE_FALLBACK
            )
        )
        blk.verification_status = (
            ReviewVerificationStatusEnum.LOW_CONFIDENCE
            if (blk.ocr_confidence < 50.0 or blk.block_type == NoteBlockTypeEnum.UNRESOLVED_CONTENT)
            else ReviewVerificationStatusEnum.PENDING_REVIEW
        )
        sync_legacy_review_status(blk)
        blk.version += 1
        blk.edited_at = datetime.now(timezone.utc)

        edits.setdefault("block_overrides", {}).pop(safe_bid, None)

        return self._save_and_sync(
            safe_vid, doc, edits, f"Restored original extracted text for block {blk.sequence_number}.", target_block=blk
        )

    def create_block(self, video_id: str, req: NotesBlockCreateRequest) -> NotesEditorMutationResponse:
        safe_vid, doc = self._load_or_require(video_id)
        clean_text = req.text_content.strip()
        if not clean_text:
            raise HTTPException(status_code=400, detail="Block content cannot be empty.")

        insert_idx = len(doc.blocks)
        ref_blk: ReconstructedBoardBlockSchema | None = None
        if req.insert_after_block_id:
            after_id = self._validate_block_id(req.insert_after_block_id)
            for idx, b in enumerate(doc.blocks):
                if b.block_id == after_id:
                    insert_idx = idx + 1
                    ref_blk = b
                    break
            if ref_blk is None:
                raise HTTPException(status_code=404, detail=f"Reference block '{after_id}' not found.")
        elif doc.blocks:
            ref_blk = doc.blocks[-1]

        frame_id = "manual_entry"
        ts_sec = ref_blk.timestamp_seconds if ref_blk else 0.0
        ts_fmt = ref_blk.formatted_timestamp if ref_blk else "00:00"
        img_url = None
        fallback_url = None
        if req.source_frame_id:
            frame_id = self.notes_storage.validate_id(req.source_frame_id, "frame_id")
            manifest_summary, manifest_frames = self.frame_storage.load_manifest(safe_vid)
            matched = next((f for f in manifest_frames if f.frame_id == frame_id), None)
            if not matched:
                raise HTTPException(status_code=404, detail=f"Source frame '{frame_id}' not found.")
            ts_sec = matched.timestamp_seconds
            ts_fmt = matched.formatted_timestamp
            img_url = matched.image_url
            fallback_url = img_url
        elif ref_blk and ref_blk.source_frame_id:
            frame_id = ref_blk.source_frame_id

        now = datetime.now(timezone.utc)
        new_id = f"man_{uuid4().hex[:10]}"
        new_blk = ReconstructedBoardBlockSchema(
            block_id=new_id,
            project_id=doc.project_id,
            video_id=safe_vid,
            source_type=doc.source_type,
            sequence_number=insert_idx + 1,
            block_type=req.block_type,
            state_change_type=BoardStateChangeTypeEnum.NEW_ADDITION,
            content_provenance=ContentProvenanceEnum.MANUAL_CORRECTION,
            source_frame_id=frame_id,
            related_frame_ids=[frame_id] if frame_id != "manual_entry" else [],
            timestamp_seconds=ts_sec,
            formatted_timestamp=ts_fmt,
            text_content=clean_text,
            raw_text_snapshot="",
            image_url=img_url,
            fallback_image_url=fallback_url,
            image_ref_type="original_frame" if img_url else None,
            ocr_confidence=100.0,
            manual_correction_status="corrected",
            correction_note=(req.correction_note or "Manually added in Notes Editor").strip(),
            review_status="approved",
            verification_status=req.verification_status,
            is_manually_added=True,
            version=1,
            edited_at=now,
            original_block_type=req.block_type,
            reconstruction_version="8.0",
        )
        sync_legacy_review_status(new_blk)
        doc.blocks.insert(insert_idx, new_blk)

        edits = self.notes_storage.load_notes_edits(safe_vid)
        edits.setdefault("added_blocks", []).append(new_blk.model_dump(mode="json"))
        edits["block_order"] = [b.block_id for b in doc.blocks]

        return self._save_and_sync(
            safe_vid, doc, edits, "Added manual notes block.", target_block=new_blk
        )

    def delete_block(self, video_id: str, block_id: str) -> NotesEditorMutationResponse:
        safe_vid, doc = self._load_or_require(video_id)
        safe_bid = self._validate_block_id(block_id)

        idx = next((i for i, b in enumerate(doc.blocks) if b.block_id == safe_bid), None)
        if idx is None:
            raise HTTPException(status_code=404, detail=f"Block '{safe_bid}' was not found.")
        removed = doc.blocks.pop(idx)

        edits = self.notes_storage.load_notes_edits(safe_vid)
        if removed.is_manually_added:
            edits["added_blocks"] = [
                a for a in edits.get("added_blocks", []) if a.get("block_id") != safe_bid
            ]
        else:
            deleted_ids = edits.setdefault("deleted_block_ids", [])
            if safe_bid not in deleted_ids:
                deleted_ids.append(safe_bid)
            edits.setdefault("deleted_blocks_backup", {})[safe_bid] = removed.model_dump(mode="json")
            edits["promoted_blocks"] = [
                p for p in edits.get("promoted_blocks", []) if p.get("block_id") != safe_bid
            ]
            edits["promoted_frames"] = [
                pf for pf in edits.get("promoted_frames", []) if pf.get("block_id") != safe_bid
            ]
        edits["block_order"] = [b.block_id for b in doc.blocks]

        return self._save_and_sync(
            safe_vid, doc, edits, f"Removed block '{safe_bid}' from reconstructed notes."
        )

    def reorder_blocks(
        self, video_id: str, req: NotesBlockReorderRequest
    ) -> NotesEditorMutationResponse:
        safe_vid, doc = self._load_or_require(video_id)
        cleaned_ids = [self._validate_block_id(bid) for bid in req.block_ids]
        existing_map = {b.block_id: b for b in doc.blocks}
        if len(cleaned_ids) != len(existing_map) or set(cleaned_ids) != set(existing_map.keys()):
            raise HTTPException(
                status_code=400,
                detail="Reorder payload must contain the exact set of current block IDs without duplicates.",
            )

        doc.blocks = [existing_map[bid] for bid in cleaned_ids]
        edits = self.notes_storage.load_notes_edits(safe_vid)
        edits["block_order"] = cleaned_ids

        return self._save_and_sync(safe_vid, doc, edits, "Reordered notes blocks cleanly.")

    def bulk_verify(
        self, video_id: str, req: NotesBulkVerifyRequest
    ) -> NotesEditorMutationResponse:
        safe_vid, doc = self._load_or_require(video_id)
        target_set = {self._validate_block_id(b) for b in req.block_ids} if req.block_ids else None
        now = datetime.now(timezone.utc)
        edits = self.notes_storage.load_notes_edits(safe_vid)
        overrides = edits.setdefault("block_overrides", {})

        verified_now = 0
        skipped_uncertain = 0
        for blk in doc.blocks:
            if target_set is not None and blk.block_id not in target_set:
                continue
            cur = derive_verification_status(blk)
            if req.include_pending_only and cur != ReviewVerificationStatusEnum.PENDING_REVIEW:
                continue
            # Safety rule: never auto-verify low-confidence or unresolved blocks unless explicitly confirmed
            if (cur == ReviewVerificationStatusEnum.LOW_CONFIDENCE or blk.block_type == NoteBlockTypeEnum.UNRESOLVED_CONTENT) and not req.allow_low_confidence:
                skipped_uncertain += 1
                continue
            if cur == ReviewVerificationStatusEnum.VERIFIED:
                continue
            blk.verification_status = ReviewVerificationStatusEnum.VERIFIED
            sync_legacy_review_status(blk)
            blk.version += 1
            blk.edited_at = now
            verified_now += 1
            overrides[blk.block_id] = {
                "block_type": blk.block_type.value,
                "text_content": blk.text_content,
                "correction_note": blk.correction_note,
                "manual_correction_status": blk.manual_correction_status,
                "verification_status": ReviewVerificationStatusEnum.VERIFIED.value,
                "version": blk.version,
                "edited_at": now.isoformat(),
            }

        msg = f"Verified {verified_now} block(s)."
        if skipped_uncertain:
            msg += f" Skipped {skipped_uncertain} low-confidence/unresolved block(s) requiring individual review."
        return self._save_and_sync(safe_vid, doc, edits, msg)

    def get_frame_evidence(self, video_id: str, frame_id: str) -> FrameEvidenceResponse:
        safe_vid = validate_video_id(video_id)
        safe_fid = self.notes_storage.validate_id(frame_id, "frame_id")
        _, manifest_frames = self.frame_storage.load_manifest(safe_vid)
        if not manifest_frames:
            raise HTTPException(status_code=404, detail="Frame manifest not found for this video.")

        idx_match = next((i for i, f in enumerate(manifest_frames) if f.frame_id == safe_fid), None)
        if idx_match is None:
            raise HTTPException(status_code=404, detail=f"Source frame '{safe_fid}' not found.")

        frame_meta = manifest_frames[idx_match]
        ocr_summary, ocr_results = self.ocr_storage.load_results(safe_vid)
        ocr_map = {r.frame_id: r for r in ocr_results}
        ocr_entry = ocr_map.get(safe_fid)

        clean_path = self.notes_storage.clean_board_path(safe_vid, safe_fid, create=False)
        clean_url = f"/api/v1/notes/{safe_vid}/frames/{safe_fid}/clean-image" if clean_path.is_file() else None

        prev_fid = manifest_frames[idx_match - 1].frame_id if idx_match > 0 else None
        next_fid = manifest_frames[idx_match + 1].frame_id if idx_match + 1 < len(manifest_frames) else None

        neighbors: list[dict] = []
        for offset in (-2, -1, 1, 2):
            ni = idx_match + offset
            if 0 <= ni < len(manifest_frames):
                nf = manifest_frames[ni]
                no = ocr_map.get(nf.frame_id)
                ntxt = ""
                nconf = 0.0
                if no:
                    ntxt = no.corrected_text or no.validated_text or no.raw_text or ""
                    nconf = float(no.ocr_confidence or 0.0)
                neighbors.append({
                    "frame_id": nf.frame_id,
                    "frame_index": nf.sequence_number,
                    "formatted_timestamp": nf.formatted_timestamp,
                    "image_url": nf.image_url,
                    "ocr_text": ntxt[:400],
                    "ocr_confidence": round(nconf, 1),
                })

        raw_txt = ocr_entry.raw_text if ocr_entry else ""
        cleaned_txt = ocr_entry.validated_text if ocr_entry else ""
        corrected_txt = (
            ocr_entry.corrected_text
            if ocr_entry and ocr_entry.has_manual_correction
            else None
        )
        conf = float(ocr_entry.ocr_confidence) if ocr_entry else 0.0

        return FrameEvidenceResponse(
            video_id=safe_vid,
            frame_id=safe_fid,
            frame_index=frame_meta.sequence_number,
            formatted_timestamp=frame_meta.formatted_timestamp,
            timestamp_seconds=frame_meta.timestamp_seconds,
            image_url=frame_meta.image_url,
            clean_board_url=clean_url,
            raw_ocr_text=raw_txt,
            cleaned_ocr_text=cleaned_txt,
            corrected_ocr_text=corrected_txt,
            ocr_confidence=round(conf, 2),
            prev_frame_id=prev_fid,
            next_frame_id=next_fid,
            neighbor_candidates=neighbors,
        )

    def associate_coverage_frame(
        self, video_id: str, req: CoverageAssociateFrameRequest
    ) -> NotesEditorMutationResponse:
        safe_vid, doc = self._load_or_require(video_id)
        safe_fid = self.notes_storage.validate_id(req.frame_id, "frame_id")
        ev = self.get_frame_evidence(safe_vid, safe_fid)

        target_blk: ReconstructedBoardBlockSchema | None = None
        edits = self.notes_storage.load_notes_edits(safe_vid)
        now = datetime.now(timezone.utc)

        if req.target_block_id and not req.create_new_block:
            safe_bid = self._validate_block_id(req.target_block_id)
            target_blk = next((b for b in doc.blocks if b.block_id == safe_bid), None)
            if not target_blk:
                raise HTTPException(status_code=404, detail=f"Target block '{safe_bid}' not found.")
            if safe_fid not in target_blk.related_frame_ids:
                target_blk.related_frame_ids.append(safe_fid)
            if not target_blk.image_url:
                target_blk.image_url = ev.clean_board_url or ev.image_url
            target_blk.fallback_image_url = target_blk.fallback_image_url or ev.image_url
            target_blk.version += 1
            target_blk.edited_at = now
        else:
            # Duplicate prevention: if this source frame is already included in doc.blocks as a promoted/visual block, return idempotently
            existing_blk = next(
                (
                    b
                    for b in doc.blocks
                    if b.source_frame_id == safe_fid
                    and (b.block_id.startswith("cov_") or b.block_type == req.block_type or b.image_url is not None)
                ),
                None,
            )
            if existing_blk is not None:
                return self._save_and_sync(
                    safe_vid,
                    doc,
                    edits,
                    f"Frame '{safe_fid}' is already included in chronological notes.",
                    target_block=existing_blk,
                )

            # Materialize clean PiP-free board image when clean_boards/{safe_fid}.jpg is not yet cached
            try:
                clean_p = self.notes_storage.clean_board_path(safe_vid, safe_fid, create=False)
                if not clean_p.is_file():
                    import cv2
                    from app.services.board_composite_service import BoardCompositeService

                    rdir = self.frame_storage.run_dir(safe_vid, doc.summary.extraction_run_id, create=False)
                    for ext in ("png", "jpg"):
                        cand_orig = (rdir / "originals" / f"{safe_fid}.{ext}").resolve()
                        if cand_orig.is_file():
                            raw_bgr = cv2.imread(str(cand_orig), cv2.IMREAD_COLOR)
                            if raw_bgr is not None and raw_bgr.size > 0:
                                clean_bgr = BoardCompositeService(self.settings.tesseract_path).sanitize_board_image_for_pdf(raw_bgr)
                                out_clean = self.notes_storage.clean_board_path(safe_vid, safe_fid, create=True)
                                cv2.imwrite(str(out_clean), clean_bgr, [int(cv2.IMWRITE_JPEG_QUALITY), 94])
                                ev = self.get_frame_evidence(safe_vid, safe_fid)
                            break
            except Exception:
                pass

            chosen_text = (
                (req.text_content or "").strip()
                or (ev.corrected_ocr_text or "").strip()
                or (ev.cleaned_ocr_text or "").strip()
            )
            new_id = f"cov_{uuid4().hex[:10]}"
            target_blk = ReconstructedBoardBlockSchema(
                block_id=new_id,
                project_id=doc.project_id,
                video_id=safe_vid,
                source_type=doc.source_type,
                sequence_number=len(doc.blocks) + 1,
                block_type=req.block_type,
                state_change_type=BoardStateChangeTypeEnum.NEW_ADDITION,
                content_provenance=(
                    ContentProvenanceEnum.VALIDATED_OCR
                    if chosen_text
                    else ContentProvenanceEnum.BOARD_IMAGE_FALLBACK
                ),
                source_frame_id=safe_fid,
                related_frame_ids=[safe_fid],
                timestamp_seconds=ev.timestamp_seconds,
                formatted_timestamp=ev.formatted_timestamp,
                text_content=chosen_text,
                raw_text_snapshot=ev.raw_ocr_text,
                image_url=ev.clean_board_url or ev.image_url,
                fallback_image_url=ev.image_url,
                image_ref_type="original_frame",
                ocr_confidence=ev.ocr_confidence,
                manual_correction_status="corrected" if req.text_content else "unmodified",
                correction_note="Promoted from Frame Coverage Report via Notes Editor",
                review_status="review_required",
                verification_status=(
                    ReviewVerificationStatusEnum.MANUALLY_CORRECTED
                    if req.text_content
                    else ReviewVerificationStatusEnum.PENDING_REVIEW
                ),
                is_manually_added=False,
                version=1,
                edited_at=now,
                original_block_type=req.block_type,
                reconstruction_version="8.2",
            )
            sync_legacy_review_status(target_blk)
            insert_at = next(
                (i for i, b in enumerate(doc.blocks) if b.timestamp_seconds > target_blk.timestamp_seconds),
                len(doc.blocks),
            )
            doc.blocks.insert(insert_at, target_blk)
            for seq_i, blk_item in enumerate(doc.blocks, start=1):
                blk_item.sequence_number = seq_i
            edits.setdefault("promoted_blocks", []).append(target_blk.model_dump(mode="json"))

        # Update coverage report entry cleanly using FrameCoverageEntrySchema fields
        updated_cov = []
        included_count = 0
        excluded_count = 0
        for entry in doc.frame_coverage_report:
            if entry.frame_id == safe_fid:
                entry.included = True
                entry.role = f"restored:{target_blk.block_id}"
                entry.reason = "Restored to notes via Board Coverage Inspector"
            if entry.included:
                included_count += 1
            else:
                excluded_count += 1
            updated_cov.append(entry)
        doc.frame_coverage_report = updated_cov
        if updated_cov:
            doc.included_frames_count = included_count
            doc.excluded_frames_count = excluded_count
        cov_payload = {
            "video_id": safe_vid,
            "total_frames": len(updated_cov),
            "included_frames_count": included_count,
            "excluded_frames_count": excluded_count,
            "frames": [c.model_dump(mode="json") for c in updated_cov],
        }
        self.notes_storage.atomic_write_json(self.notes_storage.coverage_report_path(safe_vid), cov_payload)

        edits.setdefault("promoted_frames", []).append({
            "frame_id": safe_fid,
            "block_id": target_blk.block_id,
            "promoted_at": now.isoformat(),
        })
        edits["block_order"] = [b.block_id for b in doc.blocks]

        return self._save_and_sync(
            safe_vid, doc, edits, f"Frame '{safe_fid}' associated with board notes.", target_block=target_blk
        )
