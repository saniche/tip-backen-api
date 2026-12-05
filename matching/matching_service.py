from dataclasses import dataclass, field

from sqlalchemy import desc, select
from sqlalchemy.orm import Session

from candidate_profile.profile_service import resolve_profile
from jobs.criteria import to_matching_groups
from matching.job_matching import build_match_result
from matching.llm_matching import JobData, get_llm_match_output
from shared.models import Job, JobMatchingResult, MatchReport, UserProfile


@dataclass
class MatchReportResult:
    id: str
    job_id: str
    score: int | None
    eligible: bool
    breakdown: dict | None = None
    rank: int | None = None
    explanation: dict | None = None


@dataclass
class MatchReportView:
    id: str
    user_id: str
    profile_id: str
    results: list[MatchReportResult] = field(default_factory=list)


def _job_data(job: Job) -> JobData:
    # Typed criteria: hard constraints take the strict qualification path, the rest the skill path.
    required = to_matching_groups(job.required)
    desirable = to_matching_groups(job.desirable)
    if isinstance(required, list):
        # Flat requirements have no qualification/skill split; keep them on the flexible skill path.
        required = {"qualifications": [], "skills": required}
    if isinstance(desirable, list):
        desirable = {"qualifications": [], "skills": desirable}
    return JobData(
        title=job.title,
        required=required,
        desirable=desirable,
        tools_and_technologies=job.tools_and_technologies,
        key_responsibilities=job.key_responsibilities,
        company=job.company,
        location=job.location,
        salary=job.salary,
        url=job.url,
        source=job.source,
        summary=job.summary,
    )


def _view(report: MatchReport, results: list[JobMatchingResult]) -> MatchReportView:
    return MatchReportView(
        id=report.id,
        user_id=report.user_id,
        profile_id=report.profile_id,
        results=[
            MatchReportResult(
                id=result.id,
                job_id=result.job_id,
                score=int(result.score) if result.score is not None else None,
                eligible=result.eligible,
                breakdown=result.breakdown,
                rank=result.rank,
                explanation=result.llm_match_output,
            )
            for result in sorted(
                results,
                key=lambda item: (
                    item.rank or 0,
                    item.score is None,
                    -(item.score or 0),
                ),
            )
        ],
    )


def create_pending_match_report(
    db: Session, user_id: str, job_ids: list[str], profile_id: str | None = None, *, commit: bool = True
) -> MatchReport:
    if not job_ids:
        raise ValueError("At least one job id is required")
    profile = resolve_profile(db, user_id, profile_id)
    jobs = {job.id: job for job in db.execute(select(Job).where(Job.id.in_(job_ids))).scalars().all()}
    if any(job_id not in jobs for job_id in job_ids):
        raise ValueError("Job not found")
    if any(job.status != "completed" for job in jobs.values()):
        raise ValueError("Job processing has not completed")

    report = MatchReport(user_id=user_id, profile_id=profile_id or profile.id, status="pending", rules_version="v2")
    db.add(report)
    if commit:
        db.commit()
        db.refresh(report)
    else:
        db.flush()
    return report


async def process_match_report(
    db: Session, report_id: str, user_id: str, job_ids: list[str], *, commit: bool = True
) -> MatchReportView:
    report = db.get(MatchReport, report_id)
    if report is None or report.user_id != user_id:
        raise ValueError("Match report not found")
    profile = db.get(UserProfile, report.profile_id)
    if profile is None or profile.user_id != user_id:
        raise ValueError("Profile not found")
    jobs = {job.id: job for job in db.execute(select(Job).where(Job.id.in_(job_ids))).scalars().all()}
    if any(job_id not in jobs for job_id in job_ids):
        raise ValueError("Job not found")

    prepared = []
    for job_id in job_ids:
        job = jobs[job_id]
        job_data = _job_data(job)
        llm_output = await get_llm_match_output(profile.data, job_data)
        scored = build_match_result(llm_output, job_data)
        prepared.append((job, llm_output, scored))

    persisted = []
    for job, llm_output, scored in prepared:
        result = JobMatchingResult(
            report_id=report.id,
            user_id=user_id,
            job_id=job.id,
            profile_id=profile.id,
            score=scored.score,
            eligible=scored.eligible,
            scoring_status=scored.scoring_status,
            breakdown={"groups": scored.breakdown, "effective_weights": scored.effective_weights},
            llm_match_output=llm_output.model_dump(mode="json"),
            profile_snapshot=dict(profile.data),
            job_snapshot={
                "id": job.id,
                "title": job.title,
                "company": job.company,
                "location": job.location,
                "required": job.required,
                "desirable": job.desirable,
                "tools_and_technologies": job.tools_and_technologies,
            },
            rules_version="v2",
        )
        db.add(result)
        persisted.append(result)
    for rank, result in enumerate(
        sorted(persisted, key=lambda item: (item.score is None, -(item.score or 0))),
        start=1,
    ):
        result.rank = rank
    report.status = "completed"
    if commit:
        db.commit()
    else:
        db.flush()
    return _view(report, persisted)


async def create_match_report(
    db: Session, user_id: str, job_ids: list[str], profile_id: str | None = None
) -> MatchReportView:
    report = create_pending_match_report(db, user_id, job_ids, profile_id)
    try:
        return await process_match_report(db, report.id, user_id, job_ids)
    except Exception:
        db.rollback()
        persisted_report = db.get(MatchReport, report.id)
        if persisted_report is not None:
            db.delete(persisted_report)
            db.commit()
        raise


def list_match_reports(db: Session, user_id: str) -> list[MatchReportView]:
    reports = (
        db.execute(select(MatchReport).where(MatchReport.user_id == user_id).order_by(desc(MatchReport.created_at)))
        .scalars()
        .all()
    )
    return [
        _view(
            report,
            db.execute(select(JobMatchingResult).where(JobMatchingResult.report_id == report.id)).scalars().all(),
        )
        for report in reports
    ]


def get_match_report(db: Session, user_id: str, report_id: str) -> MatchReportView:
    report = db.get(MatchReport, report_id)
    if report is None or report.user_id != user_id:
        raise PermissionError("Forbidden")
    results = db.execute(select(JobMatchingResult).where(JobMatchingResult.report_id == report.id)).scalars().all()
    return _view(report, results)
