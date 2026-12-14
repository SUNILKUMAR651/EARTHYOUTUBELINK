from fastapi import APIRouter, Depends, status

from app.config import Settings, get_settings
from app.schemas.project_schema import ProjectDraftSchema
from app.services.project_service import ProjectService

router = APIRouter(prefix="/projects", tags=["Projects"])


def get_project_service(
    settings: Settings = Depends(get_settings),
) -> ProjectService:
    return ProjectService(settings)


@router.get(
    "",
    response_model=list[ProjectDraftSchema],
    summary="List persisted projects and recover existing backend uploads",
)
def list_projects(
    service: ProjectService = Depends(get_project_service),
) -> list[ProjectDraftSchema]:
    return service.list_projects()


@router.post(
    "",
    response_model=ProjectDraftSchema,
    status_code=status.HTTP_200_OK,
    summary="Save or update a project draft on the backend",
)
def upsert_project(
    project: ProjectDraftSchema,
    service: ProjectService = Depends(get_project_service),
) -> ProjectDraftSchema:
    return service.upsert_project(project)


@router.delete(
    "/{project_id}",
    summary="Remove a project entry without deleting underlying uploaded videos",
)
def delete_project(
    project_id: str,
    service: ProjectService = Depends(get_project_service),
) -> dict:
    return service.delete_project(project_id)


@router.post(
    "/recover-uploads",
    response_model=list[ProjectDraftSchema],
    summary="Restore any dismissed backend uploads into My Projects without altering video files",
)
def recover_uploaded_projects(
    service: ProjectService = Depends(get_project_service),
) -> list[ProjectDraftSchema]:
    return service.recover_dismissed_uploads()
