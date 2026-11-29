# Quy ước Git & Quy trình làm việc cho Antigravity

Áp dụng bắt buộc cho mọi phiên làm việc trong dự án này:

1. **Tạo nhánh mới từ `dev` khi làm chức năng mới:**
   - Trước khi bắt đầu phát triển một chức năng mới, luôn chuyển sang nhánh `dev` và tạo một nhánh mới từ `dev` (ví dụ `feat/<ten-chuc-nang>`) để làm việc trên nhánh đó.
   - Không làm trực tiếp trên `main` hoặc `dev`.

2. **Không tự động dùng Git để stage / commit / push sau khi làm xong:**
   - Sau khi viết mã, chỉnh sửa và kiểm thử xong, **tuyệt đối không chạy** `git add`, `git commit`, `git push`, `git reset`, hay bất kỳ lệnh Git nào làm thay đổi trạng thái staging/lịch sử commit.
   - Giữ nguyên toàn bộ các thay đổi trong working tree để người dùng tự theo dõi từng file đã tạo/chỉnh sửa trong giao diện diff.

3. **Bàn giao commit message cho người dùng tự push:**
   - Khi hoàn tất công việc, luôn tóm tắt rõ danh sách file đã tạo/sửa và **đề xuất sẵn câu lệnh / thông điệp commit chuẩn** để người dùng tự review, tự commit và tự push.
