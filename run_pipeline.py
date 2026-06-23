import os
import re
import json
import time
import logging
import warnings
from typing import List, Dict, Tuple, Set
from concurrent.futures import ThreadPoolExecutor, as_completed
import matplotlib.pyplot as plt
import networkx as nx
import pandas as pd
from dotenv import load_dotenv
from openai import OpenAI

# Tắt cảnh báo không cần thiết
warnings.filterwarnings("ignore")

# Cấu hình logging chuyên nghiệp
logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s - %(levelname)s - %(message)s',
    handlers=[
        logging.StreamHandler(),
        logging.FileHandler("pipeline.log", encoding="utf-8")
    ]
)
logger = logging.getLogger(__name__)

# Đọc cấu hình từ file .env
load_dotenv()
api_key = os.getenv("OPENAI_API_KEY")

if not api_key or "your_openai" in api_key:
    logger.error("Vui lòng cấu hình OpenAI API Key chính xác trong file .env")
    print("\n[ERROR] Bạn chưa cấu hình OpenAI API Key trong file .env!")
    print("Hãy mở file .env ở thư mục gốc của dự án, thay thế 'your_openai_api_key_here' bằng API Key thực tế của bạn, sau đó chạy lại script.\n")
    exit(1)

# Khởi tạo OpenAI Client
client = OpenAI(api_key=api_key)

# Bộ lưu trữ thống kê token & chi phí với Thread-safety
import threading
class ThreadSafeTokenTracker:
    def __init__(self):
        self.prompt_tokens = 0
        self.completion_tokens = 0
        self.total_tokens = 0
        self.lock = threading.Lock()
        self.start_time = time.time()
    
    def add(self, usage):
        if usage:
            with self.lock:
                self.prompt_tokens += usage.prompt_tokens
                self.completion_tokens += usage.completion_tokens
                self.total_tokens += usage.total_tokens
            
    def get_cost(self):
        with self.lock:
            # Giá của gpt-4o-mini: $0.150 / 1M input tokens, $0.600 / 1M output tokens
            input_cost = (self.prompt_tokens / 1_000_000) * 0.150
            output_cost = (self.completion_tokens / 1_000_000) * 0.600
            return input_cost + output_cost

    def get_duration(self):
        return time.time() - self.start_time

indexing_tracker = ThreadSafeTokenTracker()
querying_tracker = ThreadSafeTokenTracker()


# ==========================================
# BƯỚC 1 & 2: TRÍCH XUẤT THỰC THỂ & XÂY DỰNG ĐỒ THỊ (INDEXING)
# ==========================================

class GraphRAGSystem:
    def __init__(self):
        self.graph = nx.MultiDiGraph()
        self.entity_metadata = {}
        self.lock = threading.Lock()
        
    def normalize_name(self, name: str) -> str:
        """Chuẩn hóa tên thực thể để khử trùng lặp (Deduplication)"""
        if not name:
            return ""
        return re.sub(r'\s+', ' ', name.strip()).lower()

    def add_entity(self, name: str, entity_type: str):
        norm = self.normalize_name(name)
        if norm:
            with self.lock:
                if norm not in self.entity_metadata:
                    self.entity_metadata[norm] = {
                        "display_name": name.strip(),
                        "type": entity_type.strip().upper()
                    }
                self.graph.add_node(norm, type=entity_type.strip().upper(), name=name.strip())

    def add_relation(self, source: str, relation: str, target: str, description: str = ""):
        s_norm = self.normalize_name(source)
        t_norm = self.normalize_name(target)
        if s_norm and t_norm:
            with self.lock:
                self.graph.add_edge(
                    s_norm, 
                    t_norm, 
                    relation=relation.strip().upper(), 
                    description=description.strip()
                )

    def extract_triples_from_text(self, text: str, doc_name: str) -> List[Dict]:
        """Sử dụng LLM trích xuất các bộ ba Triples (Subject, Relation, Object)"""
        prompt = f"""
        Bạn là một chuyên gia phân tích dữ liệu đồ thị tri thức. 
        Hãy đọc đoạn văn bản dưới đây trích từ tài liệu "{doc_name}" và trích xuất tất cả các thực thể (Entities) và các mối quan hệ (Relationships) giữa chúng dưới dạng các bộ ba (triples).
        
        Yêu cầu trích xuất:
        1. Thực thể (Entities): Các công ty công nghệ (ví dụ: OpenAI, Tesla, Google, Microsoft), con người (Sam Altman, Elon Musk), địa điểm (California, U.S.), chỉ số tài chính, sự kiện hoặc công nghệ.
        2. Mối quan hệ (Relationships): Các mối quan hệ có ý nghĩa rõ ràng như: FOUNDED_BY, PARTNERED_WITH, INVESTED_IN, CEO_OF, COMPETES_WITH, ACQUIRED, REVENUE_IN_Q1_2024, v.v.
        3. Khử trùng lặp: Đảm bảo tên thực thể nhất quán (ví dụ: "OpenAI Inc." và "OpenAI" nên được coi là cùng một thực thể "OpenAI").
        
        Định dạng đầu ra: Hãy trả về DUY NHẤT một mảng JSON hợp lệ chứa các object có cấu trúc sau, không thêm bất kỳ văn bản giải thích nào khác ngoài JSON:
        [
          {{
            "source": "Tên thực thể nguồn (Subject)",
            "source_type": "Loại thực thể nguồn (ví dụ: Company, Person, Location)",
            "relation": "Tên mối quan hệ (viết hoa, phân cách bằng dấu gạch dưới, ví dụ: CEO_OF)",
            "target": "Tên thực thể đích (Object)",
            "target_type": "Loại thực thể đích (ví dụ: Company, Person, Location)",
            "description": "Mô tả ngắn gọn ngữ cảnh của mối quan hệ này (1 câu ngắn)"
          }}
        ]
        
        Văn bản cần xử lý:
        ---
        {text}
        ---
        """
        
        try:
            response = client.chat.completions.create(
                model="gpt-4o-mini",
                messages=[
                    {"role": "system", "content": "You are a precise information extraction system. Output only raw JSON."},
                    {"role": "user", "content": prompt}
                ],
                temperature=0.1,
                response_format={"type": "json_object"}
            )
            indexing_tracker.add(response.usage)
            
            content = response.choices[0].message.content.strip()
            data = json.loads(content)
            if isinstance(data, dict):
                for val in data.values():
                    if isinstance(val, list):
                        return val
                return [data] if "source" in data else []
            return data if isinstance(data, list) else []
        except Exception as e:
            logger.error(f"Lỗi khi trích xuất triples từ {doc_name}: {e}")
            return []

    def build_graph(self, documents: Dict[str, str]):
        """Xây dựng đồ thị tri thức từ tập tài liệu song song sử dụng ThreadPoolExecutor"""
        logger.info("Bắt đầu trích xuất thực thể và mối quan hệ bằng đa luồng...")
        doc_list = list(documents.items())
        all_triples = []
        
        def process_doc(index, doc_name, content):
            logger.info(f"Đang xử lý: {doc_name} ({index+1}/{len(doc_list)})...")
            return self.extract_triples_from_text(content, doc_name)
            
        # Sử dụng tối đa 12 threads để tăng tốc cuộc gọi API song song
        with ThreadPoolExecutor(max_workers=12) as executor:
            futures = {executor.submit(process_doc, i, name, content): name for i, (name, content) in enumerate(doc_list)}
            for future in as_completed(futures):
                name = futures[future]
                try:
                    triples = future.result()
                    all_triples.extend(triples)
                except Exception as e:
                    logger.error(f"Lỗi xử lý file {name}: {e}")
                    
        # Thêm toàn bộ triples vào đồ thị một cách an toàn
        for t in all_triples:
            if not all(k in t for k in ["source", "relation", "target"]):
                continue
            src = t["source"]
            src_type = t.get("source_type", "Entity")
            rel = t["relation"]
            tgt = t["target"]
            tgt_type = t.get("target_type", "Entity")
            desc = t.get("description", "")
            
            self.add_entity(src, src_type)
            self.add_entity(tgt, tgt_type)
            self.add_relation(src, rel, tgt, desc)
                
        logger.info(f"Đã xây dựng xong đồ thị tri thức với {self.graph.number_of_nodes()} nodes và {self.graph.number_of_edges()} edges.")

    def traverse_subgraph_2hop(self, query_entities: List[str]) -> str:
        """Tìm node tương ứng và duyệt các node lân cận trong phạm vi 2-hop"""
        visited_nodes = set()
        subgraph_triples = []
        
        matched_nodes = []
        for q_ent in query_entities:
            q_norm = self.normalize_name(q_ent)
            for node in self.graph.nodes():
                display_name = self.entity_metadata[node]["display_name"]
                if q_norm == node or q_norm in node or node in q_norm or q_norm in display_name.lower():
                    matched_nodes.append(node)
                    
        matched_nodes = list(set(matched_nodes))
        if not matched_nodes:
            return "Không tìm thấy thực thể nào liên quan trong Đồ thị tri thức."
            
        hop1_nodes = set(matched_nodes)
        hop2_nodes = set()
        
        for node in hop1_nodes:
            if self.graph.has_node(node):
                for target in self.graph.neighbors(node):
                    hop2_nodes.add(target)
                    edge_data = self.graph.get_edge_data(node, target)
                    for idx in edge_data:
                        rel_info = edge_data[idx]
                        subgraph_triples.append({
                            "source": self.entity_metadata[node]["display_name"],
                            "source_type": self.entity_metadata[node]["type"],
                            "relation": rel_info["relation"],
                            "target": self.entity_metadata[target]["display_name"],
                            "target_type": self.entity_metadata[target]["type"],
                            "description": rel_info["description"]
                        })
                        
        for node in hop2_nodes:
            if node not in hop1_nodes and self.graph.has_node(node):
                for target in self.graph.neighbors(node):
                    edge_data = self.graph.get_edge_data(node, target)
                    for idx in edge_data:
                        rel_info = edge_data[idx]
                        subgraph_triples.append({
                            "source": self.entity_metadata[node]["display_name"],
                            "source_type": self.entity_metadata[node]["type"],
                            "relation": rel_info["relation"],
                            "target": self.entity_metadata[target]["display_name"],
                            "target_type": self.entity_metadata[target]["type"],
                            "description": rel_info["description"]
                        })
                        
        text_parts = []
        unique_triples = {f"{t['source']}-{t['relation']}-{t['target']}": t for t in subgraph_triples}
        
        text_parts.append("Dưới đây là các kết nối tri thức tìm thấy từ đồ thị (2-hop):")
        for key, t in unique_triples.items():
            desc_str = f" ({t['description']})" if t['description'] else ""
            text_parts.append(f"- [{t['source_type']}] {t['source']} -> {t['relation']} -> [{t['target_type']}] {t['target']}{desc_str}")
            
        return "\n".join(text_parts)

    def extract_entities_from_query(self, query: str) -> List[str]:
        """Sử dụng LLM trích xuất thực thể chính từ câu hỏi"""
        prompt = f"""
        Hãy trích xuất các thực thể chính (như tên công ty, tên người, công nghệ, chỉ số) trong câu hỏi dưới đây.
        Trả về kết quả dưới dạng danh sách ngăn cách bởi dấu phẩy.
        Ví dụ: "Sam Altman đã làm gì ở OpenAI?" -> OpenAI, Sam Altman
        
        Câu hỏi: "{query}"
        Danh sách thực thể:
        """
        try:
            response = client.chat.completions.create(
                model="gpt-4o-mini",
                messages=[{"role": "user", "content": prompt}],
                temperature=0.0
            )
            querying_tracker.add(response.usage)
            entities = response.choices[0].message.content.strip().split(",")
            return [e.strip() for e in entities if e.strip()]
        except Exception as e:
            logger.error(f"Lỗi khi trích xuất thực thể từ câu hỏi: {e}")
            return []

    def query(self, query_text: str) -> Tuple[str, str]:
        """Thực thi truy vấn GraphRAG"""
        query_entities = self.extract_entities_from_query(query_text)
        graph_context = self.traverse_subgraph_2hop(query_entities)
        
        prompt = f"""
        Bạn là một trợ lý phân tích dữ liệu cao cấp. Hãy trả lời câu hỏi dưới đây của người dùng dựa trên thông tin kết nối từ Đồ thị tri thức (GraphRAG Context).
        
        Đồ thị tri thức Context:
        ---
        {graph_context}
        ---
        
        Câu hỏi của người dùng: "{query_text}"
        
        Yêu cầu trả lời:
        - Sử dụng chính xác các kết nối và thông tin được cung cấp trong đồ thị.
        - Nếu đồ thị không chứa đủ thông tin để trả lời câu hỏi một cách đầy đủ, hãy trả lời tốt nhất có thể dựa trên các liên kết có sẵn và nêu rõ những gì đồ thị còn thiếu.
        - Trả lời bằng tiếng Việt, súc tích và logic.
        """
        
        try:
            response = client.chat.completions.create(
                model="gpt-4o-mini",
                messages=[{"role": "user", "content": prompt}],
                temperature=0.3
            )
            querying_tracker.add(response.usage)
            answer = response.choices[0].message.content.strip()
            return answer, graph_context
        except Exception as e:
            logger.error(f"Lỗi khi truy vấn GraphRAG: {e}")
            return f"Lỗi truy vấn: {e}", ""

    def visualize_and_save(self, filename: str = "knowledge_graph.png"):
        """Trực quan hóa đồ thị tri thức"""
        plt.figure(figsize=(14, 10))
        
        degrees = dict(self.graph.degree())
        top_nodes = sorted(degrees, key=degrees.get, reverse=True)[:45]
        subgraph = self.graph.subgraph(top_nodes)
        
        pos = nx.spring_layout(subgraph, k=0.5, iterations=50)
        
        node_colors = []
        for node in subgraph.nodes():
            ent_type = self.entity_metadata.get(node, {}).get("type", "Entity")
            if ent_type == "COMPANY":
                node_colors.append("#1f77b4")
            elif ent_type == "PERSON":
                node_colors.append("#ff7f0e")
            elif ent_type == "LOCATION":
                node_colors.append("#2ca02c")
            else:
                node_colors.append("#bcbd22")
                
        nx.draw_networkx_nodes(subgraph, pos, node_size=800, node_color=node_colors, alpha=0.9)
        nx.draw_networkx_edges(subgraph, pos, width=1.5, alpha=0.5, edge_color="gray", arrows=True)
        
        labels = {node: self.entity_metadata.get(node, {}).get("display_name", node) for node in subgraph.nodes()}
        nx.draw_networkx_labels(subgraph, pos, labels=labels, font_size=8, font_family="sans-serif", font_weight="bold")
        
        edge_labels = {}
        for u, v, data in subgraph.edges(data=True):
            edge_labels[(u, v)] = data.get("relation", "")
            
        nx.draw_networkx_edge_labels(subgraph, pos, edge_labels=edge_labels, font_size=6, alpha=0.7)
        
        plt.title("Tech Company Knowledge Graph (Top 45 Nodes)", fontsize=16, fontweight="bold", pad=20)
        plt.axis("off")
        plt.tight_layout()
        plt.savefig(filename, dpi=300)
        plt.close()
        logger.info(f"Đã lưu ảnh trực quan hóa đồ thị tri thức tại: {filename}")


# ==========================================
# TRIỂN KHAI HỆ THỐNG FLAT RAG (VECTOR SEARCH)
# ==========================================

class FlatRAGSystem:
    def __init__(self):
        self.chunks: List[Dict[str, str]] = []
        self.embeddings_cache = {}
        self.lock = threading.Lock()
        
    def add_documents(self, documents: Dict[str, str], chunk_size: int = 1000, overlap: int = 150):
        """Phân mảnh văn bản thành các chunks nhỏ"""
        logger.info("Bắt đầu phân mảnh tài liệu cho Flat RAG...")
        for doc_name, content in documents.items():
            words = content.split()
            step = chunk_size - overlap
            for i in range(0, len(words), step):
                chunk_words = words[i:i + chunk_size]
                chunk_text = " ".join(chunk_words)
                self.chunks.append({
                    "doc_name": doc_name,
                    "content": chunk_text
                })
        logger.info(f"Đã tạo ra {len(self.chunks)} chunks tài liệu.")

    def get_embedding(self, text: str) -> List[float]:
        """Tạo embedding cho văn bản sử dụng model OpenAI"""
        with self.lock:
            if text in self.embeddings_cache:
                return self.embeddings_cache[text]
            
        try:
            text_to_embed = text[:4000]
            response = client.embeddings.create(
                model="text-embedding-3-small",
                input=[text_to_embed]
            )
            # Cộng dồn token Embeddings vào Indexing
            indexing_tracker.prompt_tokens += response.usage.prompt_tokens
            indexing_tracker.total_tokens += response.usage.total_tokens
            
            embedding = response.data[0].embedding
            with self.lock:
                self.embeddings_cache[text] = embedding
            return embedding
        except Exception as e:
            logger.error(f"Lỗi tạo embedding: {e}")
            return [0.0] * 1536

    def compute_cosine_similarity(self, vec1: List[float], vec2: List[float]) -> float:
        import numpy as np
        a = np.array(vec1)
        b = np.array(vec2)
        norm_a = np.linalg.norm(a)
        norm_b = np.linalg.norm(b)
        if norm_a == 0 or norm_b == 0:
            return 0.0
        return float(np.dot(a, b) / (norm_a * norm_b))

    def retrieve(self, query: str, top_k: int = 4) -> List[Dict]:
        """Truy vấn các chunks tương tự nhất với câu hỏi"""
        query_vector = self.get_embedding(query)
        
        similarities = []
        for chunk in self.chunks:
            chunk_vector = self.get_embedding(chunk["content"])
            sim = self.compute_cosine_similarity(query_vector, chunk_vector)
            similarities.append((sim, chunk))
            
        similarities.sort(key=lambda x: x[0], reverse=True)
        return [chunk for _, chunk in similarities[:top_k]]

    def query(self, query_text: str) -> Tuple[str, str]:
        """Truy vấn Flat RAG"""
        retrieved_chunks = self.retrieve(query_text, top_k=4)
        
        context_parts = []
        for i, chunk in enumerate(retrieved_chunks, 1):
            context_parts.append(f"Tài liệu tham khảo [{i}] ({chunk['doc_name']}):\n{chunk['content']}\n")
        flat_context = "\n".join(context_parts)
        
        prompt = f"""
        Bạn là một trợ lý phân tích dữ liệu cao cấp. Hãy trả lời câu hỏi dưới đây của người dùng dựa trên các tài liệu tham khảo (Flat RAG Context).
        
        Tài liệu tham khảo Context:
        ---
        {flat_context}
        ---
        
        Câu hỏi của người dùng: "{query_text}"
        
        Yêu cầu trả lời:
        - Chỉ sử dụng thông tin từ tài liệu tham khảo được cung cấp. Không tự suy diễn hay thêm thông tin ngoài ngữ cảnh.
        - Trả lời bằng tiếng Việt, súc tích và logic.
        """
        
        try:
            response = client.chat.completions.create(
                model="gpt-4o-mini",
                messages=[{"role": "user", "content": prompt}],
                temperature=0.3
            )
            querying_tracker.add(response.usage)
            answer = response.choices[0].message.content.strip()
            return answer, flat_context
        except Exception as e:
            logger.error(f"Lỗi khi truy vấn Flat RAG: {e}")
            return f"Lỗi truy vấn: {e}", ""


# ==========================================
# BƯỚC 4: SINH CÂU HỎI BENCHMARK & ĐÁNH GIÁ (EVALUATION)
# ==========================================

def generate_benchmark_questions(documents: Dict[str, str], num_questions: int = 20) -> List[str]:
    """Sử dụng LLM sinh ra 20 câu hỏi multi-hop phức tạp từ dataset"""
    logger.info("Đang tự động sinh 20 câu hỏi benchmark đa bước (multi-hop)...")
    
    summaries = []
    for doc_name, content in list(documents.items())[:15]:
        summaries.append(f"- File {doc_name}: {content[:400]}")
    summary_text = "\n".join(summaries)
    
    prompt = f"""
    Bạn là một kỹ sư kiểm thử hệ thống RAG (QA Engineer). Dưới đây là tóm tắt một số tài liệu trong tập dữ liệu Tech Company Corpus:
    ---
    {summary_text}
    ---
    
    Nhiệm vụ của bạn là hãy sinh ra đúng {num_questions} câu hỏi benchmark đa bước (multi-hop questions).
    Yêu cầu của câu hỏi:
    1. Multi-hop: Câu hỏi đòi hỏi phải liên kết thông tin từ 2 tài liệu trở lên hoặc liên kết mối quan hệ giữa nhiều thực thể (ví dụ: So sánh doanh thu Q1 2024 của Tesla và BYD, hoặc tìm công ty đầu tư vào OpenAI và đối thủ cạnh tranh của công ty đó).
    2. Độ khó cao: Tránh các câu hỏi đơn giản dạng tra cứu trực tiếp.
    3. Ngữ cảnh: Phải hoàn toàn dựa trên dữ liệu ngành xe điện và các công ty công nghệ được mô tả trong dataset trên.
    
    Hãy trả về kết quả là một mảng JSON hợp lệ chứa các câu hỏi dạng chuỗi.
    Mẫu đầu ra:
    [
      "Câu hỏi 1...",
      "Câu hỏi 2..."
    ]
    """
    
    try:
        response = client.chat.completions.create(
            model="gpt-4o-mini",
            messages=[
                {"role": "system", "content": "You are a benchmark generator. Output only raw JSON."},
                {"role": "user", "content": prompt}
            ],
            temperature=0.5,
            response_format={"type": "json_object"}
        )
        indexing_tracker.add(response.usage)
        
        content = response.choices[0].message.content.strip()
        data = json.loads(content)
        if isinstance(data, dict):
            for val in data.values():
                if isinstance(val, list):
                    return val[:num_questions]
            return []
        return data[:num_questions] if isinstance(data, list) else []
    except Exception as e:
        logger.error(f"Lỗi khi sinh câu hỏi benchmark: {e}")
        # Mặc định dự phòng nếu API lỗi
        return [
            "Tesla đã ghi nhận kết quả doanh số Q1 2024 như thế nào và các thương hiệu xe điện sang trọng khác như Cadillac, Mercedes-Benz, BMW có sự phát triển trái ngược ra sao?",
            "Sự sụt giảm doanh số của Tesla trong Q1 2024 bị ảnh hưởng bởi những yếu tố nào và thị phần của họ đã thay đổi như thế nào so với năm trước?",
            "Những thành phố nào của Mỹ đang dẫn đầu về tỷ lệ áp dụng xe điện và những chính sách hỗ trợ tiêu biểu ở đó là gì?",
            "Giá giao dịch trung bình (ATP) của xe điện tại Mỹ đã thay đổi thế nào trong Q1 2024 và việc giảm giá của Tesla có kích thích được doanh số không?",
            "Có bao nhiêu phần trăm xe điện tại Mỹ được bán thông qua hình thức thuê tài chính (leasing) trong Q1 2024 và lý do người mua chọn hình thức này là gì?",
            "Tại sao doanh số của mẫu xe Chevrolet Bolt lại sụt giảm mạnh trong Q1 2024 và kế hoạch tiếp theo của hãng cho mẫu xe này là gì?",
            "Sự phát triển của hạ tầng trạm sạc công cộng và tại nơi làm việc ảnh hưởng thế nào đến tỷ lệ áp dụng xe điện giữa các khu vực đô thị tại Mỹ?",
            "Các bang có quy định Xe không phát thải (ZEV) ghi nhận tỷ lệ thị phần xe điện mới khác biệt thế nào so với các bang không áp dụng quy định này?",
            "Thương hiệu xe điện sang trọng nào ghi nhận mức tăng trưởng doanh số ấn tượng nhất trong Q1 2024 nhờ mẫu xe cụ thể nào?",
            "Nhận định của Stephanie Valdez Streaty (Cox Automotive) về xu hướng thị trường xe điện Mỹ trong năm 2024 là gì?",
            "Mối tương quan giữa chính sách hỗ trợ người tiêu dùng trị giá từ $1,500 đến $5,500 và tỷ lệ sở hữu xe điện tại các siêu đô thị lớn của Mỹ là gì?",
            "Doanh số xe điện của Ford tăng trưởng bao nhiêu phần trăm trong Q1 2024 và vị thế của Ford so với Tesla trên thị trường phi sang trọng như thế nào?",
            "Nhà phân tích Cox Automotive dự báo thị phần xe điện tại Mỹ sẽ đạt mức bao nhiêu phần trăm vào cuối năm 2024?",
            "Làm thế nào để các bang có quy định ZEV chiếm tới 2/3 tổng lượng xe điện bán ra tại Mỹ dù chỉ chiếm chưa đầy 1/3 lượng xe hạng nhẹ thông thường?",
            "Sự suy giảm quý đầu tiên (quarter-over-quarter downturn) của doanh số xe điện tại Mỹ kể từ Q2 2020 diễn ra vào thời gian nào?",
            "Mẫu xe điện sang trọng Lyriq đã đóng góp thế nào vào tăng trưởng doanh số chung của Cadillac trong báo cáo Q1 2024?",
            "Những bang nào của Mỹ đã thể hiện sự thành công vượt trội trong việc thúc đẩy xe điện nhờ việc triển khai mạnh mẽ các chính sách từ chính quyền bang, địa phương và công ty điện lực?",
            "Yếu tố cơ sở hạ tầng (trạm sạc công cộng và trạm sạc tại nơi làm việc) tại 10 thành phố hàng đầu về xe điện vượt trội thế nào so với trung bình phần còn lại của nước Mỹ?",
            "Chi phí giao dịch trung bình cho một chiếc xe điện mới tại Mỹ trong Q1 2024 là bao nhiêu và nó đã giảm bao nhiêu phần trăm so với cùng kỳ năm ngoái?",
            "Chính sách Inflation Reduction Act (Đạo luật giảm lạm phát) mang lại lợi ích tài chính nào cho những người mua xe điện thông qua hình thức thuê tài chính?"
        ]

def evaluate_answers(question: str, flat_ans: str, graph_ans: str) -> Dict:
    """Sử dụng LLM-as-a-judge đánh giá câu trả lời"""
    prompt = f"""
    Bạn là một giám khảo độc lập đánh giá chất lượng câu trả lời của các hệ thống AI (RAG Evaluation Expert).
    Hãy đánh giá và so sánh hai câu trả lời dưới đây cho cùng một câu hỏi.
    
    Câu hỏi: "{question}"
    
    Câu trả lời A (Flat RAG):
    ---
    {flat_ans}
    ---
    
    Câu trả lời B (GraphRAG):
    ---
    {graph_ans}
    ---
    
    Hãy chấm điểm cho mỗi câu trả lời trên thang điểm từ 1 đến 10 dựa trên các tiêu chí sau:
    1. Độ chính xác thông tin (Accuracy)
    2. Độ đầy đủ thông tin (Completeness) - Có trả lời trọn vẹn các khía cạnh đa bước của câu hỏi không?
    3. Tránh hiện tượng ảo giác (No Hallucination)
    
    Định dạng đầu ra: Hãy trả về DUY NHẤT một đối tượng JSON có cấu trúc sau:
    {{
      "flat_rag_score": 8.5,
      "graph_rag_score": 9.5,
      "winner": "GraphRAG" // hoặc "FlatRAG" hoặc "Tie",
      "reason": "Giải thích ngắn gọn lý do tại sao hệ thống đó chiến thắng hoặc tốt hơn ở điểm nào (1-2 câu)."
    }}
    """
    
    try:
        response = client.chat.completions.create(
            model="gpt-4o-mini",
            messages=[
                {"role": "system", "content": "You are a precise evaluation judge. Output only raw JSON."},
                {"role": "user", "content": prompt}
            ],
            temperature=0.0,
            response_format={"type": "json_object"}
        )
        querying_tracker.add(response.usage)
        return json.loads(response.choices[0].message.content.strip())
    except Exception as e:
        logger.error(f"Lỗi khi đánh giá câu trả lời: {e}")
        return {
            "flat_rag_score": 0.0,
            "graph_rag_score": 0.0,
            "winner": "Error",
            "reason": f"Lỗi gọi API đánh giá: {e}"
        }


# ==========================================
# PIPELINE THỰC THI CHÍNH
# ==========================================

def main():
    print("==========================================================================")
    print("           BẮT ĐẦU CHẠY PIPELINE THỰC NGHIỆM GRAPH RAG VS FLAT RAG        ")
    print("           (CHẠY SONG SONG ĐA LUỒNG TỐI ƯU HÓA TỐC ĐỘ)                   ")
    print("==========================================================================")
    
    # 1. Đọc dữ liệu dataset
    dataset_dir = "dataset"
    documents = {}
    
    logger.info("Đang đọc và tiền xử lý tập dữ liệu...")
    for filename in sorted(os.listdir(dataset_dir)):
        if filename.endswith(".txt"):
            filepath = os.path.join(dataset_dir, filename)
            with open(filepath, "r", encoding="utf-8", errors="ignore") as f:
                content = f.read()
                # Cắt ngắn tối đa 15,000 ký tự
                if len(content) > 15000:
                    content = content[:15000] + "\n... [TRUNCATED] ..."
                documents[filename] = content
                
    logger.info(f"Đã tải thành công {len(documents)} tài liệu từ dataset.")
    
    # 2. Khởi tạo và xây dựng Đồ thị tri thức (GraphRAG) - SONG SONG
    start_graph_build = time.time()
    graph_rag = GraphRAGSystem()
    graph_rag.build_graph(documents)
    graph_build_time = time.time() - start_graph_build
    
    # Vẽ đồ thị tri thức
    graph_rag.visualize_and_save("knowledge_graph.png")
    
    # 3. Khởi tạo và xây dựng Vector Store (Flat RAG)
    start_vector_build = time.time()
    flat_rag = FlatRAGSystem()
    flat_rag.add_documents(documents, chunk_size=300, overlap=50)
    
    # Đóng gói tạo embeddings song song để tăng tốc Flat RAG indexing
    logger.info("Đang tạo embeddings cho các chunks song song...")
    chunk_contents = [c["content"] for c in flat_rag.chunks]
    with ThreadPoolExecutor(max_workers=10) as executor:
        executor.map(flat_rag.get_embedding, chunk_contents)
    flat_build_time = time.time() - start_vector_build
    logger.info("Hoàn thành xây dựng cơ sở dữ liệu vector cho Flat RAG.")
    
    # 4. Tạo bộ câu hỏi benchmark
    questions = generate_benchmark_questions(documents, num_questions=20)
    print(f"\n[OK] Đã tạo thành công {len(questions)} câu hỏi benchmark.")
    for i, q in enumerate(questions, 1):
        print(f"   Q{i}: {q}")
    print()
    
    # 5. Chạy benchmark so sánh SONG SONG
    logger.info("Bắt đầu chạy song song benchmark so sánh câu trả lời...")
    results = []
    
    def run_benchmark_item(index, q):
        t0 = time.time()
        # Chạy Flat RAG
        flat_ans, flat_context = flat_rag.query(q)
        flat_time = time.time() - t0
        
        t0 = time.time()
        # Chạy GraphRAG
        graph_ans, graph_context = graph_rag.query(q)
        graph_time = time.time() - t0
        
        # Đánh giá bằng LLM-as-a-judge
        eval_result = evaluate_answers(q, flat_ans, graph_ans)
        
        logger.info(f"Đã hoàn thành đánh giá câu hỏi Q{index+1}")
        return {
            "id": index + 1,
            "question": q,
            "flat_ans": flat_ans,
            "graph_ans": graph_ans,
            "flat_time": flat_time,
            "graph_time": graph_time,
            "flat_score": eval_result.get("flat_rag_score", 0.0),
            "graph_score": eval_result.get("graph_rag_score", 0.0),
            "winner": eval_result.get("winner", "Tie"),
            "reason": eval_result.get("reason", "")
        }
        
    with ThreadPoolExecutor(max_workers=5) as executor:
        futures = [executor.submit(run_benchmark_item, idx, q) for idx, q in enumerate(questions)]
        for future in as_completed(futures):
            results.append(future.result())
            
    # Sắp xếp lại kết quả theo thứ tự ID
    results.sort(key=lambda x: x["id"])
    
    # 6. Thống kê kết quả & chi phí
    df = pd.DataFrame(results)
    
    # Xuất kết quả chi tiết thành bảng Markdown
    report_content = []
    report_content.append("# Báo cáo so sánh Flat RAG và GraphRAG\n")
    report_content.append("## 1. Kết quả thử nghiệm\n")
    report_content.append("| ID | Câu hỏi | Thời gian Flat RAG (s) | Thời gian GraphRAG (s) | Điểm Flat RAG | Điểm GraphRAG | Người thắng | Lý do |")
    report_content.append("|---|---|---|---|---|---|---|---|")
    
    for r in results:
        q_short = r['question'].replace('|', '\\|')
        reason_short = r['reason'].replace('|', '\\|')
        report_content.append(f"| {r['id']} | {q_short} | {r['flat_time']:.2f} | {r['graph_time']:.2f} | {r['flat_score']} | {r['graph_score']} | **{r['winner']}** | {reason_short} |")
        
    report_content.append("\n## 2. Thống kê tổng hợp\n")
    report_content.append(f"- **Tổng số câu hỏi đánh giá:** {len(questions)}")
    report_content.append(f"- **Số lần GraphRAG chiến thắng:** {len(df[df['winner'] == 'GraphRAG'])}")
    report_content.append(f"- **Số lần Flat RAG chiến thắng:** {len(df[df['winner'] == 'FlatRAG'])}")
    report_content.append(f"- **Số lần hòa (Tie):** {len(df[df['winner'] == 'Tie'])}")
    report_content.append(f"- **Điểm số trung bình Flat RAG:** {df['flat_score'].mean():.2f} / 10")
    report_content.append(f"- **Điểm số trung bình GraphRAG:** {df['graph_score'].mean():.2f} / 10")
    report_content.append(f"- **Thời gian phản hồi trung bình Flat RAG:** {df['flat_time'].mean():.2f} giây")
    report_content.append(f"- **Thời gian phản hồi trung bình GraphRAG:** {df['graph_time'].mean():.2f} giây")
    
    report_content.append("\n## 3. Phân tích chi phí & thời gian xây dựng (Cost & Resource Analysis)\n")
    report_content.append(f"### Quá trình xây dựng đồ thị & chỉ mục (Indexing Phase)")
    report_content.append(f"- **Thời gian xây dựng Đồ thị tri thức (GraphRAG):** {graph_build_time:.2f} giây")
    report_content.append(f"- **Thời gian phân mảnh và nhúng (Flat RAG):** {flat_build_time:.2f} giây")
    report_content.append(f"- **Số lượng token sử dụng cho Indexing:** {indexing_tracker.total_tokens} (Prompt: {indexing_tracker.prompt_tokens}, Completion: {indexing_tracker.completion_tokens})")
    report_content.append(f"- **Chi phí API cho Indexing (ước lượng gpt-4o-mini):** ${indexing_tracker.get_cost():.5f}")
    
    report_content.append(f"\n### Quá trình truy vấn & Đánh giá (Querying & Evaluation Phase)")
    report_content.append(f"- **Số lượng token sử dụng cho Querying & Judge:** {querying_tracker.total_tokens} (Prompt: {querying_tracker.prompt_tokens}, Completion: {querying_tracker.completion_tokens})")
    report_content.append(f"- **Chi phí API cho Querying & Judge (ước lượng):** ${querying_tracker.get_cost():.5f}")
    
    report_content.append(f"\n### Tổng chi phí thực hiện bài Lab (Total Cost)")
    total_cost = indexing_tracker.get_cost() + querying_tracker.get_cost()
    report_content.append(f"- **Tổng chi phí toàn bộ bài Lab:** **${total_cost:.4f}**")
    
    report_content.append("\n## 4. Phân tích so sánh chất lượng")
    report_content.append("### Các trường hợp Flat RAG bị ảo giác/thiếu thông tin nhưng GraphRAG trả lời đúng:")
    
    better_cases = df[df['graph_score'] - df['flat_score'] >= 1.0]
    if len(better_cases) > 0:
        for idx, row in better_cases.iterrows():
            report_content.append(f"\n#### Câu hỏi {row['id']}: {row['question']}")
            report_content.append(f"- **Flat RAG:** {row['flat_ans']}")
            report_content.append(f"- **GraphRAG:** {row['graph_ans']}")
            report_content.append(f"- **Phân tích của giám khảo:** {row['reason']}")
    else:
        report_content.append("\nKhông có sự chênh lệch điểm quá lớn (>= 1.0 điểm) giữa hai hệ thống RAG trong bài test này.")
        
    with open("benchmark_report.md", "w", encoding="utf-8") as f:
        f.write("\n".join(report_content))
        
    logger.info("Đã ghi nhận kết quả và tạo file báo cáo benchmark_report.md thành công.")
    
    print("\n==========================================================================")
    print("           ĐÃ HOÀN THÀNH BÀI LAB GRAPHRAG THÀNH CÔNG!                     ")
    print("==========================================================================")
    print(f"1. Ảnh đồ thị tri thức được lưu tại: knowledge_graph.png")
    print(f"2. Bảng so sánh 20 câu hỏi benchmark được lưu tại: benchmark_report.md")
    print(f"3. Tổng chi phí API OpenAI thực tế ước tính: ${total_cost:.4f}")
    print("==========================================================================\n")

if __name__ == "__main__":
    main()
