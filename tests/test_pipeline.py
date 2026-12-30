import json
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

class PipelineConfigTests(unittest.TestCase):
    def test_six_topics_and_two_signal_levels(self):
        data = json.loads((ROOT / "topics.json").read_text(encoding="utf-8"))
        self.assertEqual(len(data["topics"]), 6)
        self.assertIn("文化、阅读与思想评论", {x["topic"] for x in data["topics"]})
        for topic in data["topics"]:
            self.assertTrue(topic["high"])
            self.assertTrue(topic["weak"])
            self.assertFalse(set(topic["high"]) & set(topic["weak"]))

    def test_feeds_have_focused_daily_and_watch_pools(self):
        feeds = json.loads((ROOT / "feeds.json").read_text(encoding="utf-8"))
        self.assertTrue(feeds)
        self.assertTrue(all(x.get("pool") in {"daily", "watch"} for x in feeds))
        pools = {x["name"]: x["pool"] for x in feeds}
        self.assertEqual(pools["Aeon"], "daily")
        self.assertEqual(pools["Psyche"], "daily")
        self.assertEqual(pools["Greater Good"], "daily")
        self.assertEqual(pools["APS"], "daily")
        self.assertEqual(pools["McKinsey"], "watch")
        self.assertEqual(pools["Pew Research"], "watch")
        self.assertEqual(pools["BBC News"], "watch")
        self.assertIn("daily", set(pools.values()))
        self.assertIn("watch", set(pools.values()))

    def test_30_editorial_regression_fixtures(self):
        import importlib.util
        spec = importlib.util.spec_from_file_location("collector", ROOT / "scripts" / "collect.py")
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        topics = json.loads((ROOT / "topics.json").read_text(encoding="utf-8"))["topics"]
        fixtures = json.loads((ROOT / "fixtures" / "daily-brief-fixture.json").read_text(encoding="utf-8"))["fixtures"]
        self.assertEqual(len(fixtures), 30)
        mismatches = []
        for item in fixtures:
            result = mod.classify_article(item, topics)
            if result["primary"] != item["expected_primary"]:
                mismatches.append((item["id"], item["expected_primary"], result["primary"]))
        self.assertEqual(mismatches, [])

    def test_psychology_singletons_are_classified_but_generic_ai_is_not(self):
        import importlib.util
        spec = importlib.util.spec_from_file_location("collector", ROOT / "scripts" / "collect.py")
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        topics = json.loads((ROOT / "topics.json").read_text(encoding="utf-8"))["topics"]
        grief = {"title": "The Surprising Connection Between Grief and Gratitude",
                 "summary": "A psychology essay about grief and emotional adjustment."}
        ai_toy = {"title": "AI Plush Toys and Human Behavior",
                  "summary": "A technology report about conversational toys for children."}
        self.assertEqual(mod.classify_article(grief, topics)["primary"], "心理学哲学与认知")
        self.assertIsNone(mod.classify_article(ai_toy, topics)["primary"])

    def test_video_shortlist_requires_relevance_and_excludes_politics(self):
        import importlib.util
        spec = importlib.util.spec_from_file_location("collector", ROOT / "scripts" / "collect.py")
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        signals = json.loads((ROOT / "topics.json").read_text(encoding="utf-8"))["exclusion_signals"]
        good = {"title": "A midlife career change", "primary": "人生与个人成长",
                "scores": {"audience_relevance": 5.0, "video_expression": 4.0}}
        weak = {"title": "A midlife career change", "primary": "人生与个人成长",
                "scores": {"audience_relevance": 2.0, "video_expression": 4.0}}
        political = {"title": "Trump's political motives in Cuba", "primary": "社会现象与生活观察",
                     "scores": {"audience_relevance": 8.0, "video_expression": 8.0}}
        self.assertTrue(mod.is_video_candidate(good, signals))
        self.assertFalse(mod.is_video_candidate(weak, signals))
        self.assertFalse(mod.is_video_candidate(political, signals))


    def test_video_exclusions_match_whole_words_not_substrings(self):
        import importlib.util
        spec = importlib.util.spec_from_file_location("collector", ROOT / "scripts" / "collect.py")
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        signals = json.loads((ROOT / "topics.json").read_text(encoding="utf-8"))["exclusion_signals"]
        base = {"primary": "人生与个人成长",
                "scores": {"audience_relevance": 4.8, "video_expression": 4.3}}
        harmless = dict(base, title="Practices that help people move toward happier lives")
        political = dict(base, title="The human cost of war")
        self.assertTrue(mod.is_video_candidate(harmless, signals))
        self.assertFalse(mod.is_video_candidate(political, signals))

    def test_video_shortlist_allows_two_items_per_source(self):
        import importlib.util
        spec = importlib.util.spec_from_file_location("collector", ROOT / "scripts" / "collect.py")
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        items = [
            {"link": "a", "source": "Greater Good"},
            {"link": "b", "source": "Greater Good"},
            {"link": "c", "source": "Greater Good"},
            {"link": "d", "source": "Psyche"},
        ]
        selected = mod.select_diverse(items, 3, "video", per_source=2)
        self.assertEqual(len(selected), 3)
        self.assertEqual(sum(x["source"] == "Greater Good" for x in selected), 2)
        self.assertEqual(sum(x["source"] == "Psyche" for x in selected), 1)

    def test_video_digest_is_low_burden(self):
        import importlib.util
        spec = importlib.util.spec_from_file_location("collector", ROOT / "scripts" / "collect.py")
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        rendered = mod.render_md("2026-12-30", [], [], [], {
            "total": 14, "ok": 14, "hits": 10, "body_attempted": 8,
            "detail": [{"name": "Aeon", "status": "ok", "fetched": 4}]
        })
        self.assertIn("视频号选题情报", rendered)
        self.assertIn("不要求逐篇阅读", rendered)
        self.assertIn("无需为了日报读完其他文章", rendered)
        self.assertNotIn("## 一、值得阅读", rendered)

    def test_video_candidate_thresholds_allow_relevant_personal_topics(self):
        import importlib.util
        spec = importlib.util.spec_from_file_location("collector", ROOT / "scripts" / "collect.py")
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        signals = json.loads((ROOT / "topics.json").read_text(encoding="utf-8"))["exclusion_signals"]
        candidate = {"title": "A midlife career change", "primary": "人生与个人成长",
                     "scores": {"audience_relevance": 4.2, "video_expression": 3.2}}
        self.assertTrue(mod.is_video_candidate(candidate, signals))

    def test_regressions(self):
        import importlib.util
        spec = importlib.util.spec_from_file_location("collector", ROOT / "scripts" / "collect.py")
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        topics = json.loads((ROOT / "topics.json").read_text(encoding="utf-8"))["topics"]
        austen = {"title":"The Secret to a Good Jane Austen Adaptation",
                  "summary":"A discussion of literary adaptation, novels and young women.",
                  "content":"A cultural essay about Jane Austen adaptations and the economic and marital constraints faced by women in her novels."}
        self.assertEqual(mod.classify_article(austen, topics)["primary"], "文化、阅读与思想评论")
        hyena = {"title":"The social life of spotted hyenas",
                 "summary":"Researchers examine cooperation and hierarchy in a hyena clan.",
                 "content":"Spotted hyenas form complex social groups."}
        self.assertIsNone(mod.classify_article(hyena, topics)["primary"])
        self.assertTrue(mod.is_metadata_title("Acknowledgements"))
        self.assertTrue(mod.is_metadata_title("Survey methodology"))
        activist = {"title":"Lessons in Realistic Optimism From Young Activists",
                    "summary":"Young activists discuss democracy and social justice."}
        newsletter = {"title":"What are Americans' favorite foreign cuisines?",
                      "summary":"Global Attitudes & Trends A digest of the Center's latest findings from its worldwide public opinion surveys and demographic research · Subscribe"}
        self.assertIsNone(mod.classify_article(activist, topics)["primary"])
        self.assertIsNone(mod.classify_article(newsletter, topics)["primary"])

    def test_article_parser_prefers_main_article_body(self):
        import importlib.util
        spec = importlib.util.spec_from_file_location("collector", ROOT / "scripts" / "collect.py")
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        html = """<html><body><p>Navigation recommendation paragraph that should not be selected because it is outside the article container.</p>
        <main><article><h1>Article heading that is long enough to be retained by the parser.</h1>
        <p>This is the actual article body paragraph. It contains enough words to pass the minimum paragraph length threshold.</p>
        </article></main><aside><p>Related content paragraph that should not be included in the extracted body.</p></aside></body></html>"""
        parser = mod.ArticleParser()
        parser.feed(html)
        self.assertTrue(parser.container_paragraphs)
        self.assertTrue(all("actual article body" in x or "Article heading" in x for x in parser.container_paragraphs))
        self.assertFalse(any("Navigation recommendation" in x or "Related content" in x for x in parser.container_paragraphs))

if __name__ == "__main__":
    unittest.main()
