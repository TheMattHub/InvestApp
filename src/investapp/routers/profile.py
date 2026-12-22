from fastapi import APIRouter, HTTPException

from investapp.models import ProfileFitSummary, SavedProfileResponse, UserProfile
from investapp.services import exclusions
from investapp.services.profile import ProfileService
from investapp.storage import AppRepository

router = APIRouter(prefix="/api/profile", tags=["profile"])
profile_service = ProfileService()
repository = AppRepository()


@router.post("/fit", response_model=ProfileFitSummary)
def profile_fit(profile: UserProfile) -> ProfileFitSummary:
    return profile_service.summarize_fit(profile)


@router.put("/default", response_model=SavedProfileResponse)
def save_default_profile(profile: UserProfile) -> SavedProfileResponse:
    updated_at = repository.save_profile(profile)
    exclusions.refresh_soon(repository)
    fit_summary = profile_service.summarize_fit(profile)

    return SavedProfileResponse(
        profile_id="default",
        updated_at=updated_at,
        profile=profile,
        fit_summary=fit_summary,
    )


@router.get("/default", response_model=SavedProfileResponse)
def get_default_profile() -> SavedProfileResponse:
    stored_profile = repository.get_profile()
    if stored_profile is None:
        raise HTTPException(status_code=404, detail="No saved profile found.")

    profile, updated_at = stored_profile
    fit_summary = profile_service.summarize_fit(profile)

    return SavedProfileResponse(
        profile_id="default",
        updated_at=updated_at,
        profile=profile,
        fit_summary=fit_summary,
    )
