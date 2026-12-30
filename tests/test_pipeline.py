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

    def test_feeds_have_pool(self):
        feeds = json.loads((ROOT / "feeds.json").read_text(encoding="utf-8"))
        self.assertTrue(feeds)
        self.assertTrue(all(x.get("pool") in {"daily", "watch"} for x in feeds))

    def test_28_editorial_regression_fixtures(self):
        import importlib.util
        spec = importlib.util.spec_from_file_location("collector", ROOT / "scripts" / "collect.py")
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        topics = json.loads((ROOT / "topics.json").read_text(encoding="utf-8"))["topics"]
        fixtures = json.loads((ROOT / "fixtures" / "daily-brief-fixture.json").read_text(encoding="utf-8"))["fixtures"]
        self.assertEqual(len(fixtures), 28)
        mismatches = []
        for item in fixtures:
            result = mod.classify_article(item, topics)
            if result["primary"] != item["expected_primary"]:
                mismatches.append((item["id"], item["expected_primary"], result["primary"]))
        self.assertEqual(mismatches, [])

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

if __name__ == "__main__":
    unittest.main()
