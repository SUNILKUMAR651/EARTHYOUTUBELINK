import logging
from pathlib import Path

from fastapi import BackgroundTasks, HTTPException, UploadFile, status

from app.config import Settings
from app.schemas.frame_schema import FrameExtractionRequest, normalize_extraction_mode
from app.schemas.ocr_schema import OCRJobStatusEnum, OCRScopeEnum, OCRStartRequest
from app.schemas.project_schema import ProjectDraftSchema, SelectedFileSchema
from app.schemas.video_schema import OutputModeEnum, ProcessingQualityEnum, VideoUploadResponse
from app.schemas.youtube_schema import (
    YouTubeIngestionCapabilitiesResponse,
    YouTubeIngestionResponse,
    YouTubeProcessRequest,
    YouTubeProjectStatusResponse,
)
from app.services.frame_job_service import ACTIVE_JOB_STATUSES, FrameJobService
from app.services.ocr_job_service import OCRJobService
from app.services.project_service import ProjectService
from app.services.video_service import STATUS_PROGRESS_MAP, VideoService

ACTIVE_OCR_JOB_STATUSES = {
    OCRJobStatusEnum.QUEUED,
    OCRJobStatusEnum.DETECTING_BOARD_REGION,
    OCRJobStatusEnum.PREPROCESSING_IMAGES,
    OCRJobStatusEnum.EXTRACTING_TEXT,
}

logger = logging.getLogger(__name__)


class YouTubeIngestionService:
    """
    Policy-compliant YouTube video ingestion coordinator.

    BoardVerse AI strictly complies with YouTube Terms of Service and platform protections:
    official YouTube Data API v3 and oEmbed endpoints provide metadata only, never
    downloadable media streams. Direct ingestion is supported solely when an explicitly
    authorized local media library directory (AUTHORIZED_MEDIA_DIR) contains a permitted
    copy for the video ID; otherwise users associate their own authorized local video file
    while preserving original YouTube project IDs and metadata.
    """

    DEFAULT_LIMITATION_REASON = (
        "Official YouTube Data API v3 and oEmbed endpoints provide lecture metadata only "
        "and do not supply downloadable video streams. Direct downloading from YouTube is "
        "not performed in order to respect platform policies, DRM, and access controls. "
        "Associate an authorized local video file (MP4/MOV/MKV/AVI/WEBM) to run Phase 3 "
        "preparation and automatic Phase 4 frame extraction."
    )

    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self.project_service = ProjectService(settings)
        self.video_service = VideoService(settings)

    def get_capabilities(self) -> YouTubeIngestionCapabilitiesResponse:
        auth_dir = self.settings.authorized_media_path
        auth_enabled = auth_dir is not None
        methods = ["authorized_direct_media_url", "associate_local_video"]
        if auth_enabled:
            methods.insert(0, "authorized_local_library")

        return YouTubeIngestionCapabilitiesResponse(
            direct_stream_ingestion_supported=False,
            authorized_library_configured=auth_enabled,
            authorized_direct_media_url_supported=True,
            supported_methods=methods,
            limitation_reason=self.DEFAULT_LIMITATION_REASON,
            fallback_method="associate_local_video",
        )

    def _find_project(
        self,
        project_id: str,
        owner_user_id: str | None = None,
        enforce_owner: bool = False,
    ) -> ProjectDraftSchema:
        projects = self.project_service.list_projects(
            owner_user_id=owner_user_id,
            enforce_owner=enforce_owner,
        )
        match = next((p for p in projects if p.id == project_id), None)
        if match is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"YouTube project '{project_id}' was not found.",
            )
        if match.sourceType != "youtube":
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Project '{project_id}' has sourceType '{match.sourceType}', expected 'youtube'.",
            )
        return match

    def _find_authorized_media_file(self, youtube_video_id: str | None) -> Path | None:
        if not youtube_video_id:
            return None
        auth_dir = self.settings.authorized_media_path
        if auth_dir is None:
            return None
        base_resolved = auth_dir.resolve()
        for ext in sorted(self.settings.allowed_extensions_set):
            candidate = (base_resolved / f"{youtube_video_id}{ext}").resolve()
            if (
                base_resolved in candidate.parents
                and candidate.is_file()
            ):
                return candidate
        return None

    def _link_upload_to_project(
        self,
        proj: ProjectDraftSchema,
        upload_res: VideoUploadResponse,
        ingestion_label: str,
    ) -> ProjectDraftSchema:
        ext = Path(upload_res.original_filename).suffix.lower() or ".mp4"
        proj.fileInfo = SelectedFileSchema(
            name=upload_res.original_filename,
            sizeBytes=upload_res.file_size_bytes,
            mimeType=upload_res.content_type,
            extension=ext,
            lastModified=int(upload_res.uploaded_at.timestamp() * 1000),
            durationSeconds=(
                upload_res.metadata.duration_seconds if upload_res.metadata else None
            ),
            width=upload_res.metadata.width if upload_res.metadata else None,
            height=upload_res.metadata.height if upload_res.metadata else None,
        )
        proj.status = upload_res.status.value
        proj.backendVideoId = upload_res.video_id
        proj.backendStoredFilename = upload_res.stored_filename
        proj.backendStatus = upload_res.status.value
        proj.backendPhase = (
            "Phase 3 (Preparation Completed)"
            if upload_res.status.value == "preparation_completed"
            else "Phase 3 (Metadata Extracted · Preparing)"
        )
        proj.backendProgressPercent = upload_res.progress_percent
        proj.backendUploadedAt = upload_res.uploaded_at.isoformat()
        proj.backendMessage = upload_res.message
        proj.backendMetadata = upload_res.metadata
        proj.youtubeIngestionStatus = ingestion_label
        if upload_res.frame_extraction_status:
            proj.frameExtractionStatus = upload_res.frame_extraction_status
        if upload_res.frame_extraction_run_id:
            proj.frameExtractionRunId = upload_res.frame_extraction_run_id
        # Strictly preserve proj.id, proj.youtubeUrl, proj.youtubeVideoId, and proj.youtubeMetadata
        return self.project_service.upsert_project(
            proj,
            owner_user_id=proj.ownerUserId,
            enforce_owner=bool(proj.ownerUserId),
        )

    def start_authorized_ingestion(
        self,
        project_id: str,
        background_tasks: BackgroundTasks | None = None,
        owner_user_id: str | None = None,
        enforce_owner: bool = False,
    ) -> YouTubeIngestionResponse:
        proj = self._find_project(
            project_id,
            owner_user_id=owner_user_id,
            enforce_owner=enforce_owner,
        )

        if proj.backendVideoId:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=(
                    f"YouTube project '{project_id}' already has associated video "
                    f"'{proj.backendVideoId}'. Use Check Status, Extract Frames, or Re-Extract Frames."
                ),
            )

        yt_id = proj.youtubeVideoId or (
            proj.youtubeMetadata.video_id if proj.youtubeMetadata else None
        )
        authorized_file = self._find_authorized_media_file(yt_id)

        if authorized_file is None:
            proj.youtubeIngestionStatus = "direct_ingestion_unavailable"
            self.project_service.upsert_project(proj)
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail=(
                    f"{self.DEFAULT_LIMITATION_REASON} No pre-authorized file found in "
                    "AUTHORIZED_MEDIA_DIR for this YouTube video ID."
                ),
            )

        upload_res = self.video_service.ingest_local_source_path(
            source_path=authorized_file,
            original_filename=authorized_file.name,
            output_mode=proj.outputMode,
            quality=proj.quality,
            background_tasks=background_tasks,
            preserve_intermediate_steps=proj.preserveIntermediateSteps,
            auto_extract_frames=True,
            auto_run_ocr=True,
            auto_generate_pdf=True,
            owner_user_id=owner_user_id or proj.ownerUserId,
        )
        updated_proj = self._link_upload_to_project(
            proj=proj,
            upload_res=upload_res,
            ingestion_label=upload_res.status.value,
        )
        logger.info(
            "Ingested authorized local library video '%s' -> video_id=%s for YouTube project '%s'",
            authorized_file.name,
            upload_res.video_id,
            updated_proj.id,
        )
        return YouTubeIngestionResponse(
            project_id=updated_proj.id,
            youtube_video_id=yt_id,
            ingestion_method="authorized_local_library",
            ingestion_supported=True,
            status=upload_res.status.value,
            message=(
                f"Authorized local file '{authorized_file.name}' validated and queued "
                "for Phase 3 preparation and automatic Phase 4 frame extraction."
            ),
            upload=upload_res,
            frame_extraction_status=upload_res.frame_extraction_status,
            frame_extraction_run_id=upload_res.frame_extraction_run_id,
        )

    async def associate_local_video(
        self,
        project_id: str,
        file: UploadFile,
        output_mode: OutputModeEnum | None = None,
        quality: ProcessingQualityEnum | None = None,
        preserve_intermediate_steps: bool | None = None,
        auto_extract_frames: bool = True,
        auto_run_ocr: bool = False,
        auto_generate_pdf: bool = False,
        background_tasks: BackgroundTasks | None = None,
        owner_user_id: str | None = None,
        enforce_owner: bool = False,
    ) -> YouTubeIngestionResponse:
        proj = self._find_project(
            project_id,
            owner_user_id=owner_user_id,
            enforce_owner=enforce_owner,
        )

        # Prevent duplicate extraction/OCR runs if a pipeline job is already active on linked video
        if proj.backendVideoId:
            existing_job = FrameJobService(self.settings).get_status(proj.backendVideoId)
            if existing_job.status in ACTIVE_JOB_STATUSES:
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail=(
                        f"A frame extraction job for project '{project_id}' is currently active "
                        f"({existing_job.status.value}). Wait for completion or cancel it first."
                    ),
                )
            existing_ocr = OCRJobService(self.settings).get_status(proj.backendVideoId)
            if existing_ocr.status in ACTIVE_OCR_JOB_STATUSES:
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail=(
                        f"An OCR job for project '{project_id}' is currently active "
                        f"({existing_ocr.status.value}). Wait for completion or cancel it first."
                    ),
                )

        effective_mode = output_mode or proj.outputMode
        effective_quality = quality or proj.quality
        effective_preserve = (
            proj.preserveIntermediateSteps
            if preserve_intermediate_steps is None
            else preserve_intermediate_steps
        )

        upload_res = await self.video_service.handle_upload(
            file=file,
            output_mode=effective_mode,
            quality=effective_quality,
            background_tasks=background_tasks,
            preserve_intermediate_steps=effective_preserve,
            auto_extract_frames=auto_extract_frames,
            auto_run_ocr=auto_run_ocr,
            auto_generate_pdf=auto_generate_pdf,
            owner_user_id=owner_user_id or proj.ownerUserId,
        )
        updated_proj = self._link_upload_to_project(
            proj=proj,
            upload_res=upload_res,
            ingestion_label=upload_res.status.value,
        )
        yt_id = updated_proj.youtubeVideoId or (
            updated_proj.youtubeMetadata.video_id if updated_proj.youtubeMetadata else None
        )
        logger.info(
            "Associated local video '%s' (%s) with YouTube project '%s' (%s)",
            upload_res.original_filename,
            upload_res.video_id,
            updated_proj.id,
            yt_id,
        )
        return YouTubeIngestionResponse(
            project_id=updated_proj.id,
            youtube_video_id=yt_id,
            ingestion_method="associate_local_video",
            ingestion_supported=True,
            status=upload_res.status.value,
            message=(
                f"Associated local video '{upload_res.original_filename}' with YouTube project "
                "while preserving original YouTube metadata. Phase 3 preparation and automatic "
                "Phase 4 frame extraction are running"
                + (" (with Phase 5 OCR queued after extraction)." if auto_run_ocr else ".")
            ),
            upload=upload_res,
            frame_extraction_status=upload_res.frame_extraction_status,
            frame_extraction_run_id=upload_res.frame_extraction_run_id,
        )

    def ingest_authorized_direct_url(
        self,
        project_id: str,
        media_url: str,
        auto_extract_frames: bool = True,
        auto_run_ocr: bool = False,
        auto_generate_pdf: bool = False,
        background_tasks: BackgroundTasks | None = None,
        owner_user_id: str | None = None,
        enforce_owner: bool = False,
    ) -> YouTubeIngestionResponse:
        proj = self._find_project(
            project_id,
            owner_user_id=owner_user_id,
            enforce_owner=enforce_owner,
        )
        if proj.backendVideoId:
            existing_job = FrameJobService(self.settings).get_status(proj.backendVideoId)
            if existing_job.status in ACTIVE_JOB_STATUSES:
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail="Frame extraction is already active on this YouTube project.",
                )
        upload_res = self.video_service.ingest_authorized_direct_media_url(
            media_url=media_url,
            output_mode=proj.outputMode,
            quality=proj.quality,
            background_tasks=background_tasks,
            preserve_intermediate_steps=proj.preserveIntermediateSteps,
            auto_extract_frames=auto_extract_frames,
            auto_run_ocr=auto_run_ocr,
            auto_generate_pdf=auto_generate_pdf,
            owner_user_id=owner_user_id or proj.ownerUserId,
        )
        updated_proj = self._link_upload_to_project(
            proj=proj,
            upload_res=upload_res,
            ingestion_label=upload_res.status.value,
        )
        yt_id = updated_proj.youtubeVideoId or (
            updated_proj.youtubeMetadata.video_id if updated_proj.youtubeMetadata else None
        )
        return YouTubeIngestionResponse(
            project_id=updated_proj.id,
            youtube_video_id=yt_id,
            ingestion_method="authorized_direct_media_url",
            ingestion_supported=True,
            status=upload_res.status.value,
            message=(
                f"Authorized direct media '{upload_res.original_filename}' validated and queued "
                "into the unified Phase 3 -> 4 -> 5 pipeline while preserving original YouTube metadata."
            ),
            upload=upload_res,
            frame_extraction_status=upload_res.frame_extraction_status,
            frame_extraction_run_id=upload_res.frame_extraction_run_id,
        )

    def process_project(
        self,
        project_id: str,
        request: YouTubeProcessRequest,
        background_tasks: BackgroundTasks | None = None,
        owner_user_id: str | None = None,
        enforce_owner: bool = False,
    ) -> YouTubeProjectStatusResponse:
        """Unified idempotent trigger/retry for a YouTube project across Phase 3 -> 4 -> 5/5.1 OCR."""
        proj = self._find_project(
            project_id,
            owner_user_id=owner_user_id,
            enforce_owner=enforce_owner,
        )

        if not proj.backendVideoId:
            yt_id = proj.youtubeVideoId or (
                proj.youtubeMetadata.video_id if proj.youtubeMetadata else None
            )
            if self._find_authorized_media_file(yt_id) is not None:
                self.start_authorized_ingestion(
                    project_id=project_id,
                    background_tasks=background_tasks,
                    owner_user_id=owner_user_id,
                    enforce_owner=enforce_owner,
                )
                return self.get_project_status(
                    project_id,
                    owner_user_id=owner_user_id,
                    enforce_owner=enforce_owner,
                )
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail=(
                    "Authorized Media Required: No authorized local file or direct media URL is linked to this "
                    "YouTube project yet. Associate an authorized local video first."
                ),
            )

        vid = proj.backendVideoId
        p3 = self.video_service.get_status(vid)
        if p3.status.value == "failed":
            self.video_service.run_preparation(vid)
            p3 = self.video_service.get_status(vid)
            if p3.status.value == "failed":
                return self.get_project_status(project_id)

        if p3.status.value != "preparation_completed":
            return self.get_project_status(project_id)

        frame_svc = FrameJobService(self.settings)
        f_status = frame_svc.get_status(vid)
        if f_status.status in ACTIVE_JOB_STATUSES:
            return self.get_project_status(project_id)

        need_extract = (
            request.force_reprocess
            or f_status.status.value != "extraction_completed"
        )
        if request.run_frame_extraction and need_extract:
            # Propagate auto_generate_pdf flag cleanly so extraction -> OCR -> PDF completes automatically
            try:
                vid_meta = self.video_service._read_metadata_file(vid)
                vid_meta["auto_run_ocr"] = bool(request.run_ocr)
                vid_meta["auto_generate_pdf"] = bool(request.generate_pdf and request.run_ocr)
                self.video_service._write_metadata_file(vid, vid_meta)
            except Exception:
                pass
            mode = normalize_extraction_mode(request.mode or proj.quality.value)
            req = FrameExtractionRequest(
                mode=mode.value,
                preserve_intermediate_steps=proj.preserveIntermediateSteps,
                conservative_duplicate_filtering=True,
                preserve_pre_erasure_frames=True,
                output_format=self.settings.frame_output_format,
                project_id=proj.id,
                auto_run_ocr=request.run_ocr,
            )
            frame_svc.start_extraction(vid, req)
            return self.get_project_status(
                project_id,
                owner_user_id=owner_user_id,
                enforce_owner=enforce_owner,
            )

        if request.run_ocr and f_status.status.value == "extraction_completed":
            try:
                vid_meta = self.video_service._read_metadata_file(vid)
                vid_meta["auto_generate_pdf"] = bool(request.generate_pdf)
                self.video_service._write_metadata_file(vid, vid_meta)
            except Exception:
                pass
            ocr_svc = OCRJobService(self.settings)
            o_status = ocr_svc.get_status(vid)
            if o_status.status in ACTIVE_OCR_JOB_STATUSES:
                return self.get_project_status(
                    project_id,
                    owner_user_id=owner_user_id,
                    enforce_owner=enforce_owner,
                )
            if request.force_reprocess or o_status.status in {
                OCRJobStatusEnum.AWAITING_OCR,
                OCRJobStatusEnum.FAILED,
                OCRJobStatusEnum.CANCELLED,
                OCRJobStatusEnum.INTERRUPTED,
            }:
                if o_status.status in {OCRJobStatusEnum.FAILED, OCRJobStatusEnum.INTERRUPTED} and not request.force_reprocess:
                    ocr_svc.retry_failed_or_interrupted(vid, project_id=proj.id)
                else:
                    ocr_svc.start_ocr(
                        vid,
                        OCRStartRequest(
                            scope=OCRScopeEnum.ALL,
                            force_reprocess=request.force_reprocess,
                            preserve_manual_corrections=True,
                            project_id=proj.id,
                        ),
                    )
            elif request.generate_pdf and o_status.status in {
                OCRJobStatusEnum.OCR_COMPLETED,
                OCRJobStatusEnum.REVIEW_REQUIRED,
            }:
                from app.schemas.notes_schema import PDFGenerationRequest
                from app.services.notes_job_service import NotesJobService

                try:
                    NotesJobService(self.settings).ensure_pdf_ready(
                        vid,
                        PDFGenerationRequest(
                            output_mode=proj.outputMode,
                            project_id=proj.id,
                            force_regenerate=request.force_reprocess,
                        ),
                    )
                except HTTPException as exc:
                    if exc.status_code != status.HTTP_409_CONFLICT:
                        raise
        return self.get_project_status(
            project_id,
            owner_user_id=owner_user_id,
            enforce_owner=enforce_owner,
        )

    @staticmethod
    def _derive_pipeline_stage_label(
        youtube_metadata,
        backend_video_id: str | None,
        phase3_status: str | None,
        frame_status: str | None,
        ocr_status: str | None,
    ) -> str:
        if youtube_metadata and getattr(youtube_metadata, "availability_status", "") in {"unavailable", "restricted"} and not backend_video_id:
            return "Source Unavailable"
        if not backend_video_id:
            return "Authorized Media Required" if youtube_metadata else "Metadata Available"
        if phase3_status == "failed" or frame_status in {"failed", "interrupted"} or ocr_status in {"failed", "interrupted"}:
            return "Processing Failed"
        if ocr_status == "ocr_completed":
            return "OCR Completed"
        if ocr_status == "review_required":
            return "Review Required"
        if ocr_status in {"queued", "detecting_board_region", "preprocessing_images", "extracting_text"}:
            return "OCR Running"
        if frame_status in {"queued", "validating_video", "extracting_frames", "analyzing_visual_changes", "filtering_duplicates", "evaluating_quality", "saving_frames", "generating_manifest"}:
            return "Frame Extraction Running"
        if phase3_status != "preparation_completed":
            return "Video Preparing"
        if frame_status == "extraction_completed":
            return "Frame Extraction Completed"
        return "Video Preparing"

    def get_project_status(
        self,
        project_id: str,
        owner_user_id: str | None = None,
        enforce_owner: bool = False,
    ) -> YouTubeProjectStatusResponse:
        proj = self._find_project(
            project_id,
            owner_user_id=owner_user_id,
            enforce_owner=enforce_owner,
        )
        caps = self.get_capabilities()
        yt_id = proj.youtubeVideoId or (
            proj.youtubeMetadata.video_id if proj.youtubeMetadata else None
        )

        if not proj.backendVideoId:
            has_auth_file = self._find_authorized_media_file(yt_id) is not None
            stage_label = self._derive_pipeline_stage_label(
                proj.youtubeMetadata, None, None, None, None
            )
            return YouTubeProjectStatusResponse(
                project_id=proj.id,
                youtube_video_id=yt_id,
                youtube_metadata=proj.youtubeMetadata,
                direct_ingestion_supported=caps.direct_stream_ingestion_supported or has_auth_file,
                authorized_library_configured=caps.authorized_library_configured,
                youtube_ingestion_status=(
                    "authorized_file_available"
                    if has_auth_file
                    else (
                        "direct_ingestion_unavailable"
                        if proj.youtubeMetadata
                        else "metadata_pending"
                    )
                ),
                limitation_reason=caps.limitation_reason,
                backend_video_id=None,
                pipeline_stage_label=stage_label,
                pdf_ready=False,
            )

        p3_status: str | None = proj.backendStatus
        p3_progress: int | None = proj.backendProgressPercent
        p3_message: str | None = proj.backendMessage
        video_meta = proj.backendMetadata
        try:
            st_res = self.video_service.get_status(proj.backendVideoId)
            p3_status = st_res.status.value
            p3_progress = st_res.progress_percent
            p3_message = st_res.message
            if st_res.metadata is not None:
                video_meta = st_res.metadata
        except HTTPException:
            p3_progress = STATUS_PROGRESS_MAP.get(
                proj.backendStatus, (0, "")  # type: ignore[arg-type]
            )[0]

        frame_job = None
        try:
            frame_job = FrameJobService(self.settings).get_status(proj.backendVideoId)
        except HTTPException:
            frame_job = None

        ocr_job = None
        try:
            ocr_job = OCRJobService(self.settings).get_status(proj.backendVideoId)
        except HTTPException:
            ocr_job = None

        ingestion_stage = p3_status or "metadata_retrieved"
        if frame_job is not None and frame_job.status.value != "not_started":
            ingestion_stage = frame_job.status.value
        if ocr_job is not None and ocr_job.status.value != "awaiting_ocr":
            ingestion_stage = ocr_job.status.value

        stage_label = self._derive_pipeline_stage_label(
            proj.youtubeMetadata,
            proj.backendVideoId,
            p3_status,
            frame_job.status.value if frame_job else None,
            ocr_job.status.value if ocr_job else None,
        )

        actual_pdf_ready = False
        if proj.backendVideoId:
            try:
                from app.services.notes_job_service import NotesJobService

                pdf_st = NotesJobService(self.settings).get_pdf_status(proj.backendVideoId)
                actual_pdf_ready = bool(pdf_st.pdf_ready)
                if actual_pdf_ready:
                    stage_label = "PDF Ready (Outdated)" if pdf_st.is_outdated else "PDF Ready"
            except Exception:
                actual_pdf_ready = False

        return YouTubeProjectStatusResponse(
            project_id=proj.id,
            youtube_video_id=yt_id,
            youtube_metadata=proj.youtubeMetadata,
            direct_ingestion_supported=caps.direct_stream_ingestion_supported
            or caps.authorized_library_configured,
            authorized_library_configured=caps.authorized_library_configured,
            youtube_ingestion_status=ingestion_stage,
            limitation_reason=caps.limitation_reason,
            backend_video_id=proj.backendVideoId,
            phase3_status=p3_status,
            phase3_progress_percent=p3_progress,
            phase3_message=p3_message,
            video_metadata=video_meta,
            frame_extraction_status=frame_job,
            ocr_status=ocr_job,
            pipeline_stage_label=stage_label,
            pdf_ready=actual_pdf_ready,
        )

    def detach_project_video(self, project_id: str, delete_unshared_media: bool = True) -> YouTubeProjectStatusResponse:
        """Safely detach an associated video from a YouTube project while keeping YouTube metadata."""
        import shutil
        proj = self._find_project(project_id)
        old_vid = proj.backendVideoId

        if old_vid:
            try:
                if FrameJobService(self.settings).get_status(old_vid).status in ACTIVE_JOB_STATUSES:
                    raise HTTPException(
                        status_code=status.HTTP_409_CONFLICT,
                        detail="Cannot detach video while frame extraction is actively running.",
                    )
            except HTTPException as exc:
                if exc.status_code == status.HTTP_409_CONFLICT:
                    raise
            try:
                if OCRJobService(self.settings).get_status(old_vid).status in ACTIVE_OCR_JOB_STATUSES:
                    raise HTTPException(
                        status_code=status.HTTP_409_CONFLICT,
                        detail="Cannot detach video while OCR processing is actively running.",
                    )
            except HTTPException as exc:
                if exc.status_code == status.HTTP_409_CONFLICT:
                    raise

        cleaned = self.project_service._clear_youtube_video_refs(proj)
        self.project_service.upsert_project(cleaned)

        if old_vid and delete_unshared_media:
            stored_raw, dismissed_ids = self.project_service._read_store()
            other_refs = any(
                item.get("backendVideoId") == old_vid and item.get("id") != project_id
                for item in stored_raw
            )
            if not other_refs:
                if old_vid in dismissed_ids:
                    dismissed_ids = [d for d in dismissed_ids if d != old_vid]
                    self.project_service._write_store(stored_raw, dismissed_ids)
                for f in self.settings.upload_path.glob(f"{old_vid}*"):
                    f.unlink(missing_ok=True)
                for folder in (self.settings.frames_path / old_vid, self.settings.ocr_path / old_vid):
                    if folder.exists():
                        shutil.rmtree(folder)

        return self.get_project_status(project_id)
