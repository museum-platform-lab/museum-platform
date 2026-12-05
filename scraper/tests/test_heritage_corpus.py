"""
Museum Platform - Heritage Corpus Automated Test Suite
Covers:
- URL normalization & deduplication
- Category & pagination traversal
- Parser fidelity & metadata extraction (LSb., dimensions, decree)
- Parser contamination resistance (no nav/footer/share pollution)
- Media metadata & caption extraction
- RAG section chunks & exact evidence spans
- KG candidate relations with epistemic status (ASSERTED/DERIVED/HYPOTHESIZED) & PENDING_REVIEW
- Legacy dataset matching (multi-attribute & registration number)
- State machine checkpoint, resume & failure ledger with exponential backoff
- Source registry & multi-source adapters
"""

import os
import sys
import unittest
import tempfile
import shutil
import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

from requests import Response

# Add scraper to sys.path
sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from heritage_corpus.url_normalizer import URLNormalizer
from heritage_corpus.vnmh_parser import VNMHParser
from heritage_corpus.rag_preparer import RAGPreparer
from heritage_corpus.kg_preparer import KGPreparer
from heritage_corpus.legacy_matcher import LegacyMatcher
from heritage_corpus.state_manager import CorpusStateManager
from heritage_corpus.source_registry import SourceRegistry
from heritage_corpus.storage import CorpusStorage
from heritage_corpus.models import ParsedDocument
from heritage_corpus.crawler import HeritageCorpusCrawler


MOCK_ARTICLE_HTML = """
<!DOCTYPE html>
<html>
<head>
    <title>Bảo vật quốc gia: Thạp Đào Thịnh</title>
</head>
<body>
    <form id="form1">
        <div class="top-header">Navigation Header Should Be Ignored</div>
        <nav class="navbar"><a href="/vi/Articles/1001/bao-vat-quoc-gia">Menu</a></nav>
        
        <div class="container">
            <div class="col-lg-12">
                <ol class="breadcrumb">
                    <li><a href="/vi">Trang chủ</a></li>
                    <li><a href="/vi/Articles/1001/bao-vat-quoc-gia">Bảo vật quốc gia</a></li>
                </ol>
                <h2 class="page-header">Bảo vật quốc gia: Thạp Đào Thịnh</h2>
                
                <div class="row blogpost-stat">
                    <div class="col-sm-6">
                        <i class="fa fa-calendar"></i> 27/03/2023
                        <i class="fa fa-clock-o"></i> 10:46
                        <i class="fa fa-eye"></i> 15230
                    </div>
                    <div class="col-sm-6 text-right">
                        <span class="starrr">Rating to ignore</span>
                    </div>
                </div>

                <div class="text-justify article-abstracts">
                    Thạp đồng Đào Thịnh là một bảo vật khảo cổ học vô giá thuộc nền văn hóa Đông Sơn.
                </div>

                <div class="text-justify article-detail">
                    <p><strong>Số đăng ký:</strong> LSb. 32967</p>
                    <p><strong>Chất liệu:</strong> Đồng thau</p>
                    <p><strong>Kích thước:</strong> Đường kính miệng 61cm, cao 90cm</p>
                    <p><strong>Niên đại:</strong> Văn hóa Đông Sơn, khoảng 2500 - 2000 năm cách ngày nay</p>
                    <p><strong>Quyết định công nhận số:</strong> 1426/QĐ-TTg ngày 1/10/2012 của Thủ tướng Chính phủ</p>
                    <p>Thạp được phát hiện tại thôn Đào Thịnh, huyện Trấn Yên, tỉnh Yên Bái.</p>

                    <h3>Đặc điểm hình thái và hoa văn</h3>
                    <p>Nắp thạp có hình nón cụt, trên nắp đúc nổi bốn khối tượng nam nữ giao hoan đặc sắc.</p>
                    <div>
                        <img src="/DataFiles/2023/03/Thap_Dao_Thinh_1.jpg" alt="Thạp đồng Đào Thịnh">
                    </div>
                    <p align="center"><em>Hiện vật Thạp đồng Đào Thịnh tại phòng trưng bày</em></p>

                    <h3>Giá trị lịch sử và nghệ thuật</h3>
                    <p>Đây là chiếc thạp có kích thước lớn nhất và hoa văn trang trí tinh xảo nhất trong các thạp Đông Sơn.</p>
                    <p>Hiện vật đang được lưu giữ tại: Bảo tàng Lịch sử quốc gia, Hà Nội.</p>
                    <p><a href="https://baotanglichsu.vn/vi/Articles/1001/73801/lien-ket.html">Xem thêm tài liệu liên quan</a></p>
                    
                    <p align="right">Lê Thị Hồng Thu</p>
                </div>

                <div class="article-source">Bảo tàng Lịch sử quốc gia</div>
                <hr>
                <div class="row">Chia sẻ: Facebook, Zalo</div>
                <footer>Bản quyền thuộc về BTLSQG</footer>
            </div>
        </div>
    </form>
</body>
</html>
"""

MOCK_HUB_HTML = """
<!DOCTYPE html>
<html>
<body>
    <div class="container">
        <div class="thumb">
            <h4><a href="/vi/Articles/1001/73800/bao-vat-quoc-gia-thap-djao-thinh.html">Thạp Đào Thịnh</a></h4>
        </div>
        <div class="thumb">
            <h4><a href="/vi/Articles/1001/76300/so-vang.html">Sổ vàng</a></h4>
        </div>
        <ul class="pagination">
            <li class="active"><span>1</span></li>
            <li><a href="/vi/Articles/1001/bao-vat-quoc-gia/Page2">2</a></li>
            <li><a href="/vi/Articles/1001/bao-vat-quoc-gia/Page3">3</a></li>
        </ul>
    </div>
</body>
</html>
"""


class TestHeritageCorpus(unittest.TestCase):
    def test_partial_reprocess_preserves_other_documents(self):
        source = Path(__file__).resolve().parents[1] / "heritage_corpus/data/raw_documents"
        with tempfile.TemporaryDirectory() as tmp:
            shutil.copytree(source, Path(tmp) / "raw_documents")
            crawler = HeritageCorpusCrawler(output_dir=tmp, state_db=str(Path(tmp) / "state.db"))
            try:
                crawler.reprocess_local()
                files = list(Path(tmp).glob("*.jsonl"))

                def rows(path):
                    return sorted(path.read_text(encoding="utf-8").splitlines())

                before = {path: rows(path) for path in files}
                parsed = before[Path(tmp) / "parsed_documents.jsonl"]
                self.assertGreater(len(parsed), 1)
                target = json.loads(parsed[0])["doc_id"]
                for targets in ([target], [target], ["missing"]):
                    crawler.reprocess_local(targets)
                    self.assertEqual(before, {path: rows(path) for path in files})
            finally:
                crawler.state.close()

    def test_crawl_and_inventory_with_offline_http(self):
        base = "https://baotanglichsu.vn"
        sitemap = base + "/Sitemap.aspx"
        hub = base + "/vi/Articles/1001/bao-vat-quoc-gia"
        article = hub.rsplit("/", 1)[0] + "/73800/fixture.html"
        malformed = article.replace("73800", "73801")
        limited = article.replace("73800", "73802")
        body = "Text before a nested paragraph."
        pages = {
            sitemap: f'<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9"><url><loc>{hub}</loc></url></urlset>',
            hub: "".join(f'<a href="{url}">Fixture</a>' for url in (article, malformed, limited)),
            article: f'<div class="article-detail">{body}<p>Middle block.</p>Trailing text.</div>',
            malformed: "<html>No article container</html>",
            limited: "",
            base + "/vi": "<html/>",
            base + "/en": "<html/>",
            base + "/robots.txt": "User-agent: *\nAllow: /",
        }

        def http_get(url, **kwargs):
            response = Response()
            response.status_code = 429 if url == limited else 200
            response._content = pages[url].encode()
            if url == limited:
                response.headers["Retry-After"] = "120"
            return response

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            previous_worker = CorpusStateManager(str(root / "queue.db"))
            live_url = article.replace("73800", "73803")
            try:
                for url, lease in ((sitemap, -1), (live_url, 3600)):
                    previous_worker.add_to_queue(url, "VNMH", "SITEMAP" if url == sitemap else "ARTICLE")
                    self.assertEqual(previous_worker.get_next_batch(lease_seconds=lease)[0]["url"], url)
            finally:
                previous_worker.close()
            crawler = HeritageCorpusCrawler(output_dir=directory, state_db=str(root / "queue.db"),
                                           seed_urls=[sitemap], rate_limit_delay=0)
            try:
                before = datetime.now(timezone.utc)
                with patch.object(crawler.adapter.session, "get", side_effect=http_get):
                    self.assertEqual(crawler.generate_url_inventory()["articles"], 3)
                    manifest = crawler.run()
                self.assertEqual(manifest.status, "COMPLETED", manifest.config)
                self.assertEqual((manifest.quarantined_urls, manifest.failed_urls), (1, 1))
                self.assertTrue(crawler.state.is_visited(article))
                statuses = dict(crawler.state.conn.execute("SELECT url, status FROM crawl_queue"))
                self.assertEqual(statuses[malformed], "quarantined")
                self.assertEqual(statuses[limited], "queued")
                self.assertEqual(statuses[live_url], "processing")
                retry_at, = crawler.state.conn.execute(
                    "SELECT next_retry_at FROM crawl_queue WHERE url = ?", (limited,)).fetchone()
                self.assertGreaterEqual((datetime.fromisoformat(retry_at) - before).total_seconds(), 120)
                docs = [json.loads(line) for line in (root / "parsed_documents.jsonl").read_text("utf8").splitlines()]
                self.assertEqual(len(docs), 2)
                by_url = {doc["canonical_url"]: doc for doc in docs}
                self.assertEqual(by_url[article]["canonical_clean_text"], body + "\n\nMiddle block.\n\nTrailing text.")
                self.assertEqual(by_url[malformed]["validation_status"], "PARSE_FAILED")
                chunks = [json.loads(line) for line in (root / "document_sections.jsonl").read_text("utf8").splitlines()]
                self.assertEqual({chunk["doc_id"] for chunk in chunks}, {by_url[article]["doc_id"]})
                for doc in docs:
                    archive = root / "raw_documents" / doc["doc_id"] / (doc["content_hash"] + ".json")
                    self.assertEqual(json.loads(archive.read_text("utf8"))["raw_html"], pages[doc["canonical_url"]])
            finally:
                crawler.state.close()


    def test_url_normalization_and_deduplication(self):
        base = "https://baotanglichsu.vn"

        # 1. Relative link resolution
        rel_url = "/vi/Articles/1001/73800/bao-vat-quoc-gia-thap-djao-thinh.html"
        norm = URLNormalizer.normalize_url(rel_url, base)
        self.assertEqual(norm, "https://baotanglichsu.vn/vi/Articles/1001/73800/bao-vat-quoc-gia-thap-djao-thinh.html")

        # 2. Tracking params and fragments
        dirty = "https://baotanglichsu.vn/vi/Articles/1001/bao-vat-quoc-gia/?utm_source=fb&fbclid=123#overview"
        clean = URLNormalizer.normalize_url(dirty)
        self.assertEqual(clean, "https://baotanglichsu.vn/vi/Articles/1001/bao-vat-quoc-gia")

        # 3. Path parsing & Stable ID
        p_info = URLNormalizer.parse_vnmh_path(norm)
        self.assertTrue(p_info["is_valid_vnmh"])
        self.assertEqual(p_info["language"], "vi")
        self.assertEqual(p_info["category_id"], "1001")
        self.assertEqual(p_info["article_id"], "73800")
        self.assertEqual(p_info["stable_doc_id"], "VNMH-VI-1001-73800")

        # 4. Out of scope / loop rejection
        self.assertIsNone(URLNormalizer.normalize_url("https://external-website.com/news"))
        self.assertIsNone(URLNormalizer.normalize_url("javascript:void(0)"))
        self.assertIsNone(URLNormalizer.normalize_url("/vi/Search?query=trong+dong"))

    def test_pagination_and_hub_extraction(self):
        hub_url = "https://baotanglichsu.vn/vi/Articles/1001/bao-vat-quoc-gia"
        links = VNMHParser.extract_hub_links(MOCK_HUB_HTML, hub_url)

        self.assertEqual(len(links["articles"]), 2)
        self.assertIn("https://baotanglichsu.vn/vi/Articles/1001/73800/bao-vat-quoc-gia-thap-djao-thinh.html", links["articles"])
        self.assertIn("https://baotanglichsu.vn/vi/Articles/1001/76300/so-vang.html", links["articles"])

        self.assertEqual(len(links["paginations"]), 2)
        self.assertIn("https://baotanglichsu.vn/vi/Articles/1001/bao-vat-quoc-gia/Page2", links["paginations"])
        self.assertIn("https://baotanglichsu.vn/vi/Articles/1001/bao-vat-quoc-gia/Page3", links["paginations"])

    def test_parser_metadata_and_fidelity(self):
        url = "https://baotanglichsu.vn/vi/Articles/1001/73800/bao-vat-quoc-gia-thap-djao-thinh.html"
        retrieved_at = "2026-11-09T16:00:00Z"
        doc, sections, links, media = VNMHParser.parse_article(MOCK_ARTICLE_HTML, url, retrieved_at)

        # Title & Author
        self.assertEqual(doc.title, "Bảo vật quốc gia: Thạp Đào Thịnh")
        self.assertEqual(doc.author, "Lê Thị Hồng Thu")

        # Temporal published date (NOT crawl date!)
        self.assertEqual(doc.published_at, "2023-03-27T10:46:00")
        self.assertEqual(doc.view_count, 15230)

        # Structured metadata
        meta = doc.metadata_fields
        self.assertEqual(meta.get("registration_number"), "LSb. 32967")
        self.assertIn("Đồng", meta.get("material", ""))
        self.assertIn("Đông Sơn", meta.get("era_culture", ""))
        self.assertIn("1426/QĐ-TTg", meta.get("recognition_decree", ""))
        self.assertIn("Yên Bái", meta.get("discovery_location", ""))
        self.assertIn("Bảo tàng Lịch sử quốc gia", meta.get("storage_location", ""))

        # Classification
        self.assertEqual(doc.classification, "ARTIFACT_PROFILE")

        # Media & Caption association
        self.assertEqual(len(media), 1)
        self.assertEqual(media[0].alt_text, "Thạp đồng Đào Thịnh")
        self.assertEqual(media[0].caption, "Hiện vật Thạp đồng Đào Thịnh tại phòng trưng bày")
        self.assertFalse(media[0].download_permitted)  # Safety first: metadata only

        # Outgoing links
        self.assertEqual(len(links), 1)
        self.assertEqual(links[0].link_type, "INTERNAL_ARTICLE")

    def test_parser_contamination_resistance(self):
        url = "https://baotanglichsu.vn/vi/Articles/1001/73800/thap.html"
        doc, sections, _, _ = VNMHParser.parse_article(MOCK_ARTICLE_HTML, url, "2026-11-09T16:00:00Z")

        # Content must NOT contain header, nav, share or footer
        self.assertNotIn("Navigation Header", doc.content_text)
        self.assertNotIn("Chia sẻ:", doc.content_text)
        self.assertNotIn("Rating to ignore", doc.content_text)
        self.assertNotIn("Bản quyền thuộc về BTLSQG", doc.content_text)

    def test_rag_evidence_spans(self):
        url = "https://baotanglichsu.vn/vi/Articles/1001/73800/thap.html"
        doc, sections, _, _ = VNMHParser.parse_article(MOCK_ARTICLE_HTML, url, "2026-11-09T16:00:00Z")
        chunks = RAGPreparer.prepare_chunks(doc, sections)

        self.assertGreater(len(chunks), 1)
        # Check first chunk (Summary)
        c0 = chunks[0]
        self.assertEqual(c0.heading_path, ["Bảo vật quốc gia: Thạp Đào Thịnh", "Tóm tắt"])
        self.assertTrue(c0.index_eligibility)
        self.assertIn("Đông Sơn", c0.temporal_context or "")
        self.assertEqual(c0.char_start, 0)
        self.assertGreater(c0.char_end, 0)

    def test_kg_candidate_edges(self):
        url = "https://baotanglichsu.vn/vi/Articles/1001/73800/thap.html"
        doc, sections, _, _ = VNMHParser.parse_article(MOCK_ARTICLE_HTML, url, "2026-11-09T16:00:00Z")
        chunks = RAGPreparer.prepare_chunks(doc, sections)
        mentions, edges = KGPreparer.extract_kg_candidates(doc, chunks)

        # Check entity mentions
        entity_types = {m.entity_type for m in mentions}
        self.assertIn("ARTIFACT", entity_types)
        self.assertIn("INSTITUTION", entity_types)
        self.assertIn("CULTURE", entity_types)
        self.assertIn("LOCATION", entity_types)
        self.assertIn("PERSON", entity_types)

        # Check candidate relations
        rel_types = {e.relation_type for e in edges}
        self.assertIn("CURRENTLY_HELD_BY", rel_types)
        self.assertIn("ASSOCIATED_WITH_CULTURE", rel_types)
        self.assertIn("DISCOVERED_AT", rel_types)
        self.assertNotIn("CREATED_BY", rel_types)
        authors = [e for e in edges if e.relation_type == "AUTHORED_BY"]
        self.assertEqual([(e.source_entity_type, e.target_entity) for e in authors],
                         [("DOCUMENT", doc.author)])

        # Epistemic status & Review Status
        for e in edges:
            self.assertEqual(e.review_status, "PENDING_REVIEW")
            self.assertIn(e.epistemic_status, ("ASSERTED", "DERIVED", "HYPOTHESIZED"))

    def test_legacy_matching(self):
        url = "https://baotanglichsu.vn/vi/Articles/1001/73800/thap.html"
        doc, _, _, _ = VNMHParser.parse_article(MOCK_ARTICLE_HTML, url, "2026-11-09T16:00:00Z")
        
        matcher = LegacyMatcher()
        matches = matcher.find_matches(doc)

        # Thạp Đào Thịnh should match legacy ID 3 with high confidence
        matched_ids = [m.legacy_artifact_id for m in matches]
        self.assertIn(3, matched_ids)

        match_record = next(m for m in matches if m.legacy_artifact_id == 3)
        self.assertGreaterEqual(match_record.confidence_score, 0.8)
        self.assertEqual(match_record.review_status, "PENDING_REVIEW")
        self.assertIn("Thạp đồng Đào Thịnh", match_record.evidence_notes)
        self.assertIn("Đông Sơn", match_record.evidence_notes)

    def test_state_manager_resume_and_failure_ledger(self):
        with tempfile.NamedTemporaryFile(suffix=".db", delete=False) as f:
            temp_db = f.name

        state = None
        state_resumed = None
        try:
            state = CorpusStateManager(temp_db)
            url1 = "https://baotanglichsu.vn/vi/Articles/1001/73800/thap.html"
            url2 = "https://baotanglichsu.vn/vi/Articles/1001/failed.html"

            # Add to queue
            self.assertTrue(state.add_to_queue(url1, "VNMH", "ARTICLE", priority=5))
            self.assertTrue(state.add_to_queue(url2, "VNMH", "ARTICLE", priority=5))
            # Duplicate rejected
            self.assertFalse(state.add_to_queue(url1, "VNMH", "ARTICLE"))

            # Complete url1
            state.mark_completed("VNMH-VI-1001-73800", url1, "VNMH", "vi", "hash123", 200)
            self.assertTrue(state.is_visited(url1))

            # Fail url2 (attempt 1)
            state.mark_failed(url2, "VNMH", "HTTP_ERROR", "HTTP 500 Internal Error", http_status=500, max_retries=3)
            self.assertFalse(state.is_visited(url2))  # Failed is NOT visited/completed!

            stats = state.get_queue_stats()
            self.assertEqual(stats["completed"], 1)
            self.assertEqual(stats["total_crawled"], 1)
            self.assertEqual(stats["unresolved_failures"], 1)

            state.close()
            state = None

            # Resume from same DB
            state_resumed = CorpusStateManager(temp_db)
            self.assertTrue(state_resumed.is_visited(url1))
            self.assertFalse(state_resumed.is_visited(url2))
            state_resumed.close()
            state_resumed = None
        finally:
            if state:
                state.close()
            if state_resumed:
                state_resumed.close()
            if os.path.exists(temp_db):
                try:
                    os.remove(temp_db)
                except OSError:
                    pass

    def test_source_registry_and_multi_source(self):
        reg = SourceRegistry()
        sources = reg.list_sources()
        source_ids = {s.source_id for s in sources}

        self.assertIn("VNMH", source_ids)
        self.assertIn("DCH", source_ids)
        self.assertIn("UNESCO_WH", source_ids)
        self.assertIn("UNESCO_ICH", source_ids)
        self.assertIn("WIKIDATA", source_ids)
        self.assertIn("COMMONS", source_ids)
        self.assertIn("SCHOLARLY", source_ids)

        vnmh = reg.get("VNMH")
        self.assertTrue(vnmh.enabled)
        self.assertEqual(vnmh.provenance_tier, "OFFICIAL_MUSEUM")


if __name__ == "__main__":
    unittest.main()
