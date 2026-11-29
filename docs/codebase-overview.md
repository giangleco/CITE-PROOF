# Tổng quan Kiến trúc & Phân tích Mã nguồn — CiteProof AI

| Thuộc tính | Giá trị |
|---|---|
| Ngày phân tích | 29/11/2026 |
| Trạng thái Git hiện tại | `main` tại commit `9f618d5` (đã merge PR #1 từ `origin/feat/multi-provider-completion` @ `ed34691`, `0 diff`) |
| Quy mô kiểm thử | 1.865 test tự động đạt, 3 test live/grobid skip mặc định, độ phủ (coverage) ~96%, `mypy --strict` & `ruff` sạch |
| Lăng kính phân tích | `project-development` · `multi-agent-patterns` · `context-fundamentals` |

---

## 1. Tổng quan kiến trúc & Tech Stack

### 1.1 Triết lý thiết kế dưới 3 lăng kính kỹ thuật

1. **Góc nhìn `project-development` (Kỷ luật Modular Monolith & "Một bộ đánh giá, hai mục đích"):**
   - Dự án được tối ưu cho ràng buộc **một người phát triển & vận hành (solo-developer)** nhưng phải phục vụ đồng thời cả **sản phẩm Pilot** lẫn **bài báo nghiên cứu thực nghiệm** (`D-01`, `ADR-001`..`ADR-005`).
   - Toàn bộ hệ thống gói gọn trong **một codebase Python 3.12 duy nhất** và **PostgreSQL 17 (`pgvector`) làm hạ tầng hợp nhất** cho 4 vai trò: cơ sở dữ liệu quan hệ, hàng đợi công việc (`FOR UPDATE SKIP LOCKED`), kho tìm kiếm toàn văn (`tsvector` + dự phòng `vector`), và tầng lưu trữ cache (`llm_cache`, `metadata_cache`). Không dùng Redis, Celery, LangGraph, LiteLLM hay SPA frontend tách rời.
   - Bộ đánh giá (`citeproof.evaluation`) không viết luồng xử lý riêng mà nhập dữ liệu chuẩn D1–D5 thành các bản ghi thật trên DB riêng (`citeproof_eval`) rồi chạy thẳng qua cùng `StageRegistry` và `work_once` của sản phẩm (`TK-15`).

2. **Góc nhìn `multi-agent-patterns` ("Code điều phối, LLM đề xuất, Validator tất định quyết định"):**
   - Bác bỏ mô hình LLM Supervisor hoặc Swarm truyền tin tự do để tránh hiệu ứng "tam sao thất bản" (*telephone game*), bùng nổ chi phí (~15x token) và mất tính tái lập (`07a` §4.1, `ADR-009`, `ADR-010`).
   - Xương sống là **DAG Pipeline tất định 9 bước (S1–S9)**. LLM chỉ được đóng khung vào đúng 2 hình thái:
     - **5 Stateless Structured Workers (W1–W5):** Gọi đơn lượt qua `LLMClient.complete_structured`, không có tool, ép đầu ra JSON khớp Pydantic schema (thử lại tối đa 1 lần kèm phản hồi `SCHEMA_INVALID`).
     - **2 Bounded Read-Only Agents (A1, A2):** Chạy trên vòng lặp tự viết `AgentRunner` với ngân sách cứng (`max_steps`, `max_context_tokens`, `max_total_input_tokens`, `max_wall_seconds`). Công cụ chỉ đọc, khóa phạm vi (scope) từ phía server qua closure; kết quả nộp (`submit_*`) bắt buộc đi qua bộ kiểm tra nghiệp vụ tất định trước khi ghi DB.
   - **Giao tiếp qua trạng thái chung (DB-as-Filesystem Memory):** Các stage và agent tuyệt đối không truyền lịch sử hội thoại cho nhau; mọi bàn giao đều đọc/ghi qua các bảng PostgreSQL có khóa ngoại chặt chẽ.

3. **Góc nhìn `context-fundamentals` (Kỹ thuật quản trị Context, Prefix Caching & Chống Prompt Injection):**
   - **Ngân sách chú ý nhỏ & đường cong chữ U:** Không bao giờ nạp toàn văn bài báo vào một lời gọi LLM. Ở bước phán quyết (W5), context chỉ chứa metadata tài liệu + 1 claim + câu lân cận + tối đa `k=6` đoạn văn nguồn (250–400 token/chunk) xếp giảm dần theo điểm truy xuất RRF; quy tắc cốt lõi đặt ở đầu system prompt và nhắc lại tại thẻ `<reminder>` cuối user prompt (kèm chỉ dẫn ngôn ngữ giải thích).
   - **Tách phần tĩnh/động để tối ưu Prompt Caching:** Mọi file prompt (`src/citeproof/prompts/<task>/v1.md`) tách biệt phần `system` bất biến và phần `user` biến thiên qua dấu phân cách `=== USER ===`. `AnthropicProvider` gắn `cache_control={"type": "ephemeral"}` lên khối `system`.
   - **ID ngắn theo phiên (`IdMap`) & Khám phá tăng dần (Progressive Disclosure):** Chuyển đổi UUID sang ID ngắn tất định (`chunk_1`, `cand_1`, `r1`, `m1`, `sec_1`) giúp tiết kiệm token, triệt tiêu lỗi LLM chép sai UUID và giữ ổn định khóa SHA-256 của cache. Với Agent A2, công cụ buộc đi theo luồng `source_outline` → `source_search` (chỉ trả preview 240 ký tự) → `source_read` (tối đa 3 chunk, cắt cứng ở `TOOL_OUTPUT_LIMIT = 6000` ký tự); ở chế độ leo thang `V2+A2`, A2 chỉ nhận trạng thái và ID chunk của W5 mà **không nhận lời giải thích cũ** (`FirstPass`) nhằm tránh thiên kiến mỏ neo (*anchoring bias*).
   - **Rào chắn dữ liệu không tin cậy:** Mọi văn bản của người dùng và nguồn ngoài đều được bọc qua `render_data_block(..., untrusted=True)` (escape `&`, `<`, `>` một chiều), ngăn dữ liệu đóng thẻ XML để chèn chỉ dẫn giả mạo; trước khi kiểm tra trích dẫn nguyên văn, `unescape_evidence` khôi phục lại ký tự gốc để đối sánh chính xác vị trí ký tự.

---

### 1.2 Tech Stack tổng thể

| Tầng | Công nghệ / Thư viện | Vai trò trong CiteProof |
|---|---|---|
| Ngôn ngữ & Quản lý gói | Python `>=3.12`, `uv`, `ruff`, `mypy` (strict) | Toàn bộ backend, worker, CLI, evaluation harness |
| Web & Giao diện | FastAPI, Jinja2, HTMX, CSS tĩnh (`.stitch/DESIGN.md`) | Giao diện "Bàn đối chiếu" server-rendered (ADR-005), font Geist / Literata / Geist Mono, CSP chặt |
| Cơ sở dữ liệu & Queue | PostgreSQL 17 + `pgvector`, SQLAlchemy 2 (async `psycopg` v3), Alembic (11 migrations) | Lưu trữ miền nghiệp vụ, hàng đợi `jobs` có lease/heartbeat, full-text search `tsvector`, cache |
| Đọc & Phân tích tài liệu | GROBID `0.8.1` (TEI XML qua `defusedxml`), `pypdfium2` (fallback), `python-docx` | Đọc PDF/DOCX/Text, bóc tách cấu trúc mục/trang, danh mục tham khảo và tọa độ ký tự |
| Truy cập LLM & Agent | `anthropic` SDK (`>=2.13,<3`), `openai` SDK (`>=2,<3`), Pydantic v2 | Đa nhà cung cấp sau protocol `LLMProvider` (`AnthropicProvider` & `OpenAICompatibleProvider`, ADR-011) |
| Tra cứu học thuật & OA | `httpx`, `rapidfuzz`, `idna`, `SafeHttpClient` | Crossref, OpenAlex, Semantic Scholar; nguồn mở arXiv, ACL Anthology, OpenAlex OA, Unpaywall; chống SSRF |
| Bảo mật & Triển khai | `argon2-cffi`, Docker Compose, Caddy 2 (HTTPS prod), GitHub Actions + `gitleaks` | Băm mật khẩu Argon2id, session/CSRF, giới hạn tốc độ theo IP, container hóa local & pilot |

---

### 1.3 Luồng dữ liệu đầu-cuối (End-to-End Data Flow)

```mermaid
flowchart TD
    subgraph WEB["Tầng Web / CLI (FastAPI + Services)"]
        U["Người dùng tải PDF / DOCX / Văn bản<br/>hoặc Tải thêm PDF nguồn thiếu"] --> DOC["services/documents.py & sources.py<br/>Kiểm tra chữ ký file, lưu Storage, tạo VerificationRun + Job S1"]
    end

    subgraph WORKER["Tầng Worker Bất đồng bộ (pipeline/worker.py + PostgreSQL Jobs)"]
        DOC --> S1["S1 ParseStage<br/>GROBID TEI / pypdfium2 / python-docx<br/>Nhận diện ngôn ngữ, bảng mã cũ, trang scan → parsed.json"]
        S1 --> S2["S2 ExtractReferencesStage<br/>GROBID CitationList + Rule + W1 (reference.parse)<br/>→ bảng reference_entries"]
        S1 --> S4["S4 CitationsStage<br/>Tách câu, bắt marker số & tác giả-năm, liên kết<br/>+ W2 (claim.extract) → citations, citation_links, claims"]
        S2 --> S4
        S2 --> S3["S3 CheckReferencesStage<br/>MetadataGateway (Crossref → OpenAlex → S2) + check_url<br/>Leo thang A1 (reference_resolver, ≤6 bước)<br/>→ works, reference_checks, domain_flag"]
        S3 --> S5["S5 FetchSourcesStage<br/>Tải OA: arXiv → ACL → OpenAlex → Unpaywall + Abstract<br/>(SafeHttpClient + pg_advisory_xact_lock) → source_files"]
        S4 --> S5
        S5 --> S6["S6 IndexSourcesStage<br/>Parse nguồn + chia chunk 250-400 token (chồng lấn 1 câu)<br/>Sinh cột tsvector → source_chunks"]
        S6 --> S7["S7 RetrieveStage<br/>Lexical ts_rank_cd trong phạm vi 1 nguồn + RRF<br/>Chế độ X2 gọi W3 (claim.translate) → retrieval_results"]
        S7 --> S8["S8 VerifyStage<br/>Precheck + CostGate + Verifier (V0..V4, V2+A2)<br/>W4 (decompose), W5 (judge), A2 (evidence_investigator, ≤8 bước)<br/>+ Validator tất định (locate_quote, apply_rules)<br/>→ claim_verifications, evidence"]
        S8 --> S9["S9 FinalizeStage<br/>Gộp kết quả run cha (nếu partial run) + chốt cost_estimate"]
    end

    subgraph OUT["Đầu ra Báo cáo (services/report.py)"]
        S9 --> RPT["Báo cáo 4 tab (Tổng quan, Tham khảo, Nhận định & Tờ đối chiếu, Thiếu toàn văn)<br/>+ Xuất Markdown (.md) & Bản in tĩnh (.html) + Thu thập Feedback"]
    end
```

---

### 1.4 Kiến trúc phân lớp các Module & Quy tắc giao tiếp

Mã nguồn dưới `src/citeproof/` tuân thủ kiến trúc **Modular Monolith phân lớp nghiêm ngặt**:

| Phân lớp / Gói | Trách nhiệm chính | Quy tắc giao tiếp & Cô lập giao dịch |
|---|---|---|
| `core/` | `Settings`, `StrEnum`, kiểu miền (`ParsedReference`), phân cây lỗi `CiteProofError`, bảng mặc định bất biến (`defaults.py`), JSON logging | Không phụ thuộc bất kỳ tầng nào khác; nguồn sự thật duy nhất cho cấu hình mặc định |
| `db/` & `migrations/` | 14 file model SQLAlchemy (`users`, `documents`, `references`, `sources`, `citations`, `runs`, `jobs`, `llm`, `agents`, `retrieval`, `feedback`, `auth`, `usage`) + 11 bản migration Alembic | Truy cập qua `AsyncSession`; ràng buộc toàn vẹn kép bằng cả code lẫn PostgreSQL `CHECK` / partial unique index |
| `storage/` | Lưu trữ tệp cục bộ (`LocalStorage`) theo cây `documents/<uid>/<docid>/...` và `sources/open/<sha256>.*` | Ghi idempotent theo khóa hoặc SHA-256; không giữ giao dịch DB trong lúc đọc/ghi đĩa |
| `parsing/` | Bộ đọc PDF (`grobid` TEI + `pypdfium2`), DOCX, văn bản thuần, tách danh mục tham khảo, phát hiện bảng mã TCVN3/VNI | Thuần CPU/dữ liệu; luôn được các stage bọc qua `asyncio.to_thread` để không nghẽn vòng lặp heartbeat |
| `integrations/` | `GrobidClient`, `SafeHttpClient` (chống SSRF toàn diện IPv4/IPv6/DNS/redirect), `MetadataGateway` (cache + rate-limit + circuit breaker), các bộ giải địa chỉ OA | Tách biệt hoàn toàn khỏi logic pipeline; lỗi mạng chuyển hóa thành `RetryableError` hoặc `ExternalServiceError` không chứa URL nhạy cảm/nội dung bài |
| `llm/` | `LLMClient`, `AgentRunner`, `PromptLoader`, `IdMap`/`render_data_block`, `PgCacheStore`, `PgCallLogger`, `AnthropicProvider`, `OpenAICompatibleProvider` | Mọi lời gọi LLM của toàn hệ thống đi qua đây; tự động quản lý cache theo namespace (`doc:<uuid>` hoặc `eval:<name>@<hash>`) và ghi bảng `llm_calls` |
| `pipeline/` | Hàng đợi `jobs.py`, vòng lặp `worker.py` (kèm heartbeat), quản lý DAG `runs.py`, `RunConfig` đóng băng, `PipelineDeps`, `process_units` | **Quy tắc vàng về giao dịch:** Worker chạy mạng/GROBID/LLM *ngoài* giao dịch DB, sau đó mở `fenced_session` cực ngắn (khóa `FOR KEY SHARE` kiểm tra token `locked_at`) chỉ để ghi kết quả |
| `modules/*` | 7 module nghiệp vụ thực thi S1–S9 (`documents`, `references`, `citations`, `sources`, `retrieval`, `verification`, `reports`) | Không gọi chéo tùy tiện giữa các module ngang hàng; giao tiếp qua các bảng trạng thái trên DB và `RunInfo` |
| `services/` | Nghiệp vụ ứng dụng cho Web & CLI (`auth`, `documents`, `sources`, `report`, `reverify`, `feedback`, `deletion`, `runs_view`, `sample`) | Kiểm soát quyền sở hữu (`user_id`), hạn mức ngày, tạo lần chạy mới / lần chạy con (`parent_run_id`), xóa cascade sạch cả DB lẫn Storage |
| `api/` & `web/` | Endpoint `/api/v1/health`, middleware bảo mật/rate-limit/proxy, các route Jinja2 + HTMX | Chỉ đọc kết quả từ `services` và xếp việc vào bảng `jobs`; tuyệt đối không gọi LLM, GROBID hay API ngoài trong tiến trình web |
| `evaluation/` | Nhập tập dữ liệu JSONL, điều khiển worker trên DB `_eval`/`_test`, tính Macro-F1 (bootstrap CI), Recall@k, MRR, xuất `dump.sql.gz` | Tái sử dụng 100% logic của `pipeline` và `modules` |

---

## 2. Trạng thái hiện tại của nhánh `feat/multi-provider-completion`

> **Thực trạng nhánh Git:** Nhánh `origin/feat/multi-provider-completion` (đỉnh `ed34691`, gồm 22 commit phát triển tính từ `56cb260`) **đã được gộp hoàn toàn vào `main` (`9f618d5`, PR #1)** với **`0 diff`**. Workspace hiện đang đứng ở `main` (`9f618d5`) với cây thư mục sạch.

### 2.1 Những hạng mục đã hoàn thiện (Completed)

1. **Kiến trúc Đa nhà cung cấp LLM (`ADR-011`):**
   - Bổ sung `OpenAICompatibleProvider` (`src/citeproof/llm/providers/openai_compatible.py`) dùng SDK chính thức `openai` (Chat Completions), hỗ trợ OpenAI, Gemini (OpenAI endpoint), OpenRouter, DeepSeek, Ollama/vLLM.
   - Hỗ trợ cả **Worker structured output** (3 chế độ: `json_schema` với `strict: false`, `json_object`, `none`) lẫn **Agent multi-turn tool calling** (chuyển đổi hai chiều giữa định dạng khối chuẩn nội bộ kiểu Anthropic và tin nhắn `tool_calls`/`role: tool` của OpenAI qua `to_chat_messages` / `from_chat_message`).
   - Chuẩn hóa định danh nhà cung cấp (`src/citeproof/llm/identity.py`): giữ nguyên `"anthropic"` cho Anthropic và sinh `"openai_compatible:<host>[:port]"` (xử lý đúng cả IPv6 literal và cổng mặc định 80/443) cho nhánh OpenAI-compatible.
   - Siết chặt kiểm tra khởi động trong `Settings` (`src/citeproof/core/settings.py`): khi đã cấu hình LLM, bắt buộc khai báo đủ cả **8 tác vụ `LLMTask`** trong `CITEPROOF_LLM_MODELS` và **đầy đủ đơn giá `[input, output]`** trong `CITEPROOF_LLM_PRICES` (model local khai `[0, 0]`), ngăn chặn triệt để rủi ro model thiếu giá làm vô hiệu hóa trần chi phí `run_max_cost_usd`.

2. **Cô lập vòng đời Run, Đồng ý dữ liệu (Re-consent) & Đánh giá đa Provider:**
   - **Đóng băng Provider theo Run:** `RunConfig.provider` ghi nhận định danh lúc tạo run; `worker.py` chặn các stage dùng LLM (`S2, S3, S4, S7, S8`) với mã lỗi không thử lại `LLM_PROVIDER_CHANGED` nếu môi trường đổi provider giữa chừng; `services/reverify.py`, `services/runs_view.py`, `services/sources.py` và giao diện web chặn/ẩn các thao tác tiếp tục hoặc tạo run con trên báo cáo cũ khác provider.
   - **Đồng ý lại tự động khi đổi Provider:** Migration `0011_consent_llm_provider.py` thêm cột `users.consent_llm_provider`; `auth.needs_consent` yêu cầu người dùng xác nhận lại điều khoản mỗi khi đổi sang provider/host mới; commit cuối `ed34691` đã vá nốt kiểm tra `ConsentedUser` trên mọi POST route tạo tác vụ LLM (`/resume`, `/reverify`, `/retry-lookups`, `/missing/.../upload`).
   - **Contract Tests & Harness Đánh giá:** Bộ contract test tham số hóa (`tests/llm/contract/test_provider_contract.py`) kiểm tra đồng nhất cả hai provider trên SDK giả; bộ đánh giá hỗ trợ mọi provider cùng cờ `--provider-identity` khi chạy `replay` và kiểm tra đủ bảng giá model trong cấu hình benchmark (`ed34691`).

3. **Hoàn tất trọn vẹn 4 đợt khắc phục sau Completion Audit:**
   - **Đợt 1 (Hạ tầng & Tài liệu):** Nạp `.env` và `extra_hosts: host.docker.internal` trong `docker-compose.yml` (`A-1`), viết mới hướng dẫn cấu hình đa provider trong `README.md` (`A-2`), đồng bộ `project-status.md` (`A-3`) và `task-tracking.md` (`A-4`).
   - **Đợt 2 (Phân loại ~97 mục deferred & sửa dứt điểm toàn bộ 9 lỗi P1):** Khử trùng lặp an toàn trước unique index ở migration `0010` (`5f7df9f`, `44020b8`); thu hồi job `RUNNING` có `lease_expires_at IS NULL` (`5f7df9f`); thêm schema version vào cache key metadata và không cache `not_found` khi mọi bản ghi bị loại do thiếu trường (`e45defd`); coi HTTP `403/429` ở `check_url` là "chưa rõ" thay vì link chết (`e45defd`); kiểm tra bảo toàn tập số ở W3 `translate.py`, kiểm tra ranh giới từ/số ở `locate_quote`, và cơ chế giữ chỗ chi phí 2 tầng (`closed` / `stopped`) trong `_CostGate` của S8 (`6d0475d`, `25f2811`); bọc `SecurityHeadersMiddleware` ra ngoài cùng để cả lỗi `429`/`413` đều có security headers, bỏ truyền mật khẩu qua `argv` ở `smoke.py`, và chặn giá trị `CHANGE_ME_` khi `CITEPROOF_ENV=pilot` (`3dff9fe`).
   - **Đợt 3 (Xuất báo cáo HTML in được — `T-604`):** Hoàn thiện route `GET /runs/{run_id}/report.html`, template tĩnh `report_print.html` (không JS/HTMX, tương thích CSP) và `report-print.css` đồng bộ nội dung với bản xuất Markdown (`9b990ba`, `b535443`).
   - **Đợt 4 (Coverage & Hướng dẫn Live Check):** Tích hợp `pytest-cov` vào CI (đạt 96% trên 11.010 câu lệnh), bổ sung `docs/live-check.md`, và chạy đạt kiểm thử GROBID live (`65db256`).

---

### 2.2 Những gì đang làm dở, còn thiếu hoặc đã vừa được xử lý bổ sung

Qua đối chiếu trực tiếp mã nguồn với đặc tả thiết kế, có **4 nhóm điểm khuyết** — trong đó **2 hạng mục mã nguồn cốt lõi đã được vá ngay trong đợt rà soát này**:

1. **[Đã vá trong đợt hoàn thiện 29/11/2026] Cô lập khóa cache của Agent (`agent_step_cache_key`) theo `provider`:**
   - Trước đó, [cache.py](file:///home/hoang/CITE-PROOF/src/citeproof/llm/cache.py#L89-L109) chỉ băm `(namespace, agent, agent_version, tool_catalog_version, model, messages)` mà bỏ sót `provider` (do tài liệu thiết kế nhầm dòng log `LLMCallRecord` ở `agent_runner.py:440` là nơi tạo khóa cache).
   - **Đã xử lý:** Bổ sung tham số bắt buộc `provider: str` vào `agent_step_cache_key`, truyền `provider=self._provider.name` trong [agent_runner.py](file:///home/hoang/CITE-PROOF/src/citeproof/llm/agent_runner.py#L364-L376), mở rộng `ScriptedProvider(name=...)` và bổ sung test hồi quy `test_agent_step_key_tracks_messages_and_provider` + `test_cache_key_isolates_providers` (xác nhận cả `READ_WRITE` và `REPLAY_ONLY` không bao giờ dùng chéo cache giữa hai host `openai_compatible` cùng tên model).

2. **[Đã vá trong đợt hoàn thiện 29/11/2026] Gia cố `OpenAICompatibleProvider` & Banner đổi Provider ở tab Tổng quan:**
   - Bổ sung bắt `httpx.TransportError` → `RetryableError` (không lộ dữ liệu) trong [openai_compatible.py](file:///home/hoang/CITE-PROOF/src/citeproof/llm/providers/openai_compatible.py#L251-L269), đồng bộ hành vi với `AnthropicProvider`, kèm test `test_raw_httpx_transport_error_is_retryable_without_leaking`.
   - Truyền cờ `provider_changed` vào `overview_page` ([report.py](file:///home/hoang/CITE-PROOF/src/citeproof/web/routes/report.py#L92-L104)) và hiển thị thông báo `labels.LLM_PROVIDER_CHANGED` ngay tại [report_overview.html](file:///home/hoang/CITE-PROOF/src/citeproof/web/templates/pages/report_overview.html#L20-L21), kèm assertion trong [test_report_provider_changed.py](file:///home/hoang/CITE-PROOF/tests/web/test_report_provider_changed.py).

3. **[Chưa kiểm chứng thực tế — cần cấu hình LLM] Luồng gọi LLM thật (Live LLM Check, `A-6`):**
   - Trong `docs/live-check.md`, mục `(b)` (`pytest -m live`) và `(d)` (chạy một bài PDF thật đầu-cuối qua giao diện để đo chi phí/độ trễ thực tế) vẫn ở trạng thái *"chưa chạy: chưa cấu hình LLM"*.
   - Rủi ro thực tế khi cắm provider tương thích OpenAI lần đầu: mặc định `LLM_MAX_TOKENS` cho `verdict.*` và `agent.*` trong `core/defaults.py` đang đặt là **`16000`**, cần rà khớp với giới hạn token đầu ra của model thực tế, đồng thời hiệu chỉnh `RUN_MAX_COST_USD = 5.0` và mức đặt chỗ `judge_reserve` bằng số đo token thật.

4. **[Hạng mục ngoài mã / Chờ quyết định sản phẩm & Nghiên cứu]:**
   - **Chặn Pilot:** Câu hỏi mở **Q-03** (chốt tên chính thức `CITEPROOF_LLM_PROVIDER_NAME` và URL chính sách dữ liệu `CITEPROOF_LLM_PROVIDER_POLICY_URL` hiển thị trên màn hình `/consent`) và **T-606** (triển khai máy chủ + tên miền thật với `docker-compose.prod.yml`, diễn tập `restore.sh`).
   - **Nợ kỹ thuật nhỏ còn lại (P2):** Xử lý biên khối `tool_result` mồ côi trong `to_chat_messages`, loại bỏ `--password` khỏi `argv` ở `scripts/ui_snapshots.py`, quét placeholder ở các biến Compose thuần (`POSTGRES_PASSWORD`, `CITEPROOF_DOMAIN`), và 62 mục nợ nhỏ ở `completion-audit.md` §5.
   - **Chặn Thực nghiệm bài báo:** Công tác nghiên cứu nền M0 (`T-001`..`T-010`), xây dựng & gán nhãn bộ dữ liệu thật D1–D5 (`T-E01`..`T-E07`), chạy ma trận thực nghiệm V0–V4 × X1/X2 (`T-701`..`T-705`), và dọn dẹp các nhánh Git cũ (`feat/core-pipeline`, `origin/feat/multi-provider-completion`). Backend lưu trữ S3 (`T-202`) đang được chủ động hoãn sau Pilot.

---

## 3. Điểm nóng kỹ thuật (Critical Paths)

Dưới đây là bản đồ các tệp trọng yếu nhất quyết định tính đúng đắn, an toàn, chi phí và khả năng tái lập của hệ thống:

### 3.1 Lõi Truy cập LLM, Agent Runtime & Quản trị Context

| File | Vai trò cốt lõi & Cơ chế nhạy cảm cần nắm vững |
|---|---|
| [client.py](file:///home/hoang/CITE-PROOF/src/citeproof/llm/client.py) | `LLMClient.complete_structured`: Kiểm tra `validate_namespace`, tra/ghi `PgCacheStore` (xử lý tranh chấp ghi đồng thời *first-writer-wins* để kết quả hiện tại luôn khớp khi `replay`), validate JSON bằng Pydantic, thử lại tối đa 1 lần kèm danh sách lỗi trường dữ liệu, và ghi log chi phí vào `llm_calls`. |
| [agent_runner.py](file:///home/hoang/CITE-PROOF/src/citeproof/llm/agent_runner.py) | Vòng lặp thực thi Agent A1/A2 (~620 dòng): Quản lý 4 chiều ngân sách (`max_steps`, `max_context_tokens`, `max_total_input_tokens`, `max_wall_seconds` qua `asyncio.timeout_at`), thực thi song song các tool trong cùng một lượt, cơ chế nhắc `NUDGE_TEXT` / `LAST_CALL_TEXT`, lưu vết `agent_runs` ngay từ lúc bắt đầu với trạng thái mặc định `ERROR` (để crash giữa chừng vẫn có dấu vết), và cache từng bước hội thoại. |
| [openai_compatible.py](file:///home/hoang/CITE-PROOF/src/citeproof/llm/providers/openai_compatible.py) & [anthropic.py](file:///home/hoang/CITE-PROOF/src/citeproof/llm/providers/anthropic.py) | Hai adapter thực thi protocol `LLMProvider`. `AnthropicProvider` dùng streaming (`messages.stream`) để tránh timeout trên tác vụ suy luận dài, bật ephemeral prompt caching và refusal fallback beta cho Sonnet/Opus. `OpenAICompatibleProvider` dịch hai chiều lịch sử khối nội bộ sang Chat Completions, chuẩn hóa `finish_reason` về `stop_reason` nội bộ và che giấu toàn bộ nội dung prompt/response khỏi chuỗi lỗi ngoại lệ. |
| [context.py](file:///home/hoang/CITE-PROOF/src/citeproof/llm/context.py) & [cache.py](file:///home/hoang/CITE-PROOF/src/citeproof/llm/cache.py) | `IdMap` (ánh xạ tất định UUID ↔ ID ngắn), `render_data_block` (escape XML chống prompt injection), `canonical_json` (chuẩn hóa Unicode NFC, sắp xếp khóa dict, cấm `NaN`/datetime thiếu timezone) và hàm băm khóa cache SHA-256. |
| [settings.py](file:///home/hoang/CITE-PROOF/src/citeproof/core/settings.py) & [identity.py](file:///home/hoang/CITE-PROOF/src/citeproof/llm/identity.py) | Kiểm tra tính hợp lệ của cấu hình ngay lúc khởi động (`_llm_provider_consistent`, `_anthropic_prices`, `_pilot_no_placeholders`) và chuẩn hóa chuỗi định danh nhà cung cấp LLM dùng xuyên suốt từ cache, run config đến consent. |

### 3.2 Điều phối Pipeline, Hàng đợi PostgreSQL & Quản lý State/Memory

| File | Vai trò cốt lõi & Cơ chế nhạy cảm cần nắm vững |
|---|---|
| [jobs.py](file:///home/hoang/CITE-PROOF/src/citeproof/pipeline/jobs.py) | Hàng đợi trên bảng `jobs`: Nhận việc bằng `FOR UPDATE SKIP LOCKED`, gia hạn lease bằng `clock_timestamp()`, thu hồi job mồ côi kể cả khi `lease_expires_at` là `NULL`, và đặc biệt là context manager **`fenced_session`** (khóa `FOR KEY SHARE` kiểm tra khớp token `locked_at` trước khi commit kết quả stage — ngăn chặn hoàn toàn lỗi *split-brain* khi worker cũ bị treo rồi tỉnh dậy ghi đè). |
| [worker.py](file:///home/hoang/CITE-PROOF/src/citeproof/pipeline/worker.py) & [runs.py](file:///home/hoang/CITE-PROOF/src/citeproof/pipeline/runs.py) | Vòng lặp worker chạy song song task xử lý stage với task `_keep_lease` heartbeat; chốt chặn `_check_provider` trước các stage dùng LLM; quản lý chuyển trạng thái DAG S1→S9 theo thứ tự khóa nghiêm ngặt **`verification_runs` trước → `jobs` sau** để chống deadlock giữa nhiều worker; hỗ trợ `create_partial_run` và `resume_run`. |
| [config.py](file:///home/hoang/CITE-PROOF/src/citeproof/pipeline/config.py) | Đóng băng toàn bộ tham số thực thi (`variant`, `models`, `effort`, `max_tokens`, `prompts`, `tool_catalogs`, `limits`, `scope`, `provider`) vào cột JSONB `verification_runs.config` lúc tạo run; đảm bảo run cũ tiếp tục sau lỗi không bị trôi cấu hình theo `Settings` mới. |
| [deletion.py](file:///home/hoang/CITE-PROOF/src/citeproof/services/deletion.py) | Thực thi quyền riêng tư dữ liệu của bộ nhớ 5 lớp (`07a` §4.7.3): Xóa phản hồi, ngắt liên kết `llm_calls.cache_key = NULL` (giữ thống kê chi phí ẩn danh nhưng xóa sạch nội dung trong `llm_cache` qua cascade của `documents`), dọn `works` bài mẫu mồ côi và xóa cây thư mục vật lý trong Storage. |

### 3.3 Logic Nghiệp vụ Lõi (Kiểm chứng Trích dẫn, Hậu kiểm Tất định & Chống SSRF)

| File | Vai trò cốt lõi & Cơ chế nhạy cảm cần nắm vững |
|---|---|
| [stage.py (verification)](file:///home/hoang/CITE-PROOF/src/citeproof/modules/verification/stage.py) | Trái tim của S8: Tiền kiểm tất định (`precheck.py`), giới hạn `max_claims`, và bộ điều tiết chi phí đồng thời **`_CostGate` + `_PairBudget`** (đặt chỗ trước `judge_reserve` cho mỗi cặp đang bay để nhiều coroutine song song không bao giờ vượt trần `max_cost_usd`, nhưng vẫn cho phép cặp đã giữ chỗ hoàn tất các bước con). |
| [rules.py](file:///home/hoang/CITE-PROOF/src/citeproof/modules/verification/rules.py) & [quotes.py](file:///home/hoang/CITE-PROOF/src/citeproof/modules/verification/quotes.py) | Hàng rào chống ảo giác 6 bước (`apply_rules`): Đối chiếu chunk ID hợp lệ, tìm vị trí nguyên văn `locate_quote` (chuẩn hóa NFC + gộp khoảng trắng + kiểm tra ranh giới từ/số để `"95.7%"` không khớp nhầm vào `"195.7%"` + ánh xạ ngược tọa độ ký tự gốc), kiểm tra số lượng bằng chứng tối thiểu theo từng trạng thái (`EVIDENCE_MINIMUM`), áp quy tắc không kết luận `UNSUPPORTED` khi chỉ có `ABSTRACT`, và tự động bật cờ `needs_user_review`. |
| [v4_agentic.py](file:///home/hoang/CITE-PROOF/src/citeproof/modules/verification/verifiers/v4_agentic.py) & [escalation.py](file:///home/hoang/CITE-PROOF/src/citeproof/modules/verification/verifiers/escalation.py) | Hiện thực Agent A2 (`evidence_investigator`) và chiến lược leo thang `V2+A2`: Khóa cứng `SourceSession` vào đúng `source_file_id` của cặp đang xét; ép điều kiện kép chỉ cho phép trích dẫn các chunk đã thực sự mở qua `source_read` (`ss.read`). |
| [stage_check.py](file:///home/hoang/CITE-PROOF/src/citeproof/modules/references/stage_check.py) & [resolver_agent.py](file:///home/hoang/CITE-PROOF/src/citeproof/modules/references/resolver_agent.py) | Kiểm tra tài liệu tham khảo (S3): Kết hợp `CascadeResolver` trên `MetadataGateway` với bước leo thang Agent A1; hàm `verify_agent_candidate` tái kiểm tra độc lập ứng viên của A1 với trường parse gốc hoặc `raw_text` bằng `rapidfuzz` (không bao giờ tin văn bản do agent tự viết lại) và bảo toàn quy tắc trung thực `_honest` (`NOT_FOUND` bắt buộc có ít nhất một nguồn tra thành công, ngược lại gán `LOOKUP_FAILED`). |
| [http_safe.py](file:///home/hoang/CITE-PROOF/src/citeproof/integrations/http_safe.py) | Chốt chặn an ninh mạng (`SafeHttpClient`): Tự phân giải DNS và ghim thẳng IP đã kiểm duyệt vào kết nối TCP (kèm `Host` header và TLS `sni_hostname`) ở từng bước redirect để chống DNS rebinding và SSRF vào dải IP nội bộ/loopback/cloud metadata, đồng thời giải nén luồng có giới hạn dung lượng chống zip-bomb. |

### 3.4 Lược đồ Dữ liệu & Điểm neo Schema

- **Models & Ràng buộc DB:** Tập hợp tại `src/citeproof/db/models/` và các bản nâng cấp quan trọng nhất `migrations/versions/0009_claim_pairs.py`, `0010_source_access.py`, `0011_consent_llm_provider.py`. Đáng chú ý nhất là:
  - Khóa duy nhất `NULLS NOT DISTINCT` trên `claim_verifications (run_id, claim_id, reference_entry_id, verifier)` cho phép lưu song song kết quả vòng đầu (`V2`) và vòng leo thang (`V2+A2` trỏ qua `escalated_from`) cũng như các trích dẫn không liên kết được (`reference_entry_id IS NULL`).
  - Partial unique index `uq_source_files_open_work_sha` kết hợp `pg_advisory_xact_lock` ở S5 giúp chia sẻ kho PDF Open Access toàn cục giữa mọi người dùng mà không bao giờ rò rỉ tệp `USER_UPLOAD` cá nhân.
- **Schemas Đánh giá & Báo cáo:** `src/citeproof/schemas/report.py` và `src/citeproof/evaluation/runner.py` định nghĩa hợp đồng dữ liệu đầu ra cho cả 4 tab Web UI, bản xuất Markdown/HTML và báo cáo thực nghiệm khoa học.

---

## 4. Đề xuất bước tiếp theo (3 Ưu tiên hàng đầu cần làm ngay)

Để khép kín hoàn toàn tính năng đa nhà cung cấp LLM hiện tại và sẵn sàng chuyển sang giai đoạn chạy thực nghiệm / mở Pilot mà không phát sinh lỗi ngầm, dưới đây là **3 việc ưu tiên cao nhất cần thực hiện ngay theo đúng thứ tự**:

### Ưu tiên 1: ~~Vá lỗ hổng thiếu `provider` trong `agent_step_cache_key` (Kèm Unit & Contract Test)~~ — **ĐÃ HOÀN TẤT (29/11/2026)**
- Đã thêm tham số bắt buộc `provider: str` vào `agent_step_cache_key` ([cache.py](file:///home/hoang/CITE-PROOF/src/citeproof/llm/cache.py#L89-L109)), truyền `self._provider.name` trong [agent_runner.py](file:///home/hoang/CITE-PROOF/src/citeproof/llm/agent_runner.py#L364-L376) và xác nhận xanh toàn bộ 1.865 test (bao gồm `test_agent_step_key_tracks_messages_and_provider` và `test_cache_key_isolates_providers`).

### Ưu tiên 2: Cấu hình một Provider thật và chạy trọn vẹn quy trình Kiểm chứng Live (`docs/live-check.md`)
- **Vấn đề:** Toàn bộ 1.865 bài kiểm thử hiện tại chạy trên provider kịch bản giả (`ScriptedProvider` / `MockTransport`); hệ thống chưa từng thực hiện một cuộc gọi mạng thật nào tới API LLM thực tế (`A-6`).
- **Hành động cụ thể:**
  1. Thiết lập `.env` với một nhà cung cấp thực tế (OpenAI / Gemini qua `openai_compatible`, Anthropic, hoặc Ollama cục bộ cho bước smoke-test luồng chạy) kèm đủ 8 khóa `CITEPROOF_LLM_MODELS`, `CITEPROOF_LLM_PRICES` và rà soát `CITEPROOF_LLM_MAX_TOKENS` tương thích với giới hạn đầu ra của model đã chọn.
  2. Thực thi `CITEPROOF_LIVE_LLM=1 uv run pytest -m live -q` để xác thực cả luồng structured output (`LLMClient`) lẫn vòng lặp gọi công cụ (`AgentRunner`) trên mạng thật.
  3. Chạy thử tối thiểu 1 bài khóa luận/bài báo PDF thật (song ngữ Việt–Anh) qua giao diện Docker Compose đầu-cuối (S1→S9), kiểm tra trang "Chi tiết kỹ thuật" của admin để ghi nhận số liệu thực tế về độ trễ, tỷ lệ khớp quote nguyên văn, mức giữ chỗ `judge_reserve` so với `CITEPROOF_RUN_MAX_COST_USD` và điền kết quả vào bảng cuối file `docs/live-check.md` (làm cơ sở thực nghiệm cho `T-008` / `T-703`).

### Ưu tiên 3: Khép kín các hạng mục Vận hành trước giờ G của Pilot (Q-03, Dọn Git & `T-606`)
- **Phần mã đã hoàn tất (29/11/2026):** Đã thêm banner `provider_changed` trên trang tổng quan báo cáo (`report_overview.html` + `report.py`) và bổ sung bắt `httpx.TransportError` thành `RetryableError` trong `OpenAICompatibleProvider._mapped` (đều có test xác nhận xanh).
- **Hành động còn lại (cần quyết định / hạ tầng của chủ dự án):**
  1. **Chốt thông tin pháp lý màn hình đồng ý (`Q-03`):** Đặt tường minh `CITEPROOF_LLM_PROVIDER_NAME` và `CITEPROOF_LLM_PROVIDER_POLICY_URL` để thay chuỗi giữ chỗ `[chưa chốt nhà cung cấp]` trên `/consent`.
  2. **Dọn dẹp nhánh Git & Triển khai `T-606`:** Xóa nhánh remote `origin/feat/multi-provider-completion` đã merge, chốt xử lý nhánh cũ `feat/core-pipeline`, cấu hình `.env.production` trên máy chủ thật và diễn tập khôi phục `scripts/restore.sh` trước khi mở Pilot.
