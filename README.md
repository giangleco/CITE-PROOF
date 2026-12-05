# CiteProof AI

Kiểm tra trích dẫn cho bài báo, luận văn và khóa luận (tiếng Việt và tiếng Anh). Với một bản thảo, CiteProof trả lời hai câu hỏi:

1. **Tài liệu tham khảo có thật và ghi đúng thông tin không?** Đối chiếu DOI, tiêu đề, tác giả, năm với Crossref, OpenAlex, Semantic Scholar và các kho trong nước.
2. **Câu trích dẫn có được nguồn ủng hộ không?** Tìm đoạn liên quan trong văn bản của nguồn được trích, để LLM phán quyết, và luôn kèm đoạn trích nguyên văn làm bằng chứng.

CiteProof là công cụ hỗ trợ người đọc: mọi kết luận đều có bằng chứng để người dùng tự kiểm, và hệ thống nói rõ khi chưa đủ căn cứ thay vì đoán.

## Mục lục

- [1. Kết quả CiteProof trả về](#1-kết-quả-citeproof-trả-về)
- [2. Chức năng](#2-chức-năng)
- [3. Cách hoạt động: 9 bước xử lý](#3-cách-hoạt-động-9-bước-xử-lý)
- [4. Kiến trúc và cấu trúc mã](#4-kiến-trúc-và-cấu-trúc-mã)
- [5. Chạy trên máy](#5-chạy-trên-máy)
- [6. Cấu hình](#6-cấu-hình)
- [7. Triển khai pilot](#7-triển-khai-pilot)
- [8. Đánh giá](#8-đánh-giá)
- [9. REST API](#9-rest-api)
- [10. Phát triển](#10-phát-triển)
- [11. Giới hạn đã biết](#11-giới-hạn-đã-biết)

---

## 1. Kết quả CiteProof trả về

### Trạng thái tài liệu tham khảo

| Trạng thái | Nhãn trên giao diện | Ý nghĩa |
|---|---|---|
| `MATCHED` | Đã xác minh | Tìm thấy bài khớp, thông tin đúng |
| `METADATA_MISMATCH` | Lệch thông tin | Tìm thấy bài nhưng tác giả, năm hoặc DOI khác với bài viết (báo cáo nêu rõ trường nào lệch) |
| `NOT_FOUND_IN_SEARCHED_SOURCES` | Chưa tìm thấy trong nguồn đã tra | Không nguồn nào có bài này; báo cáo liệt kê các nguồn đã tra |
| `UNSUPPORTED_TYPE` | Loại tài liệu chưa hỗ trợ tra cứu | Trang web, luận văn, tài liệu khác không có DOI (tài liệu có URL vẫn được kiểm tra URL và archive.org) |
| `PARSE_FAILED` | Chưa tách được thông tin | Không đọc được tiêu đề lẫn DOI từ chuỗi tham khảo |
| `LOOKUP_FAILED` | Chưa tra được, lỗi kết nối | Mọi nguồn đều lỗi; có nút tra lại |

### Trạng thái nhận định (claim)

| Trạng thái | Nhãn trên giao diện |
|---|---|
| `SUPPORTED` | Được nguồn hỗ trợ |
| `PARTIALLY_SUPPORTED` | Hỗ trợ một phần |
| `CONTRADICTED` | Mâu thuẫn với nguồn |
| `UNSUPPORTED` | Nguồn không nói điều này |
| `UNVERIFIABLE` | Chưa kiểm chứng được, kèm lý do bên dưới |

Lý do "chưa kiểm chứng được": trích dẫn không trỏ được tới mục nào trong danh mục (`REFERENCE_UNRESOLVED`); tài liệu chưa tìm thấy (`REFERENCE_NOT_FOUND`); chưa có văn bản nguồn, người dùng có thể tải PDF lên (`NO_ACCESSIBLE_TEXT`); chỉ có tóm tắt và chưa đủ (`ABSTRACT_ONLY_INSUFFICIENT`); không đọc được văn bản nguồn (`SOURCE_PARSE_FAILED`); có văn bản nhưng chưa đủ rõ (`EVIDENCE_INCONCLUSIVE`); nguồn không phải tiếng Việt hay tiếng Anh (`SOURCE_LANGUAGE_UNSUPPORTED`); câu không chứa nhận định (`NOT_A_CLAIM`); lỗi hệ thống (`PROCESSING_ERROR`).

---

## 2. Chức năng

### 2.1. Người dùng

| Nhóm | Chức năng | Đường dẫn |
|---|---|---|
| Tài khoản | Đăng ký (mở, hoặc bằng mã mời), đăng nhập, đăng xuất | `/register`, `/login` |
| | Đồng ý xử lý dữ liệu: màn hình nêu nhà cung cấp LLM, embedding và các dịch vụ bên ngoài; phải đồng ý lại khi nội dung đổi | `/consent` |
| | Quên mật khẩu: email chứa link đặt lại, dùng một lần, có hạn | `/password/forgot` |
| | Đổi mật khẩu; tự xóa tài khoản cùng toàn bộ dữ liệu | `/account` |
| | Tạo và thu hồi tối đa 10 token API (`cp_...`) | `/account` |
| Kiểm tra bài | Tải lên **PDF** hoặc **DOCX**, hoặc **dán văn bản** (thân bài và danh mục tham khảo riêng) | `/documents/new` |
| | Theo dõi tiến độ 9 bước theo thời gian thực; hủy; "Tiếp tục từ bước N" khi một bước lỗi | `/runs/{id}` |
| | Kiểm tra lại cùng tài liệu; xóa tài liệu | `/documents` |
| Báo cáo | **Tổng quan**: số liệu tài liệu tham khảo và nhận định, việc nên làm tiếp | `/runs/{id}/report` |
| | **Tài liệu tham khảo**: trạng thái, trường lệch, nguồn đã tra, nút tra lại nguồn lỗi | `/runs/{id}/references` |
| | **Nhận định**: lọc theo trạng thái hoặc số tham khảo; ngăn chi tiết có đoạn trích nguồn, giải thích, giới hạn | `/runs/{id}/claims` |
| | **Thiếu toàn văn**: tài liệu chưa có văn bản; tải PDF của nguồn lên rồi **Kiểm tra lại** chỉ các nhận định liên quan | `/runs/{id}/missing` |
| | Phản hồi đúng/sai cho từng phán quyết | ngăn chi tiết |
| | Xuất **Markdown**, **HTML bản in**, **PDF** | `report.md`, `report.html`, `report.pdf` |

Mỗi người dùng được `CITEPROOF_RUNS_PER_DAY` lần chạy mỗi 24 giờ (mặc định 20).

### 2.2. Quản trị viên

Có mọi quyền của người dùng, không bị giới hạn số lần chạy, cộng thêm:

- **Người dùng** (`/admin/users`): xem danh sách, tạo tài khoản, khóa, mở khóa, xóa vĩnh viễn.
- **Mã mời** (`/admin/invites`): tạo và thu hồi mã mời dùng một lần.
- **Tùy chọn khi tạo lần chạy** (người dùng thường luôn chạy mặc định):
  - Biến thể kiểm chứng: `V0`, `V1`, `V2` (mặc định), `V3`, `V4`, `V2+A2` ([mục 3.4](#34-biến-thể-kiểm-chứng)).
  - Xuyên ngôn ngữ: `X2` (mặc định: dịch nhận định không phải tiếng Anh sang tiếng Anh để tìm thêm bằng chứng) hoặc `X1` (không dịch).
  - Bật Agent A1 tra lại tài liệu tham khảo chưa tìm thấy.
- Phần "Chi tiết kỹ thuật" trong báo cáo.
- **CLI** (`python -m citeproof.cli`): `create-user [--admin]`, `create-invite`, `seed-sample` (chỉ local), `harvest-oai`.

### 2.3. REST API

Mọi chức năng của người dùng có thể gọi qua `/api/v1` bằng token. Xem [mục 9](#9-rest-api).

### 2.4. Bộ đánh giá

Đo độ chính xác trên bộ dữ liệu đã gán nhãn: Macro-F1 cho phán quyết nhận định, Accuracy cho tài liệu tham khảo, so sánh các biến thể. Xem [mục 8](#8-đánh-giá).

---

## 3. Cách hoạt động: 9 bước xử lý

Mỗi lần kiểm tra là một **lần chạy** gồm 9 bước, do `worker` xử lý bất đồng bộ qua hàng đợi job trong PostgreSQL (lease có heartbeat, thử lại với backoff, tiếp tục được sau khi worker khởi động lại). Lần chạy **đóng băng cấu hình** lúc tạo: biến thể, X1/X2, chế độ truy xuất, model LLM, model embedding, giới hạn. Đổi cấu hình chỉ ảnh hưởng lần chạy mới.

Kết quả cấp tài liệu (S1, S2, S4) và cấp nguồn (S5, S6) được tạo một lần rồi dùng lại cho các lần chạy sau và cho mọi người dùng.

| Bước | Làm gì | Nguồn / công cụ (theo thứ tự thử) | Kết quả | Khi lỗi |
|---|---|---|---|---|
| **S1** Đọc tài liệu | Chuyển file thành văn bản có cấu trúc, nhận diện ngôn ngữ, đếm trang | PDF: **GROBID**; DOCX: parser nội bộ; văn bản dán: dùng trực tiếp | `parsed.json`, ngôn ngữ, số trang | GROBID không có → `pypdfium2` (cảnh báo `PDF_TEXT_FALLBACK`) |
| **S2** Tách danh mục tham khảo | Tách từng mục và các trường (tác giả, năm, tiêu đề, DOI, loại) | **GROBID** → **luật** lấp chỗ thiếu (giữ cách viết tên người Việt) → **LLM** `reference.parse` cho mục chưa có tiêu đề lẫn DOI | `reference_entries` | Dùng luật (cảnh báo `REFERENCE_PARSE_DEGRADED`) |
| **S3** Tra cứu tài liệu tham khảo | Xác minh từng mục tồn tại và đúng thông tin | Xem [3.1](#31-tra-cứu-tài-liệu-tham-khảo-s3) | `works`, `reference_checks` | Ngắt nguồn lỗi; mục lỗi → `LOOKUP_FAILED` |
| **S4** Trích dẫn và nhận định | Tìm marker (`[1]`, `[2-4]`, `[1, tr. 25]`, `(Nguyễn và cs., 2020)`), nối với mục tham khảo, cắt phần câu là nhận định | Luật → **LLM** `claim.extract` | `citations`, `citation_links`, `claims` | Giữ nhận định theo luật |
| **S5** Lấy văn bản nguồn | Lấy tóm tắt và PDF toàn văn của các bài đã khớp | Xem [3.2](#32-lấy-văn-bản-nguồn-s5) | `source_files` | Không có → `NO_ACCESSIBLE_TEXT`, người dùng tải lên |
| **S6** Lập chỉ mục nguồn | Đọc PDF nguồn, chia đoạn 250–400 token (giữ trang, mục), tạo vector | **GROBID** (dự phòng `pypdfium2`); **embedding** khi bật hybrid | `source_chunks` (văn bản, chỉ mục full-text, vector 1024 chiều) | Đoạn lưu không có vector, lần chạy sau bổ sung |
| **S7** Tìm đoạn liên quan | Với mỗi cặp nhận định–nguồn toàn văn, chọn `RETRIEVAL_K` đoạn liên quan nhất | Xem [3.3](#33-tìm-đoạn-liên-quan-s7) | `retrieval_results` | Bỏ qua với V0, V1, V3 |
| **S8** Đối chiếu nhận định | Tiền kiểm tất định, rồi phán quyết theo biến thể | **LLM** `verdict.judge` hoặc agent A2 | `claim_verifications` (trạng thái, giải thích, đoạn trích) | Lỗi một cặp → `PROCESSING_ERROR` cho cặp đó; quá trần chi phí → dừng gọi LLM |
| **S9** Hoàn tất | Cộng chi phí LLM; lần chạy con (Kiểm tra lại) gộp kết quả lần chạy cha | | `cost_estimate` | Báo cáo dựng khi xem, không lưu sẵn |

### 3.1. Tra cứu tài liệu tham khảo (S3)

1. Không có tiêu đề lẫn DOI → `PARSE_FAILED`, không tra.
2. Trang web, luận văn, loại khác không có DOI → `UNSUPPORTED_TYPE`. Mọi tài liệu không có DOI mà có URL (kể cả khi GROBID không nhận ra là trang web): kiểm tra URL còn hoạt động và tìm bản lưu trên **archive.org**; báo cáo hiện kết quả này và gợi ý kiểm tra liên kết không truy cập được.
3. Có DOI → **Crossref** theo DOI → **OpenAlex** theo DOI.
4. Chưa khớp và có tiêu đề → tìm theo tiêu đề ở **Crossref** → **OpenAlex** → **Semantic Scholar**, dừng ở nguồn đầu tiên có bài khớp.
5. Tài liệu có chữ tiếng Việt (hoặc luận văn tiếng Việt không DOI) → nguồn trong nước: **chỉ mục OAI-PMH cục bộ** (mặc định VJOL, tra trong DB) → **DSpace REST** (mặc định kho ĐHQGHN) → **DSpace OpenSearch** (nếu cấu hình) → **CORE** (khi có khóa). Chỉ nhận khi họ tác giả đầu khớp và năm lệch không quá 1.
6. Tùy chọn **Agent A1** (LLM có công cụ tra cứu) khi không tìm thấy, parse lỗi, hoặc hai ứng viên sát điểm. Mã, không phải LLM, quyết định kết quả cuối.

Mọi lời gọi đi qua cache (`metadata_cache`: 30 ngày nếu tìm thấy, 7 ngày nếu không), giới hạn tốc độ theo nguồn, thử lại tối đa 2 lần khi lỗi tạm thời, và ngắt mạch nguồn lỗi 3 lần liên tiếp trong một lần chạy. Kết quả là lĩnh vực của các bài đã khớp (OpenAlex) cũng được dùng để cảnh báo bài ngoài lĩnh vực hỗ trợ (`OUT_OF_DOMAIN`).

### 3.2. Lấy văn bản nguồn (S5)

- **Tóm tắt**: lấy từ metadata đã tra (Crossref dạng JATS, OpenAlex dạng chỉ mục đảo).
- **Toàn văn PDF**: **arXiv** → **ACL Anthology** → **OpenAlex** (bản truy cập mở) → **Unpaywall** (chỉ khi có `CITEPROOF_CONTACT_EMAIL`) → galley OJS từ chỉ mục OAI (chỉ host trong `CITEPROOF_OAI_FULLTEXT_HOSTS`). Dừng ở PDF đầu tiên tải được.
- Mọi URL tải qua client chống SSRF (chặn IP nội bộ, địa chỉ metadata đám mây, scheme lạ), giới hạn dung lượng `CITEPROOF_MAX_SOURCE_BYTES`.
- Người dùng tải PDF lên ở tab **Thiếu toàn văn**: hệ thống so tiêu đề của file với tài liệu tham khảo và cảnh báo nếu không khớp.

### 3.3. Tìm đoạn liên quan (S7)

- **Lexical**: tìm theo từ khóa bằng PostgreSQL full-text (`ts_rank_cd`).
- **Vector** (khi bật embedding): so độ tương đồng cosine giữa vector của nhận định và vector từng đoạn (pgvector).
- **X2**: nhận định không phải tiếng Anh được dịch sang tiếng Anh (LLM `claim.translate`) để tìm thêm; bản dịch làm mất con số bị bỏ.
- Gộp các danh sách bằng **Reciprocal Rank Fusion** (k = 60), lấy `CITEPROOF_RETRIEVAL_K` đoạn (mặc định 6).
- Chế độ: `hybrid` khi đã cấu hình embedding, ngược lại `lexical`. Chế độ `vector` chỉ dùng trong bộ đánh giá.

### 3.4. Biến thể kiểm chứng

| Biến thể | Đọc gì | Khi nào dùng |
|---|---|---|
| `V0` | Chỉ nhận định và thông tin tài liệu tham khảo, không đọc nguồn ("closed-book") | Mốc so sánh trong đánh giá |
| `V1` | Toàn bộ tóm tắt của nguồn | Khi chỉ có tóm tắt |
| **`V2`** (mặc định) | Các đoạn toàn văn tìm ở S7; không có toàn văn thì như V1 | Dùng thường ngày |
| `V3` | Tách nhận định thành tối đa 4 ý (LLM `claim.decompose`), mỗi ý tìm và phán quyết riêng rồi gộp | Nhận định dài, nhiều ý |
| `V4` | Agent A2 tự điều hướng, tìm và đọc trong toàn văn | Chính xác hơn, tốn hơn |
| `V2+A2` | Chạy V2; chỉ khi V2 ra "không hỗ trợ" hoặc "hỗ trợ một phần" trên toàn văn thì A2 xem lại | Cân bằng chi phí và độ chính xác |

Trước khi gọi LLM, S8 tiền kiểm tất định (không phải nhận định, trích dẫn không nối được, tài liệu chưa tìm thấy, không có nguồn, nguồn không có đoạn, ngôn ngữ không hỗ trợ, không có LLM). Mỗi lời gọi LLM được kiểm trần chi phí `CITEPROOF_RUN_MAX_COST_USD` trước khi gửi; quá trần thì cặp đó nhận `COST_LIMIT_REACHED`.

### 3.5. Các tác vụ LLM

| Khóa | Bước | Việc |
|---|---|---|
| `reference.parse` (W1) | S2 | Tách trường của mục tham khảo khó |
| `claim.extract` (W2) | S4 | Cắt phần câu là nhận định |
| `claim.translate` (W3) | S7 | Dịch nhận định cho X2 |
| `claim.decompose` (W4) | S8 (V3) | Tách nhận định thành các ý |
| `verdict.judge` (W5) | S8 | Phán quyết trên đoạn bằng chứng |
| `verdict.judge_closed_book` | S8 (V0) | Phán quyết không có nguồn |
| `agent.reference_resolver` (A1) | S3 | Agent tra lại tài liệu tham khảo |
| `agent.evidence_investigator` (A2) | S8 (V4, V2+A2) | Agent đọc toàn văn |

Kết quả LLM được cache theo provider, model và prompt; không có LLM thì các bước hạ về luật (cảnh báo `LLM_NOT_CONFIGURED`).

---

## 4. Kiến trúc và cấu trúc mã

### 4.1. Các dịch vụ (Docker Compose)

| Service | Vai trò |
|---|---|
| `db` | PostgreSQL 17 với `pgvector` (vector) và `pg_trgm` (so khớp gần đúng) |
| `grobid` | Đọc PDF học thuật (cổng 8070) |
| `migrate` | Chạy Alembic migration rồi thoát |
| `app` | Web (FastAPI + Jinja + HTMX) và REST API, cổng 8000 |
| `worker` | Chạy 9 bước xử lý |
| `s3` (profile `s3`) | SeaweedFS để thử lưu file kiểu S3 ở local |

Pilot (`docker-compose.prod.yml`) thêm `caddy` (HTTPS tự động), `oai-harvest` (thu thập chỉ mục mỗi 24 giờ) và `backup` (sao lưu DB và storage mỗi ngày).

### 4.2. Thư mục mã nguồn (`src/citeproof/`)

| Thư mục | Nội dung |
|---|---|
| `web/` | Route giao diện, template, CSS/JS, nhãn tiếng Việt, bảo mật (CSP, CSRF), giới hạn tốc độ |
| `api/` | REST API `/api/v1` |
| `services/` | Nghiệp vụ dùng chung cho web/API: tài khoản, tài liệu, báo cáo, PDF, xóa dữ liệu, token, mật khẩu, admin, thu hồi OAI |
| `pipeline/` | Worker, hàng đợi job, cấu hình lần chạy (`RunConfig`), registry các bước |
| `modules/` | Logic từng bước: `documents` (S1), `references` (S2, S3, A1), `citations` (S4), `sources` (S5, S6), `retrieval` (S7), `verification` (S8, V0–V4), `reports` (S9) |
| `integrations/` | Kết nối bên ngoài: GROBID, metadata (Crossref, OpenAlex, Semantic Scholar, DSpace, CORE, chỉ mục OAI), nguồn mở (arXiv, ACL, OpenAlex, Unpaywall, galley OAI), embedding, mail, HTTP chống SSRF |
| `llm/` | Provider (Anthropic, OpenAI-compatible), cache, theo dõi chi phí, agent runner, công cụ cho agent |
| `prompts/` | Prompt theo tác vụ và phiên bản |
| `parsing/` | Đọc PDF/TEI/DOCX/văn bản, nhận diện ngôn ngữ và bảng mã tiếng Việt cũ (TCVN3, VNI) |
| `db/` | ORM model (tài liệu, tham khảo, trích dẫn, nguồn, truy xuất, phán quyết, job, LLM, người dùng, OAI...) |
| `storage/` | Lưu file local hoặc S3 |
| `evaluation/` | Bộ đánh giá |
| `core/` | Cấu hình (`settings.py`), mặc định, enum, lỗi, log |

Ngoài ra: `migrations/` (Alembic), `benchmark/configs/` (cấu hình thực nghiệm), `docker/` (Dockerfile, Caddy, khởi tạo DB), `scripts/` (sao lưu/khôi phục, smoke test, chụp màn hình giao diện), `tests/`.

### 4.3. Bảo mật và quyền riêng tư

- Mật khẩu băm Argon2; token API và token đặt lại mật khẩu chỉ lưu SHA-256; chống dò mật khẩu theo email và theo IP.
- CSP chặt, CSRF cho mọi form, cookie Secure ngoài môi trường local, giới hạn số yêu cầu mỗi IP.
- Mọi URL lấy từ bài của người dùng (bản mở, trang web) đi qua client chống SSRF; dựng PDF báo cáo không truy cập mạng ngoài.
- Người dùng chỉ thấy dữ liệu của mình (tài nguyên của người khác trả 404); xóa tài khoản xóa toàn bộ tài liệu, lần chạy và file.
- Log không chứa nội dung bài, URL, truy vấn hay khóa API.

---

## 5. Chạy trên máy

```bash
cp .env.example .env                  # rồi điền khóa cần thiết (mục 6)
docker compose up -d --build          # db, grobid, migrate, app (cổng 8000), worker
```

Mở http://127.0.0.1:8000. Tạo tài khoản bằng CLI (mật khẩu nhập ẩn hai lần):

```bash
uv run python -m citeproof.cli create-user --email ban@vi.du --name "Tên bạn" --admin
uv run python -m citeproof.cli create-invite --days 14    # mã mời cho người khác đăng ký ở /register
uv run python -m citeproof.cli seed-sample --email ban@vi.du   # thêm bài mẫu đủ mọi trạng thái
```

CLI chạy trên máy host, nối tới DB ở `localhost:5432` (mặc định của `CITEPROOF_DATABASE_URL`).

Sau khi sửa `.env`, chạy `docker compose up -d` để `app` và `worker` nhận cấu hình mới. Làm khi không có lần chạy đang dở, vì khởi động lại worker làm gián đoạn lần chạy. `docker-compose.yml` không đặt `restart:`, nên sau khi khởi động lại máy cần chạy lại `docker compose up -d`.

Theo dõi worker:

```bash
docker compose logs -f worker | grep -E "stage_|embedding_skipped|error"
```

### Thực nghiệm giao diện

- **Bài mẫu**: nút "Thêm bài mẫu" ở trang "Tài liệu của tôi", hoặc lệnh `seed-sample`. Chỉ có khi `CITEPROOF_ENV=local`.
- **Chế độ thử** ở form "Kiểm tra bài mới" (chỉ local): đặt thời gian mỗi bước và bước giả lập lỗi để xem trang tiến độ, lỗi và "Tiếp tục từ bước N".
- Tài khoản `--admin` thấy thêm lựa chọn biến thể và phần "Chi tiết kỹ thuật".
- Khi chạy sau reverse proxy (pilot), đặt `CITEPROOF_TRUSTED_PROXIES` là IP của proxy; nếu không, mọi người dùng chung một IP và giới hạn đăng nhập theo IP sẽ chặn cả lớp.

---

## 6. Cấu hình

Mọi biến nằm trong `.env` (Compose tự nạp, tệp không bắt buộc phải có). Ý nghĩa và giá trị mặc định của **từng biến** được ghi chú trong [`.env.example`](.env.example). Bảng dưới tóm tắt dịch vụ bên ngoài:

| Dịch vụ | Dùng ở | Cần gì | Biến |
|---|---|---|---|
| LLM | S2, S3 (A1), S4, S7, S8 | Khóa của provider | `CITEPROOF_LLM_PROVIDER`, `..._API_KEY`, `CITEPROOF_LLM_MODELS`, `CITEPROOF_LLM_PRICES` |
| Embedding (bật hybrid) | S6, S7 | Endpoint `/embeddings`, vector 1024 chiều | `CITEPROOF_EMBEDDING_*` |
| GROBID | S1, S2, S6 | Có sẵn trong compose | `CITEPROOF_GROBID_URL` |
| Crossref | S3, S5 | Không cần khóa | `CITEPROOF_CONTACT_EMAIL` (nên có) |
| OpenAlex | S3, S5 | Khóa miễn phí (nên có) | `CITEPROOF_OPENALEX_API_KEY` |
| Semantic Scholar | S3 | Khóa (nên có, không có hay bị 429) | `CITEPROOF_SEMANTIC_SCHOLAR_API_KEY` |
| Unpaywall | S5 | Email liên hệ | `CITEPROOF_CONTACT_EMAIL` |
| arXiv, ACL Anthology, archive.org | S3, S5 | Không cần | `CITEPROOF_WEB_ARCHIVE_LOOKUP` |
| DSpace (kho trong nước) | S3 | Không cần | `CITEPROOF_DSPACE_REST_URLS`, `CITEPROOF_DSPACE_OPENSEARCH_URLS` |
| CORE | S3 | Khóa | `CITEPROOF_CORE_API_KEY` |
| Chỉ mục OAI-PMH | S3, S5 | Chạy `harvest-oai` | `CITEPROOF_OAI_*` |
| Email | Quên mật khẩu | SMTP (pilot) | `CITEPROOF_MAIL_BACKEND`, `CITEPROOF_SMTP_*` |
| S3 / MinIO / R2 | Lưu file | Tùy chọn | `CITEPROOF_STORAGE_BACKEND`, `CITEPROOF_S3_*` |

### 6.1. LLM

Chỉ một provider LLM mỗi lần triển khai, chọn bằng `CITEPROOF_LLM_PROVIDER`: `anthropic` (mặc định) hoặc `openai_compatible` (mọi máy chủ có API Chat Completions kiểu OpenAI: OpenAI, Gemini, OpenRouter, FPT AI Factory, Ollama...). Đặt biến vào `.env` ở thư mục gốc, rồi `docker compose up -d --build`.

**Anthropic** (mặc định):

```bash
echo 'CITEPROOF_ANTHROPIC_API_KEY=sk-ant-...' >> .env
```

**Tương thích OpenAI**: đặt `CITEPROOF_LLM_PROVIDER=openai_compatible`, `CITEPROOF_OPENAI_BASE_URL` (và `CITEPROOF_OPENAI_API_KEY` nếu máy chủ cần khóa), cùng `CITEPROOF_LLM_MODELS` và `CITEPROOF_LLM_PRICES`.

`CITEPROOF_LLM_MAX_TOKENS` (mặc định 16000 cho `verdict.*` và `agent.*`) phải nằm trong giới hạn token đầu ra của model đã chọn, nếu không provider trả 400 và tác vụ ghi `PROCESSING_ERROR`.

`CITEPROOF_RUN_MAX_COST_USD` phải lớn hơn một lần giữ chỗ chi phí của W5 (giá đầu ra x `max_tokens` của `verdict.judge`, khoảng 0,16 USD với mặc định); nếu thấp hơn, không lệnh gọi W5 nào chạy và các cặp nhận `COST_LIMIT_REACHED`.

| Nhà cung cấp | `CITEPROOF_OPENAI_BASE_URL` | Ghi chú |
|---|---|---|
| OpenAI | `https://api.openai.com/v1` | Cần `CITEPROOF_OPENAI_API_KEY` |
| Gemini | `https://generativelanguage.googleapis.com/v1beta/openai/` | Cần khóa Gemini; tên model theo Gemini |
| OpenRouter | `https://openrouter.ai/api/v1` | Tên model dạng `hãng/model` |
| FPT AI Factory | `https://mkp-api.fptcloud.com/v1` | Cần khóa FPT Marketplace; với `DeepSeek-V4-Flash` đặt `CITEPROOF_OPENAI_STRUCTURED_OUTPUT=none` |
| Ollama | `http://localhost:11434/v1` | Không cần khóa; giá `[0,0]`. Trong Docker dùng `http://host.docker.internal:11434/v1` (worker đã có `extra_hosts: host.docker.internal:host-gateway`) |

Quy tắc bắt buộc (server từ chối khởi động nếu vi phạm):

- **Đặt model cho TẤT CẢ tác vụ trong `CITEPROOF_LLM_MODELS`**, đủ 8 khóa (map này thay hẳn mặc định, không trộn): `reference.parse`, `claim.extract`, `claim.translate`, `claim.decompose`, `verdict.judge`, `verdict.judge_closed_book`, `agent.reference_resolver`, `agent.evidence_investigator`. Thiếu khóa nào hoặc thiếu giá của model nào thì khởi động báo lỗi nêu tên khóa/model đó (thiếu khóa cũng bị từ chối với Anthropic khi đã có khóa API).
- **Mọi model trong `CITEPROOF_LLM_MODELS` phải có giá** trong `CITEPROOF_LLM_PRICES`: JSON `{"model":[đầu_vào,đầu_ra]}`, USD trên 1 triệu token. Model chạy cục bộ khai `[0,0]`.
- Nên đặt `CITEPROOF_LLM_PROVIDER_NAME` và `CITEPROOF_LLM_PROVIDER_POLICY_URL` để màn hình đồng ý nêu đúng nhà cung cấp (thiếu tên thì chỉ có cảnh báo trong log).

Ví dụ OpenAI (chép nguyên vào `.env`; tên model và giá chỉ để minh họa, kiểm tra lại giá hiện hành của hãng):

```bash
CITEPROOF_LLM_PROVIDER=openai_compatible
CITEPROOF_OPENAI_BASE_URL=https://api.openai.com/v1
CITEPROOF_OPENAI_API_KEY=sk-...
CITEPROOF_LLM_MODELS='{"reference.parse":"gpt-4o-mini","claim.extract":"gpt-4o-mini","claim.translate":"gpt-4o-mini","claim.decompose":"gpt-4o-mini","verdict.judge":"gpt-4o","verdict.judge_closed_book":"gpt-4o","agent.reference_resolver":"gpt-4o","agent.evidence_investigator":"gpt-4o"}'
CITEPROOF_LLM_PRICES='{"gpt-4o-mini":[0.15,0.6],"gpt-4o":[2.5,10.0]}'
CITEPROOF_LLM_PROVIDER_NAME=OpenAI
CITEPROOF_LLM_PROVIDER_POLICY_URL=https://openai.com/policies/privacy-policy
```

Ví dụ Ollama chạy trong Docker (đã `ollama pull qwen2.5:14b`):

```bash
CITEPROOF_LLM_PROVIDER=openai_compatible
CITEPROOF_OPENAI_BASE_URL=http://host.docker.internal:11434/v1
CITEPROOF_LLM_MODELS='{"reference.parse":"qwen2.5:14b","claim.extract":"qwen2.5:14b","claim.translate":"qwen2.5:14b","claim.decompose":"qwen2.5:14b","verdict.judge":"qwen2.5:14b","verdict.judge_closed_book":"qwen2.5:14b","agent.reference_resolver":"qwen2.5:14b","agent.evidence_investigator":"qwen2.5:14b"}'
CITEPROOF_LLM_PRICES='{"qwen2.5:14b":[0,0]}'
CITEPROOF_LLM_PROVIDER_NAME="Ollama (máy chủ nội bộ)"
```

Biến tinh chỉnh (tùy chọn): `CITEPROOF_OPENAI_TIMEOUT_SECONDS` (600), `CITEPROOF_OPENAI_MAX_RETRIES` (2), `CITEPROOF_OPENAI_STRUCTURED_OUTPUT` (`json_schema` mặc định; `json_object` hoặc `none` cho máy chủ không hỗ trợ schema), `CITEPROOF_OPENAI_SEND_REASONING_EFFORT` (`false`). Fallback phía server khi model từ chối và prompt caching chỉ có ở Anthropic.

**Hệ quả khi đổi provider.** Định danh provider là `anthropic` hoặc `openai_compatible:<host>[:port]` (đổi host cũng là đổi provider). Mỗi lần chạy đóng băng provider lúc tạo, nên sau khi đổi: báo cáo cũ không kiểm chứng lại hoặc tiếp tục được (hiện thông báo yêu cầu tạo lần kiểm tra mới); người dùng phải đồng ý lại; cache LLM tách riêng theo định danh nên không dùng lại kết quả của provider cũ.

Không cấu hình provider nào (không có khóa Anthropic, hoặc `openai_compatible` thiếu `CITEPROOF_OPENAI_BASE_URL`) thì các bước dùng LLM hạ cấp về luật và lần chạy có cảnh báo `LLM_NOT_CONFIGURED`.

**Thêm một provider mới:**

1. Cài `LLMProvider` (`src/citeproof/llm/providers/base.py`) trong `src/citeproof/llm/providers/`.
2. Thêm vào contract test tham số hóa `tests/llm/contract/test_provider_contract.py` (SDK giả, không gọi mạng).
3. Đăng ký trong `make_provider` (`src/citeproof/llm/factory.py`), và cho định danh ở `src/citeproof/llm/identity.py`.
4. Thêm giá trị vào `llm_provider` trong `src/citeproof/core/settings.py` (cùng biến cấu hình riêng của provider).

### 6.2. Embedding (tìm kiếm hybrid)

Đặt `CITEPROOF_EMBEDDING_BASE_URL` là bật hybrid cho các lần chạy mới. Endpoint phải tương thích OpenAI (`/embeddings`) và trả vector **đúng 1024 chiều** (cột `source_chunks.embedding`).

| Nhà cung cấp | Base URL | Model | Ghi chú |
|---|---|---|---|
| FPT AI Factory | `https://mkp-api.fptcloud.com/v1` | `Vietnamese_Embedding` | Tinh chỉnh từ BGE-M3, ngữ cảnh 8k, trả sẵn 1024 chiều: **không** đặt `CITEPROOF_EMBEDDING_DIMENSIONS`. Nhanh, rẻ |
| Ollama | `http://host.docker.internal:11434/v1` | `bge-m3` | Model thiết kế gốc; miễn phí, chạy trên máy |
| Gemini | `https://generativelanguage.googleapis.com/v1beta/openai/` | `gemini-embedding-2` | Bắt buộc `CITEPROOF_EMBEDDING_DIMENSIONS=1024`. Gói miễn phí tính mỗi đoạn là một request (khoảng 100 đoạn/phút, 1.000 đoạn/ngày) nên dễ bị 429 và thiếu vector |
| OpenAI | `https://api.openai.com/v1` | `text-embedding-3-*` | Đặt `CITEPROOF_EMBEDDING_DIMENSIONS=1024` |

Không nên dùng `multilingual-e5-large`: ngữ cảnh chỉ 512 token và cần tiền tố `query:`/`passage:` mà CiteProof không thêm.

Khi đổi model embedding: S7 chỉ dùng vector của đúng model đã đóng băng trong lần chạy, và S6 chỉ bổ sung vector cho đoạn **chưa có** vector. Vì vậy sau khi đổi model, xóa vector cũ để lần chạy sau nhúng lại:

```bash
docker compose exec db psql -U citeproof -d citeproof -c \
  "update source_chunks set embedding=null, embedding_model=null where embedding_model='<model cũ>'"
```

Embedding lỗi tạm thời (ví dụ 429) không làm hỏng lần chạy: đoạn được lưu không có vector (log `embedding_skipped`), chỉ tìm được bằng từ khóa, và lần chạy sau tự bổ sung.

### 6.3. Tra cứu học thuật

- `CITEPROOF_CONTACT_EMAIL`: email thật của **người vận hành** (không phải người dùng). Đưa Crossref và OpenAlex vào "polite pool" và **bật Unpaywall**; thiếu thì Unpaywall bị bỏ qua.
- `CITEPROOF_OPENALEX_API_KEY`: tạo miễn phí tại openalex.org → Settings → API key. Không có khóa thì hạn mức nhỏ, dùng chung theo IP.
- `CITEPROOF_SEMANTIC_SCHOLAR_API_KEY`: xin tại semanticscholar.org/product/api (form yêu cầu email học thuật hoặc công ty, duyệt thủ công). Code tự giới hạn 0,3 request/giây.
- `CITEPROOF_CORE_API_KEY`: đăng ký tại core.ac.uk/services/api; chọn đúng loại (Academic, Non-Academic, Personal) theo cách bạn dùng. Khóa sai thì CORE trả 401 và nguồn này bị ngắt trong lần chạy.
- Bảng giới hạn tốc độ theo nguồn: `CITEPROOF_METADATA_RATE_LIMITS`.

### 6.4. Email (quên mật khẩu)

`CITEPROOF_MAIL_BACKEND`:

- `none` (mặc định trong mã): tắt, ẩn link "Quên mật khẩu?".
- `file`: mỗi thư ghi thành `.eml` trong `var/mail` của container `app`, dùng ở local. Đọc bằng `docker compose exec app sh -c 'cat var/mail/*.eml'`.
- `smtp`: gửi thật qua `CITEPROOF_SMTP_*`. Link trong thư dựng từ `CITEPROOF_PUBLIC_BASE_URL` (mặc định `https://CITEPROOF_DOMAIN`, rồi `http://localhost:8000`).

### 6.5. GROBID

GROBID đã chạy sẵn trong compose (cổng 8070, worker gọi qua `http://grobid:8070`); không cần cài thêm. Khi GROBID không truy cập được, bước đọc PDF dùng `pypdfium2` dự phòng.

### 6.6. Chỉ mục tạp chí Việt Nam (OAI-PMH)

`harvest-oai` tải danh mục bài báo (tiêu đề, tác giả, năm, tạp chí, DOI, link; không có toàn văn) của các endpoint trong `CITEPROOF_OAI_ENDPOINTS` (mặc định VJOL) vào bảng `oai_records`. Bước tra cứu tài liệu tham khảo dùng bảng này để xác minh bài tạp chí trong nước không có DOI, chỉ khi tài liệu là tiếng Việt (hoặc luận văn không DOI) và các nguồn quốc tế không khớp. Bảng trống thì nguồn này không tìm được gì.

**Chạy trên máy chủ, không chạy đủ ở máy cá nhân:** lần đầu với VJOL mất vài giờ (`Crawl-delay: 5` giây mỗi trang). Ở local chỉ thử vài trang:

```bash
uv run python -m citeproof.cli harvest-oai --max-pages 5
```

Khi triển khai pilot, service `oai-harvest` trong `docker-compose.prod.yml` tự chạy ngay khi khởi động rồi lặp lại mỗi 24 giờ; không cần chạy tay. Bị ngắt giữa chừng (khởi động lại, mất mạng) thì lần sau tiếp tục từ chỗ dở; các lần sau chỉ tải bài mới. Theo dõi trên máy chủ:

```bash
docker compose -f docker-compose.prod.yml --env-file .env.production logs -f oai-harvest
docker compose -f docker-compose.prod.yml --env-file .env.production exec db \
  psql -U citeproof -d citeproof -c "select count(*) from oai_records"
```

---

## 7. Triển khai pilot

Một máy chủ, HTTPS tự động qua Caddy:

```bash
cp .env.production.example .env.production   # quyền 600, thay mọi giá trị CHANGE_ME_*
docker compose -f docker-compose.prod.yml --env-file .env.production up -d
```

- DNS của `CITEPROOF_DOMAIN` phải trỏ về máy chủ trước khi khởi động (Caddy xin chứng chỉ).
- Ở `CITEPROOF_ENV=pilot`, app **từ chối khởi động** khi thiếu biến bắt buộc hoặc còn `CHANGE_ME_` (ví dụ tên nhà cung cấp LLM/embedding cho màn hình đồng ý, mật khẩu DB, tên miền).
- Dùng `CITEPROOF_MAIL_BACKEND=smtp` và đặt `CITEPROOF_TRUSTED_PROXIES` đúng IP của Caddy.
- Service `backup` sao lưu DB và storage mỗi ngày vào `./backups` (giữ `BACKUP_KEEP_DAYS` ngày); khôi phục bằng `scripts/restore.sh`. Nên diễn tập khôi phục trước khi có người dùng thật.
- Service `oai-harvest` tự thu thập chỉ mục tạp chí Việt Nam ([6.6](#66-chỉ-mục-tạp-chí-việt-nam-oai-pmh)).

---

## 8. Đánh giá

```bash
make eval          # bộ đánh giá mini; gọi LLM thật (cần khóa, trừ server cục bộ) và ghi cache
make eval-replay   # phát lại cache đó, không gọi LLM
```

Bộ đánh giá chạy trên DB riêng (`CITEPROOF_EVAL_DATABASE_URL`) và provider đang cấu hình, với 3 chế độ cache: `read_write`, `replay` (không gọi LLM, chi phí 0), `fresh`. Cấu hình thực nghiệm trong `benchmark/configs/`: `v0`, `v1`, `v2-x1`, `v2-x1-hybrid`, `v2-x1-vector`, `v2-x2`, `v3`. Bộ dữ liệu thật đặt ở `benchmark/datasets/` (không commit); xem [`benchmark/README.md`](benchmark/README.md).

Để phát lại cache của provider khác mà không cần cấu hình nó (chỉ ở chế độ replay): `uv run python -m citeproof.evaluation run --dataset tests/fixtures/eval/mini.jsonl --config benchmark/configs/v2-x2.yaml --mode replay --provider-identity openai_compatible:<host>[:port]`.

---

## 9. REST API

API JSON tại `/api/v1`, song song với giao diện web. Schema OpenAPI: `/api/v1/openapi.json`.

- **Xác thực:** tạo token ở trang Tài khoản → mục "Token API" (chỉ hiện một lần), rồi gửi
  `Authorization: Bearer cp_…`. Frontend cùng domain có thể dùng cookie phiên; khi đó các request
  thay đổi dữ liệu phải gửi header `X-CSRF-Token`. Đổi/đặt lại mật khẩu thu hồi mọi token.
- **Lỗi:** `{"error": {"code": "...", "message": "...", "details": {}}}`.
  - 400: `INVALID_INPUT` (JSON/tham số sai; `details.errors` liệt kê `loc` và `type` từng trường),
    `EMPTY_FILE`, `WRONG_PASSWORD` hoặc mã lỗi nghiệp vụ khác.
  - 401 `UNAUTHENTICATED`: chỉ khi token/phiên không hợp lệ.
  - 403 `CONSENT_REQUIRED`/`CSRF_FAILED`; 404 `NOT_FOUND` (tài nguyên của người khác cũng là
    404); 409 (ví dụ `RUN_NOT_ACTIVE`); 413 `FILE_TOO_LARGE`.
  - 429 `QUOTA_EXCEEDED` (hết lượt trong ngày) hoặc `RATE_LIMITED` (quá số yêu cầu mỗi phút, có
    header `Retry-After`; tải tệp chịu giới hạn riêng chặt hơn).
- **Đọc:** `GET /me`, `GET /documents?limit=&cursor=`, `GET /documents/{id}`, `GET /runs/{id}`,
  `GET /runs/{id}/references`, `GET /runs/{id}/claims`, `GET /runs/{id}/claims/{cv_id}`,
  `GET /runs/{id}/missing-sources`, `GET /runs/{id}/report?format=md|html|pdf`.
- **Ghi:** `POST /me/consent`, `DELETE /me`, `POST /documents` (multipart `file`),
  `POST /documents/text` (JSON), `DELETE /documents/{id}`, `POST /documents/{id}/runs`,
  `POST /runs/{id}/cancel|resume|reverify|retry-lookups`,
  `POST /runs/{id}/reference-entries/{ref_id}/source-file`,
  `POST /claim-verifications/{id}/feedback`. Thao tác gửi việc cho LLM cần đã đồng ý dữ liệu.
  - `POST /documents/{id}/runs` nhận body JSON tùy chọn (`variant`, `cross_lingual`,
    `resolver_enabled`, chỉ admin có tác dụng); không gửi body thì chạy mặc định.
  - `DELETE /me` cần body `{"password": "..."}`; sai mật khẩu → 400 `WRONG_PASSWORD`, tính vào giới
    hạn đăng nhập (quá số lần → 429).

```bash
TOKEN=cp_xxx
curl -s -H "Authorization: Bearer $TOKEN" -F file=@bai.pdf http://localhost:8000/api/v1/documents
curl -s -H "Authorization: Bearer $TOKEN" http://localhost:8000/api/v1/runs/<run_id>
curl -s -H "Authorization: Bearer $TOKEN" \
  "http://localhost:8000/api/v1/runs/<run_id>/report?format=pdf" -o bao-cao.pdf
```

---

## 10. Phát triển

```bash
make check                                # ruff, ruff format --check, mypy strict
CITEPROOF_REQUIRE_DB=1 uv run pytest -q   # cần db đang chạy
uv run python scripts/ui_snapshots.py --email E --password P --out /tmp/shots   # chụp màn hình các trang
```

Lưu ý: một số test đọc `.env` ở thư mục gốc, nên cấu hình local (ví dụ `CITEPROOF_MAIL_BACKEND=file`, cấu hình LLM) có thể làm vài test về cấu hình pilot báo lỗi. CI chạy không có `.env` nên không bị ảnh hưởng.

---

## 11. Giới hạn đã biết

- Chỉ nhận **PDF và DOCX** (văn bản thuần thì dán vào form). Bài và nguồn chỉ hỗ trợ **tiếng Việt và tiếng Anh**.
- **Phần mềm và bộ dữ liệu** (GitHub, UCI, Kaggle...) không có DOI nên thường bị báo "chưa tìm thấy" dù có thật; tài liệu có URL chỉ được kiểm tra URL và archive.org.
- Nhiều bài không có bản truy cập mở, nên nhiều nhận định ở trạng thái "chưa kiểm chứng được" cho tới khi người dùng tải PDF nguồn lên.
- Kết quả phụ thuộc chất lượng LLM; mọi phán quyết nên được người đọc kiểm lại qua đoạn trích nguồn.
- Chỉ mục tạp chí Việt Nam chỉ có khi đã chạy `harvest-oai`; dữ liệu VJOL lặp tên tác giả (không ảnh hưởng so khớp, vì chỉ so tác giả đầu).
- Chưa có đăng nhập SSO/OAuth.
