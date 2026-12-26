from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from wos_filter.models import WosRecord
from wos_filter.project_loading import prepare_project
from wos_filter.project_workspace import WorkspaceStore, record_to_json
from wos_filter.shared_vocabulary import SharedVocabularyStore


class ProjectLoadingTests(unittest.TestCase):
    def test_cache_restores_the_bibliography_and_invalidates_when_rules_change(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            store = WorkspaceStore(root / "projects")
            shared = SharedVocabularyStore(root / "vocabulary.json")
            project_id = store.last_project_id()
            project = store.load(project_id)
            project.update(citation_backfill_version=1, historical_merge_pairs={}, records=[
                record_to_json(WosRecord(
                    {"TI": [f"Article {i}"], "PY": ["2024"], "DE": ["Mouth guard; mouth-guard"]},
                    f"PT J\nTI Article {i}\nPY 2024\nDE Mouth guard; mouth-guard\nER", "fixture.txt", i))
                for i in range(501)
            ])
            store.save(project)
            before = store._project_path(project_id).read_bytes()
            cold = prepare_project(store, shared, project_id)
            with patch("wos_filter.project_loading.normalize_records", side_effect=AssertionError("expected cache hit")):
                warm = prepare_project(store, shared, project_id)
            self.assertEqual(cold.raw, warm.raw)
            self.assertEqual(cold.normalized, warm.normalized)
            self.assertEqual(cold.retained, warm.retained)
            self.assertEqual(cold.report, warm.report)
            self.assertEqual(store._project_path(project_id).read_bytes(), before)

            view = {**project, "auto_keyword": False}
            store.save_view(view)
            restored = prepare_project(store, shared, project_id)
            self.assertNotEqual(restored.normalized[0].text("DE"), cold.normalized[0].text("DE"))
            self.assertEqual(restored.normalized[0].text("DE"), project["records"][0]["fields"]["DE"][0])

            cache = store.root / project_id / "bibliography-1x.zlib"
            cache.write_bytes(b"corrupted cache")
            self.assertEqual(prepare_project(store, shared, project_id).normalized, restored.normalized)
