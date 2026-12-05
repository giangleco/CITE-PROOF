"""Bộ so khớp tất định của S3 (spec §7.3, QĐ-20; Review Focus #4)."""

import unicodedata

import pytest

from citeproof.core.domain import ParsedReference
from citeproof.integrations.metadata import WorkAuthor, WorkRecord
from citeproof.modules.references.matcher import (
    CLOSE_DELTA,
    DOI_TITLE_CONFLICT,
    SHORT_TITLE_TOKENS,
    TITLE_ACCEPT,
    TITLE_EXACT,
    TITLE_WEAK,
    Mismatch,
    first_author_matches,
    match_candidate,
    pick_best,
    title_similarity,
)

HE_TITLE = "Deep Residual Learning for Image Recognition"
HE_AUTHORS = [WorkAuthor(family="He", given="Kaiming"), WorkAuthor(family="Zhang", given="Xiangyu")]
VI_TITLE = "Phân loại văn bản tiếng Việt bằng học sâu"
HE_DOI_PRINTED = "https://doi.org/10.1109/CVPR.2016.90"


def _ref(**fields: object) -> ParsedReference:
    base: dict[str, object] = {
        "title": HE_TITLE,
        "authors": ["He, K.", "Zhang, X."],
        "year": 2016,
        "venue": "CVPR",
    }
    return ParsedReference.model_validate(base | fields)


def _record(**fields: object) -> WorkRecord:
    base: dict[str, object] = {
        "source": "crossref",
        "source_id": "10.1109/cvpr.2016.90",
        "title": HE_TITLE,
        "authors": HE_AUTHORS,
        "year": 2016,
        "venue": "2016 IEEE Conference on Computer Vision and Pattern Recognition (CVPR)",
        "doi": "10.1109/cvpr.2016.90",
    }
    return WorkRecord.model_validate(base | fields)


def test_thresholds_match_spec() -> None:
    assert (TITLE_ACCEPT, TITLE_WEAK, TITLE_EXACT, CLOSE_DELTA) == (90, 75, 95, 5.0)


def test_exact_match_is_matched() -> None:
    result = match_candidate(_ref(), _record())
    assert result.accepted
    assert result.mismatches == ()
    assert result.title_score == 100
    assert result.score == 1.0


def test_year_off_by_one_is_mismatch() -> None:
    result = match_candidate(_ref(year=2016), _record(year=2017))
    assert result.accepted
    assert result.mismatches == (Mismatch(field="year", in_document="2016", found="2017"),)


def test_doi_match_with_title_typo_flags_title() -> None:
    typo = "Deep Residual Networks for Image Recognition"
    result = match_candidate(
        _ref(title=typo, doi="https://doi.org/10.1109/CVPR.2016.90"), _record()
    )
    assert 85 <= result.title_score < TITLE_ACCEPT  # 88.6
    assert result.accepted
    assert result.score == 1.0  # chấp nhận qua DOI
    assert result.mismatches == (Mismatch(field="title", in_document=typo, found=HE_TITLE),)


def test_vietnamese_first_author_matches_folded() -> None:
    ref = ParsedReference(title=VI_TITLE, authors=["Nguyễn Văn An"], year=2020)
    crossref = WorkRecord(
        source="crossref",
        source_id="10.1000/vi",
        title=VI_TITLE,
        authors=[WorkAuthor(family="Nguyen", given="Van An")],
        year=2020,
    )
    assert match_candidate(ref, crossref).mismatches == ()
    # OpenAlex/Semantic Scholar đoán họ là từ cuối của tên hiển thị (ruling b của Task 8).
    openalex = crossref.model_copy(
        update={"source": "openalex", "authors": [WorkAuthor(family="An", given="Nguyễn Văn")]}
    )
    assert match_candidate(ref, openalex).mismatches == ()


def test_vietnamese_name_written_given_first_in_record() -> None:
    ref = ParsedReference(title=VI_TITLE, authors=["Nguyễn, Q. D."], year=2020)
    record = WorkRecord(
        source="semantic_scholar",
        source_id="p1",
        title=VI_TITLE,
        authors=[WorkAuthor(family="Nguyen", given="Dat Quoc")],
        year=2020,
    )
    assert match_candidate(ref, record).mismatches == ()


def test_different_first_author_is_mismatch() -> None:
    ref = ParsedReference(title=VI_TITLE, authors=["Trần Thị Bích"], year=2020)
    record = WorkRecord(
        source="crossref",
        source_id="10.1000/vi",
        title=VI_TITLE,
        authors=[WorkAuthor(family="Nguyen", given="Van An")],
        year=2020,
    )
    result = match_candidate(ref, record)
    assert result.accepted
    assert result.mismatches == (
        Mismatch(field="authors", in_document="Trần Thị Bích", found="Van An Nguyen"),
    )


def test_nfd_reference_matches_nfc_record() -> None:
    nfd_title = unicodedata.normalize("NFD", VI_TITLE)
    assert nfd_title != VI_TITLE
    ref = ParsedReference(
        title=nfd_title, authors=[unicodedata.normalize("NFD", "Nguyễn Văn An")], year=2020
    )
    record = WorkRecord(
        source="crossref",
        source_id="10.1000/vi",
        title=unicodedata.normalize("NFC", VI_TITLE),
        authors=[WorkAuthor(family="Nguyễn", given="Văn An")],
        year=2020,
    )
    result = match_candidate(ref, record)
    assert result.title_score == 100
    assert result.accepted
    assert result.mismatches == ()


def test_mixed_normalisation_author_matches() -> None:
    mixed = unicodedata.normalize("NFD", "Nguyễn") + " Văn An"
    assert first_author_matches(mixed, WorkAuthor(family="Nguyễn", given="Văn An"))


def test_weak_title_needs_author_and_year() -> None:
    near = "Deep Residual Learning in Image Classification"  # 77.8
    assert TITLE_WEAK <= title_similarity(HE_TITLE, near) < TITLE_ACCEPT
    record = _record(title=near, doi=None)
    assert match_candidate(_ref(year=2017), record).accepted
    assert not match_candidate(_ref(year=2018), record).accepted
    assert not match_candidate(_ref(year=None), record).accepted
    assert not match_candidate(_ref(authors=["Smith, J."]), record).accepted


def test_low_title_rejected() -> None:
    other = "Densely connected convolutional networks for image recognition"  # 64.6
    record = _record(title=other, doi="10.1109/cvpr.2017.243", authors=[WorkAuthor(family="Huang")])
    result = match_candidate(_ref(), record)
    assert 55 <= result.title_score < TITLE_WEAK
    assert not result.accepted
    assert result.score == pytest.approx(result.title_score / 100)


def test_different_doi_is_mismatch_when_accepted_by_title() -> None:
    result = match_candidate(_ref(doi="10.1000/wrong.1"), _record())
    assert result.accepted
    assert result.score == pytest.approx(result.title_score / 100)
    assert result.mismatches == (
        Mismatch(field="doi", in_document="10.1000/wrong.1", found="10.1109/cvpr.2016.90"),
    )


def test_venue_and_missing_fields_not_reported() -> None:
    ref = _ref(venue="NeurIPS", year=None, authors=[])
    result = match_candidate(ref, _record(venue="Advances in Neural Information Processing"))
    assert result.accepted
    assert result.mismatches == ()


def test_missing_title_only_accepted_by_doi() -> None:
    no_title = _ref(title=None)
    assert not match_candidate(no_title, _record(doi=None)).accepted
    by_doi = match_candidate(no_title.model_copy(update={"doi": "10.1109/cvpr.2016.90"}), _record())
    assert by_doi.accepted
    assert by_doi.title_score == 0
    # Bài không ghi tiêu đề: không phải lệch tiêu đề.
    assert by_doi.mismatches == ()


def test_close_call_needs_review() -> None:
    first = _record(title="Deep residual learning for visual recognition", doi=None)  # 92.7
    second = _record(title="Deep Residual Networks for Image Recognition", doi=None)  # 88.6
    best = pick_best(_ref(), [second, first])
    assert best is not None
    assert best.record is first
    assert best.result.title_score - match_candidate(_ref(), second).title_score < CLOSE_DELTA
    assert best.close_call


def test_clear_winner_is_not_close_call() -> None:
    other = _record(title="Deep Residual Learning in Image Classification", doi=None)  # 77.8
    best = pick_best(_ref(), [other, _record()])
    assert best is not None
    assert best.result.title_score == 100
    assert not best.close_call


def test_preprint_and_published_version_prefer_matching_year() -> None:
    preprint = _record(source="openalex", year=2015, doi="10.48550/arxiv.1512.03385")
    published = _record(source="openalex", year=2016)
    best = pick_best(_ref(), [preprint, published])
    assert best is not None
    assert best.record is published
    # Bản preprint lệch năm so với bài: không phải ứng viên mơ hồ.
    assert not best.close_call


def test_pick_best_none_when_nothing_accepted() -> None:
    other = _record(title="Going deeper with convolutions", authors=[WorkAuthor(family="Szegedy")])
    assert pick_best(_ref(), [other]) is None
    assert pick_best(_ref(), []) is None


# --- Quyết định của controller (sau Task 9) ------------------------------------------------------

BERT_TITLE = "BERT: Pre-training of Deep Bidirectional Transformers for Language Understanding"


def test_ruling_constants() -> None:
    assert (DOI_TITLE_CONFLICT, SHORT_TITLE_TOKENS) == (60, 4)


def test_doi_hit_with_unrelated_title_needs_review() -> None:
    record = _record(title=BERT_TITLE)
    result = match_candidate(_ref(doi=HE_DOI_PRINTED), record)
    assert result.title_score < DOI_TITLE_CONFLICT
    assert result.accepted  # DOI vẫn trỏ tới bản ghi này: giữ liên kết
    assert result.needs_review
    assert result.mismatches == (Mismatch(field="title", in_document=HE_TITLE, found=BERT_TITLE),)


def test_doi_hit_with_title_in_other_normalisation_is_matched() -> None:
    ref = ParsedReference(
        title=unicodedata.normalize("NFD", VI_TITLE.upper()),
        authors=["Nguyễn Văn An"],
        year=2020,
        doi="10.1000/VI.1",
    )
    record = WorkRecord(
        source="crossref",
        source_id="10.1000/vi.1",
        title=VI_TITLE,
        authors=[WorkAuthor(family="Nguyễn", given="Văn An")],
        year=2020,
        doi="10.1000/vi.1",
    )
    result = match_candidate(ref, record)
    assert result.accepted and result.score == 1.0
    assert result.mismatches == ()
    assert not result.needs_review


def test_doi_hit_with_typo_title_does_not_need_review() -> None:
    typo = "Deep Residual Networks for Image Recognition"  # 88.6
    result = match_candidate(_ref(title=typo, doi=HE_DOI_PRINTED), _record())
    assert not result.needs_review


SHORT = "Attention mechanisms"
LONG = "Attention mechanisms for neural machine translation"


def test_short_title_contained_in_longer_title_needs_year_or_author() -> None:
    record = _record(title=LONG, doi=None, year=2019, authors=[WorkAuthor(family="Bahdanau")])
    assert title_similarity(SHORT, LONG) == 100
    rejected = match_candidate(_ref(title=SHORT, year=2015), record)
    assert not rejected.accepted
    assert pick_best(_ref(title=SHORT, year=2015), [record]) is None


def test_short_title_with_matching_year_is_accepted() -> None:
    record = _record(title=LONG, doi=None, year=2019, authors=[WorkAuthor(family="Bahdanau")])
    assert match_candidate(_ref(title=SHORT, year=2019), record).accepted


def test_short_title_with_matching_first_author_is_accepted() -> None:
    record = _record(title=LONG, doi=None, year=2019, authors=[WorkAuthor(family="He")])
    assert match_candidate(_ref(title=SHORT, year=2015), record).accepted


def test_short_title_rule_counts_folded_tokens() -> None:
    # "Long Short-Term Memory" có 4 từ sau chuẩn hóa: không phải tiêu đề ngắn.
    record = _record(
        title="Long Short-Term Memory", doi=None, year=1997, authors=[WorkAuthor(family="X")]
    )
    assert match_candidate(_ref(title="Long short-term memory", year=2010), record).accepted
    # Tiêu đề ngắn nhưng DOI trùng: vẫn chấp nhận theo DOI.
    by_doi = _record(title=LONG, year=2019, authors=[WorkAuthor(family="Bahdanau")])
    assert match_candidate(_ref(title=SHORT, year=2015, doi=HE_DOI_PRINTED), by_doi).accepted


# --- Vòng sửa 1 (review Task 9) ------------------------------------------------------------------

SURVEY = "A survey on deep learning for natural language processing"


def _survey_ref() -> ParsedReference:
    return ParsedReference(title=SURVEY, authors=["Trần Văn Bình"], year=2021)


def _goodfellow(**fields: object) -> WorkRecord:
    base: dict[str, object] = {
        "source": "crossref",
        "source_id": "10.1000/dl",
        "title": "Deep Learning",
        "authors": [WorkAuthor(family="Goodfellow", given="Ian")],
        "year": 2016,
        "doi": "10.1000/dl",
    }
    return WorkRecord.model_validate(base | fields)


def test_subset_candidate_title_needs_year_or_author() -> None:
    candidate = _goodfellow()
    assert title_similarity(SURVEY, candidate.title) == 100
    assert not match_candidate(_survey_ref(), candidate).accepted
    assert pick_best(_survey_ref(), [candidate]) is None
    # Năm trùng hoặc cùng họ tác giả đầu thì được chấp nhận như trước.
    assert match_candidate(_survey_ref(), _goodfellow(year=2021)).accepted
    tran = _goodfellow(authors=[WorkAuthor(family="Trần", given="Văn Bình")])
    assert match_candidate(_survey_ref(), tran).accepted


def test_genuine_paper_wins_over_subset_candidate() -> None:
    genuine = WorkRecord(
        source="crossref",
        source_id="10.1000/survey",
        title="A Survey of Deep Learning for Natural Language Processing",  # 98.2
        authors=[WorkAuthor(family="Tran", given="Van Binh")],
        year=2021,
        doi="10.1000/survey",
    )
    best = pick_best(_survey_ref(), [_goodfellow(), genuine])
    assert best is not None
    assert best.result.score < 1.0
    assert best.record is genuine
    assert best.result.mismatches == ()


def test_fewer_mismatches_rank_before_score() -> None:
    title = "Deep learning for natural language processing"
    ref = ParsedReference(title=title, authors=["Trần Văn Bình"], year=2021)
    other_author = WorkRecord(
        source="crossref",
        source_id="10.1000/a",
        title=title,
        authors=[WorkAuthor(family="Smith", given="John")],
        year=2021,
    )
    typo = WorkRecord(
        source="crossref",
        source_id="10.1000/b",
        title="Deep learning for natural language procesing",  # 98.9
        authors=[WorkAuthor(family="Tran", given="Van Binh")],
        year=2021,
    )
    best = pick_best(ref, [other_author, typo])
    assert best is not None
    assert best.record is typo
    assert best.result.score < 1.0
    assert not best.close_call  # ứng viên còn lại lệch nhiều trường hơn


def test_single_token_given_name_is_not_reguessed() -> None:
    # OpenAlex "Le Song" → family "Song", given "Le": "Le" không phải họ của tác giả này.
    le_song = WorkAuthor(family="Song", given="Le")
    assert not first_author_matches("Le, Q.", le_song)
    assert first_author_matches("Song, L.", le_song)
    ref = _ref(authors=["Le, Q."])
    result = match_candidate(ref, _record(authors=[le_song]))
    assert Mismatch(field="authors", in_document="Le, Q.", found="Le Song") in result.mismatches


def test_multi_token_given_name_is_reguessed() -> None:
    # OpenAlex "Nguyễn Văn An" → family "An", given "Nguyễn Văn": họ thật là "Nguyễn".
    assert first_author_matches("Nguyễn, V. A.", WorkAuthor(family="An", given="Nguyễn Văn"))
    assert first_author_matches("Nguyen V. A.", WorkAuthor(family="An", given="Nguyễn Văn"))


def test_vietnamese_same_surname_different_given_name_is_other_author() -> None:
    assert not first_author_matches("Nguyễn Văn A", WorkAuthor(family="Nguyễn", given="Thị Thưa"))
    # OpenAlex đoán họ là từ cuối của tên hiển thị.
    assert first_author_matches("Nguyễn Văn An", WorkAuthor(family="An", given="Nguyễn Văn"))
    assert first_author_matches("Nguyễn V. A.", WorkAuthor(family="Nguyễn", given="Văn An"))
    assert not first_author_matches("Nguyen, V. A.", WorkAuthor(family="Nguyen", given="Van Binh"))


def test_given_name_rule_skips_middle_name_fragments() -> None:
    assert first_author_matches("Nguyễn Văn", WorkAuthor(family="Nguyễn", given="Văn An"))


def test_given_name_rule_ignores_western_names() -> None:
    assert first_author_matches("Lam, W.", WorkAuthor(family="Lam", given="Wai"))
    assert first_author_matches("W. Lam", WorkAuthor(family="Lam", given="Wai"))
    assert first_author_matches("Le, Q.", WorkAuthor(family="Le", given="Quoc"))
    # Cụm viết tắt so theo chữ đầu; bản ghi ghi tên theo thứ tự phương Tây vẫn khớp.
    assert first_author_matches("Lai, M.-W.", WorkAuthor(family="Lai", given="Ming-Wei"))
    assert first_author_matches("Ho, T. K.", WorkAuthor(family="Ho", given="Tin Kam"))
    assert not first_author_matches("Lam, J.", WorkAuthor(family="Lam", given="Wai"))


def test_weak_title_vietnamese_namesake_not_accepted() -> None:
    ref = ParsedReference(
        title="Ứng dụng học máy trong phân loại văn bản tiếng Việt",
        authors=["Nguyễn Văn A"],
        year=2015,
    )
    record = WorkRecord(
        source="dspace:repository.vnu.edu.vn",
        source_id="VNU_1/1",
        title="Phân loại câu tiếng Việt và ứng dụng trong vấn đề hỏi đáp tự động",
        authors=[WorkAuthor(family="Nguyễn", given="Thị Thưa")],
        year=2015,
    )
    assert not match_candidate(ref, record).accepted


@pytest.mark.parametrize(
    ("ref_author", "family", "given"),
    [
        # Viết tắt liền, tên đệm viết tắt, tên gạch nối, thiếu tên đệm (review cuối nhánh)
        ("Tran, T.B.", "Tran", "Thi Binh"),
        ("Nguyen, V.A.", "Nguyen", "Van An"),
        ("Nguyen, T.T.H.", "Nguyen", "Thi Thu Ha"),
        ("Nguyen VA", "Nguyen", "Van An"),
        ("Nguyen, A. V.", "Nguyen", "An Van"),
        ("Nguyen, H. T.", "Nguyen", "Hoa Thi"),
        ("Nguyễn Văn An", "Nguyen", "V.A."),
        ("Nguyễn Văn An", "Nguyen", "Van-An"),
        ("Lê Đức Trọng", "Le", "Duc-Trong"),
        ("Nguyen, V.", "Nguyen", "Van Binh"),
        # Tên phương Tây/Trung Quốc có họ trùng họ Việt và có tên đệm viết tắt
        ("Lam, M. S.", "Lam", "Monica"),
        ("Le, Q. V.", "Le", "Quoc"),
        ("Do, C. B.", "Do", "Chuong"),
        ("Ha, D. R.", "Ha", "David"),
        ("Lam, W. K.", "Lam", "Wai-Kin"),
    ],
)
def test_given_name_rule_accepts_common_initial_forms(
    ref_author: str, family: str, given: str
) -> None:
    assert first_author_matches(ref_author, WorkAuthor(family=family, given=given))


@pytest.mark.parametrize(
    ("ref_author", "family", "given"),
    [
        ("Nguyễn Văn A", "Nguyễn", "Thị Thưa"),
        ("Nguyễn Văn A", "Nguyễn", "Văn Thưa"),
        ("Nguyen, V. A.", "Nguyen", "Van Binh"),
        ("Tran, T.B.", "Tran", "Thi Hoa"),
        ("Lam, J.", "Lam", "Wai"),
    ],
)
def test_given_name_rule_still_rejects_other_people(
    ref_author: str, family: str, given: str
) -> None:
    assert not first_author_matches(ref_author, WorkAuthor(family=family, given=given))
