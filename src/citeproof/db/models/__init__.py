"""Các model ORM; import module model tại đây để đăng ký lên Base.metadata."""

from citeproof.db.models.agents import AgentRun
from citeproof.db.models.auth import (
    ApiToken,
    Invite,
    LoginAttempt,
    PasswordResetToken,
    WebSession,
)
from citeproof.db.models.citations import Citation, CitationLink, Claim
from citeproof.db.models.documents import Document
from citeproof.db.models.feedback import Feedback
from citeproof.db.models.jobs import Job
from citeproof.db.models.llm import LLMCacheEntry, LLMCall, MetadataCacheEntry
from citeproof.db.models.oai import OaiHarvestState, OaiRecord
from citeproof.db.models.references import ReferenceCheck, ReferenceEntry, Work
from citeproof.db.models.retrieval import RetrievalResult
from citeproof.db.models.runs import ClaimVerification, Evidence, VerificationRun
from citeproof.db.models.sources import SourceChunk, SourceFile
from citeproof.db.models.usage import UsageEvent
from citeproof.db.models.users import User

__all__ = [
    "AgentRun",
    "ApiToken",
    "Citation",
    "CitationLink",
    "Claim",
    "ClaimVerification",
    "Document",
    "Evidence",
    "Feedback",
    "Invite",
    "Job",
    "LLMCacheEntry",
    "LLMCall",
    "LoginAttempt",
    "MetadataCacheEntry",
    "OaiHarvestState",
    "OaiRecord",
    "PasswordResetToken",
    "ReferenceCheck",
    "ReferenceEntry",
    "RetrievalResult",
    "SourceChunk",
    "SourceFile",
    "UsageEvent",
    "User",
    "VerificationRun",
    "WebSession",
    "Work",
]
