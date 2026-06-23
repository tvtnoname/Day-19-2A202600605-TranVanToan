# GraphRAG vs Flat RAG Benchmark: Tech Company Corpus

Dự án này triển khai một pipeline hoàn chỉnh để so sánh hiệu quả giữa hai hệ thống: **GraphRAG** (đồ thị tri thức sử dụng NetworkX) và **Flat RAG** (tìm kiếm vector truyền thống) trên bộ dữ liệu 70 tài liệu (Tech Company Corpus) về thị trường xe điện và ngành công nghệ.

## 🚀 Tính năng nổi bật

- **Trích xuất Đồ thị tri thức (Graph Indexing):** Sử dụng `gpt-4o-mini` để nhận diện các thực thể (Company, Person, Location, v.v.) và mối quan hệ giữa chúng, lưu trữ vào cấu trúc đồ thị đa hướng của `NetworkX`.
- **Tìm kiếm đa bước (Multi-hop Querying):** Tự động phân tích các thực thể trong câu hỏi, truy cập đồ thị tri thức và duyệt 2-hop lân cận để lấy bối cảnh liên kết thông tin.
- **Tối ưu hóa đa luồng (Multi-threading):** Sử dụng `ThreadPoolExecutor` song song hóa các cuộc gọi API trích xuất và truy vấn, giúp rút ngắn tổng thời gian thực thi gấp 10 lần (hoàn thành toàn bộ bài lab dưới 2 phút).
- **Sinh câu hỏi & Đánh giá tự động (LLM-as-a-judge):** Tự động sinh ra 20 câu hỏi benchmark đa bước (multi-hop) phức tạp từ dữ liệu gốc, chạy thử nghiệm trên cả hai hệ thống RAG và chấm điểm tự động thông qua giám khảo LLM độc lập.
- **Trực quan hóa đồ thị:** Vẽ và xuất sơ đồ liên kết giữa các thực thể cốt lõi thành file `knowledge_graph.png`.
- **Thống kê chi phí chi tiết:** Ghi nhận chính xác lượng token tiêu thụ và chi phí API OpenAI thực tế.

---

## 🛠️ Cài đặt & Cấu hình

### 1. Chuẩn bị môi trường
Dự án được tối ưu nhất trên môi trường Python 3.10. Bạn có thể sử dụng conda để tạo môi trường:

```bash
conda create -n venv python=3.10
conda activate venv
```

### 2. Cài đặt các thư viện
Cài đặt các gói phụ trợ cần thiết cho xử lý ngôn ngữ, đồ thị và trực quan hóa:

```bash
pip install networkx matplotlib openai pandas python-dotenv langchain langchain-openai langchain-community faiss-cpu pypdf
```

### 3. Cấu hình khóa API
Tạo file `.env` tại thư mục gốc của dự án và thêm OpenAI API Key của bạn:

```env
OPENAI_API_KEY=sk-proj-xxxxxx...
```

---

## 💻 Cách chạy dự án

Để bắt đầu chạy toàn bộ quy trình từ tải dữ liệu, xây dựng đồ thị, sinh câu hỏi và đánh giá benchmark, bạn chỉ cần thực thi câu lệnh:

```bash
python run_pipeline.py
```

---

## 📊 Kết quả thử nghiệm tiêu biểu

Sau khi hoàn thành, hệ thống sẽ tự động xuất ra hai sản phẩm chính:
1. **`knowledge_graph.png`**: Ảnh trực quan hóa 45 thực thể có bậc kết nối cao nhất trong đồ thị.
2. **`benchmark_report.md`**: Bảng so sánh 20 câu hỏi chi tiết.

### Bảng thống kê hiệu năng tóm tắt

| Chỉ số so sánh | Flat RAG (Vector Search) | GraphRAG (Đồ thị NetworkX) |
| :--- | :---: | :---: |
| **Điểm số trung bình (thang 10)** | 8.32 / 10 | **9.00 / 10** |
| **Thời gian phản hồi trung bình** | **7.42 giây** | 8.60 giây |
| **Số lần chiến thắng** | 3 / 20 | **17 / 20** |
| **Thời gian xây dựng chỉ mục** | **24.00 giây** | 85.56 giây |
| **Tổng chi phí API thực tế** | - | **$0.1113** (~2.800 VNĐ) |

### 📌 Kết luận chính:
- **GraphRAG** thể hiện ưu thế vượt trội khi trả lời các câu hỏi đa bước đòi hỏi tổng hợp thông tin chéo giữa nhiều văn bản khác nhau (ví dụ: so sánh doanh số hoặc tìm quan hệ đối tác gián tiếp). Hệ thống có khả năng nhận biết dữ liệu bị thiếu từ đồ thị, hạn chế tối đa ảo giác.
- **Flat RAG** phù hợp hơn cho các câu hỏi tra cứu trực tiếp hoặc thông tin chỉ tập trung trong một đoạn văn duy nhất. Tuy nhiên, nó thường đưa ra câu trả lời rời rạc khi cần xâu chuỗi thông tin phức tạp.
