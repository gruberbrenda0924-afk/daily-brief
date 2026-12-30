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
