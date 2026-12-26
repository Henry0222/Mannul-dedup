"""Exercise existing workspace startup using copies, including view overlays."""
from __future__ import annotations

import copy
import hashlib
import json
import os
import shutil
import time
import traceback
from pathlib import Path


def _hash_tree(path: Path) -> dict[str, str]:
    return {str(file.relative_to(path)): hashlib.sha256(file.read_bytes()).hexdigest()
            for file in sorted(path.rglob("*")) if file.is_file()}


def run_existing_workspace_startup_check(output_dir: str | Path, app_sources: list[str]) -> dict:
    # The caller also isolates TEMP/TMP and MPLCONFIGDIR before importing main.
    from .gui import WosFilterApp, create_root
    from .project_workspace import WorkspaceStore

    output = Path(output_dir).resolve()
    output.mkdir(parents=True, exist_ok=True)
    if any(output.iterdir()):
        raise FileExistsError("启动验证目录必须为空，拒绝覆盖已有结果。")
    checks = []
    callback_errors: list[str] = []
    root = None

    def event_pump(milliseconds: int = 1100) -> None:
        deadline = time.monotonic() + milliseconds / 1000
        while time.monotonic() < deadline:
            root.update()
            time.sleep(0.02)
        if callback_errors:
            raise AssertionError("Tk callback failed:\n" + "\n".join(callback_errors))

    def close_root() -> None:
        nonlocal root
        if root is not None:
            for timer in root.tk.call("after", "info"):
                root.after_cancel(timer)
            root.destroy()
            root = None

    def open_app():
        nonlocal root
        root = create_root()
        root.report_callback_exception = lambda typ, value, tb: callback_errors.append(
            "".join(traceback.format_exception(typ, value, tb)))
        root.withdraw()
        app = WosFilterApp(root)
        event_pump()
        return app

    try:
        for index, app_source in enumerate(app_sources):
            source = Path(app_source).resolve() / "data"
            assert (source / "projects/index.json").is_file(), source
            assert not output.is_relative_to(source) and not source.is_relative_to(output)
            before = _hash_tree(source)
            clone = output / f"app_{index}"
            shutil.copytree(source, clone / "data", copy_function=shutil.copy2)
            assert _hash_tree(clone / "data") == before
            original_index = json.loads((source / "projects/index.json").read_text(encoding="utf-8-sig"))
            for project_id in original_index["project_ids"]:
                original_project = source / "projects" / project_id / "project.json"
                original_view = original_project.with_name("view.json")
                if original_view.exists():
                    copied_project = clone / "data/projects" / project_id / "project.json"
                    copied_view = copied_project.with_name("view.json")
                    assert (original_view.stat().st_mtime_ns >= original_project.stat().st_mtime_ns) == (
                        copied_view.stat().st_mtime_ns >= copied_project.stat().st_mtime_ns)
            os.environ["MANNUL_GUI_SELFTEST_DIR"] = str(clone)
            os.environ["MANNUL_WORKSPACE_ROOT"] = str(clone / "data/projects")
            app = open_app()
            assert app.project_data["id"] == original_index["last_project_id"]
            assert set(app.project_ids) == set(original_index["project_ids"])
            project_checks = []
            for project_id in original_index["project_ids"]:
                position = app.project_ids.index(project_id)
                app.project_list.selection_clear(0, "end")
                app.project_list.selection_set(position)
                app._on_project_selected()
                event_pump()
                expected = json.loads((source / "projects" / project_id / "project.json").read_text(encoding="utf-8-sig"))
                assert app.project_data["id"] == project_id
                assert len(app.raw_records) == len(expected["records"])
                # Activate each tab using the actual notebook event path. No AI,
                # exports or external VOS launch is invoked.
                for tab in range(4):
                    app.tabs.select(tab)
                    event_pump()
                project_checks.append({"id": project_id, "name": app.project_data["name"],
                    "records": len(app.raw_records), "all_four_tabs": True,
                    "legacy_rule_format_changes": copy.deepcopy(getattr(app, "_saved_vocabulary_changes", []))})
                print(json.dumps({"workspace": index, "loaded": app.project_data["name"]}), flush=True)

            # Exercise optional container variants on an existing real project.
            cases = [None, {"databases": None}, {"databases": []}, {"databases": "wos"},
                     {"databases": [{}]}, {"databases": ["wos"], "excluded_labels": None}]
            loaded = copy.deepcopy(app.project_data)
            for settings in cases:
                candidate = copy.deepcopy(loaded)
                candidate["vos_settings"] = settings
                app._load_project(candidate["id"], loaded=candidate)
                app.vos_panel._sync_database_choices(app.parsed.records if app.parsed else [])
                root.update()
                selected = {kind for kind, variable in app.vos_panel.database_vars.items() if variable.get()}
                available = set(app.vos_panel.database_vars)
                if isinstance(settings, dict) and settings.get("databases") == []:
                    assert selected == set()
                elif settings is None or settings.get("databases") is None or not isinstance(settings.get("databases"), list) or settings.get("databases") == [{}]:
                    assert selected == available
                assert not callback_errors

            # A persisted null selection is a legitimate state, and must survive
            # closing and construction of a fresh app instance.
            selected_id = app.project_data["id"]
            reopen_project = app.workspace_store.load(selected_id)
            reopen_project["vos_settings"] = {"databases": None}
            app.workspace_store.save_view(reopen_project)
            close_root()
            app = open_app()
            assert app.project_data["id"] == selected_id
            assert app.vos_panel._saved_databases is None
            close_root()
            assert _hash_tree(source) == before, "Original workspace was changed"
            checks.append({"source": str(source), "startup_project": original_index["last_project_id"],
                           "projects": project_checks, "null_restart": True,
                           "optional_container_variants": len(cases), "source_files_unchanged": len(before)})
        result = {"workspaces": checks, "Tk_callback_errors": callback_errors,
                  "original_data_unchanged": True}
        with (output / "STARTUP_SELFTEST_OK.json").open("x", encoding="utf-8") as stream:
            json.dump(result, stream, ensure_ascii=False, indent=2)
        return result
    finally:
        close_root()
