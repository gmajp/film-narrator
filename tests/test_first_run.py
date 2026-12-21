import json
import shutil
from pathlib import Path

from film_narrator.synthesis.scripts import profile


def test_empty_workspace(tmp_path, monkeypatch):
    monkeypatch.delenv("VZB_PROJECT", raising=False)
    monkeypatch.setattr(profile, "ROOT", tmp_path)
    monkeypatch.setattr(profile, "BASE", tmp_path / "视频合成")
    rel = Path("src/film_narrator/synthesis/config/影片.json")
    template = tmp_path / rel
    template.parent.mkdir(parents=True)
    shutil.copyfile(Path(__file__).resolve().parents[1] / rel, template)
    before = template.read_bytes()
    assert profile.load()["src_video"] == ""
    assert profile.active_profile_path() == tmp_path / "projects/default.json"
    profile.ensure_dirs()
    assert profile.out_dir().is_dir()
    assert template.read_bytes() == before
    legacy = profile.BASE / "config/影片.json"
    legacy.parent.mkdir(parents=True)
    legacy.write_text(json.dumps({"name": "existing"}), encoding="utf-8")
    assert profile.load()["name"] == "existing"
