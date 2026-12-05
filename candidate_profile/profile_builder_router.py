import logging
from dataclasses import asdict

from fastapi import APIRouter, Depends, File, HTTPException, UploadFile
from sqlalchemy import desc, select
from sqlalchemy.orm import Session

import shared.queue as background_queue
from api.openapi import error_responses
from api.schemas.requests.profiles import ProfileSessionCreate, ProfileUpdate
from api.schemas.responses.profiles import (
    CurrentProfileResponse,
    ProfileFileUploadResponse,
    ProfileSessionDetailResponse,
    ProfileSessionResponse,
)
from auth.security import get_current_user
from candidate_profile.profile_builder import extract_profile
from candidate_profile.profile_service import (
    apply_profile_edits,
    begin_profile_write,
    get_owned_profile,
    merge_profile_values,
)
from shared.database import SessionLocal, get_db
from shared.document_text import DOCX_CONTENT_TYPE, DocumentTextError, extract_docx_text
from shared.models import (
    ProcessingJob,
    ProcessingJobStatus,
    ProcessingJobType,
    ProfileFileStatus,
    ProfileFragment,
    ProfileSession,
    ProfileSessionStatus,
    User,
    UserFile,
    UserProfile,
)
from shared.processing_service import (
    fail_processing_job,
    start_processing_job,
)
from shared.retry import is_transient_failure

router = APIRouter(prefix="")
logger = logging.getLogger("tip-api")

SUPPORTED_PROFILE_CONTENT_TYPES = {
    "application/pdf",
    DOCX_CONTENT_TYPE,
    "text/plain",
    "text/markdown",
    "text/x-markdown",
}


def _extract_docx_text(content: bytes) -> str:
    try:
        return extract_docx_text(content)
    except DocumentTextError as error:
        raise HTTPException(422, str(error)) from error


async def _run_profile_session(
    session_id: str, user_id: str, processing_job_id: str, *,
    db: Session | None = None, retry_transient: bool = False,
) -> None:
    db = db if db is not None else SessionLocal()
    file_ids = []
    try:
        session = db.get(ProfileSession, session_id)
        if session is None or session.user_id != user_id:
            raise ValueError("Profile session not found")
        start_processing_job(db, processing_job_id)
        session.status = ProfileSessionStatus.PROCESSING
        db.commit()
        files = db.execute(
            select(UserFile).where(UserFile.session_id == session_id).order_by(UserFile.created_at, UserFile.id)
        ).scalars().all()
        file_ids = [file.id for file in files]
        saved_fragments = db.execute(
            select(ProfileFragment)
            .where(ProfileFragment.file_id.in_(file_ids))
            .order_by(ProfileFragment.created_at, ProfileFragment.id)
        ).scalars().all()
        saved_by_file = {fragment.file_id: fragment.data for fragment in saved_fragments}
        inputs = [(file.id, file.filename, file.content, file.status) for file in files]
        output_language = session.output_language
        for file in files:
            if file.status != ProfileFileStatus.COMPLETED:
                file.status = ProfileFileStatus.PROCESSING
                file.error = None
        db.commit()

        fragments = []
        new_fragments = {}
        for file_id, filename, content, status in inputs:
            if status == ProfileFileStatus.COMPLETED and file_id in saved_by_file:
                fragments.append({"data": saved_by_file[file_id], "evidence_type": "extracted"})
                continue
            extracted = await extract_profile(
                {"content": content, "name": filename},
                output_language=output_language,
            )
            fragment_data = {
                "name": extracted.Name,
                "email": extracted.Email,
                "phone": extracted.Phone,
                "location": extracted.Location,
                "linkedin": extracted.LinkedIn,
                "tagline": extracted.Tagline,
                "summary": extracted.Summary,
                "soft_skills": extracted.SoftSkills,
                "core_competences": extracted.CoreCompetences,
                "additional_informations": extracted.AdditionalInformations,
                "certifications": [asdict(item) for item in extracted.Certifications],
                "work_experiences": [asdict(item) for item in extracted.WorkExperiences],
                "education": [asdict(item) for item in extracted.Education],
                "total_years_of_experience": extracted.TotalYearsOfExperience,
                "preferred_job_titles": extracted.PreferredJobTitles,
                "preferred_locations": extracted.PreferredLocations,
                "skills": [asdict(item) for item in extracted.Skills],
                "languages": extracted.Languages,
                "source": filename,
            }
            new_fragments[file_id] = fragment_data
            fragments.append({"data": fragment_data, "evidence_type": "extracted"})

        db.rollback()
        begin_profile_write(db)
        session = db.execute(
            select(ProfileSession).where(ProfileSession.id == session_id).with_for_update()
        ).scalar_one()
        profile = (
            get_owned_profile(db, user_id, session.profile_id, for_update=True)
            if session.profile_id else None
        )
        if session.profile_id and profile is None:
            raise ValueError("Session profile was deleted")
        merged, evidence = merge_profile_values(
            profile.data if profile else {}, profile.evidence if profile else {}, fragments
        )
        if profile is None:
            profile = UserProfile(
                user_id=user_id, data=merged, evidence=evidence, output_language=session.output_language
            )
            db.add(profile)
            db.flush()
            session.profile_id = profile.id
        else:
            profile.data = merged
            profile.evidence = evidence
        for file in db.execute(select(UserFile).where(UserFile.id.in_(file_ids))).scalars():
            if file.id in new_fragments:
                db.add(ProfileFragment(file_id=file.id, data=new_fragments[file.id], evidence_type="extracted"))
            file.status = ProfileFileStatus.COMPLETED
            file.error = None
        db.flush()
        remaining = db.execute(
            select(UserFile.id).where(
                UserFile.session_id == session_id, UserFile.status != ProfileFileStatus.COMPLETED
            ).limit(1)
        ).first()
        session.status = ProfileSessionStatus.PROCESSING if remaining else ProfileSessionStatus.COMPLETED
        processing_job = db.get(ProcessingJob, processing_job_id)
        if processing_job is None:
            raise ValueError("Processing job not found")
        processing_job.status = ProcessingJobStatus.DONE
        processing_job.result_id = profile.id
        processing_job.error = None
        db.commit()
    except Exception as ex:
        logger.exception("Profile processing failed", extra={"processing_job_id": processing_job_id})
        db.rollback()
        if retry_transient and is_transient_failure(ex):
            raise
        begin_profile_write(db)
        session = db.execute(
            select(ProfileSession).where(ProfileSession.id == session_id).with_for_update()
        ).scalar_one_or_none()
        if session:
            session.status = ProfileSessionStatus.FAILED
        for file in db.execute(select(UserFile).where(UserFile.id.in_(file_ids))).scalars():
            if file.status != ProfileFileStatus.COMPLETED:
                file.status = ProfileFileStatus.FAILED
                file.error = "Profile processing failed"
        if session and db.execute(
            select(UserFile.id).where(
                UserFile.session_id == session_id, UserFile.status == ProfileFileStatus.PENDING,
                UserFile.id.not_in(file_ids),
            ).limit(1)
        ).first():
            session.status = ProfileSessionStatus.PROCESSING
        db.commit()
        fail_processing_job(db, processing_job_id, "Profile processing failed")
    finally:
        db.close()


@router.post(
    "/profile/sessions",
    response_model=ProfileSessionResponse,
    status_code=201,
    summary="Create a profile session",
    description="Creates an authenticated user's profile-building session with the selected output language.",
    tags=["Profile Processing"],
    responses=error_responses(401, 422, 500),
)
def create_profile_session(
    payload: ProfileSessionCreate = ProfileSessionCreate(),
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    session = ProfileSession(user_id=current_user.id, output_language=payload.output_language)
    db.add(session)
    db.commit()
    db.refresh(session)
    return {"id": session.id, "status": session.status.value, "output_language": session.output_language}


@router.post(
    "/profile/sessions/{session_id}/files",
    response_model=ProfileFileUploadResponse,
    status_code=202,
    summary="Upload a profile source file",
    description="Accepts a supported profile document up to 10 MiB and starts background extraction.",
    tags=["Profile Processing"],
    responses=error_responses(401, 404, 409, 422, 500, 502, 503),
)
async def upload_profile_file(
    session_id: str,
    file: UploadFile = File(..., json_schema_extra={"format": "binary"}),
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    session = db.get(ProfileSession, session_id)
    if not session or session.user_id != current_user.id:
        raise HTTPException(404, "Profile session not found")
    if session.profile_id and get_owned_profile(db, current_user.id, session.profile_id) is None:
        raise HTTPException(409, "Session profile was deleted; create a new session")
    content_type = (file.content_type or "").split(";", 1)[0].strip().lower()
    if content_type not in SUPPORTED_PROFILE_CONTENT_TYPES:
        raise HTTPException(422, "Unsupported file type")
    content = await file.read()
    if len(content) > 10 * 1024 * 1024:
        raise HTTPException(422, "File exceeds maximum size")
    text_content = (
        _extract_docx_text(content) if content_type == DOCX_CONTENT_TYPE else content.decode("utf-8", errors="replace")
    )
    queue = await background_queue.connect_queue()
    try:
        begin_profile_write(db)
        session = db.execute(
            select(ProfileSession).where(ProfileSession.id == session_id).with_for_update()
            .execution_options(populate_existing=True)
        ).scalar_one()
        if session.profile_id and get_owned_profile(db, current_user.id, session.profile_id, for_update=True) is None:
            raise HTTPException(409, "Session profile was deleted; create a new session")
        session.status = ProfileSessionStatus.PROCESSING
        user_file = UserFile(
            user_id=current_user.id,
            session_id=session.id,
            filename=file.filename or "document",
            content_type=file.content_type,
            content=text_content,
        )
        db.add(user_file)
        processing_job = ProcessingJob(user_id=current_user.id, job_type=ProcessingJobType.PROFILE_BUILD)
        db.flush()
        outbox = background_queue.persist_work(db, processing_job, "profile", {
            "session_id": session.id, "user_id": current_user.id, "file_id": user_file.id,
        })
        response = {"file_id": user_file.id, "processing_job_id": processing_job.id, "status": "pending"}
        await background_queue.publish_work(queue, db, outbox)
    finally:
        await queue.aclose()
    return response


@router.get(
    "/profile/sessions/{session_id}",
    response_model=ProfileSessionDetailResponse,
    status_code=200,
    summary="Get a profile session",
    description="Returns the session state and processing state for each uploaded file.",
    tags=["Profile Processing"],
    responses=error_responses(401, 404, 500),
)
def get_profile_session(session_id: str, current_user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    session = db.get(ProfileSession, session_id)
    if not session or session.user_id != current_user.id:
        raise HTTPException(404, "Profile session not found")
    files = db.execute(select(UserFile).where(UserFile.session_id == session.id)).scalars().all()
    return {
        "id": session.id,
        "status": session.status.value,
        "output_language": session.output_language,
        "files": [{"id": item.id, "status": item.status.value, "error": item.error} for item in files],
    }


@router.get(
    "/profile",
    response_model=CurrentProfileResponse,
    status_code=200,
    summary="Get the current profile",
    description="Returns the authenticated user's latest active profile.",
    tags=["Profiles"],
    responses=error_responses(401, 404, 500),
)
def get_profile(current_user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    profile = (
        db.execute(
            select(UserProfile)
            .where(
                UserProfile.user_id == current_user.id,
                UserProfile.deleted_at.is_(None),
            )
            .order_by(desc(UserProfile.created_at), desc(UserProfile.id))
        )
        .scalars()
        .first()
    )
    if profile is None:
        raise HTTPException(status_code=404, detail="Profile not found")
    return {
        "id": profile.id,
        "user_id": profile.user_id,
        "data": profile.data,
        "output_language": profile.output_language,
        "label": profile.label,
    }


@router.post(
    "/profile",
    response_model=CurrentProfileResponse,
    status_code=201,
    summary="Create a profile",
    description="Creates a profile for the authenticated user.",
    tags=["Profiles"],
    responses=error_responses(401, 422, 500),
)
def create_profile(
    payload: ProfileUpdate, current_user: User = Depends(get_current_user), db: Session = Depends(get_db)
):
    profile = UserProfile(
        user_id=current_user.id, data={}, evidence={}, output_language=payload.output_language, label=payload.label
    )
    db.add(profile)
    apply_profile_edits(profile, payload.data, payload.output_language, payload.label)
    db.commit()
    db.refresh(profile)
    return {
        "id": profile.id,
        "user_id": profile.user_id,
        "data": profile.data,
        "output_language": profile.output_language,
        "label": profile.label,
    }


@router.put(
    "/profile/{profile_id}",
    response_model=CurrentProfileResponse,
    status_code=200,
    summary="Update a profile",
    description="Updates an active profile owned by the authenticated user.",
    tags=["Profiles"],
    responses=error_responses(401, 404, 422, 500),
)
def update_profile(
    profile_id: str,
    payload: ProfileUpdate,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    begin_profile_write(db)
    profile = get_owned_profile(db, current_user.id, profile_id, for_update=True)
    if profile is None:
        raise HTTPException(404, "Profile not found")
    apply_profile_edits(profile, payload.data, payload.output_language, payload.label)
    db.commit()
    db.refresh(profile)
    return {
        "id": profile.id,
        "user_id": profile.user_id,
        "data": profile.data,
        "output_language": profile.output_language,
        "label": profile.label,
    }
