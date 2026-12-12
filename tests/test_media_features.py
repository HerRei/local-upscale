import os

from localsr.core import media_features


def test_a_refused_replace_leaves_no_temporary_file(monkeypatch):
    """Windows refuses os.replace while another thread replaces the same file: the answer is
    still given, and the temporary file does not stay behind."""
    monkeypatch.setattr(media_features, "_media_runtime_key", lambda: "build")
    monkeypatch.setattr(media_features, "_ask_media_runtime", lambda: True)

    def refused(source, target):
        raise PermissionError(5, "Access is denied", os.fspath(target))

    monkeypatch.setattr(os, "replace", refused)
    assert media_features.inverse_telecine_available() is True
    folder = media_features.probe_cache_path().parent
    assert [path.name for path in folder.iterdir()] == []
