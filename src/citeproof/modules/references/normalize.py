"""Chuẩn hóa dùng chung cho S2, S3, S4: DOI, gấp dấu, tiêu đề, họ tác giả (spec §7.2).

`normalize_doi` nằm ở `core.domain` (preflight F05) và `fold` ở `parsing.references` (bộ tách
danh mục dùng chung với S1); module này xuất lại để các stage chỉ cần một chỗ import.
"""

import re
import unicodedata
from collections.abc import Sequence

from citeproof.core.domain import ParsedReference, normalize_doi
from citeproof.parsing.references import fold

__all__ = [
    "VIETNAMESE_FAMILY_NAMES",
    "family_name",
    "fold",
    "is_initial",
    "nfc",
    "nfc_reference",
    "normalize_doi",
    "repair_vietnamese_authors",
    "title_norm",
]

# Họ người Việt phổ biến (đã gấp dấu). Không có tên đệm/tên gọi hay gặp ("van", "thi", "an").
VIETNAMESE_FAMILY_NAMES: frozenset[str] = frozenset(
    {
        "nguyen", "tran", "le", "pham", "hoang", "huynh", "phan", "vu", "vo", "dang",
        "bui", "do", "ho", "ngo", "duong", "ly", "dinh", "dao", "doan", "truong",
        "trinh", "luong", "luu", "mai", "cao", "lam", "ha", "ta", "quach", "chu",
        "kieu", "la", "tang", "trieu", "vuong", "tong", "ton", "khuc", "nghiem", "phung",
        "giang", "hua", "lai", "dam", "mac", "thach", "ung", "nong", "khong", "au",
    }
)  # fmt: skip

_NON_WORD = re.compile(r"[\W_]+")
_DOTTED_INITIAL = re.compile(r"(?:[^\W\d_]{1,2}\.)+(?:-?[^\W\d_]{1,2}\.?)*")


def nfc(text: str) -> str:
    return unicodedata.normalize("NFC", text)


def title_norm(text: str) -> str:
    """Tiêu đề để so khớp: NFC, chữ thường, dấu câu thành khoảng trắng, gộp khoảng trắng."""
    return _NON_WORD.sub(" ", nfc(text).lower()).strip()


def is_initial(token: str) -> bool:
    """Chữ viết tắt tên: "A.", "M.-W", "Th.", hoặc chữ hoa không dấu chấm tối đa 3 ký tự ("AN")."""
    value = token.strip(",;")
    if not value:
        return False
    if "." in value:
        return _DOTTED_INITIAL.fullmatch(value) is not None
    return value.isalpha() and value.isupper() and len(value) <= 3


def family_name(author: str) -> str:
    """Họ của một tác giả viết như trong bài.

    Phần trước dấu phẩy ("Nguyen, V. A."); không có dấu phẩy thì từ đầu nếu là họ người Việt
    ("Nguyễn Văn An", "Trần T. B."); còn lại là từ cuối không phải chữ viết tắt ("A. Vaswani").
    """
    text = author.strip()
    if "," in text:
        head = text.split(",", 1)[0].strip()
        if head:
            return head
    tokens = text.split()
    if not tokens:
        return text
    if fold(tokens[0].strip(",;.")) in VIETNAMESE_FAMILY_NAMES:
        return tokens[0].strip(",;")
    for token in reversed(tokens):
        if not is_initial(token):
            return token.strip(",;")
    return tokens[-1].strip(",;")


_VIETNAMESE_MIDDLE = frozenset({"van", "thi"})


_VIETNAMESE_FINALS = ("ch", "ng", "nh", "c", "m", "n", "p", "t", "a", "e", "i", "o", "u", "y")


def _vietnamese_syllable(token: str) -> bool:
    """Có thể là một tiếng Việt: không có f, j, w, z và kết thúc bằng nguyên âm hoặc âm cuối hợp lệ.

    Loại "Dijk", "Gool", "John", "Smith" (tên phương Tây thường gặp sau một họ Việt đứng riêng).
    """
    word = fold(token.strip(",;."))
    return word.isalpha() and not set(word) & set("fjwz") and word.endswith(_VIETNAMESE_FINALS)


def _vietnamese_head(fragment: str) -> bool:
    """Mảnh tên không dấu phẩy, 1-2 từ, bắt đầu bằng họ người Việt."""
    tokens = fragment.split()
    return (
        "," not in fragment
        and 1 <= len(tokens) <= 2
        and fold(tokens[0].strip(",;.")) in VIETNAMESE_FAMILY_NAMES
    )


def _given_tail(fragment: str) -> bool:
    """Mảnh tên gọi: không dấu phẩy, 1-2 tiếng Việt, không bắt đầu bằng họ người Việt."""
    tokens = fragment.split()
    return (
        "," not in fragment
        and 1 <= len(tokens) <= 2
        and fold(tokens[0].strip(",;.")) not in VIETNAMESE_FAMILY_NAMES
        and all(_vietnamese_syllable(token) for token in tokens)
    )


def _split_pair(head: str, tail: str) -> bool:
    """Hai mảnh là một tên bị tách: họ đứng riêng, họ + "Văn"/"Thị", hoặc đuôi là một tên gọi đơn.

    Mảnh hai từ khác ("Nguyễn Trãi", "Lê Minh") là một tên đầy đủ, trừ khi mảnh sau chỉ có một từ.
    """
    if not (_vietnamese_head(head) and _given_tail(tail)):
        return False
    head_tokens = head.split()
    return (
        len(head_tokens) == 1
        or fold(head_tokens[1].strip(",;.")) in _VIETNAMESE_MIDDLE
        or len(tail.split()) == 1
    )


def _vietnamese_full_name(name: str) -> bool:
    """Tên đã ghép trông như tên Việt: có chữ riêng tiếng Việt hoặc tên đệm "Văn"/"Thị".

    Chặn ghép nhầm tên Trung Quốc dạng "Tên Họ" ("Le Zhang", "Wei Chen").
    """
    middle = {fold(token.strip(",;.")) for token in name.split()[1:]}
    return looks_vietnamese(name) or bool(middle & _VIETNAMESE_MIDDLE)


def repair_vietnamese_authors(authors: Sequence[str]) -> list[str]:
    """Ghép lại tên người Việt bị GROBID tách đôi ("Nguyễn Văn", "An" → "Nguyễn Văn An")."""
    repaired: list[str] = []
    i = 0
    while i < len(authors):
        current = authors[i]
        if i + 1 < len(authors) and _split_pair(current, authors[i + 1]):
            joined = f"{current.strip()} {authors[i + 1].strip()}"
            if _vietnamese_full_name(joined):
                repaired.append(joined)
                i += 2
                continue
        repaired.append(current)
        i += 1
    return repaired


def nfc_reference(ref: ParsedReference) -> ParsedReference:
    """Mọi trường chữ ở dạng NFC (trường từ TEI, rule hay W1 đều đi qua đây)."""

    def norm(value: str | None) -> str | None:
        return None if value is None else nfc(value)

    return ParsedReference(
        title=norm(ref.title),
        authors=[nfc(author) for author in ref.authors],
        year=ref.year,
        venue=norm(ref.venue),
        doi=norm(ref.doi),
        isbn=norm(ref.isbn),
        url=norm(ref.url),
        label=norm(ref.label),
    )


# Chữ chỉ tiếng Việt dùng: ơ, ư và các chữ mang dấu thanh U+1EA0 đến U+1EF9. Không tính ă â đ ê ô
# vì tiếng Pháp, Bồ Đào Nha, Romania, Croatia cũng có ("forêt", "Analiză", "Đorđević").
_VIETNAMESE_LETTERS = re.compile("[ơưƠƯ\u1ea0-\u1ef9]")


def looks_vietnamese(*texts: str | None) -> bool:
    """Có văn bản nào chứa chữ cái riêng của tiếng Việt không (tiêu đề, nơi đăng, tác giả)."""
    return any(
        text and _VIETNAMESE_LETTERS.search(unicodedata.normalize("NFC", text)) for text in texts
    )
