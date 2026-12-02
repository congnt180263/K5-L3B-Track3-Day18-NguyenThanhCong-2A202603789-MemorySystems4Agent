# Báo cáo cá nhân — Day18 Track3: Memory Systems for AI Agent

## Thông tin và cách tái hiện

- Họ và tên: Nguyễn Thành Công (vui lòng kiểm tra lại họ tên có dấu nếu cần)
- MSSV: `2A202603789`
- Link repo: `https://github.com/congnt180263/K5-L3B-Track3-Day18-NguyenThanhCong-2A202603789-MemorySystems4Agent`
- Commit nền trước khi nộp: ` 2fa508e` *(cập nhật hash commit mới nhất ngay sau khi commit bài làm trước khi push)*
- Môi trường thực tế: Python `3.14.6` trên Windows (`.venv`), chỉ cài đặt dependency offline từ `lab/config/requirements.txt` (`python-dotenv==1.0.1`, `tabulate==0.9.0`, `pytest==8.4.2`).
- Lệnh cài đặt và kiểm chứng từ root repo:

```powershell
python -m venv .venv
.venv\Scripts\Activate.ps1
python -m pip install -r lab/config/requirements.txt
python lab/tools/check_frozen.py
python lab/tools/test_lab.py lab/tests/autograder -q
python lab/tools/test_lab.py lab/tests/student -q
python lab/src/benchmark.py
python lab/tools/test_lab.py -q
```

---

## Thiết kế CP1–CP3

### 1. Phân tách 3 lớp bộ nhớ
- **Short-term / Within-session memory (`BaselineAgent` trong `lab/src/agent_baseline.py`)**: lưu danh sách message theo từng `thread_id` trong `self.sessions` (`SessionState`). Không dùng `user_id` để chia sẻ giữa các thread và không ghi đĩa, nên nhớ được trong thread hiện tại nhưng quên hoàn toàn khi đổi sang `thread_id` mới.
- **Persistent long-term memory (`UserProfileStore` trong `lab/src/memory_store.py`)**: ánh xạ mỗi `user_id` tới một tệp `User.md` riêng biệt trong `<state_dir>/profiles/<safe_user_id>/User.md`, cung cấp đầy đủ CRUD (`path_for`, `read_text`, `write_text`, `edit_text`, `file_size`). Dữ liệu ghi xuống đĩa ở dạng UTF-8, giúp `AdvancedAgent` đọc lại được hồ sơ kể cả sau khi khởi tạo instance mới.
- **Compact memory (`CompactMemoryManager` trong `lab/src/memory_store.py`)**: giữ nguyên vẹn `keep_messages` tin nhắn gần nhất trong `messages`; khi tổng token (`estimate_tokens(summary) + sum(estimate_tokens(m["content"]))`) vượt `threshold_tokens` và `len(messages) > keep_messages`, phần tin nhắn cũ được tóm tắt bởi `summarize_messages` và hợp nhất vào `summary` thông qua `_merge_summary`, đồng thời giữ lại `Facts:` đã trích xuất từ các lần nén trước để không bị mất dữ kiện đầu hội thoại khi nén lặp lại nhiều lần.

### 2. Estimator, định dạng `User.md`, xử lý correction/nhiễu và bảo vệ đường dẫn
- **Token estimator (`estimate_tokens`)**: dùng chung cho cả hai agent, `CompactMemoryManager` và `benchmark.py`. Chuẩn hóa khoảng trắng bằng `normalize_text`, trả về `0` nếu chuỗi rỗng/chỉ có khoảng trắng, và `max(1, (len(cleaned) + 3) // 4)` cho chuỗi có nội dung.
- **Định dạng `User.md`**: lưu dạng Markdown có cấu trúc (`# User Profile: <user_id>` và các dòng `- <field>: <value>` theo `PROFILE_FIELDS`, qua `render_profile_markdown` và `parse_profile_markdown`). Khi cập nhật trường đã có, `_persist_profile_updates` trong `AdvancedAgent` ưu tiên dùng `edit_text` để thay thế đúng giá trị cũ, hoặc ghi lại file sạch khi thêm trường mới.
- **Xử lý câu hỏi, nhiễu và correction (`extract_profile_updates`, `merge_profile_facts`)**:
  - Tách câu bằng `split_sentences` (`vi_text.py`), loại bỏ câu hỏi (kết thúc bằng `?` hoặc chứa cụm nghi vấn như `"phải không"`, `"là gì"`, `"có ... không"`...).
  - Tách mệnh đề qua `_split_clauses`, bỏ qua các mệnh đề chứa tín hiệu nhiễu (`"chỉ là câu đùa"`, `"chỉ là nơi đi họp"`, `"ví dụ cũ"`, `"đừng lấy"`...).
  - Với các vế đính chính (`"không còn ở X ... chuyển sang Y"`, `"từ X sang Y"`, `"chứ không còn..."`), chỉ giữ giá trị hiện tại ở vế khẳng định. Các trường đơn trị (`name`, `location`, `profession`, `favorite_drink`, `favorite_food`, `pet`) được ghi đè khi cập nhật để triệt tiêu fact cũ; các trường đa trị (`interests`, `response_style`) được gộp theo tập thẻ duy nhất.
- **Tách biệt user/thread và bảo vệ đường dẫn**:
  - `UserProfileStore.path_for` chặn `user_id` rỗng hoặc chứa `..`, `/`, `\`, `:`, `\x00` bằng `ValueError`; các ký tự đặc biệt khác được slugify kèm hậu tố SHA-256 8 ký tự để hai user hợp lệ khác nhau không bao giờ dùng chung file, và kiểm tra `resolved.is_relative_to(root_dir.resolve())`.
  - `AdvancedAgent._thread_key` dùng khóa nội bộ `f"{user_id}::{thread_id}"` trong `CompactMemoryManager` để hai user dùng cùng tên `thread_id` vẫn cô lập hoàn toàn lịch sử và số lần compact.

---

## Hai bảng benchmark CP4

Kết quả chạy trực tiếp từ `lab/src/benchmark.py` (lưu trong [lab/results/benchmark.txt](../../lab/results/benchmark.txt)):

### Standard Benchmark (10 conversations, 101 turns, 14 recall questions)

| Agent | Agent tokens only | Prompt tokens processed | Cross-session recall | Response quality | Memory growth (bytes) | Compactions |
|---|---:|---:|---:|---:|---:|---:|
| Baseline | 3346 | 14268 | 0.036 | 0.23 | 0 | 0 |
| Advanced | 5412 | 32459 | 1.000 | 5.00 | 428 | 1 |

### Long-Context Stress Benchmark (1 conversation, 16 turns, 3 recall questions)

| Agent | Agent tokens only | Prompt tokens processed | Cross-session recall | Response quality | Memory growth (bytes) | Compactions |
|---|---:|---:|---:|---:|---:|---:|
| Baseline | 3159 | 25513 | 0.000 | 0.00 | 0 | 0 |
| Advanced | 3611 | 9572 | 1.000 | 5.00 | 286 | 19 |

### Công thức, phạm vi phép đo và đối chiếu hai lần chạy
- **Cross-session recall (`recall_points`)**: chuẩn hóa Unicode NFC và `casefold()` cả câu trả lời lẫn từng chuỗi trong `expected_contains`. Đủ mọi chuỗi = `1.0`, có ít nhất 1 chuỗi = `0.5`, không có chuỗi nào hoặc `expected` rỗng = `0.0`.
- **Response quality (`heuristic_quality`, thang 0–5)**:
  $$\text{quality} = \min\Big(5.0,\; 3.5 \times \text{recall} + \text{completeness} + \text{conciseness\_bonus}\Big)$$
  trong đó nếu câu trả lời rỗng trả `0.0`; nếu không chứa cụm từ chối (`"chưa có thông tin"`, `"không biết"`), `completeness` cộng `1.0` (nếu độ dài ≥ 10 ký tự, ngược lại `0.5`) và `conciseness_bonus` cộng `0.5` (nếu ≤ 500 ký tự và có ≥ 5 từ hoặc định dạng bullet). **Giới hạn:** đây chỉ là heuristic ngoại tuyến kiểm tra độ khớp từ khóa và hình thức câu trả lời, không đánh giá được độ tự nhiên hay lập luận ngữ nghĩa như LLM thật hoặc LLM-as-a-judge.
- **Phạm vi cộng chỉ số (`run_agent_benchmark`)**:
  - Mỗi conversation chạy xong toàn bộ `turns` trên một thread huấn luyện riêng, rồi hỏi ngay từng câu trong `recall_questions` trên **một thread mới hoàn toàn**. `expected_contains` chỉ dùng ở hàm chấm, không truyền vào agent.
  - `Agent tokens only` cộng `estimate_tokens(user) + estimate_tokens(assistant)` của mọi lượt ở cả thread huấn luyện lẫn thread recall.
  - `Prompt tokens processed` cộng tổng ngữ cảnh thực sự nạp ở mỗi lượt: với Baseline là toàn bộ lịch sử thread tới lượt hiện tại; với Advanced là `User.md` + `summary` + `recent messages` (message hiện tại đã nằm trong `recent` nên chỉ tính đúng 1 lần).
  - `Memory growth (bytes)` là tổng chênh lệch kích thước `User.md` (sau trừ trước) của các user trong suite; `Compactions` là tổng số lần nén trên tất cả thread huấn luyện và recall.
  - Mỗi suite dùng `tempfile.TemporaryDirectory()` và `dataclasses.replace(config, state_dir=...)` nên state luôn sạch trước khi chạy.
- **Đối chiếu 2 lần chạy**: chạy `python lab/src/benchmark.py` hai lần liên tiếp và so sánh bằng `Compare-Object` cho kết quả giống nhau **100% từng dòng** trên cả Standard và Stress, chứng minh chế độ offline hoàn toàn xác định (deterministic).

---

## Phân tích và test CP5

### 1. Phân tích kết quả & Trade-off
- **Recall qua instance mới**: nhờ lưu `User.md` xuống đĩa tại `<state_dir>/profiles/<user>/User.md`, khi khởi tạo lại `AdvancedAgent` và hỏi trên thread mới hoàn toàn, agent đạt `1.000` ở cả Standard lẫn Stress, trong khi `BaselineAgent` quên gần như toàn bộ (`0.036` và `0.000`).
- **Tại sao Advanced tốn `Prompt tokens` hơn ở hội thoại ngắn (Standard: 32,459 vs 14,268)?** Mỗi cuộc hội thoại trong Standard chỉ dài 10–11 lượt ngắn, hầu như không vượt ngưỡng `compact_threshold_tokens=600` (chỉ có 1 lần compact toàn suite), trong khi `AdvancedAgent` lượt nào cũng phải nạp thêm toàn bộ nội dung `User.md` (tối đa 428 bytes) vào prompt, và sinh câu trả lời chi tiết hơn nên cũng làm tăng cả `Agent tokens only` (5,412 vs 3,346).
- **Compact memory giảm prompt load thế nào ở thread dài (Stress: 9,572 vs 25,513)?** Khi hội thoại có 16 lượt văn bản rất dài, `BaselineAgent` phải nhồi toàn bộ lịch sử tích lũy qua từng lượt khiến `Prompt tokens processed` tăng vọt lên 25,513. Ngược lại, `AdvancedAgent` kích hoạt nén 19 lần, chỉ giữ 4 tin nhắn gần nhất cộng `summary` cô đọng và `User.md`, giúp giảm **62.5%** lượng prompt token xử lý mà vẫn giữ `Cross-session recall = 1.000`.
- **Memory growth, rủi ro fact sai, mất thông tin summary & giới hạn so khớp chuỗi**:
  - `User.md` tăng kích thước tuyến tính theo số trường và lượng sở thích tích lũy (`428` bytes ở Standard, `286` bytes ở Stress). Nếu không giới hạn hoặc dọn dẹp theo thời gian (memory decay), file hồ sơ sẽ phình to mãi.
  - Nếu bộ trích xuất dựa trên rule gặp cách diễn đạt mới hoặc câu đùa không khớp từ khóa lọc, `User.md` có thể lưu nhầm fact sai và truyền sai qua nhiều phiên sau đó. Tương tự, `summary` chỉ giữ một số dòng tóm tắt gần nhất ngoài các fact được ghim, nên chi tiết hội thoại không thuộc `PROFILE_FIELDS` vẫn có thể bị mờ dần sau nhiều lần nén.
  - Hiện tượng thú vị chứng minh giới hạn của substring matching: trong Standard, `BaselineAgent` vẫn nhận được `0.036` điểm recall (`0.5 / 14`) dù trả lời `"Mình chưa có thông tin đó trong bộ nhớ hiện tại."` vì chuỗi `"ai"` (trong `expected_contains` của `conv-05`) vô tình là chuỗi con của từ `"hiện tại"` khi `casefold()`. Điều này khẳng định kiểm tra bằng substring đơn thuần có thể tạo điểm dương giả (false positive).

### 2. Kiểm thử cá nhân và lỗi thực tế đã phát hiện
- Bộ test tự viết tại [lab/tests/student/test_agents.py](../../lab/tests/student/test_agents.py) (5 test pass, log ở [lab/results/pytest-student.txt](../../lab/results/pytest-student.txt)):
  1. `test_user_markdown_read_write_edit`: kiểm tra tạo, đọc, `edit_text` thay đúng 1 lần xuất hiện, trả `False` khi không tìm thấy chuỗi, cô lập giữa `alice` và `bob`, và chặn path traversal `../../etc/passwd`.
  2. `test_compact_trigger`: kiểm tra thread dài kích hoạt nhiều lần compact, giữ nguyên vẹn 2 tin nhắn gần nhất, giữ fact tên đầu hội thoại trong `summary` và không ảnh hưởng thread khác.
  3. `test_cross_session_recall`: dùng ca ngoài dataset (`Bảo Trâm`, `Cần Thơ`, `data engineer`), kiểm chứng `AdvancedAgent` nhớ sau khi tạo instance mới còn `BaselineAgent` quên ở thread mới và không tạo `User.md`.
  4. `test_compact_reduces_prompt_load_on_long_thread`: đối chứng 25 lượt dài, xác nhận `AdvancedAgent` kích hoạt compact và có tổng `prompt_token_usage` nhỏ hơn `BaselineAgent`.
  5. `test_correction_noise_and_same_thread_name_isolation`: ca ngoài dataset kiểm tra sửa nơi ở (`Hải Phòng` → `Quy Nhơn`), lọc nhiễu (`Vinh chỉ là nơi đi họp`) và tách biệt hai user dùng chung tên thread `shared_name`.
- Log autograder 27/27 pass được lưu tại [lab/results/pytest-core.txt](../../lab/results/pytest-core.txt); toàn bộ 52 test (`test_lab.py -q`) và `check_frozen.py` (39/39 file khóa khớp) đều pass.
- **Lỗi thực tế đã phát hiện và khắc phục**:
  1. Khi chạy `test_correction_questions_and_noise`, câu `"giờ mình chuyển sang sống ở Huế"` làm regex `chuyển sang ...` trong `_extract_profession` bắt nhầm từ `"sống"` thành `profession`, khiến câu trả lời thành `"nghề nghiệp hiện tại của bạn là sống"`. Đã sửa bằng cách bổ sung `"sống"`, `"ở"`, `"học"`, `"dùng"` vào danh sách loại trừ của `_extract_profession` và kiểm tra lại với toàn bộ suite `cp2 or cp3` (8/8 pass).
  2. Khi chạy test cá nhân `test_cross_session_recall` với câu tự nhiên `"Mình ở Cần Thơ và làm data engineer."`, `_extract_profession` chưa bắt mẫu `"và làm <nghề>"`. Đã bổ sung nhánh `\bvà\s+làm` vào regex nghề nghiệp và xác nhận 5/5 test cá nhân pass.

---

## Bonus và tự đánh giá

- **Phần Bonus (B1–B3):** Không thực hiện (chỉ tập trung hoàn thiện 100 điểm phần bắt buộc offline theo yêu cầu core).
- **Tự đánh giá phần bắt buộc (100/100 điểm tham khảo theo Rubric):**
  - C1 (5/5): `estimate_tokens` ổn định, trả 0 cho chuỗi rỗng, dùng chung toàn hệ thống.
  - C2 (10/10): `UserProfileStore` đủ CRUD, `edit_text` thay 1 lần, chặn path traversal và cô lập user.
  - C3 (15/15): `CompactMemoryManager` nén khi vượt ngưỡng, giữ `keep_messages` gần nhất, kế thừa fact cũ khi nén nhiều lần, giảm prompt load ở thread dài.
  - C4 (10/10): `BaselineAgent` nhớ trong thread, quên thread mới, không tạo `User.md`, đếm đủ token/prompt.
  - C5 (15/15): `AdvancedAgent` đọc lại `User.md` sau khi tạo instance mới, tính prompt gồm profile + summary + recent đúng 1 lần.
  - C6 (10/10): xử lý correction, bỏ qua câu hỏi/câu đùa/nơi đi họp, cô lập user ngay cả khi trùng `thread_id`.
  - C7 (10/10): định nghĩa đủ 6 chỉ số, recall chuẩn hóa NFC + `casefold()`, công thức quality 0–5 rõ ràng kèm giới hạn.
  - C8 (10/10): giao thức benchmark chuẩn, hỏi recall ngay sau từng conversation trên thread mới, dùng `TemporaryDirectory` tách biệt từng suite, lặp lại 100%.
  - C9 (5/5): hoàn thiện 4 test bắt buộc + 1 test mở rộng ngoài dataset với assertion kiểm chứng kết quả thực chất.
  - C10 (10/10): báo cáo đúng quy cách, đầy đủ bảng số liệu thật, phân tích trade-off, lỗi đã debug và log kèm theo.

---

## AI, tài liệu tham khảo và khó khăn

- **Công cụ AI và phần hỗ trợ**: Sử dụng trợ lý AI trong IDE để tổng hợp yêu cầu từ tài liệu đề bài, hỗ trợ thiết kế cấu trúc trích xuất fact tiếng Việt, viết code khung và bổ sung test cá nhân trong `lab/src/` và `lab/tests/student/`.
- **Tài liệu tham khảo**: Toàn bộ tài liệu nội bộ của đề bài gồm [docs/contracts.md](../../docs/contracts.md), [docs/CHECKPOINTS.md](../../docs/CHECKPOINTS.md), [docs/RULES.md](../../docs/RULES.md), [docs/RUBRIC.md](../../docs/RUBRIC.md), [docs/SUBMISSION.md](../../docs/SUBMISSION.md) và [docs/student_guide.md](../../docs/student_guide.md).
- **Cách tự kiểm chứng**: Không tin mặc định output sinh ra mà tự kiểm chứng lại bằng cách chạy từng nhóm `cp1` → `cp4`, test hàm `extract_profile_updates` trên toàn bộ 11 conversation trong `lab/raw-data/`, viết thêm ca ngoài dataset (phát hiện 2 lỗi regex thực tế đã nêu ở trên), kiểm tra chênh lệch 2 lần chạy `benchmark.py`, và xác nhận `check_frozen.py` đạt `39/39`.
- **Khó khăn**: Tiếng Việt có nhiều cách diễn đạt tự nhiên và dễ gây nhầm lẫn giữa địa điểm/nghề nghiệp cũ và mới trong cùng một câu (như `"không còn ở X, chuyển sang sống ở Y"` hay `"chỉ là câu đùa"`). Việc tách xử lý theo từng câu → từng mệnh đề và loại trừ vế phủ định giúp giải quyết sạch các ca đính chính mà vẫn giữ code gọn, dễ giải thích.
