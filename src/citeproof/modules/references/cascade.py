"""Chuỗi tra cứu tất định của S3 (spec §7.3, QĐ-19; `07a` §4.3.5).

Thứ tự cho một mục:
1. Không có tiêu đề lẫn DOI hợp lệ → `PARSE_FAILED`, không tra.
2. `WEB`, `THESIS`, `OTHER` không có DOI → `UNSUPPORTED_TYPE`, không tra (độ phủ kém, "chưa
   tìm thấy" sẽ gây hiểu lầm). Có DOI thì luôn tra.
3. Có DOI → Crossref theo DOI, rồi OpenAlex theo DOI.
4. Chưa có ứng viên được chấp nhận và bài có tiêu đề → tìm Crossref (bibliographic), OpenAlex,
   Semantic Scholar theo thứ tự; dừng ở nguồn đầu tiên có ứng viên được chấp nhận và không lệch
   trường nào. Ứng viên lệch được giữ làm dự phòng (ít trường lệch nhất, rồi điểm cao nhất, hòa
   thì nguồn trước) và chỉ dùng khi không nguồn nào (kể cả nguồn trong nước) khớp hẳn. Ứng viên
   không lệch nhưng thiếu đúng trường mà dự phòng lệch (bản ghi không ghi năm) không thay được
   dự phòng. Không có
   tiêu đề thì không tìm kiếm: truy vấn rỗng không gọi API nào nên không được tính là đã tra.
5. Nguồn trong nước (chức năng #2: chỉ mục OAI, kho DSpace, OpenSearch, CORE) khi gateway có:
   sau bước 4 nếu tài liệu có chữ riêng của tiếng Việt; luận văn tiếng Việt không có DOI (hoặc
   ghi "luận văn"/"luận án") chỉ tra ở các nguồn này và, nếu không khớp, vẫn là
   `UNSUPPORTED_TYPE` như trước. Bản ghi trong nước không có DOI nên chỉ được nhận khi họ tác
   giả đầu khớp và năm lệch không quá 1 (khi bài có các trường đó): tiêu đề luận văn cùng chủ đề
   thường gần trùng nhau.

`sources_searched` gồm nguồn có ít nhất một lần tra thành công trong mục này (`ok` hoặc
`not_found`, kể cả lấy từ cache), nên nguồn của bản ghi được chấp nhận luôn có mặt (PRD §4.5.2:
`MATCHED` kèm nguồn đã tra); `sources_failed` gồm nguồn có một lần lỗi hay bị ngắt mạch. Một
nguồn tra được một phần nằm ở cả hai danh sách. Không nguồn nào tra thành công →
`LOOKUP_FAILED`, không bao giờ `NOT_FOUND_IN_SEARCHED_SOURCES` với danh sách rỗng (CHECK
`not_found_needs_sources`).

Lỗi của nguồn đã thành kết quả `error` trong gateway; lỗi khác (lỗi lập trình, DB, cache)
lan ra ngoài để stage lỗi.
"""

import re
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Protocol
from uuid import UUID

from citeproof.core.domain import ParsedReference
from citeproof.core.enums import ReferenceStatus, RefType, ResolvedBy
from citeproof.integrations.metadata import SOURCES, LookupOutcome, MetadataGateway, WorkRecord
from citeproof.integrations.metadata.base import SEARCH_AUTHORS
from citeproof.modules.references.matcher import (
    BestMatch,
    MatchResult,
    first_author_matches,
    pick_best,
)
from citeproof.modules.references.normalize import looks_vietnamese, normalize_doi, title_norm
from citeproof.parsing.references import fold
from citeproof.pipeline.config import RunInfo

DOI_SOURCES: tuple[str, ...] = ("crossref", "openalex")
UNSUPPORTED_WITHOUT_DOI = frozenset({RefType.WEB, RefType.THESIS, RefType.OTHER})
_SUCCESS = frozenset({"ok", "not_found"})


@dataclass(frozen=True)
class ReferenceEntryView:
    """Một `reference_entries` đã đọc cho S3 (trường đã parse ở S2, dạng NFC)."""

    id: UUID
    raw_text: str
    parsed: ParsedReference
    ref_type: RefType


@dataclass(frozen=True)
class CascadeResult:
    status: ReferenceStatus
    record: WorkRecord | None
    match: MatchResult | None
    sources_searched: tuple[str, ...]
    sources_failed: tuple[str, ...]
    needs_user_review: bool
    close_call: bool


class ReferenceResolver(Protocol):
    async def resolve(
        self, entry: ReferenceEntryView, prior: CascadeResult | None
    ) -> CascadeResult: ...


@dataclass(frozen=True)
class EscalationResult:
    """Kết quả sau bước leo thang (A1, Task 25): kết quả cuối và ai quyết định nó."""

    result: CascadeResult
    agent_run_id: UUID | None
    resolved_by: ResolvedBy


class ReferenceEscalation(Protocol):
    async def maybe_resolve(
        self,
        entry: ReferenceEntryView,
        prior: CascadeResult,
        info: RunInfo,
        gateway: MetadataGateway,
    ) -> EscalationResult | None:
        """None: agent không chạy, giữ `prior`.

        `gateway` là gateway của lần chạy S3 (cùng bộ ngắt mạch với chuỗi tra cứu).
        """
        ...


def match_status(match: MatchResult) -> ReferenceStatus:
    return ReferenceStatus.METADATA_MISMATCH if match.mismatches else ReferenceStatus.MATCHED


def _fixed(status: ReferenceStatus) -> CascadeResult:
    """Kết quả không tra nguồn nào (`PARSE_FAILED`, `UNSUPPORTED_TYPE`)."""
    return CascadeResult(
        status=status,
        record=None,
        match=None,
        sources_searched=(),
        sources_failed=(),
        needs_user_review=False,
        close_call=False,
    )


class _SourceTally:
    """Nguồn đã tra thành công và nguồn lỗi trong một mục, theo thứ tự `SOURCES`."""

    def __init__(self, order: Iterable[str]) -> None:
        self._order = tuple(order)
        self._ok: set[str] = set()
        self._failed: set[str] = set()

    def add(self, outcome: LookupOutcome) -> None:
        target = self._ok if outcome.status in _SUCCESS else self._failed
        target.add(outcome.source)

    @property
    def searched(self) -> tuple[str, ...]:
        return tuple(s for s in self._order if s in self._ok)

    @property
    def failed(self) -> tuple[str, ...]:
        return tuple(s for s in self._order if s in self._failed)


class CascadeResolver:
    """Chuỗi tra cứu tuần tự qua `MetadataGateway` (một gateway cho mỗi lần chạy S3)."""

    def __init__(self, gateway: MetadataGateway) -> None:
        self._gateway = gateway
        available = set(gateway.sources)
        self._order = tuple(s for s in SOURCES if s in available)
        self._domestic = tuple(s for s in gateway.sources if s not in SOURCES)

    async def resolve(
        self, entry: ReferenceEntryView, prior: CascadeResult | None
    ) -> CascadeResult:
        """Kết quả tra cứu của một mục; `prior` không dùng (chuỗi tra luôn chạy từ đầu)."""
        ref = entry.parsed
        doi = normalize_doi(ref.doi)
        has_title = bool(ref.title and title_norm(ref.title))
        if not has_title and doi is None:
            return _fixed(ReferenceStatus.PARSE_FAILED)
        domestic_thesis = (
            doi is None
            and entry.ref_type is RefType.THESIS
            and bool(self._domestic)
            and _vietnamese_thesis(entry)
        )
        if doi is None and entry.ref_type in UNSUPPORTED_WITHOUT_DOI and not domestic_thesis:
            return _fixed(ReferenceStatus.UNSUPPORTED_TYPE)
        tally = _SourceTally(self._order + self._domestic)
        if doi is not None:
            for source in (s for s in DOI_SOURCES if s in self._order):
                outcome = await self._gateway.by_doi(source, doi)
                tally.add(outcome)
                best = pick_best(ref, outcome.records)
                if best is not None:
                    return _found(best, tally)
        # Ứng viên lệch trường không dừng chuỗi tra: nguồn sau có thể có bản ghi khớp hẳn (bản
        # đăng lại năm khác trên Crossref, bản gốc trên OpenAlex). Giữ ứng viên lệch tốt nhất
        # làm dự phòng.
        fallback: BestMatch | None = None
        if has_title and not domestic_thesis:
            for source in self._order:
                outcome = await self._gateway.search(source, ref)
                tally.add(outcome)
                best = pick_best(ref, outcome.records)
                if best is not None:
                    if not best.result.mismatches:
                        if _settles(best, fallback):
                            return _found(best, tally)
                        continue
                    fallback = _better(fallback, best)
        vietnamese = looks_vietnamese(ref.title, ref.venue, *ref.authors[:SEARCH_AUTHORS])
        if has_title and self._domestic and (domestic_thesis or vietnamese):
            for source in self._domestic:
                outcome = await self._gateway.search(source, ref)
                tally.add(outcome)
                best = pick_best(ref, outcome.records)
                if best is not None and _domestic_match(ref, best.record):
                    if not best.result.mismatches:
                        if _settles(best, fallback):
                            return _found(best, tally)
                        continue
                    fallback = _better(fallback, best)
        if fallback is not None:
            return _found(fallback, tally)
        if domestic_thesis:
            # Như trước khi có nguồn trong nước: không có bản ghi đáng tin thì không báo
            # "không tìm thấy" (dễ hiểu nhầm là luận văn bịa) mà giữ `UNSUPPORTED_TYPE`.
            return _fixed(ReferenceStatus.UNSUPPORTED_TYPE)
        status = (
            ReferenceStatus.NOT_FOUND_IN_SEARCHED_SOURCES
            if tally.searched
            else ReferenceStatus.LOOKUP_FAILED
        )
        return CascadeResult(
            status=status,
            record=None,
            match=None,
            sources_searched=tally.searched,
            sources_failed=tally.failed,
            needs_user_review=False,
            close_call=False,
        )


_THESIS_WORDS = re.compile(r"\bluan (van|an)\b")


def _vietnamese_thesis(entry: ReferenceEntryView) -> bool:
    ref = entry.parsed
    if looks_vietnamese(ref.title, ref.venue, *ref.authors[:SEARCH_AUTHORS]):
        return True
    return _THESIS_WORDS.search(fold(entry.raw_text)) is not None


def _domestic_match(ref: ParsedReference, record: WorkRecord) -> bool:
    """Bản ghi trong nước (không DOI) chỉ được nhận khi họ tác giả đầu và năm (±1) khớp."""
    author_known = bool(ref.authors and record.authors)
    if author_known and not first_author_matches(ref.authors[0], record.authors[0]):
        return False
    return ref.year is None or record.year is None or abs(ref.year - record.year) <= 1


def _settles(clean: BestMatch, fallback: BestMatch | None) -> bool:
    """Ứng viên không lệch trường nào có thay được ứng viên lệch đã giữ không.

    Trường chỉ bị báo lệch khi cả hai phía có giá trị, nên bản ghi thiếu đúng trường mà dự phòng
    lệch (không ghi năm, không có tác giả) không chứng minh bài ghi đúng: giữ dự phòng.
    """
    if fallback is None:
        return True
    record = clean.record
    present = {
        "title": True,
        "authors": bool(record.authors),
        "year": record.year is not None,
        "doi": normalize_doi(record.doi) is not None,
    }
    return all(present.get(m.field, True) for m in fallback.result.mismatches)


def _better(current: BestMatch | None, candidate: BestMatch) -> BestMatch:
    """Ứng viên dự phòng tốt hơn: ít trường lệch hơn, rồi điểm cao hơn; hòa thì giữ nguồn trước."""
    if current is None:
        return candidate

    def rank(item: BestMatch) -> tuple[int, float]:
        return len(item.result.mismatches), -item.result.score

    return candidate if rank(candidate) < rank(current) else current


def _found(best: BestMatch, tally: _SourceTally) -> CascadeResult:
    return CascadeResult(
        status=match_status(best.result),
        record=best.record,
        match=best.result,
        sources_searched=tally.searched,
        sources_failed=tally.failed,
        needs_user_review=best.close_call or best.result.needs_review,
        close_call=best.close_call,
    )
