"""The resumable job model is usable without importing the Flask server."""

from plotter.jobs import PlotJobStore


def _store(tmp_path, *, thread_alive=False):
    return PlotJobStore(
        path=lambda: tmp_path / "resume-job.json",
        split_svg_pens=lambda _svg: [
            {"name": "Black", "colour": "#000000", "shapes": 2},
            {"name": "Blue", "colour": "#0000ff", "shapes": 1},
        ],
        thread_alive=lambda: thread_alive,
    )


def test_create_freezes_plot_inputs_and_pen_order(tmp_path):
    store = _store(tmp_path)

    created = store.create(
        b"<svg/>",
        {"copies": 2, "speed_pendown": 1200},
        {"x": 4.5, "y": 7},
    )
    loaded = store.load()

    assert loaded["id"] == created["id"]
    assert store.svg_bytes(loaded) == b"<svg/>"
    assert loaded["settings"]["speed_pendown"] == 1200
    assert loaded["placement"] == {"x": 4.5, "y": 7.0}
    assert [pen["name"] for pen in loaded["pens"]] == ["Black", "Blue"]


def test_public_state_marks_orphaned_running_job_crashed(tmp_path):
    store = _store(tmp_path, thread_alive=False)
    job = store.create(b"<svg/>", {"copies": 1}, {"x": 0, "y": 0})
    store.checkpoint(
        job,
        status="running",
        total_shapes=4,
        total_segments=20,
        completed_shapes=1,
        completed_segments=5,
    )

    public = store.public(store.load())

    assert public["status"] == "crashed"
    assert public["resumable"]
    assert public["shapes_remaining"] == 3
    assert public["segments_remaining"] == 15
    assert public["progress_fraction"] == 0.25
    assert store.load()["status"] == "crashed"


def test_corrupt_job_file_is_treated_as_absent(tmp_path):
    store = _store(tmp_path)
    (tmp_path / "resume-job.json").write_text("{not-json", encoding="utf-8")

    assert store.load() is None
