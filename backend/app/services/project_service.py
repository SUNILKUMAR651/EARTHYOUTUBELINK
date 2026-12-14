import json
from pathlib import Path

from app.config import Settings
from app.schemas.project_schema import ProjectDraftSchema, SelectedFileSchema
from app.schemas.video_schema import VideoMetadataResponse, VideoProcessingStatusEnum
from app.services.frame_storage_service import FrameStorageService
from app.services.ocr_storage_service import OCRStorageService
from app.services.video_service import VideoService


class ProjectService:
    """Lightweight JSON-backed project registry with idempotent recovery from backend uploads."""

    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self.store_path = (self.settings.output_path / "projects_store.json").resolve()

    def _read_store(self) -> tuple[list[dict], list[str]]:
        if not self.store_path.exists():
            return [], []
        try:
            raw = json.loads(self.store_path.read_text(encoding="utf-8"))
            projects = raw.get("projects", [])
            dismissed = raw.get("dismissed_video_ids", [])
            return (
                projects if isinstance(projects, list) else [],
                dismissed if isinstance(dismissed, list) else [],
            )
        except Exception:
            return [], []

    def _write_store(self, projects: list[dict], dismissed_video_ids: list[str]) -> None:
        payload = {
            "projects": projects,
            "dismissed_video_ids": dismissed_video_ids,
        }
        self.store_path.write_text(json.dumps(payload, indent=2), encoding="utf-8")

    @staticmethod
    def _build_project_from_video(video: VideoMetadataResponse) -> ProjectDraftSchema:
        ext = Path(video.original_filename).suffix.lower() or ".mp4"
        phase_label = (
            "Phase 3 (Preparation Completed)"
            if video.processing_status == VideoProcessingStatusEnum.PREPARATION_COMPLETED
            else f"Phase 3 ({video.processing_status.value})"
        )
        progress = (
            100
            if video.processing_status == VideoProcessingStatusEnum.PREPARATION_COMPLETED
            else 75
        )
        return ProjectDraftSchema(
            id=f"recovered-{video.video_id}",
            title=video.original_filename,
            subject="Recovered Backend Upload",
            sourceType="file",
            fileInfo=SelectedFileSchema(
                name=video.original_filename,
                sizeBytes=video.file_size_bytes,
                mimeType="video/mp4" if ext == ".mp4" else f"video/{ext.lstrip('.')}",
                extension=ext,
                lastModified=int(video.uploaded_at.timestamp() * 1000),
                durationSeconds=video.duration_seconds,
                width=video.width,
                height=video.height,
            ),
            youtubeUrl="",
            youtubeVideoId=None,
            outputMode=video.output_mode,
            quality=video.quality,
            preserveIntermediateSteps=True,
            flagLowConfidence=True,
            createdAt=video.uploaded_at.isoformat(),
            status=video.processing_status.value,
            backendVideoId=video.video_id,
            backendStoredFilename=video.stored_filename,
            backendStatus=video.processing_status.value,
            backendPhase=phase_label,
            backendProgressPercent=progress,
            backendUploadedAt=video.uploaded_at.isoformat(),
            backendMessage=(
                video.preparation_note
                or "Recovered automatically from existing backend upload storage."
            ),
            backendMetadata=video,
        )

    @staticmethod
    def _deduplicate_projects(
        projects: list[ProjectDraftSchema],
    ) -> tuple[list[ProjectDraftSchema], bool]:
        """
        Ensure idempotent project list:
        - Deduplicate exact duplicate project IDs.
        - Drop auto-recovered 'recovered-<video_id>' entries when a real user project
          already references that video_id (while keeping multiple intentional user
          projects with distinct IDs intact).
        """
        changed = False
        by_id: dict[str, ProjectDraftSchema] = {}
        ordered: list[ProjectDraftSchema] = []

        for proj in projects:
            if proj.id in by_id:
                changed = True
                continue
            by_id[proj.id] = proj
            ordered.append(proj)

        user_video_ids = {
            p.backendVideoId
            for p in ordered
            if p.backendVideoId and not p.id.startswith("recovered-")
        }

        deduped: list[ProjectDraftSchema] = []
        seen_yt_signatures: set[tuple[str, str]] = set()
        for proj in ordered:
            if (
                proj.id.startswith("recovered-")
                and proj.backendVideoId
                and proj.backendVideoId in user_video_ids
            ):
                changed = True
                continue
            if proj.sourceType == "youtube" and proj.youtubeVideoId and not proj.backendVideoId:
                yt_sig = (proj.youtubeVideoId, proj.title.strip().lower())
                if yt_sig in seen_yt_signatures:
                    changed = True
                    continue
                seen_yt_signatures.add(yt_sig)
            deduped.append(proj)

        return deduped, changed

    @staticmethod
    def _clear_youtube_video_refs(proj: ProjectDraftSchema) -> ProjectDraftSchema:
        """Reset video/frame/OCR references on a YouTube project cleanly while preserving YouTube metadata."""
        msg = (
            proj.youtubeMetadata.message
            if proj.youtubeMetadata
            else "Public YouTube metadata retrieved. Associate an authorized local video or permitted direct media URL."
        )
        return proj.model_copy(
            update={
                "fileInfo": None,
                "status": "metadata_retrieved" if proj.youtubeMetadata else "configured-phase-1",
                "backendVideoId": None,
                "backendStoredFilename": None,
                "backendStatus": "metadata_retrieved" if proj.youtubeMetadata else "configured-phase-1",
                "backendPhase": "YouTube Metadata Retrieved (Ingestion Pending)",
                "backendProgressPercent": None,
                "backendUploadedAt": None,
                "backendMessage": msg,
                "backendMetadata": None,
                "youtubeIngestionStatus": (
                    "direct_ingestion_unavailable" if proj.youtubeMetadata else "metadata_pending"
                ),
                "frameExtractionStatus": None,
                "frameExtractionRunId": None,
                "frameExtractionMode": None,
                "frameCount": None,
                "frameExtractionUpdatedAt": None,
                "ocrStatus": None,
                "ocrRunId": None,
                "ocrProcessedCount": None,
                "ocrSuccessCount": None,
                "ocrFailedCount": None,
                "ocrReviewCount": None,
                "backendNotesStatus": None,
                "backendNotesNotice": None,
                "backendNotesPdfReady": False,
                "notesStatus": None,
                "reconstructedBlockCount": None,
                "latestPdfJobId": None,
                "latestPdfMode": None,
                "pdfOutdated": None,
            }
        )

    def list_projects(self) -> list[ProjectDraftSchema]:
        stored_raw, dismissed_ids = self._read_store()
        backend_videos = VideoService(self.settings).list_videos()
        frame_storage = FrameStorageService(self.settings)
        ocr_storage = OCRStorageService(self.settings)
        videos_by_id = {v.video_id: v for v in backend_videos}
        dismissed_set = set(dismissed_ids)

        projects: list[ProjectDraftSchema] = []

        for item in stored_raw:
            try:
                proj = ProjectDraftSchema.model_validate(item)
                # Link legacy unlinked file drafts if they match an existing backend video by name+size
                if (
                    proj.sourceType == "file"
                    and not proj.backendVideoId
                    and proj.fileInfo is not None
                ):
                    for video in backend_videos:
                        if (
                            video.original_filename == proj.fileInfo.name
                            and video.file_size_bytes == proj.fileInfo.sizeBytes
                        ):
                            proj.backendVideoId = video.video_id
                            proj.backendStoredFilename = video.stored_filename
                            break

                if proj.backendVideoId and proj.backendVideoId in videos_by_id:
                    video = videos_by_id[proj.backendVideoId]
                    proj.backendMetadata = video
                    proj.backendStatus = video.processing_status.value
                    proj.status = video.processing_status.value
                    if video.processing_status == VideoProcessingStatusEnum.PREPARATION_COMPLETED:
                        proj.backendPhase = "Phase 3 (Preparation Completed)"
                        proj.backendProgressPercent = 100
                    frame_status = frame_storage.load_status(proj.backendVideoId)
                    if frame_status is not None:
                        proj.frameExtractionStatus = frame_status.status.value
                        proj.frameExtractionRunId = frame_status.extraction_run_id
                        proj.frameExtractionMode = (
                            frame_status.extraction_mode.value
                            if frame_status.extraction_mode
                            else proj.frameExtractionMode
                        )
                        if frame_status.summary is not None:
                            proj.frameCount = frame_status.summary.selected_frame_count
                        elif frame_status.selected_frame_count > 0:
                            proj.frameCount = frame_status.selected_frame_count
                        if frame_status.updated_at is not None:
                            proj.frameExtractionUpdatedAt = frame_status.updated_at.isoformat()
                        if proj.sourceType == "youtube":
                            st_val = frame_status.status.value
                            if st_val == "extraction_completed":
                                proj.youtubeIngestionStatus = "extraction_completed"
                            elif st_val in {"failed", "cancelled", "interrupted"}:
                                proj.youtubeIngestionStatus = st_val
                            elif st_val != "not_started":
                                proj.youtubeIngestionStatus = "extracting_frames"
                            else:
                                proj.youtubeIngestionStatus = video.processing_status.value
                    elif proj.sourceType == "youtube":
                        proj.youtubeIngestionStatus = (
                            "failed"
                            if video.processing_status == VideoProcessingStatusEnum.FAILED
                            else video.processing_status.value
                        )
                elif proj.sourceType == "youtube":
                    proj.youtubeIngestionStatus = (
                        proj.youtubeIngestionStatus
                        or ("direct_ingestion_unavailable" if proj.youtubeMetadata else "metadata_pending")
                    )

                if proj.backendVideoId and proj.backendVideoId in videos_by_id:
                    ocr_st = ocr_storage.load_status(proj.backendVideoId)
                    if ocr_st is not None:
                        proj.ocrStatus = ocr_st.status.value
                        proj.ocrRunId = ocr_st.ocr_run_id
                        proj.ocrProcessedCount = ocr_st.processed_frames
                        proj.ocrSuccessCount = ocr_st.successful_frames
                        proj.ocrFailedCount = ocr_st.failed_frames
                        proj.ocrReviewCount = ocr_st.review_required_frames
                        if proj.sourceType == "youtube" and ocr_st.status.value != "awaiting_ocr":
                            proj.youtubeIngestionStatus = ocr_st.status.value
                    try:
                        from app.services.notes_job_service import NotesJobService

                        notes_svc = NotesJobService(self.settings)
                        pdf_st = notes_svc.get_pdf_status(proj.backendVideoId)
                        rec = notes_svc.notes_storage.load_reconstruction(proj.backendVideoId)
                        if rec is not None or pdf_st.pdf_ready:
                            proj.backendNotesPdfReady = pdf_st.pdf_ready
                            proj.backendNotesStatus = pdf_st.status.value
                            proj.backendNotesNotice = pdf_st.current_activity
                            proj.notesStatus = pdf_st.status.value
                            proj.reconstructedBlockCount = rec.total_blocks if rec else 0
                            proj.latestPdfJobId = pdf_st.latest_pdf.pdf_job_id if pdf_st.latest_pdf else None
                            proj.latestPdfMode = pdf_st.latest_pdf.output_mode.value if pdf_st.latest_pdf else None
                            proj.pdfOutdated = pdf_st.is_outdated
                        else:
                            proj.backendNotesPdfReady = False
                    except Exception:
                        pass
                projects.append(proj)
            except Exception:
                continue

        projects, dedup_changed = self._deduplicate_projects(projects)
        # Recover any uploaded backend video not yet referenced by any project
        stale_cleaned = False
        reconciled_projects: list[ProjectDraftSchema] = []
        for proj in projects:
            if (
                proj.sourceType == "youtube"
                and proj.backendVideoId
                and proj.backendVideoId not in videos_by_id
            ):
                proj = self._clear_youtube_video_refs(proj)
                stale_cleaned = True
            reconciled_projects.append(proj)
        projects = reconciled_projects

        linked_video_ids = {
            p.backendVideoId for p in projects if p.backendVideoId
        }

        recovered_added = False
        for video in backend_videos:
            if video.video_id not in linked_video_ids and video.video_id not in dismissed_set:
                projects.append(self._build_project_from_video(video))
                recovered_added = True

        projects.sort(key=lambda p: p.createdAt, reverse=True)

        if recovered_added or dedup_changed or stale_cleaned:
            self._write_store(
                [p.model_dump(mode="json") for p in projects],
                dismissed_ids,
            )

        return projects

    def upsert_project(self, project: ProjectDraftSchema) -> ProjectDraftSchema:
        stored_raw, dismissed_ids = self._read_store()
        updated_list: list[dict] = []
        replaced = False

        # Never let stale browser localStorage re-attach a deleted/missing video onto a YouTube project
        if project.sourceType == "youtube" and project.backendVideoId:
            existing_vids = {v.video_id for v in VideoService(self.settings).list_videos()}
            if project.backendVideoId not in existing_vids:
                project = self._clear_youtube_video_refs(project)

        # Preserve Phase 4 status fields from disk if incoming client payload omits them
        if project.backendVideoId:
            frame_status = FrameStorageService(self.settings).load_status(
                project.backendVideoId
            )
            if frame_status is not None:
                if not project.frameExtractionStatus:
                    project.frameExtractionStatus = frame_status.status.value
                if not project.frameExtractionRunId and frame_status.extraction_run_id:
                    project.frameExtractionRunId = frame_status.extraction_run_id
                if not project.frameExtractionMode and frame_status.extraction_mode:
                    project.frameExtractionMode = frame_status.extraction_mode.value
                if project.frameCount is None and frame_status.summary is not None:
                    project.frameCount = frame_status.summary.selected_frame_count
                if not project.frameExtractionUpdatedAt and frame_status.updated_at:
                    project.frameExtractionUpdatedAt = frame_status.updated_at.isoformat()
            ocr_st = OCRStorageService(self.settings).load_status(project.backendVideoId)
            if ocr_st is not None:
                if not project.ocrStatus:
                    project.ocrStatus = ocr_st.status.value
                if not project.ocrRunId and ocr_st.ocr_run_id:
                    project.ocrRunId = ocr_st.ocr_run_id
                if project.ocrProcessedCount is None:
                    project.ocrProcessedCount = ocr_st.processed_frames
                if project.ocrSuccessCount is None:
                    project.ocrSuccessCount = ocr_st.successful_frames
                if project.ocrFailedCount is None:
                    project.ocrFailedCount = ocr_st.failed_frames
                if project.ocrReviewCount is None:
                    project.ocrReviewCount = ocr_st.review_required_frames
            try:
                from app.services.notes_job_service import NotesJobService

                notes_svc = NotesJobService(self.settings)
                pdf_st = notes_svc.get_pdf_status(project.backendVideoId)
                rec = notes_svc.notes_storage.load_reconstruction(project.backendVideoId)
                if rec is not None or pdf_st.pdf_ready:
                    if project.backendNotesPdfReady is None:
                        project.backendNotesPdfReady = pdf_st.pdf_ready
                    if not project.notesStatus:
                        project.notesStatus = pdf_st.status.value
                    if project.reconstructedBlockCount is None and rec is not None:
                        project.reconstructedBlockCount = rec.total_blocks
                    if not project.latestPdfJobId and pdf_st.latest_pdf:
                        project.latestPdfJobId = pdf_st.latest_pdf.pdf_job_id
                    if not project.latestPdfMode and pdf_st.latest_pdf:
                        project.latestPdfMode = pdf_st.latest_pdf.output_mode.value
                    if project.pdfOutdated is None:
                        project.pdfOutdated = pdf_st.is_outdated
            except Exception:
                pass

        # Match strictly by stable project ID (or reuse existing matching unassociated YouTube draft
        # to prevent accidental double-click duplicates without losing the original project ID).
        existing_yt_dup_id: str | None = None
        if (
            project.sourceType == "youtube"
            and project.youtubeVideoId
            and not project.backendVideoId
        ):
            target_sig = (project.youtubeVideoId, project.title.strip().lower())
            for item in stored_raw:
                if (
                    item.get("sourceType") == "youtube"
                    and item.get("id") != project.id
                    and (item.get("youtubeVideoId"), str(item.get("title", "")).strip().lower()) == target_sig
                ):
                    existing_yt_dup_id = item.get("id")
                    break

        if existing_yt_dup_id is not None:
            for item in stored_raw:
                if item.get("id") == existing_yt_dup_id:
                    merged_proj = project.model_copy(
                        update={
                            "id": existing_yt_dup_id,
                            "createdAt": item.get("createdAt", project.createdAt),
                            "backendVideoId": item.get("backendVideoId") or project.backendVideoId,
                            "youtubeMetadata": project.youtubeMetadata or item.get("youtubeMetadata"),
                        }
                    )
                    updated_list.append(merged_proj.model_dump(mode="json"))
                    project = merged_proj
                    replaced = True
                else:
                    updated_list.append(item)
        else:
            for item in stored_raw:
                if item.get("id") == project.id:
                    updated_list.append(project.model_dump(mode="json"))
                    replaced = True
                else:
                    updated_list.append(item)

        if not replaced:
            updated_list.insert(0, project.model_dump(mode="json"))

        # If a real user project links a video_id, remove any redundant recovered-<video_id> entry
        if project.backendVideoId and not project.id.startswith("recovered-"):
            recovered_id = f"recovered-{project.backendVideoId}"
            updated_list = [
                item for item in updated_list if item.get("id") != recovered_id
            ]

        if project.backendVideoId and project.backendVideoId in dismissed_ids:
            dismissed_ids = [
                vid for vid in dismissed_ids if vid != project.backendVideoId
            ]

        self._write_store(updated_list, dismissed_ids)
        return project

    def delete_project(self, project_id: str) -> dict:
        stored_raw, dismissed_ids = self._read_store()
        remaining: list[dict] = []
        removed_video_id: str | None = None

        for item in stored_raw:
            if item.get("id") == project_id:
                removed_video_id = item.get("backendVideoId")
            else:
                remaining.append(item)

        if not removed_video_id and project_id.startswith("recovered-"):
            removed_video_id = project_id.removeprefix("recovered-")

        # Only add to dismissed_video_ids if no other remaining project still uses that video_id
        still_used = any(
            item.get("backendVideoId") == removed_video_id for item in remaining
        )
        if (
            removed_video_id
            and not still_used
            and removed_video_id not in dismissed_ids
        ):
            dismissed_ids.append(removed_video_id)

        self._write_store(remaining, dismissed_ids)
        return {"deleted": True, "project_id": project_id}

    def recover_dismissed_uploads(self) -> list[ProjectDraftSchema]:
        """Clear dismissed upload flags so all backend videos in uploads/ appear in My Projects."""
        stored_raw, _ = self._read_store()
        self._write_store(stored_raw, [])
        return self.list_projects()
