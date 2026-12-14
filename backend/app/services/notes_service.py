from app.config import Settings
from app.schemas.notes_schema import NotesResponse
from app.services.notes_job_service import NotesJobService


class NotesService:
    """Facade for Phase 2 backward-compatible notes summary integrated with Phase 6 reconstruction & PDF state."""

    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self.job_service = NotesJobService(settings)

    def get_notes(self, video_id: str) -> NotesResponse:
        return self.job_service.get_notes_summary_response(video_id)
