"""The demo video is code (docs/demo-video.md): what it shows, when, and on what data.

Pure tests: the synthetic corpus (scripts/demo_corpus.py) without a database, the
renderer's camera and timeline (scripts/demo_render.py) without a browser or an encoder,
and the storyboard (frontend/demo/storyboard.json) against the tour that films it."""
import importlib.util
import json
import os
import random
import re
import sys
import wave

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _load(name: str):
    spec = importlib.util.spec_from_file_location(name, os.path.join(ROOT, "scripts", f"{name}.py"))
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod             # a dataclass looks its module up while it is defined
    spec.loader.exec_module(mod)
    return mod


corpus = _load("demo_corpus")
render = _load("demo_render")
video = _load("demo_video")
Rect = render.Rect


# ─────────────────────────────────────────────────────────────────────────────
# The corpus: fiction, and it says so; coherent, so the screens mean something
# ─────────────────────────────────────────────────────────────────────────────
@pytest.fixture(scope="module")
def records():
    return corpus.build_corpus()


def test_the_corpus_is_the_same_on_every_run(records):
    again = corpus.build_corpus()
    assert [(r.title, r.score, r.year, r.source) for r in records] == \
           [(r.title, r.score, r.year, r.source) for r in again]
    other = corpus.build_corpus(seed=corpus.DEFAULT_SEED + 1)
    assert [r.title for r in other] != [r.title for r in records]


def test_the_corpus_has_its_size_its_themes_and_unique_titles(records):
    assert len(records) == corpus.DEFAULT_ARTICLES
    assert len({r.title.lower() for r in records}) == len(records)
    assert {r.theme for r in records} == {name for name, *_ in corpus.THEMES}
    assert all(r.external_id.startswith(corpus.EXTERNAL_PREFIX) for r in records)


def test_the_default_threshold_keeps_the_topic_and_drops_the_rest(records):
    above = [r for r in records if r.score >= 0.45]
    assert 0.4 <= len(above) / len(records) <= 0.75
    assert not [r for r in above if r.theme == "off_topic"]
    on_topic = [r for r in records if r.theme == "wastewater"]
    assert sum(r.score >= 0.45 for r in on_topic) / len(on_topic) > 0.9


def test_no_record_contradicts_its_own_dates(records):
    """A study period ends before publication, SARS-CoV-2 exists only from 2020, a season
    is over before the paper about it is published."""
    for r in records:
        text = f"{r.title} {r.abstract}"
        for y1, y2 in re.findall(r"between (\d{4}) and (\d{4})", r.abstract):
            assert int(y1) <= int(y2) < r.year, (r.title, r.year)
        for _y1, y2 in re.findall(r"\b(\d{4})-(\d{4})\b", r.title):
            assert int(y2) < r.year, (r.title, r.year)
        for start in re.findall(r"\b(\d{4})/\d{2}\b", text):
            if "Recommendations" not in r.title:            # a guideline is for the coming season
                assert int(start) + 1 < r.year, (r.title, r.year)
        if "SARS-CoV-2" in text or "COVID-19" in text:
            assert r.year >= 2021, (r.title, r.year)


def test_every_design_reads_as_a_design_of_the_app(records):
    from api.study_design import classify
    for r in records:
        if r.design != "Not stated":
            assert classify(r.design) != "not_stated", r.design


def test_the_pico_is_what_the_app_keeps(records):
    from api.pico_map import FINDING_DIRECTIONS, normalise_pico
    for r in records:
        kept = normalise_pico(r.pico, source="abstract")
        assert all(kept[k] for k in ("P", "I", "O")), r.title
        assert kept["finding_direction"] in FINDING_DIRECTIONS
        assert bool(kept["key_finding"]) == (kept["finding_direction"] != "none"), r.title
        assert 0.5 <= kept["pico_confidence"] <= 1


def test_the_concepts_are_typed_like_the_concept_pass_writes_them(records):
    allowed = {"pathogen", "vector", "host", "population", "exposure", "intervention", "outcome", "method"}
    for r in records:
        cj = corpus.concepts_json(r)
        assert cj["concepts"] and len(cj["concepts"]) <= 8
        for c in cj["concepts"]:
            if c["t"] == "place":
                assert re.fullmatch(r"[A-Z]{2}", c["en"])
            else:
                assert c["t"] in allowed and c["en"] and c["fr"], c
        # Keywords become Topic nodes: one repeating a concept would link it to itself.
        labels = {c["en"].lower() for c in cj["concepts"]}
        assert not labels & {k.strip().lower() for k in r.keywords.split(";")}, r.title


def test_no_generated_text_carries_an_em_dash(records):
    em = chr(0x2014)
    for r in records:
        blob = json.dumps([r.title, r.abstract, r.pico, r.concepts, r.keywords, r.design], ensure_ascii=False)
        assert em not in blob, r.title


def test_identification_counts_each_record_once_per_source_that_returned_it(records):
    by_source = corpus.records_by_source(records)
    assert sum(by_source.values()) == sum(len(r.found_in) for r in records) >= len(records)
    assert set(by_source) <= {s for s, *_ in corpus.SOURCES}


def test_a_full_text_is_laid_out_in_sections_only_when_there_is_one(records):
    with_text = [r for r in records if r.has_fulltext]
    assert 0.3 < len(with_text) / len(records) < 0.9
    for r in records:
        sections = corpus.fulltext_sections(r)
        if not r.has_fulltext:
            assert sections == []
            continue
        assert [label for label, _ in sections][:2] == ["Introduction", "Methods"]
        assert all(body and "Methods:" not in body for _, body in sections)


# ─────────────────────────────────────────────────────────────────────────────
# The camera: 16:9, inside the screenshot, the box above the caption
# ─────────────────────────────────────────────────────────────────────────────
def _close(a, b, tol=1e-6):
    return abs(a - b) <= tol


def test_without_a_box_the_camera_shows_the_top_of_the_page():
    assert render.camera((1440, 810), None) == (Rect(0, 0, 1440, 810), None)
    cam, end = render.camera((1440, 3000), None, band=0.25)
    assert cam == Rect(0, 0, 1440, 810) and end is None
    assert render.camera((1920, 1080), None)[0] == Rect(0, 0, 1920, 1080)


def test_a_small_box_is_framed_close_but_not_closer_than_the_limit():
    cam, end = render.camera((1440, 810), Rect(670, 380, 100, 50), band=0.25)
    assert end is None
    assert _close(cam.w, render.MIN_CAMERA_W) and _close(cam.w / cam.h, render.ASPECT)
    assert cam.x <= 670 and cam.x + cam.w >= 770


def test_the_camera_keeps_16_9_stays_in_the_image_and_keeps_the_box_above_the_caption():
    rnd = random.Random(7)
    for _ in range(500):
        w, h = 1440.0, rnd.choice([810.0, 1200.0, 2400.0, 3000.0])
        bw, bh = rnd.uniform(40, w - 20), rnd.uniform(20, min(h, 700))
        box = Rect(rnd.uniform(0, w - bw), rnd.uniform(0, h - bh), bw, bh)
        band = rnd.choice([0.0, 0.19, 0.25])
        cam, end = render.camera((w, h), box, band)
        for c in filter(None, (cam, end)):
            assert _close(c.w / c.h, render.ASPECT, 1e-6)
            assert c.x >= -1e-6 and c.y >= -1e-6 and c.x + c.w <= w + 1e-6 and c.y + c.h <= h + 1e-6
            assert c.w >= min(render.MIN_CAMERA_W, w) - 1e-6
        if end is None and cam.w >= box.w:
            # The whole box is in the part of the frame the caption leaves free.
            assert box.x >= cam.x - 1e-6 and box.x + box.w <= cam.x + cam.w + 1e-6
            free_bottom = cam.y + cam.h * (1 - band)
            assert box.y >= cam.y - 1e-6
            assert box.y + box.h <= free_bottom + 1e-6 or _close(cam.y + cam.h, h, 1e-6)


def test_a_box_too_tall_for_the_frame_is_shown_by_panning_down_it():
    box = Rect(40, 200, 1360, 1500)
    start, end = render.camera((1440, 2400), box, band=0.25)
    assert end is not None and end.y > start.y and end.x == start.x
    assert start.y <= box.y                                   # starts at the top of the box
    assert end.y + end.h * 0.75 >= box.y + box.h - 1e-6       # ends showing its bottom


def test_a_camera_overshooting_the_screenshot_by_a_fraction_is_moved_back_inside():
    assert render._inside((10, 2700, 2890, 4320), (2880, 4300)) == (0.0, 2680.0, 2880.0, 4300.0)
    assert render._inside((-5, -3, 100, 50), (200, 200)) == (0.0, 0.0, 105.0, 53.0)


# ─────────────────────────────────────────────────────────────────────────────
# The timeline
# ─────────────────────────────────────────────────────────────────────────────
def _scene(sid, beats, kind="screen", voice=0.0, caption=True):
    s = render.Scene(id=sid, kind=kind, narration=f"Narration of {sid}.", overlay=None, band=0.25,
                     beats=beats, caption={"step": "1", "title": sid.title(), "body": f"Body of {sid}."} if caption else None)
    s.voice = voice
    return s


def _beat(image="a.png", focus=None, spot=False, hold=2.0, cut=False, size=(1440, 810)):
    return render.Beat(image=image, size=size, focus=focus, spot=spot, hold=hold, cut=cut)


def test_scenes_dip_through_the_background_beats_move_typing_cuts():
    scenes = [
        _scene("intro", [_beat("card.png", size=(1920, 1080), hold=3.0)], kind="card", caption=False),
        _scene("ask", [_beat("t1.png", Rect(300, 200, 900, 300), hold=0.12, cut=True),
                       _beat("t2.png", Rect(300, 200, 900, 300), hold=0.12, cut=True),
                       _beat("t3.png", Rect(300, 200, 900, 300), spot=True, hold=3.0, cut=True)]),
        _scene("corpus", [_beat("c.png", Rect(40, 100, 1300, 160), spot=True, hold=2.0),
                          _beat("c.png", Rect(40, 500, 1300, 200), spot=True, hold=2.5)]),
    ]
    tl = render.plan(scenes)
    kinds = [s.kind for s in tl.segments]
    assert kinds[0] == "hold"                                  # the video opens on its first frame
    assert kinds.count("dip") == 2                             # one per scene change
    assert "move" in kinds and "fade" not in kinds             # same screenshot: the camera moves
    # Typing: cuts from frame to frame, then the spotlight fades in on the last one.
    assert kinds[kinds.index("dip") + 1:kinds.index("dip") + 5] == ["hold", "hold", "spot", "hold"]
    expected = 3.0 + render.FADE_SCENE + 0.12 * 2 + 3.0 + render.FADE_SCENE + 2.0 + render.MOVE + 2.5
    assert abs(tl.seconds - expected) < 1e-9
    starts = [start for _, start, _ in tl.scenes]
    ends = [end for _, _, end in tl.scenes]
    assert starts[0] == 0 and starts[1:] == ends[:-1] and abs(ends[-1] - tl.seconds) < 1e-9


def test_a_narrated_scene_lasts_as_long_as_its_voice():
    short = [_scene("a", [_beat(hold=2.0)]), _scene("b", [_beat("b.png", hold=2.0)], voice=6.0)]
    tl = render.plan(short)
    (_, a0, a1), (_, b0, b1) = tl.scenes
    assert abs((a1 - a0) - 2.0) < 1e-9
    assert b1 - b0 >= render.NARRATION_DELAY + 6.0 + render.NARRATION_TAIL - 1e-9
    quiet = render.plan([_scene("a", [_beat(hold=2.0)]), _scene("b", [_beat("b.png", hold=9.0)], voice=1.0)])
    assert abs(quiet.scenes[1][2] - quiet.scenes[1][1] - (render.FADE_SCENE + 9.0)) < 1e-9


def test_the_subtitles_follow_the_scenes():
    scenes = [_scene("intro", [_beat(hold=3.0)], kind="card", caption=False),
              _scene("ask", [_beat("b.png", hold=4.0)])]
    tl = render.plan(scenes)
    text = render.vtt(scenes, tl)
    assert text.startswith("WEBVTT\n")
    times = re.findall(r"(\d\d:\d\d:\d\d\.\d{3}) --> (\d\d:\d\d:\d\d\.\d{3})", text)
    second_end = 3.0 + render.FADE_SCENE + 4.0
    assert times == [("00:00:00.000", "00:00:03.000"), ("00:00:03.000", f"00:00:0{second_end:.3f}")]
    assert "Narration of intro." in text and "Ask\nBody of ask." in text


def test_frames_are_exactly_the_timeline_long(tmp_path):
    Image = pytest.importorskip("PIL.Image")
    os.makedirs(tmp_path / "frames")
    Image.new("RGB", (2880, 1620), (20, 60, 40)).save(tmp_path / "frames" / "a.png")
    Image.new("RGB", (1920, 1080), (11, 20, 17)).save(tmp_path / "frames" / "card.png")
    scenes = [_scene("intro", [_beat("frames/card.png", size=(1920, 1080), hold=0.3)], kind="card"),
              _scene("a", [_beat("frames/a.png", Rect(100, 100, 400, 200), spot=True, hold=0.5),
                           _beat("frames/a.png", Rect(600, 300, 400, 200), spot=True, hold=0.4)])]
    tl = render.plan(scenes)
    n = 0
    for data in render.frames(tl, render.Composer(str(tmp_path))):
        assert len(data) == render.OUT_W * render.OUT_H * 3
        n += 1
    assert n == round(tl.seconds * render.FPS)


def test_the_narration_track_places_each_clip_at_its_scene(tmp_path):
    rate = render.TTS_RATE
    clips = {}
    for sid in ("a", "b"):
        path = tmp_path / f"{sid}.pcm"
        path.write_bytes(b"\x10\x27" * int(rate * 0.5))       # half a second of a constant sample
        clips[sid] = str(path)
    tl = render.plan([_scene("a", [_beat(hold=2.0)]), _scene("b", [_beat("b.png", hold=2.0)])])
    out = tmp_path / "n.wav"
    render.narration_track(clips, tl, str(out))
    with wave.open(str(out)) as w:
        assert w.getframerate() == rate and w.getnchannels() == 1
        assert abs(w.getnframes() / rate - tl.seconds) < 0.01
        pcm = w.readframes(w.getnframes())
    for _, start, _ in tl.scenes:
        at = int((start + render.NARRATION_DELAY) * rate) * 2
        assert pcm[at:at + 2] == b"\x10\x27"
        assert pcm[at - 2:at] == b"\x00\x00"


# ─────────────────────────────────────────────────────────────────────────────
# The storyboard: the same scenes in both languages, each one filmed by the tour
# ─────────────────────────────────────────────────────────────────────────────
STORYBOARD = os.path.join(ROOT, "frontend", "demo", "storyboard.json")
TOUR = os.path.join(ROOT, "frontend", "demo", "tour.spec.ts")
WORKFLOW = os.path.join(ROOT, ".github", "workflows", "demo-video.yml")
#: A body longer than this takes a third line on the caption card and hides the screen.
MAX_BODY = 230
#: A narration longer than this keeps one screen up for more than about fifteen seconds.
MAX_NARRATION = 240


@pytest.fixture(scope="module")
def board():
    with open(STORYBOARD, encoding="utf-8") as f:
        return json.load(f)


@pytest.fixture(scope="module")
def tour():
    with open(TOUR, encoding="utf-8") as f:
        return f.read()


def test_both_languages_caption_every_scene_the_tour_films(board, tour):
    filmed = set(re.findall(r"^  async (\w+)\(\{[\w ,]+\}\)", tour, re.M))
    assert filmed, "no scene found in the tour"
    assert set(board["en"]["scenes"]) == set(board["fr"]["scenes"]) == filmed
    assert set(board["order"]) <= filmed and len(board["order"]) == len(set(board["order"]))


def test_every_caption_fits_its_card(board):
    for lang in ("en", "fr"):
        words = board[lang]
        assert words["question"] and words["demoBadge"] and words["demoNote"]
        for card in (words["intro"], words["outro"]):
            assert card["title"] and card["subtitle"] and card["narration"]
        for sid, c in words["scenes"].items():
            assert c["step"].isdigit() and c["title"] and c["body"], (lang, sid)
            assert len(c["title"]) <= 40 and len(c["body"]) <= MAX_BODY, (lang, sid)
            assert c["body"].endswith("."), (lang, sid)          # read aloud as a sentence
            # The narration says the scene for the ear, at the pace of the screen.
            assert c["narration"].endswith(".") and len(c["narration"]) <= MAX_NARRATION, (lang, sid)


def test_both_languages_name_the_same_figures_and_only_known_ones(board, tour):
    """A caption's {figures} are read from the scenario when the tour starts: the same
    ones in both languages, on screen and in the voice, and only those the tour reads."""
    known = set(re.findall(r'"(\w+)"', re.search(r"const FACT_NAMES = \[([^\]]*)\]", tour).group(1)))
    assert {"records", "sources", "relevant", "extracted", "values"} <= known

    def figures(lang: str, sid: str, field: str) -> set[str]:
        return set(re.findall(r"\{(\w+)\}", board[lang]["scenes"][sid][field]))

    for sid in board["en"]["scenes"]:
        for field in ("body", "narration"):
            en, fr = figures("en", sid, field), figures("fr", sid, field)
            assert en == fr and en <= known, (sid, field, en, fr)
        assert figures("en", sid, "body") == figures("en", sid, "narration"), sid


def test_the_tour_shows_what_literev_extracts_generates_and_exports(board):
    """The long tour: what is extracted from each article, what the AI generates over the
    whole corpus, and every export, ending on everything a review can take away."""
    order = board["order"]
    for sid in ("corpus", "sources", "article", "prisma", "prismaSources", "strategy", "evidence",
                "epiParams", "brief", "claims", "pico", "extraction", "coverage", "sheets", "quotes",
                "downloads", "geography", "pooled", "assistant", "assistantAnswer", "clusters",
                "concepts", "variables", "alerts", "takeaway"):
        assert sid in order, sid
    assert order[-1] == "takeaway"
    en, fr = board["en"]["takeawayCard"], board["fr"]["takeawayCard"]
    assert [len(g["items"]) for g in en["groups"]] == [len(g["items"]) for g in fr["groups"]]
    assert all(g["title"] and all(g["items"]) for card in (en, fr) for g in card["groups"])
    # The title card says what is filmed: a real scenario, and the AI's text as a draft.
    for lang in ("en", "fr"):
        assert len(board[lang]["intro"]["lines"]) == 2, lang


def test_on_a_deployment_the_tour_only_reads(tour):
    """Filming the live site must never change it: a read-only key in the browser and never
    the admin one, a guard that aborts every request to the API that is not a read, and the
    questions typed, not sent."""
    assert 'const API_KEY = REMOTE ? process.env.DEMO_READ_ONLY_KEY ?? "" : process.env.DEMO_API_KEY' in tour
    assert tour.count("process.env.DEMO_READ_ONLY_KEY") == 1, "read in one place only"
    assert 'if (method !== "GET" && method !== "HEAD") return block("not a read")' in tour
    assert "await installReadOnlyGuard(page, CACHES)" in tour
    # The GETs that compute on a cold cache are aborted or read from the stored copy.
    for where in ("recommended-actions|knowledge-graph", "seir\\/projection", "variables|model\\/spec"):
        assert where in tour, where
    # The assistant's question is typed, then cleared: asking stores an answer and its cost.
    assistant = tour[tour.index("  async assistant({ page, rec })"):tour.index("  async assistantAnswer(")]
    assert 'await input.fill("")' in assistant and "press(\"Enter\")" not in assistant
    with open(os.path.join(ROOT, "scripts", "demo_video.py"), encoding="utf-8") as f:
        script = f.read()
    assert 'film_and_render(None, "")' in script
    # The key is checked before anything is filmed, and reaches the tour on a deployment only.
    remote = script[script.index("        if remote:\n            check_read_only_key"):]
    assert remote.index("check_read_only_key(") < remote.index("film_and_render(")
    assert 'env.pop("DEMO_READ_ONLY_KEY", None)' in script


def test_the_refusal_the_script_expects_is_the_server_s():
    with open(os.path.join(ROOT, "api", "core.py"), encoding="utf-8") as f:
        served = re.search(r'^READ_ONLY_REFUSAL = "(.*)"$', f.read(), re.M).group(1)
    assert video.READ_ONLY_REFUSAL == served


class _Server:
    """The answers of a deployment to the two requests of `check_read_only_key`."""

    def __init__(self, probe: tuple[int, str], counts: int = 200):
        self.probe, self.counts, self.seen = probe, counts, []

    def __call__(self, req, timeout=30):
        import io
        import urllib.error
        self.seen.append((req.get_method(), req.full_url, req.get_header("X-api-key")))
        status, detail = self.probe if req.get_method() == "DELETE" else (self.counts, "Scenario not found")
        if status == 200:
            class Ok:
                def __enter__(self):
                    self.status = 200
                    return self

                def __exit__(self, *a):
                    return False
            return Ok()
        body = io.BytesIO(json.dumps({"detail": detail}).encode())
        raise urllib.error.HTTPError(req.full_url, status, "refused", {}, body)


@pytest.mark.parametrize("probe, why", [
    ((404, "Not Found"), "may write"),                         # the master key
    ((405, "Method Not Allowed"), "may write"),
    ((403, "This needs the master key"), "may write"),         # a user key that may write
    ((401, "An access key is required"), "refused"),           # wrong or revoked
])
def test_a_key_that_may_write_or_is_refused_films_nothing(monkeypatch, probe, why):
    server = _Server(probe)
    monkeypatch.setattr(video.urllib.request, "urlopen", server)
    with pytest.raises(SystemExit) as err:
        video.check_read_only_key("https://site.example", "lrk_x", "usr-1")
    assert why in str(err.value)
    assert len(server.seen) == 1, "nothing is read after a failed check"


def test_a_read_only_key_that_sees_the_scenario_is_taken(monkeypatch):
    server = _Server((403, video.READ_ONLY_REFUSAL))
    monkeypatch.setattr(video.urllib.request, "urlopen", server)
    video.check_read_only_key("https://site.example/", "lrk_x", "usr-1")
    assert server.seen == [
        ("DELETE", "https://site.example/api/demo-tour/read-only-check", "lrk_x"),
        ("GET", "https://site.example/api/user-scenarios/usr-1/counts", "lrk_x"),
    ]
    blind = _Server((403, video.READ_ONLY_REFUSAL), counts=404)
    monkeypatch.setattr(video.urllib.request, "urlopen", blind)
    with pytest.raises(SystemExit) as err:
        video.check_read_only_key("https://site.example", "lrk_x", "usr-1")
    assert "does not see scenario usr-1" in str(err.value)


def test_the_tour_counts_the_renderer_transitions(tour):
    """A scene is held as long as its caption takes to read, transitions included: the tour
    counts them with the renderer's own durations."""
    durations = dict(re.findall(r"^const (DIP|MOVE|FADE) = ([\d.]+);", tour, re.M))
    assert float(durations["DIP"]) == render.FADE_SCENE
    assert float(durations["MOVE"]) == render.MOVE
    assert float(durations["FADE"]) == render.FADE_BEAT


def _job(workflow: str, name: str) -> str:
    """The text of one job of a workflow, up to the next job."""
    return re.search(rf"^  {name}:\n(.*?)(?=^  \w[\w-]*:\n|\Z)", workflow, re.M | re.S).group(1)


def test_the_workflow_films_a_deployment_and_commits_from_a_job_of_its_own():
    """Started by hand, the workflow films a deployment (base_url, scenario) and can commit
    the six files the site plays. The commit is a job of its own: it holds the only write
    token, takes the files from the render job's artifact, and never sees the narration key,
    which reaches the render step only."""
    with open(WORKFLOW, encoding="utf-8") as f:
        workflow = f.read()
    dispatch = workflow[workflow.index("workflow_dispatch:"):workflow.index("pull_request:")]
    for name in ("base_url:", "scenario:", "commit:"):
        assert name in dispatch, name
    assert "type: boolean" in dispatch and "default: false" in dispatch
    render_job, commit_job = _job(workflow, "render"), _job(workflow, "commit")
    for secret in ("secrets.DEMO_TTS_API_KEY", "secrets.DEMO_READ_ONLY_KEY"):
        assert workflow.count(secret) == render_job.count(secret) == 2, secret   # checked, then used
    record_step = render_job[render_job.index("- name: Record and render"):]
    assert "DEMO_TTS_API_KEY: ${{ secrets.DEMO_TTS_API_KEY }}" in record_step
    assert "DEMO_READ_ONLY_KEY: ${{ secrets.DEMO_READ_ONLY_KEY }}" in record_step
    assert "'production'" in render_job and "contents: read" in render_job
    assert "timeout-minutes: 60" in render_job
    assert "needs: render" in commit_job and "contents: write" in commit_job and "inputs.commit" in commit_job
    assert "environment" not in commit_job and "secrets." not in commit_job
    assert "actions/download-artifact" in commit_job and "demo-video" in commit_job
    assert "for lang in en fr" in commit_job and "for ext in mp4 vtt jpg" in commit_job
    assert 'name="literev-demo-$lang.$ext"' in commit_job and "git add -- $files" in commit_job
    assert "github-actions[bot]" in commit_job and "Demo video recorded by the workflow" in commit_job


def test_a_narration_clip_is_asked_once_then_read_from_the_cache(tmp_path, monkeypatch):
    calls = []

    class Answer:
        def __init__(self, data):
            self.data = data

        def read(self):
            return self.data

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

    def fake_urlopen(req, timeout):
        calls.append((req.full_url, req.get_header("Authorization"), json.loads(req.data)))
        return Answer(b"\x01\x00" * render.TTS_RATE)               # one second of sound

    monkeypatch.setattr(render.urllib.request, "urlopen", fake_urlopen)
    voice = render.Voice(api_key="k", base_url="https://tts.example/v1/")
    first = render.speak("Each article gets a score.", voice, str(tmp_path))
    again = render.speak("Each article gets a score.", voice, str(tmp_path))
    assert first == again and len(calls) == 1
    url, auth, body = calls[0]
    assert url == "https://tts.example/v1/audio/speech" and auth == "Bearer k"
    assert body["input"] == "Each article gets a score." and body["response_format"] == "pcm"
    assert "instructions" in body                                  # a gpt-4o-mini-tts voice takes them
    assert abs(render.pcm_seconds(first) - 1.0) < 1e-9
    render.speak("Another sentence.", render.Voice(api_key="k", model="tts-1"), str(tmp_path))
    assert "instructions" not in calls[-1][2]                       # tts-1 refuses them


def test_a_clip_left_unanswered_or_refused_for_a_while_is_asked_again(tmp_path, monkeypatch):
    """On 13 October the first clip got no answer for two minutes and the whole recording
    was lost. A slow or busy API is now asked again, a few times, with a growing wait."""
    import io
    import urllib.error
    answers = [TimeoutError("The read operation timed out"),
               urllib.error.HTTPError("u", 503, "busy", {}, io.BytesIO(b"{}")),
               b"\x01\x00" * render.TTS_RATE]
    waits = []

    class Answer:
        def __init__(self, data):
            self.data = data

        def read(self):
            return self.data

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

    def fake_urlopen(req, timeout):
        assert timeout == render.TTS_TIMEOUT
        a = answers.pop(0)
        if isinstance(a, Exception):
            raise a
        return Answer(a)

    monkeypatch.setattr(render.urllib.request, "urlopen", fake_urlopen)
    monkeypatch.setattr(render.time, "sleep", waits.append)
    clip = render.speak("Each article gets a score.", render.Voice(api_key="k"), str(tmp_path))
    assert abs(render.pcm_seconds(clip) - 1.0) < 1e-9 and not answers
    assert waits == [5, 10]


def test_a_refused_key_stops_at_once_and_never_quotes_the_message(tmp_path, monkeypatch):
    import io
    import urllib.error
    calls = []
    body = b'{"error": {"message": "Incorrect API key provided: sk-ab***yz", "code": "invalid_api_key"}}'

    def fake_urlopen(req, timeout):
        calls.append(req)
        raise urllib.error.HTTPError("u", 401, "unauthorized", {}, io.BytesIO(body))

    monkeypatch.setattr(render.urllib.request, "urlopen", fake_urlopen)
    monkeypatch.setattr(render.time, "sleep", lambda s: pytest.fail("a refused key is not asked again"))
    with pytest.raises(RuntimeError) as err:
        render.speak("Each article gets a score.", render.Voice(api_key="k"), str(tmp_path))
    assert len(calls) == 1
    assert "401" in str(err.value) and "invalid_api_key" in str(err.value)
    assert "sk-" not in str(err.value) and "Incorrect" not in str(err.value)


# ─────────────────────────────────────────────────────────────────────────────
# The site plays it: the build serves docs/demo/ under /demo/, the header opens it
# ─────────────────────────────────────────────────────────────────────────────
def test_the_site_serves_the_video_and_the_header_plays_it():
    """The video lived in the repository only (the README links docs/demo/), and nothing
    put it on the site. The frontend build copies docs/demo/ into its output under /demo/,
    without a second copy in git, and the header's "Demo video" button plays the one in
    the interface's language."""
    with open(os.path.join(ROOT, "frontend", "vite.config.ts"), encoding="utf-8") as f:
        vite = f.read()
    assert "'../docs/demo/'" in vite and "demoVideo()" in vite and "closeBundle" in vite
    for ext in (".mp4", ".vtt", ".jpg"):
        assert f"'{ext}'" in vite, ext
    with open(os.path.join(ROOT, "frontend", "src", "App.tsx"), encoding="utf-8") as f:
        app = f.read()
    assert "`/demo/literev-demo-${lang}.mp4`" in app and "`/demo/literev-demo-${lang}.jpg`" in app
    assert 't("header.demoVideo")' in app
    for lang in ("en", "fr"):
        assert os.path.isfile(os.path.join(ROOT, "docs", "demo", f"literev-demo-{lang}.mp4")), lang
        with open(os.path.join(ROOT, "frontend", "src", "i18n", "locales", f"{lang}.ts"), encoding="utf-8") as f:
            locale = f.read()
        for key in ("demoVideo:", "demoVideoTitle:", "demoVideoNote:", "demoVideoOpen:", "demoVideoClose:"):
            assert key in locale, (lang, key)


def test_the_header_says_how_long_the_video_is():
    """The modal's title gives the length of the file it plays, read from the video once it
    has loaded, so a new recording never leaves a stale length on screen."""
    with open(os.path.join(ROOT, "frontend", "src", "App.tsx"), encoding="utf-8") as f:
        app = f.read()
    assert "onLoadedMetadata" in app and 't("header.demoVideoTitle").replace("{minutes}"' in app
    for lang in ("en", "fr"):
        with open(os.path.join(ROOT, "frontend", "src", "i18n", "locales", f"{lang}.ts"), encoding="utf-8") as f:
            locale = f.read()
        title = re.search(r'demoVideoTitle: "([^"]*)"', locale).group(1)
        assert "{minutes}" in title and "demoVideoTitleShort:" in locale, lang


def test_a_pull_request_films_the_local_demo_outside_the_production_environment():
    """"production" accepts main only: a pull request that asked for it was refused in two
    seconds, and mailed a failure. It films the local demo, which needs no key."""
    with open(WORKFLOW, encoding="utf-8") as f:
        workflow = f.read()
    render_job = _job(workflow, "render")
    assert "name: ${{ github.event_name != 'pull_request' && 'production' || '' }}" in render_job
    assert "BASE_URL: ${{ github.event_name == 'schedule' && 'https://literev-scenario.com' || inputs.base_url }}" \
        in render_job


def test_the_site_is_filmed_by_hand_and_a_scheduled_run_only_after_a_deploy():
    """No schedule since 25 December 2026 (the Actions minutes): the film is started by hand,
    never at every deploy. The code of the night's run is kept for the day the schedule comes
    back: it films the live site at the commit "CI / Deploy" last deployed from a push to main, and
    only when that deploy came after the last night's run that went through. The publish job
    puts the files on the site. A missing key stops the run with a notice, never a failure."""
    with open(WORKFLOW, encoding="utf-8") as f:
        workflow = f.read()
    assert os.path.exists(os.path.join(ROOT, ".github", "workflows", "deploy.yml"))
    trigger = workflow[workflow.index("\non:"):workflow.index("concurrency:")]
    assert "workflow_run" not in trigger, "a recording at every deploy is what the owner did not want"
    assert "workflow_dispatch" in trigger and "cron" not in trigger, "filmed by hand"
    assert "cancel-in-progress: false" in workflow
    render_job, publish_job = _job(workflow, "render"), _job(workflow, "publish")
    since = render_job[render_job.index("id: since"):render_job.index("id: what")]
    assert "github.event_name == 'schedule'" in since and "actions: read" in render_job
    assert "workflows/deploy.yml/runs?branch=main&event=push&status=success" in since
    assert "workflows/demo-video.yml/runs?event=schedule&status=success" in since
    assert 'echo "sha=$sha"' in since and "::notice::No deploy since" in since
    assert "ref: ${{ steps.since.outputs.sha }}" in render_job
    assert "sha: ${{ steps.since.outputs.sha }}" in render_job
    assert "ref: ${{ needs.render.outputs.sha }}" in publish_job
    assert "github.event_name == 'schedule'" in publish_job
    assert 'echo "filmed=none"' in render_job and "::notice::" in render_job
    assert "--min-scenes 16" in render_job
    # The publish job: the site's recording only, files from the artifact, the deploy's SSH
    # key and no other secret, no write token on the repository.
    assert "needs: render" in publish_job and "needs.render.outputs.filmed == 'site'" in publish_job
    assert "inputs.publish" in publish_job and "contents: read" in publish_job
    assert "actions/download-artifact" in publish_job and "name: demo-video" in publish_job
    assert set(re.findall(r"secrets\.(\w+)", publish_job)) == {
        "DEPLOY_SSH_KEY", "DEPLOY_HOST", "DEPLOY_USER", "DEPLOY_HOST_KEY"}
    assert "bash scripts/ssh_to_server.sh" in publish_job and "scripts/demo_publish.sh" in publish_job
    assert "setup-node" not in publish_job and "npm" not in publish_job and "pip" not in publish_job



def test_stills_film_the_theme_asked_silent_and_keep_the_screens():
    """By hand, the tour can film the light theme, for stills that sit on a light page, and
    keep the raw screens of the French interface without paying for a narration. After a
    deploy the site's video stays dark and narrated."""
    with open(WORKFLOW, encoding="utf-8") as f:
        workflow = f.read()
    dispatch = workflow[workflow.index("workflow_dispatch:"):workflow.index("pull_request:")]
    assert "theme:" in dispatch and "options: [dark, light]" in dispatch and "default: dark" in dispatch
    assert "stills:" in dispatch
    render_job = _job(workflow, "render")
    assert "DEMO_COLOR_SCHEME: ${{ github.event_name == 'workflow_dispatch' && inputs.theme || 'dark' }}" in render_job
    assert "STILLS: ${{ github.event_name == 'workflow_dispatch' && inputs.stills && 'true' || 'false' }}" in render_job
    record_step = render_job[render_job.index("- name: Record and render"):]
    assert 'langs=(--lang fr --no-narration)' in record_step and 'langs=(--lang en --lang fr)' in record_step
    upload = render_job[render_job.index("- name: Upload the screens, for stills"):]
    assert "env.STILLS == 'true'" in upload and "name: demo-screens" in upload and "demo-work/*/frames/" in upload
    with open(os.path.join(ROOT, "frontend", "playwright.demo.config.ts"), encoding="utf-8") as f:
        config = f.read()
    assert 'colorScheme: process.env.DEMO_COLOR_SCHEME === "light" ? "light" : "dark"' in config

SIX = [f"literev-demo-{lang}.{ext}" for lang in ("en", "fr") for ext in ("mp4", "vtt", "jpg")]


def _tarball(tmp_path, names, content=b"new"):
    import io
    import tarfile
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tar:
        for name in names:
            info = tarfile.TarInfo(name)
            info.size = len(content)
            tar.addfile(info, io.BytesIO(content))
    return buf.getvalue()


def _publish(tmp_path, tarball):
    import subprocess
    env = {**os.environ, "DEMO_PUBLISHED": str(tmp_path / "lib" / "literev-demo"),
           "NGINX_ROOT": str(tmp_path / "www")}
    return subprocess.run(["bash", os.path.join(ROOT, "scripts", "demo_publish.sh")], input=tarball,
                          env=env, capture_output=True)


def test_the_published_video_is_kept_and_served_at_once(tmp_path):
    (tmp_path / "www" / "demo").mkdir(parents=True)
    for name in SIX:
        (tmp_path / "www" / "demo" / name).write_bytes(b"old")
    out = _publish(tmp_path, _tarball(tmp_path, SIX))
    assert out.returncode == 0, out.stdout + out.stderr
    for name in SIX:
        assert (tmp_path / "lib" / "literev-demo" / name).read_bytes() == b"new"
        assert (tmp_path / "www" / "demo" / name).read_bytes() == b"new"
    assert sorted(p.name for p in (tmp_path / "lib").iterdir()) == ["literev-demo"]
    assert not [p for p in (tmp_path / "www" / "demo").iterdir() if p.name.startswith(".")]


def test_an_incomplete_upload_changes_nothing(tmp_path):
    (tmp_path / "lib" / "literev-demo").mkdir(parents=True)
    for name in SIX:
        (tmp_path / "lib" / "literev-demo" / name).write_bytes(b"old")
    out = _publish(tmp_path, _tarball(tmp_path, SIX[:-1]))
    assert out.returncode != 0
    for name in SIX:
        assert (tmp_path / "lib" / "literev-demo" / name).read_bytes() == b"old"
    assert sorted(p.name for p in (tmp_path / "lib").iterdir()) == ["literev-demo"]


def test_a_deploy_keeps_the_video_filmed_after_the_one_before():
    """The build copies docs/demo/ (the committed video, older): deploy.sh puts the published
    one over it in the staging copy, before the swap."""
    with open(os.path.join(ROOT, "deploy.sh"), encoding="utf-8") as f:
        deploy = f.read()
    staged = deploy.index('cp -r "$FRONTEND_DIR/dist/"* "$STAGING/"')
    kept = deploy.index('cp "$DEMO_PUBLISHED"/literev-demo-* "$STAGING/demo/"')
    swapped = deploy.index('mv "$STAGING" "$NGINX_ROOT"')
    assert staged < kept < swapped
    assert 'DEMO_PUBLISHED="${DEMO_PUBLISHED:-/var/lib/literev-demo}"' in deploy


def _what_to_film(**env):
    """Runs the render job's "What to film" step, as the runner runs it, with these variables."""
    import subprocess
    import textwrap
    with open(WORKFLOW, encoding="utf-8") as f:
        workflow = f.read()
    step = workflow[workflow.index("id: what"):]
    step = step[:step.index("\n      - ", 1)]
    script = textwrap.dedent(step[step.index("run: |") + len("run: |"):].strip("\n"))
    production = re.search(r"PRODUCTION_URL: (\S+)", step).group(1)
    out = os.path.join(env.pop("tmp"), "out")
    full = {**os.environ, "GITHUB_OUTPUT": out, "PRODUCTION_URL": production, "AFTER_DEPLOY": "false",
            "HAS_READ_KEY": "true", "HAS_VOICE": "true", "NIGHT_SHA": "", "SCENARIO": "usr-dcee3a83fb30",
            **env}
    r = subprocess.run(["bash", "-e", "-c", script], env=full, capture_output=True, text=True, timeout=30)
    filmed = open(out).read() if os.path.exists(out) else ""
    return r, filmed


@pytest.mark.parametrize("url", ["https://their-host.example", "https://literev-scenario.com.evil.example",
                                 "http://literev-scenario.com", "https://literev-scenario.com/x"])
def test_the_read_only_key_goes_to_the_production_site_only(tmp_path, url):
    """The tour sends DEMO_READ_ONLY_KEY to base_url, and publish puts what it filmed on the
    site: any other address is refused before anything runs."""
    r, filmed = _what_to_film(tmp=str(tmp_path), BASE_URL=url)
    assert r.returncode != 0 and "base_url must be the production site" in r.stdout
    assert "filmed=site" not in filmed


def test_the_production_site_and_the_local_demo_are_filmed(tmp_path):
    r, filmed = _what_to_film(tmp=str(tmp_path), BASE_URL="https://literev-scenario.com")
    assert r.returncode == 0, r.stdout + r.stderr
    assert "filmed=site" in filmed
    (tmp_path / "out").unlink()
    r, filmed = _what_to_film(tmp=str(tmp_path), BASE_URL="")
    assert r.returncode == 0 and "filmed=local" in filmed


# ─────────────────────────────────────────────────────────────────────────────
# The site serves /demo/ revalidated (not no-store) and its subtitles as text/vtt
# ─────────────────────────────────────────────────────────────────────────────
_DEMO_SITE = """server {
    server_name literev-scenario.com;
    root /var/www/literev-frontend;

    location /api/ {
        proxy_pass http://127.0.0.1:8000/;
    }

    location ~* \\.(png|jpg|svg)$ {
        add_header Cache-Control "public"; # images
    }

    location / {
        try_files $uri $uri/ /index.html;
        add_header Cache-Control "no-cache, no-store, must-revalidate";
    }

    listen 443 ssl; # managed by Certbot
}
server {
    if ($host = literev-scenario.com) {
        return 301 https://$host$request_uri;
    } # managed by Certbot
    listen 80;
    return 404; # managed by Certbot
}
"""


def _demo(tmp_path, text):
    import subprocess
    site = tmp_path / "literev"
    site.write_text(text, encoding="utf-8")
    return subprocess.run([sys.executable, "-I", os.path.join(ROOT, "scripts", "nginx_site_headers.py"), "demo",
                           "--conf-dir", str(tmp_path), "--snippet", "/etc/nginx/snippets/literev-demo.conf",
                           "--root", "/var/www/literev-frontend", str(site)],
                          capture_output=True, text=True, timeout=30)


def test_the_demo_location_goes_into_the_server_block_that_serves_the_site(tmp_path):
    r = _demo(tmp_path, _DEMO_SITE)
    assert r.returncode == 0, r.stderr
    out = r.stdout
    assert out.count("include /etc/nginx/snippets/literev-demo.conf;") == 1
    assert "    include /etc/nginx/snippets/literev-demo.conf;\n    location /api/ {" in out
    # the certbot block, which serves no root, is left as it was; nothing else moved
    assert out.replace("    include /etc/nginx/snippets/literev-demo.conf;\n", "") == _DEMO_SITE
    again = _demo(tmp_path, out)
    assert again.returncode == 0 and again.stdout == out, "a second deploy adds nothing"


def test_a_site_with_its_own_demo_location_is_left_alone_and_named(tmp_path):
    own = _DEMO_SITE.replace("    location / {", "    location /demo/ {\n        expires 1h;\n    }\n\n    location / {")
    r = _demo(tmp_path, own)
    assert r.returncode == 0 and r.stdout == own
    assert "location /demo/" in r.stderr


def test_the_deploy_serves_the_demo_revalidated_and_its_subtitles_as_webvtt():
    """The site's `/` sets no-store, so each opening of the video downloaded its 17-19 MB
    again, and nginx's mime.types has no vtt. deploy.sh writes a `location ^~ /demo/` (the
    image regex does not take the posters) with no-cache, revalidated by the ETag, and the
    three types the folder holds, through the same nginx -t safety net."""
    with open(os.path.join(ROOT, "deploy.sh"), encoding="utf-8") as f:
        deploy = f.read()
    block = deploy[deploy.index("# d) La vidéo de démo"):deploy.index("# ── 8. Redémarrage API")]
    location = block[block.index("location ^~ /demo/ {"):block.index("NGINX\n)")]
    assert 'add_header Cache-Control "no-cache";' in location and "no-store" not in location
    assert "text/vtt vtt;" in location and "video/mp4 mp4;" in location and "image/jpeg jpg" in location
    assert "include $NGINX_HEADERS_SNIPPET;" in location, "a location with its own add_header inherits none"
    assert 'NGINX_DEMO_LOCATION="/etc/nginx/snippets/literev-demo.conf"' in block
    assert '"$NGINX_SITE_TOOL" demo' in block and '--root "$NGINX_ROOT"' in block
    assert 'install_nginx_files "vidéo de démo' in block and "|| true" in block
