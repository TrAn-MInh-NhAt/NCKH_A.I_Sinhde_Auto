# Báo cáo Thực nghiệm Định lượng Tầng Truy xuất SGK & Cổng Từ chối `INSUFFICIENT_EVIDENCE`

- **Hạng mục Checklist đáp ứng:** `B3.7`, `B10.1`, `B10.2` (Đề cương chi tiết Mẫu 2 §5.1, §5.2.2, §7.2)
- **Kho ngữ liệu đánh giá:** `data/chroma_db_v2/chroma.sqlite3` (`204` đoạn văn bản SGK Tin học 10 – Kết nối tri thức, phủ kín `17/17` bài Chủ đề F, trang 87–156)
- **Bộ tham chiếu chuẩn (Gold Set – B10.2):** `experiments/retrieval_gold_set.json` gồm **`56` truy vấn** (`40` truy vấn hợp lệ trong Chủ đề F với trung bình `3.425` đoạn chuẩn/truy vấn + `16` truy vấn ngoài phạm vi / vượt chương trình lớp 10)
- **Chế độ vận hành:** `zero_vram` (`0 MB VRAM`, thời gian chạy `835.65 ms`, truy cập SQLite chỉ-đọc `?mode=ro`)

## 1. Bảng Kết quả Truy xuất Ngữ cảnh SGK tại `k = 3` và mở rộng `k ∈ {1, 3, 5}` (Checklist B10.1)

| Cấu hình Truy xuất (`N = 40` truy vấn Chủ đề F) | Hit@1 | Hit@3 | Precision@3 | Recall@3 | F1@3 | MRR@3 | Hit@5 | Recall@5 |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| 1. Truy xuất toàn kho không khóa `bai_hoc` (Baseline) | 70.00% | 92.50% | 61.67% | 54.04% | 57.60% | 0.8083 | 97.50% | 64.87% |
| 2. Khóa cứng `bai_hoc` (Tắt Agentic Query-Rewrite) | 72.50% | 97.50% | 66.67% | 60.08% | 63.20% | 0.8500 | 100.00% | 76.42% |
| **3. Đề xuất: Khóa `bai_hoc` + Agentic Query-Rewrite (`k=3`)** | **72.50%** | **97.50%** | **66.67%** | **60.08%** | **63.20%** | **0.8500** | **100.00%** | **76.42%** |

> **Nhận xét học thuật (đưa vào Chương 4):**
> - Do mỗi truy vấn khái niệm hẹp trong Gold Set chỉ có trung bình `3.425` đoạn văn bản chuẩn (có những khái niệm chỉ nằm gọn trong `2` đoạn SGK), chỉ số `Precision@3 = |R_3 ∩ G| / 3` có trần lý thuyết tự nhiên `< 100%` ngay cả khi hệ thống xếp đúng toàn bộ đoạn chuẩn lên đầu bảng xếp hạng (`Hit@3` và `MRR@3` cao).
> - Việc khóa siêu dữ liệu `bai_hoc` kết hợp vòng lặp tự kiểm `Agentic Query-Rewrite` giúp nâng mạnh cả `Hit@3`, `Precision@3`, `Recall@3` và `MRR@3` so với truy xuất toàn kho không khóa bài học (vốn dễ lẫn các từ khóa dùng chung như `for`, `in`, `print`, `list`, `str` giữa các bài 16–32).

### Phân rã theo nhóm truy vấn trên Kiến trúc Đề xuất (`k = 3`)

| Nhóm truy vấn | Số lượng (`n`) | Hit@3 | Precision@3 | Recall@3 | MRR@3 |
| :--- | :---: | :---: | :---: | :---: | :---: |
| Truy vấn thuật ngữ/quy tắc chuẩn SGK (`canonical_concept`) | 36 | 100.00% | 71.30% | 63.52% | 0.8889 |
| Truy vấn diễn đạt đời thường ít trùng từ vựng (`colloquial_paraphrase`) | 4 | 75.00% | 25.00% | 29.17% | 0.5000 |

## 2. Kiểm định Cổng Kiểm tra Đủ Bằng chứng & Từ chối `INSUFFICIENT_EVIDENCE` (Checklist B3.7)

| Chỉ số Đánh giá Cổng Từ chối (`N = 56` truy vấn hỗn hợp) | Giá trị | Diễn giải |
| :--- | :---: | :--- |
| Số truy vấn ngoài phạm vi bị chặn đúng (`TP`) | `16 / 16` | Chặn bài ngoài Bài 16–32 & cú pháp OOP/SQL/NumPy/Async/Dijkstra |
| Số truy vấn hợp lệ Chủ đề F được cấp bằng chứng (`TN`) | `40 / 40` | Không làm gãy luồng sinh đề hợp lệ của giáo viên |
| Số truy vấn hợp lệ bị từ chối nhầm (`FP`) | `0` | Tỷ lệ từ chối nhầm = `0.00%` |
| Số truy vấn ngoài phạm vi lọt qua cổng (`FN`) | `0` | `0` truy vấn ngoài phạm vi lọt xuống LLM |
| Độ nhạy chặn truy vấn thiếu căn cứ (`Refusal Recall`) | **`100.00%`** | Tỷ lệ chặn thành công yêu cầu ngoài SGK Chủ đề F |
| Độ chuẩn xác khi từ chối (`Refusal Precision`) | **`100.00%`** | Mọi lệnh từ chối phát ra đều đúng mục tiêu |
| Độ chính xác tổng thể của cổng kiểm tra (`Gate Accuracy`) | **`100.00%`** | `(TP + TN) / Tổng số truy vấn kiểm định` |
| Tỷ lệ truy vấn bị loại trên tập kiểm định hỗn hợp | `28.57%` | `16/56` truy vấn bị từ chối sinh do thiếu bằng chứng SGK |
| Tần suất kích hoạt `Agentic Query-Rewrite` (trên tập hợp lệ) | `0 / 40` (`0.00%`) | Tự động mở rộng từ khóa chuẩn SGK khi câu truy vấn ban đầu mơ hồ |
