from fastapi import APIRouter, Depends, status

from app.config import Settings, get_settings
from app.dependencies.auth import assert_project_access, require_authenticated_user
from app.schemas.auth_schema import UserProfileSchema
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
    summary="List persisted projects owned by the authenticated user",
)
def list_projects(
    user: UserProfileSchema | None = Depends(require_authenticated_user),
    service: ProjectService = Depends(get_project_service),
) -> list[ProjectDraftSchema]:
    return service.list_projects(
        owner_user_id=user.id if user else None,
        enforce_owner=user is not None,
    )


@router.post(
    "",
    response_model=ProjectDraftSchema,
    status_code=status.HTTP_200_OK,
    summary="Save or update a project draft on the backend",
)
def upsert_project(
    project: ProjectDraftSchema,
    user: UserProfileSchema | None = Depends(require_authenticated_user),
    service: ProjectService = Depends(get_project_service),
) -> ProjectDraftSchema:
    return service.upsert_project(
        project,
        owner_user_id=user.id if user else None,
        enforce_owner=user is not None,
    )


@router.delete(
    "/{project_id}",
    summary="Remove a project entry without deleting underlying uploaded videos",
)
def delete_project(
    project_id: str,
    user: UserProfileSchema | None = Depends(require_authenticated_user),
    settings: Settings = Depends(get_settings),
    service: ProjectService = Depends(get_project_service),
) -> dict:
    assert_project_access(settings, user, project_id)
    return service.delete_project(
        project_id,
        owner_user_id=user.id if user else None,
        enforce_owner=user is not None,
    )


@router.post(
    "/recover-uploads",
    response_model=list[ProjectDraftSchema],
    summary="Restore any dismissed owned backend uploads into My Projects without altering video files",
)
def recover_uploaded_projects(
    user: UserProfileSchema | None = Depends(require_authenticated_user),
    service: ProjectService = Depends(get_project_service),
) -> list[ProjectDraftSchema]:
    return service.recover_dismissed_uploads(
        owner_user_id=user.id if user else None,
        enforce_owner=user is not None,
    )
