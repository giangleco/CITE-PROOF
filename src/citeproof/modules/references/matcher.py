"""Bộ so khớp tất định giữa tài liệu tham khảo và bản ghi metadata (spec §7.3, QĐ-20).

Tiêu đề so bằng `token_set_ratio` của rapidfuzz trên `fold(title_norm(...))`: NFC, chữ
thường, bỏ dấu câu rồi bỏ dấu tiếng Việt, nên chuỗi NFD hay lẫn chuẩn (sao chép từ PDF,
macOS) khớp bản ghi NFC (Review Focus #4).

Chấp nhận một ứng viên khi DOI trùng, hoặc điểm tiêu đề ≥ `TITLE_ACCEPT`, hoặc ≥ `TITLE_WEAK`
cùng họ tác giả đầu và năm lệch ≤ 1 (cần cả hai năm). `score` là điểm tiêu đề / 100, hoặc
1.0 khi DOI trùng.

Trường lệch chỉ báo khi cả bài lẫn bản ghi đều có giá trị: `title` (điểm < `TITLE_EXACT`),
`authors` (họ tác giả đầu khác), `year`, `doi` (bài ghi DOI khác). Không bao giờ báo `venue`
ở v1 vì tên viết tắt (NeurIPS…) gây báo lệch sai (QĐ-20).

Họ tác giả trong bài theo `family_name` (phần trước dấu phẩy; họ Việt phổ biến đứng đầu; còn
lại từ cuối). Họ của bản ghi lấy cả trường `family`, từ cuối của nó, và — chỉ khi phần `given`
có từ hai từ trở lên — họ đoán lại từ tên đầy đủ "given family": OpenAlex và Semantic Scholar
đoán họ là từ cuối của tên hiển thị, nên "Nguyễn Văn An" có `family = "An"`, đoán lại cho
"Nguyễn"; "Le Song" (`given = "Le"`) không đoán lại, nên "Le, Q." vẫn là tác giả khác.

Họ trùng chưa đủ với tên có họ Việt: nhiều người cùng họ Nguyễn, nên khi phần tên gọi của hai
phía không có cặp nào tương thích thì là tác giả khác ("Nguyễn Văn A" khác "Nguyễn Thị Thưa").
Hai phía so đối xứng: mọi từ của phần tên (sau dấu phẩy hoặc sau họ), cụm viết tắt tách thành
chữ cái ("T.B.", "VA") so theo chữ đầu, tên gạch nối tách đôi; "Văn"/"Thị" viết đủ và tên viết
theo thứ tự phương Tây trong bài ("W. Lam") không được dùng để so.

Hai quy tắc thêm (quyết định của controller sau Task 9):
- DOI trùng nhưng bài có tiêu đề và điểm tiêu đề < `DOI_TITLE_CONFLICT`: vẫn chấp nhận (DOI trỏ
  tới bản ghi này, giữ liên kết work) nhưng `needs_review`; trường lệch `title` làm trạng thái
  thành `METADATA_MISMATCH`.
- Tiêu đề ngắn hoặc tiêu đề con: khi tiêu đề của bài hay của ứng viên dưới `SHORT_TITLE_TOKENS`
  từ (sau `fold(title_norm(...))`), hoặc ứng viên có ít hơn `SUBSET_TOKEN_RATIO` số từ của bài,
  chấp nhận qua điểm tiêu đề (không có DOI trùng) còn cần năm trùng hoặc cùng họ tác giả đầu:
  `token_set_ratio` cho 100 khi mọi từ của tiêu đề này nằm trong tiêu đề kia ("Deep Learning"
  so với "A survey on deep learning for natural language processing").

Ứng viên tốt nhất xếp theo ít trường lệch hơn, rồi `score` (vòng sửa 1): ứng viên lệch tác giả
và năm không thắng bài đúng chỉ vì điểm tiêu đề cao hơn. Sát điểm (`close_call`) khi một ứng
viên khác cũng được chấp nhận, kém dưới `CLOSE_DELTA` điểm và không lệch nhiều trường hơn ứng
viên đầu: bản preprint lệch năm so với bài không làm bản chính thức thành mơ hồ.
"""

import re
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Literal

from pydantic import BaseModel, ConfigDict
from rapidfuzz import fuzz

from citeproof.core.domain import ParsedReference
from citeproof.integrations.metadata import WorkAuthor, WorkRecord
from citeproof.modules.references.normalize import (
    VIETNAMESE_FAMILY_NAMES,
    family_name,
    fold,
    is_initial,
    normalize_doi,
    title_norm,
)

TITLE_ACCEPT = 90
TITLE_WEAK = 75
TITLE_EXACT = 95
CLOSE_DELTA = 5.0
# Năm lệch tối đa khi chấp nhận qua tiêu đề gần đúng (`TITLE_WEAK`).
MAX_YEAR_DELTA = 1
# DOI trùng mà điểm tiêu đề dưới ngưỡng này: tiêu đề rõ ràng khác, gắn cờ tự kiểm tra.
DOI_TITLE_CONFLICT = 60
# Tiêu đề có ít từ hơn ngưỡng này cần thêm năm hoặc họ tác giả đầu khớp.
SHORT_TITLE_TOKENS = 4
# Ứng viên có ít hơn tỷ lệ này số từ tiêu đề của bài (tiêu đề con) cũng cần như trên.
SUBSET_TOKEN_RATIO = 0.6
# Chỉ đoán lại họ đứng đầu (tên Việt) khi phần `given` của bản ghi có ít nhất chừng này từ.
REGUESS_MIN_GIVEN_TOKENS = 2

MismatchField = Literal["title", "authors", "year", "venue", "doi"]
_NON_ALNUM = re.compile(r"[\W_]+")


class Mismatch(BaseModel):
    """Một trường lệch (`08` §4.4a): giá trị trong bài và giá trị của bản ghi tìm thấy."""

    model_config = ConfigDict(frozen=True)

    field: MismatchField
    in_document: str | None
    found: str | None


@dataclass(frozen=True)
class MatchResult:
    accepted: bool
    score: float
    title_score: float
    mismatches: tuple[Mismatch, ...]
    # DOI trùng nhưng tiêu đề rõ ràng khác (`DOI_TITLE_CONFLICT`): người dùng nên tự kiểm tra.
    needs_review: bool = False


@dataclass(frozen=True)
class BestMatch:
    record: WorkRecord
    result: MatchResult
    close_call: bool


def title_similarity(left: str | None, right: str | None) -> float:
    """`token_set_ratio` (0 đến 100) của hai tiêu đề đã chuẩn hóa và gấp dấu; thiếu một bên → 0."""
    a = fold(title_norm(left)) if left else ""
    b = fold(title_norm(right)) if right else ""
    if not a or not b:
        return 0.0
    return float(fuzz.token_set_ratio(a, b))


def _name_key(text: str) -> str:
    return _NON_ALNUM.sub("", fold(text))


def record_family_keys(author: WorkAuthor) -> set[str]:
    """Các dạng họ (đã gấp dấu, bỏ ký tự không phải chữ/số) chấp nhận cho tác giả của bản ghi."""
    keys = {_name_key(author.family)}
    tokens = author.family.split()
    if tokens:
        keys.add(_name_key(tokens[-1]))
    if author.given and len(author.given.split()) >= REGUESS_MIN_GIVEN_TOKENS:
        keys.add(_name_key(family_name(f"{author.given} {author.family}")))
    keys.discard("")
    return keys


# Tên đệm phổ biến: không phân biệt được người ("Nguyễn Văn" không cho biết tên gọi).
_MIDDLE_NAMES = frozenset({"van", "thi"})


def _vietnamese_surname(token: str) -> bool:
    return fold(token.strip(",;.")) in VIETNAMESE_FAMILY_NAMES


def _initial_letters(part: str) -> list[str]:
    """Chữ cái của một cụm viết tắt: "T.B." → t, b; "VA" → v, a; "Th." → t."""
    text = part.strip(",;")
    groups = [g for g in text.split(".") if g] if "." in text else list(text)
    return [key[0] for key in map(_name_key, groups) if key]


def _given_keys(tokens: Sequence[str]) -> tuple[set[str], set[str]]:
    """(khóa tên gọi, chữ đầu của tên đệm "Văn"/"Thị") từ phần tên không phải họ.

    Tên gạch nối tách đôi ("Duc-Trong", "M.-W."); cụm viết tắt thành từng chữ cái (khóa một ký
    tự); "Văn"/"Thị" viết đủ không phân biệt được người nên chỉ giữ chữ đầu, riêng ra.
    """
    keys: set[str] = set()
    middles: set[str] = set()
    for token in tokens:
        for part in token.split("-"):
            word = _name_key(part)
            if not word:
                continue
            if word in _MIDDLE_NAMES:
                middles.add(word[0])
            elif is_initial(part):
                keys.update(_initial_letters(part))
            else:
                keys.add(word)
    return keys, middles


def _ref_given_tokens(ref_author: str) -> list[str]:
    """Phần tên gọi của tác giả trong bài: sau dấu phẩy, hoặc sau họ Việt khi tên viết xuôi.

    Tên viết theo thứ tự phương Tây không dấu phẩy ("W. Lam") không dùng để so.
    """
    text = ref_author.strip()
    if "," in text:
        return text.split(",", 1)[1].split()
    tokens = text.split()
    if len(tokens) >= 2 and _vietnamese_surname(tokens[0]):
        return tokens[1:]
    return []


def _record_given_tokens(author: WorkAuthor) -> list[str]:
    """Phần tên gọi của tác giả bản ghi; rỗng khi không suy được (tên phương Tây).

    Họ Việt trong `family`: cả `given` ("Văn An", hay "Dat Quoc" theo thứ tự phương Tây).
    OpenAlex đoán họ là từ cuối ("Nguyễn Văn" + "An"; như `record_family_keys`, chỉ khi `given`
    có từ hai từ): phần sau họ của `given` cùng `family`.
    """
    given = (author.given or "").split()
    if given and _vietnamese_surname(author.family):
        return given
    if len(given) >= REGUESS_MIN_GIVEN_TOKENS and _vietnamese_surname(given[0]):
        return [*given[1:], *author.family.split()]
    return []


def _compatible(left: str, right: str) -> bool:
    if len(left) == 1 or len(right) == 1:
        return left[0] == right[0]
    return left == right


def _given_conflict(ref_author: str, author: WorkAuthor) -> bool:
    """Tên gọi mâu thuẫn rõ ràng: hai phía đều có, và không cặp khóa nào tương thích.

    Bài chỉ ghi một chữ viết tắt ("Nguyen, V.") có thể là chữ đầu của tên đệm, nên khi đó chữ
    đầu "Văn"/"Thị" của bản ghi cũng được so.
    """
    ref_keys, _ = _given_keys(_ref_given_tokens(ref_author))
    record_keys, record_middles = _given_keys(_record_given_tokens(author))
    candidates = set(record_keys)
    if len(ref_keys) == 1 and all(len(key) == 1 for key in ref_keys):
        candidates |= record_middles
    if not ref_keys or not candidates:
        return False
    return not any(_compatible(r, c) for r in ref_keys for c in candidates)


def first_author_matches(ref_author: str, author: WorkAuthor) -> bool:
    """Tác giả trong bài có khớp tác giả của bản ghi không (bỏ dấu, chữ thường).

    Cần họ trùng; với tên có họ Việt, tên gọi (hoặc chữ đầu của nó) cũng không được khác.
    """
    key = _name_key(family_name(ref_author))
    if not key or key not in record_family_keys(author):
        return False
    return not _given_conflict(ref_author, author)


def author_display(author: WorkAuthor) -> str:
    return " ".join(part for part in (author.given, author.family) if part)


def _has_title(ref: ParsedReference) -> bool:
    return bool(ref.title and title_norm(ref.title))


def _token_count(title: str | None) -> int:
    return len(fold(title_norm(title)).split()) if title else 0


def _needs_corroboration(ref_title: str | None, cand_title: str) -> bool:
    """Tiêu đề ngắn ở một bên, hoặc ứng viên chỉ là phần nhỏ của tiêu đề trong bài."""
    ref_tokens = _token_count(ref_title)
    cand_tokens = _token_count(cand_title)
    return (
        ref_tokens < SHORT_TITLE_TOKENS
        or cand_tokens < SHORT_TITLE_TOKENS
        or cand_tokens < SUBSET_TOKEN_RATIO * ref_tokens
    )


def match_candidate(ref: ParsedReference, cand: WorkRecord) -> MatchResult:
    """So một ứng viên với trường đã parse của tài liệu tham khảo (spec §7.3)."""
    title_score = title_similarity(ref.title, cand.title)
    ref_doi = normalize_doi(ref.doi)
    cand_doi = normalize_doi(cand.doi)
    doi_equal = ref_doi is not None and ref_doi == cand_doi
    ref_author = ref.authors[0] if ref.authors else None
    cand_author = cand.authors[0] if cand.authors else None
    same_author = (
        None
        if ref_author is None or cand_author is None
        else first_author_matches(ref_author, cand_author)
    )
    year_delta = (
        abs(ref.year - cand.year) if ref.year is not None and cand.year is not None else None
    )
    # Tiêu đề ngắn hoặc tiêu đề con: điểm tiêu đề cao chưa đủ, cần năm trùng hoặc cùng họ tác giả.
    title_corroborated = (
        not _needs_corroboration(ref.title, cand.title) or year_delta == 0 or same_author is True
    )
    accepted = (
        doi_equal
        or (title_score >= TITLE_ACCEPT and title_corroborated)
        or (
            title_score >= TITLE_WEAK
            and same_author is True
            and year_delta is not None
            and year_delta <= MAX_YEAR_DELTA
        )
    )
    mismatches: list[Mismatch] = []
    if _has_title(ref) and title_score < TITLE_EXACT:
        mismatches.append(Mismatch(field="title", in_document=ref.title, found=cand.title))
    if same_author is False and ref_author is not None and cand_author is not None:
        mismatches.append(
            Mismatch(field="authors", in_document=ref_author, found=author_display(cand_author))
        )
    if year_delta:
        mismatches.append(Mismatch(field="year", in_document=str(ref.year), found=str(cand.year)))
    if ref_doi is not None and cand_doi is not None and not doi_equal:
        doi_text = ref.doi.strip() if ref.doi else ref_doi
        mismatches.append(Mismatch(field="doi", in_document=doi_text, found=cand_doi))
    return MatchResult(
        accepted=accepted,
        score=1.0 if doi_equal else title_score / 100,
        title_score=title_score,
        mismatches=tuple(mismatches),
        needs_review=doi_equal and _has_title(ref) and title_score < DOI_TITLE_CONFLICT,
    )


def pick_best(ref: ParsedReference, cands: Sequence[WorkRecord]) -> BestMatch | None:
    """Ứng viên được chấp nhận tốt nhất: ít trường lệch nhất, rồi điểm cao nhất (thứ tự nguồn
    giữ khi hòa); không có → None.
    """
    accepted = [(cand, result) for cand in cands if (result := match_candidate(ref, cand)).accepted]
    if not accepted:
        return None
    accepted.sort(key=lambda item: (len(item[1].mismatches), -item[1].score))
    record, best = accepted[0]
    close_call = any(
        (best.score - other.score) * 100 < CLOSE_DELTA
        and len(other.mismatches) <= len(best.mismatches)
        for _, other in accepted[1:]
    )
    return BestMatch(record=record, result=best, close_call=close_call)
