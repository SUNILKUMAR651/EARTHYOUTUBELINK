from fastapi import APIRouter, Depends, Query, status
from fastapi.responses import FileResponse

from app.config import Settings, get_settings
from app.dependencies.auth import (
    assert_project_access,
    assert_video_access,
    get_user_video_ids,
    require_authenticated_user,
)
from app.schemas.auth_schema import UserProfileSchema
from app.schemas.notes_schema import (
    CoverageAssociateFrameRequest,
    FrameEvidenceResponse,
    NotesBlockCreateRequest,
    NotesBlockReorderRequest,
    NotesBlockUpdateRequest,
    NotesBulkVerifyRequest,
    NotesEditorMutationResponse,
    NotesEditorWorkspaceResponse,
    NotesOverviewStatsResponse,
    NotesResponse,
    NotesTitleUpdateRequest,
    PDFGenerationRequest,
    PDFHistoryResponse,
    PDFJobStatusResponse,
    ReconstructedNotesResponse,
    ReconstructionJobStatusResponse,
    ReconstructionStartRequest,
)
from app.services.frame_storage_service import FrameStorageService
from app.services.notes_editor_service import NotesEditorService
from app.services.notes_job_service import NotesJobService
from app.services.notes_service import NotesService
from app.services.notes_storage_service import NotesStorageService
from app.utils.file_utils import validate_video_id

router = APIRouter(prefix="/notes", tags=["Notes & PDF Generation"])


def get_notes_service(settings: Settings = Depends(get_settings)) -> NotesService:
    return NotesService(settings)


def get_notes_job_service(settings: Settings = Depends(get_settings)) -> NotesJobService:
    return NotesJobService(settings)


def get_notes_editor_service(settings: Settings = Depends(get_settings)) -> NotesEditorService:
    return NotesEditorService(settings)


@router.get(
    "/overview",
    response_model=NotesOverviewStatsResponse,
    summary="Aggregate Phase 6 board reconstruction & PDF statistics",
)
def get_notes_overview(
    user: UserProfileSchema | None = Depends(require_authenticated_user),
    settings: Settings = Depends(get_settings),
    service: NotesJobService = Depends(get_notes_job_service),
) -> NotesOverviewStatsResponse:
    allowed_ids = get_user_video_ids(settings, user)
    return service.get_overview(allowed_video_ids=allowed_ids)


@router.get(
    "/project/{project_id}/pdf/status",
    response_model=PDFJobStatusResponse,
    summary="Get PDF generation status for a project ID (supports YouTube & file projects)",
)
def get_project_pdf_status(
    project_id: str,
    user: UserProfileSchema | None = Depends(require_authenticated_user),
    settings: Settings = Depends(get_settings),
    service: NotesJobService = Depends(get_notes_job_service),
) -> PDFJobStatusResponse:
    assert_project_access(settings, user, project_id)
    video_id = service.resolve_project_to_video(project_id)
    assert_video_access(settings, user, video_id)
    return service.get_pdf_status(video_id)


@router.post(
    "/project/{project_id}/reconstruct",
    response_model=ReconstructionJobStatusResponse,
    status_code=status.HTTP_202_ACCEPTED,
    summary="Start chronological board reconstruction for a project ID",
)
def reconstruct_project_notes(
    project_id: str,
    req: ReconstructionStartRequest | None = None,
    user: UserProfileSchema | None = Depends(require_authenticated_user),
    settings: Settings = Depends(get_settings),
    service: NotesJobService = Depends(get_notes_job_service),
) -> ReconstructionJobStatusResponse:
    assert_project_access(settings, user, project_id)
    video_id = service.resolve_project_to_video(project_id)
    assert_video_access(settings, user, video_id)
    body = req or ReconstructionStartRequest(project_id=project_id)
    if not body.project_id:
        body.project_id = project_id
    return service.start_reconstruction(video_id, body)


@router.post(
    "/project/{project_id}/pdf/generate",
    response_model=PDFJobStatusResponse,
    status_code=status.HTTP_202_ACCEPTED,
    summary="Generate PDF notes for a project ID",
)
def generate_project_pdf(
    project_id: str,
    req: PDFGenerationRequest | None = None,
    user: UserProfileSchema | None = Depends(require_authenticated_user),
    settings: Settings = Depends(get_settings),
    service: NotesJobService = Depends(get_notes_job_service),
) -> PDFJobStatusResponse:
    assert_project_access(settings, user, project_id)
    video_id = service.resolve_project_to_video(project_id)
    assert_video_access(settings, user, video_id)
    body = req or PDFGenerationRequest(project_id=project_id)
    if not body.project_id:
        body.project_id = project_id
    return service.start_pdf_generation(video_id, body)


@router.get(
    "/{video_id}",
    response_model=NotesResponse,
    summary="Get structured notes and PDF readiness status for a video",
)
def get_notes(
    video_id: str,
    user: UserProfileSchema | None = Depends(require_authenticated_user),
    settings: Settings = Depends(get_settings),
    service: NotesService = Depends(get_notes_service),
) -> NotesResponse:
    assert_video_access(settings, user, video_id)
    return service.get_notes(video_id)


@router.post(
    "/{video_id}/reconstruct",
    response_model=ReconstructionJobStatusResponse,
    status_code=status.HTTP_202_ACCEPTED,
    summary="Start chronological lecture board reconstruction",
)
def start_reconstruction(
    video_id: str,
    req: ReconstructionStartRequest | None = None,
    user: UserProfileSchema | None = Depends(require_authenticated_user),
    settings: Settings = Depends(get_settings),
    service: NotesJobService = Depends(get_notes_job_service),
) -> ReconstructionJobStatusResponse:
    assert_video_access(settings, user, video_id)
    return service.start_reconstruction(video_id, req)


@router.get(
    "/{video_id}/reconstruction/status",
    response_model=ReconstructionJobStatusResponse,
    summary="Check chronological board reconstruction progress",
)
def get_reconstruction_status(
    video_id: str,
    user: UserProfileSchema | None = Depends(require_authenticated_user),
    settings: Settings = Depends(get_settings),
    service: NotesJobService = Depends(get_notes_job_service),
) -> ReconstructionJobStatusResponse:
    assert_video_access(settings, user, video_id)
    return service.get_reconstruction_status(video_id)


@router.post(
    "/{video_id}/reconstruction/cancel",
    response_model=ReconstructionJobStatusResponse,
    summary="Cancel an active board reconstruction job safely",
)
def cancel_reconstruction_job(
    video_id: str,
    user: UserProfileSchema | None = Depends(require_authenticated_user),
    settings: Settings = Depends(get_settings),
    service: NotesJobService = Depends(get_notes_job_service),
) -> ReconstructionJobStatusResponse:
    assert_video_access(settings, user, video_id)
    return service.cancel_reconstruction_job(video_id)


@router.post(
    "/{video_id}/reconstruction/retry",
    response_model=ReconstructionJobStatusResponse,
    status_code=status.HTTP_202_ACCEPTED,
    summary="Retry failed or interrupted board reconstruction safely",
)
def retry_reconstruction_job(
    video_id: str,
    user: UserProfileSchema | None = Depends(require_authenticated_user),
    settings: Settings = Depends(get_settings),
    service: NotesJobService = Depends(get_notes_job_service),
) -> ReconstructionJobStatusResponse:
    assert_video_access(settings, user, video_id)
    return service.retry_reconstruction_job(video_id)


@router.get(
    "/{video_id}/reconstructed",
    response_model=ReconstructedNotesResponse,
    summary="Retrieve structured chronological board blocks and provenance",
)
def get_reconstructed_notes(
    video_id: str,
    review_only: bool = Query(default=False),
    user: UserProfileSchema | None = Depends(require_authenticated_user),
    settings: Settings = Depends(get_settings),
    service: NotesJobService = Depends(get_notes_job_service),
) -> ReconstructedNotesResponse:
    assert_video_access(settings, user, video_id)
    return service.get_reconstructed_notes(video_id, review_only=review_only)


@router.get(
    "/{video_id}/editor",
    response_model=NotesEditorWorkspaceResponse,
    summary="Retrieve full Phase 8 Notes Editor workspace, review progress, and PDF staleness state",
)
def get_notes_editor_workspace(
    video_id: str,
    user: UserProfileSchema | None = Depends(require_authenticated_user),
    settings: Settings = Depends(get_settings),
    service: NotesEditorService = Depends(get_notes_editor_service),
) -> NotesEditorWorkspaceResponse:
    assert_video_access(settings, user, video_id)
    return service.get_workspace(video_id)


@router.put(
    "/{video_id}/editor/title",
    response_model=NotesEditorMutationResponse,
    summary="Update lecture title and optional subject in reconstructed notes and project store",
)
def update_notes_title(
    video_id: str,
    req: NotesTitleUpdateRequest,
    user: UserProfileSchema | None = Depends(require_authenticated_user),
    settings: Settings = Depends(get_settings),
    service: NotesEditorService = Depends(get_notes_editor_service),
) -> NotesEditorMutationResponse:
    assert_video_access(settings, user, video_id)
    return service.update_title(video_id, req)


@router.post(
    "/{video_id}/editor/blocks",
    response_model=NotesEditorMutationResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Insert a manually created notes block",
)
def create_notes_block(
    video_id: str,
    req: NotesBlockCreateRequest,
    user: UserProfileSchema | None = Depends(require_authenticated_user),
    settings: Settings = Depends(get_settings),
    service: NotesEditorService = Depends(get_notes_editor_service),
) -> NotesEditorMutationResponse:
    assert_video_access(settings, user, video_id)
    return service.create_block(video_id, req)


@router.put(
    "/{video_id}/editor/blocks/reorder",
    response_model=NotesEditorMutationResponse,
    summary="Reorder notes blocks safely while preserving source provenance",
)
def reorder_notes_blocks(
    video_id: str,
    req: NotesBlockReorderRequest,
    user: UserProfileSchema | None = Depends(require_authenticated_user),
    settings: Settings = Depends(get_settings),
    service: NotesEditorService = Depends(get_notes_editor_service),
) -> NotesEditorMutationResponse:
    assert_video_access(settings, user, video_id)
    return service.reorder_blocks(video_id, req)


@router.post(
    "/{video_id}/editor/blocks/bulk-verify",
    response_model=NotesEditorMutationResponse,
    summary="Bulk-verify eligible reviewed blocks (skips low-confidence blocks unless explicitly forced)",
)
def bulk_verify_notes_blocks(
    video_id: str,
    req: NotesBulkVerifyRequest | None = None,
    user: UserProfileSchema | None = Depends(require_authenticated_user),
    settings: Settings = Depends(get_settings),
    service: NotesEditorService = Depends(get_notes_editor_service),
) -> NotesEditorMutationResponse:
    assert_video_access(settings, user, video_id)
    return service.bulk_verify(video_id, req or NotesBulkVerifyRequest())


@router.put(
    "/{video_id}/editor/blocks/{block_id}",
    response_model=NotesEditorMutationResponse,
    summary="Update notes block text, type, MCQ options, or verification status atomically",
)
def update_notes_block(
    video_id: str,
    block_id: str,
    req: NotesBlockUpdateRequest,
    user: UserProfileSchema | None = Depends(require_authenticated_user),
    settings: Settings = Depends(get_settings),
    service: NotesEditorService = Depends(get_notes_editor_service),
) -> NotesEditorMutationResponse:
    assert_video_access(settings, user, video_id)
    return service.update_block(video_id, block_id, req)


@router.post(
    "/{video_id}/editor/blocks/{block_id}/restore",
    response_model=NotesEditorMutationResponse,
    summary="Restore original OCR-extracted text and clear manual edits for a notes block",
)
def restore_notes_block(
    video_id: str,
    block_id: str,
    user: UserProfileSchema | None = Depends(require_authenticated_user),
    settings: Settings = Depends(get_settings),
    service: NotesEditorService = Depends(get_notes_editor_service),
) -> NotesEditorMutationResponse:
    assert_video_access(settings, user, video_id)
    return service.restore_block(video_id, block_id)


@router.delete(
    "/{video_id}/editor/blocks/{block_id}",
    response_model=NotesEditorMutationResponse,
    summary="Delete a notes block safely (retains recoverable original backup in edits store)",
)
def delete_notes_block(
    video_id: str,
    block_id: str,
    user: UserProfileSchema | None = Depends(require_authenticated_user),
    settings: Settings = Depends(get_settings),
    service: NotesEditorService = Depends(get_notes_editor_service),
) -> NotesEditorMutationResponse:
    assert_video_access(settings, user, video_id)
    return service.delete_block(video_id, block_id)


@router.get(
    "/{video_id}/frames/{frame_id}/evidence",
    response_model=FrameEvidenceResponse,
    summary="Retrieve source frame evidence, clean board image URL, OCR text, and neighboring frames",
)
def get_frame_evidence(
    video_id: str,
    frame_id: str,
    user: UserProfileSchema | None = Depends(require_authenticated_user),
    settings: Settings = Depends(get_settings),
    service: NotesEditorService = Depends(get_notes_editor_service),
) -> FrameEvidenceResponse:
    assert_video_access(settings, user, video_id)
    return service.get_frame_evidence(video_id, frame_id)


@router.get(
    "/{video_id}/frames/{frame_id}/clean-image",
    summary="Serve clean teacher-free board composite image or safe original extracted frame fallback",
)
def get_clean_board_image(
    video_id: str,
    frame_id: str,
    user: UserProfileSchema | None = Depends(require_authenticated_user),
    settings: Settings = Depends(get_settings),
) -> FileResponse:
    safe_vid = validate_video_id(video_id)
    assert_video_access(settings, user, safe_vid)
    storage = NotesStorageService(settings)
    safe_fid = storage.validate_id(frame_id, "frame_id")
    clean_path = storage.clean_board_path(safe_vid, safe_fid, create=False)
    if clean_path.is_file() and clean_path.stat().st_size > 0:
        return FileResponse(
            path=str(clean_path),
            media_type="image/jpeg",
            headers={"Cache-Control": "private, max-age=300"},
        )
    frame_storage = FrameStorageService(settings)
    orig_path, media_type = frame_storage.resolve_frame_image_path(
        video_id=safe_vid,
        frame_id=safe_fid,
        kind="original",
    )
    return FileResponse(
        path=str(orig_path),
        media_type=media_type,
        headers={"Cache-Control": "private, max-age=300"},
    )


@router.post(
    "/{video_id}/editor/coverage/associate",
    response_model=NotesEditorMutationResponse,
    summary="Promote an excluded frame into reconstructed notes or attach it to an existing block",
)
def associate_coverage_frame(
    video_id: str,
    req: CoverageAssociateFrameRequest,
    user: UserProfileSchema | None = Depends(require_authenticated_user),
    settings: Settings = Depends(get_settings),
    service: NotesEditorService = Depends(get_notes_editor_service),
) -> NotesEditorMutationResponse:
    assert_video_access(settings, user, video_id)
    return service.associate_coverage_frame(video_id, req)


@router.post(
    "/{video_id}/pdf/ensure",
    response_model=PDFJobStatusResponse,
    summary="Ensure a verified up-to-date PDF exists in the requested mode before direct download",
)
def ensure_pdf_ready(
    video_id: str,
    req: PDFGenerationRequest | None = None,
    user: UserProfileSchema | None = Depends(require_authenticated_user),
    settings: Settings = Depends(get_settings),
    service: NotesJobService = Depends(get_notes_job_service),
) -> PDFJobStatusResponse:
    assert_video_access(settings, user, video_id)
    return service.ensure_pdf_ready(video_id, req)


@router.post(
    "/{video_id}/pdf/generate",
    response_model=PDFJobStatusResponse,
    status_code=status.HTTP_202_ACCEPTED,
    summary="Generate downloadable chronological A4 PDF notes (Board Exact / Original Snapshot / Hybrid)",
)
def generate_pdf(
    video_id: str,
    req: PDFGenerationRequest | None = None,
    user: UserProfileSchema | None = Depends(require_authenticated_user),
    settings: Settings = Depends(get_settings),
    service: NotesJobService = Depends(get_notes_job_service),
) -> PDFJobStatusResponse:
    assert_video_access(settings, user, video_id)
    return service.start_pdf_generation(video_id, req)


@router.post(
    "/{video_id}/pdf/regenerate",
    response_model=PDFJobStatusResponse,
    status_code=status.HTTP_202_ACCEPTED,
    summary="Explicitly regenerate PDF notes using latest manual corrections and selected mode",
)
def regenerate_pdf(
    video_id: str,
    req: PDFGenerationRequest | None = None,
    user: UserProfileSchema | None = Depends(require_authenticated_user),
    settings: Settings = Depends(get_settings),
    service: NotesJobService = Depends(get_notes_job_service),
) -> PDFJobStatusResponse:
    assert_video_access(settings, user, video_id)
    body = req or PDFGenerationRequest()
    body.force_regenerate = True
    return service.start_pdf_generation(video_id, body)


@router.get(
    "/{video_id}/pdf/status",
    response_model=PDFJobStatusResponse,
    summary="Get PDF generation job status and staleness check",
)
def get_pdf_status(
    video_id: str,
    user: UserProfileSchema | None = Depends(require_authenticated_user),
    settings: Settings = Depends(get_settings),
    service: NotesJobService = Depends(get_notes_job_service),
) -> PDFJobStatusResponse:
    assert_video_access(settings, user, video_id)
    return service.get_pdf_status(video_id)


@router.get(
    "/{video_id}/pdf/history",
    response_model=PDFHistoryResponse,
    summary="List persisted PDF generation history for a video",
)
def get_pdf_history(
    video_id: str,
    user: UserProfileSchema | None = Depends(require_authenticated_user),
    settings: Settings = Depends(get_settings),
    service: NotesJobService = Depends(get_notes_job_service),
) -> PDFHistoryResponse:
    assert_video_access(settings, user, video_id)
    return service.get_pdf_history(video_id)


@router.post(
    "/{video_id}/pdf/cancel",
    response_model=PDFJobStatusResponse,
    summary="Cancel an active PDF generation job safely",
)
def cancel_pdf_job(
    video_id: str,
    user: UserProfileSchema | None = Depends(require_authenticated_user),
    settings: Settings = Depends(get_settings),
    service: NotesJobService = Depends(get_notes_job_service),
) -> PDFJobStatusResponse:
    assert_video_access(settings, user, video_id)
    return service.cancel_pdf_job(video_id)


@router.post(
    "/{video_id}/pdf/retry",
    response_model=PDFJobStatusResponse,
    status_code=status.HTTP_202_ACCEPTED,
    summary="Retry failed or interrupted PDF generation safely",
)
def retry_pdf_job(
    video_id: str,
    user: UserProfileSchema | None = Depends(require_authenticated_user),
    settings: Settings = Depends(get_settings),
    service: NotesJobService = Depends(get_notes_job_service),
) -> PDFJobStatusResponse:
    assert_video_access(settings, user, video_id)
    return service.retry_pdf_job(video_id)


@router.get(
    "/{video_id}/pdf/preview",
    summary="Preview generated PDF inline in browser",
)
def preview_pdf(
    video_id: str,
    pdf_id: str | None = Query(default=None),
    mode: str | None = Query(default=None),
    user: UserProfileSchema | None = Depends(require_authenticated_user),
    settings: Settings = Depends(get_settings),
) -> FileResponse:
    assert_video_access(settings, user, video_id)
    storage = NotesStorageService(settings)
    item, pdf_path = storage.resolve_existing_pdf(video_id, pdf_id=pdf_id, output_mode=mode)
    return FileResponse(
        path=str(pdf_path),
        media_type="application/pdf",
        headers={
            "Content-Disposition": f'inline; filename="boardverse_{item.video_id[:8]}_{item.output_mode.value}.pdf"',
            "Cache-Control": "private, max-age=0, must-revalidate",
            "X-Content-Type-Options": "nosniff",
        },
    )


@router.get(
    "/{video_id}/pdf/download",
    summary="Download generated A4 PDF file",
)
def download_pdf(
    video_id: str,
    pdf_id: str | None = Query(default=None),
    mode: str | None = Query(default=None),
    user: UserProfileSchema | None = Depends(require_authenticated_user),
    settings: Settings = Depends(get_settings),
) -> FileResponse:
    assert_video_access(settings, user, video_id)
    storage = NotesStorageService(settings)
    item, pdf_path = storage.resolve_existing_pdf(video_id, pdf_id=pdf_id, output_mode=mode)
    filename = f"BoardVerse_Notes_{item.video_id[:8]}_{item.output_mode.value}.pdf"
    return FileResponse(
        path=str(pdf_path),
        media_type="application/pdf",
        filename=filename,
        headers={
            "Content-Disposition": f'attachment; filename="{filename}"',
            "Cache-Control": "no-store",
        },
    )
