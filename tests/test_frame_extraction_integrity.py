"""切帧采样与输出隔离。"""
from pathlib import Path

import pytest

from workers import frame_extract_worker as frames


@pytest.mark.parametrize("vectors, k", [
    ([[1]] * 5, 3), ([[0], [1], [1], [0]], 3), ([], 2), ([[1]], 0), ([[1]], -1),
])
def test_unique_indices(vectors, k):
    selected = frames.fps_select(vectors, k)
    assert len(selected) == min(len(vectors), max(0, k))
    assert selected == sorted(set(selected))


def test_same_stem_preserves_both_results(tmp_path, monkeypatch):
    def extract(ffmpeg, ffprobe, video, directory, n, **kwargs):
        (Path(directory) / "img_001.jpg").write_text(video)
        return ["img_001.jpg"]

    monkeypatch.setattr(frames, "_find_tool", lambda name: name)
    monkeypatch.setattr(frames, "uniform_extract", extract)
    monkeypatch.setattr(frames, "_decode_sequence", lambda *a: ((name, None) for name in a[2]))
    monkeypatch.setattr(frames, "analyze_frame", lambda _: (True, [0]))
    videos = ["one/x.mp4", "two/x.avi"]
    worker = frames.FrameExtractWorker(videos, str(tmp_path), keep=1)
    outputs = []
    worker.video_done.connect(lambda name, folder, kept: outputs.append(Path(folder)))
    worker.run()
    assert len(set(outputs)) == 2
    assert [(d / "train_0001.jpg").read_text() for d in outputs] == videos
    assert set(tmp_path.iterdir()) == set(outputs)


def test_copy_failure_preserves_prior_directory(tmp_path, monkeypatch):
    previous = tmp_path / "x"
    previous.mkdir()
    picture = previous / "train_0001.jpg"
    picture.write_bytes(b"old")
    monkeypatch.setattr(frames, "_find_tool", lambda name: name)
    monkeypatch.setattr(frames, "uniform_extract", lambda *a, **kw: ["missing.jpg"])
    monkeypatch.setattr(frames, "_decode_sequence", lambda *a: ((name, None) for name in a[2]))
    monkeypatch.setattr(frames, "analyze_frame", lambda _: (True, [0]))
    worker = frames.FrameExtractWorker(["x.mp4"], str(tmp_path), keep=1)
    errors = []
    worker.error.connect(errors.append)
    worker.run()
    assert errors and picture.read_bytes() == b"old"
    assert list(tmp_path.iterdir()) == [previous]
