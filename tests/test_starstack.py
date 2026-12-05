"""End-to-end and unit tests for starstack. Run: pytest -q
The end-to-end test builds a small synthetic Bayer data set (with darks, hot
pixels, a satellite streak, truncated frames and a corrupt file), stacks it,
and checks the things the README claims."""
import os
import subprocess
import sys

import numpy as np
import pytest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)
import starstack as ss  # noqa: E402


# ---------------------------------------------------------------- unit ------
def test_bayer_detector_sees_a_mosaic_and_not_a_plain_image():
    rng = np.random.default_rng(1)
    base = rng.normal(0.2, 0.01, (200, 300)).astype(np.float32)
    mosaic = base.copy()
    mosaic[0::2, 0::2] *= 0.8      # R
    mosaic[1::2, 1::2] *= 0.7      # B  -> greens on the anti-diagonal
    assert ss.detect_bayer(mosaic) == "RGGB"
    assert ss.detect_bayer(base) is None
    flipped = mosaic[::-1]         # what Siril's TOP-DOWN import does
    assert ss.detect_bayer(flipped) == "GBRG"


def test_darks_are_found_by_name():
    assert ss.looks_like_dark("20260201T033720_070_DarkframeMean.tiff")
    assert ss.looks_like_dark("darkframe_003.fit")
    assert ss.looks_like_dark("master_dark_1x0s.fit")
    assert not ss.looks_like_dark("20260201T033719_987_StackInput.tiff")


def test_session_naming(tmp_path):
    sess = tmp_path / "20260201T033715_387"
    sess.mkdir()
    (sess / "manifest.json").write_text('{"nameTarget": "M81 - Bode\'s Galaxy"}')
    assert ss.session_name(str(sess)) == "M81 - Bode's Galaxy"
    bare = tmp_path / "plain"
    bare.mkdir()
    assert ss.session_name(str(bare)) == "plain"


def test_find_sessions_ignores_folders_without_images(tmp_path):
    from astropy.io import fits
    for name, with_img in (("a", True), ("b", True), ("notes", False)):
        d = tmp_path / name
        d.mkdir()
        if with_img:
            fits.PrimaryHDU(np.zeros((8, 8), np.uint16)).writeto(d / "x.fit")
    found = [os.path.basename(p) for p in ss.find_sessions(str(tmp_path))]
    assert found == ["a", "b"]
    assert ss.find_sessions(str(tmp_path / "a")) == []   # a folder of frames is not a night


def test_classify_names():
    assert ss.classify_name("20260201T033719_987_StackInput.tiff") == "light"
    assert ss.classify_name("20260201T033720_070_DarkframeMean.tiff") == "dark"
    assert ss.classify_name("20260201T042554_221_StackSum.tiff") == "extra"
    assert ss.classify_name("preview.jpg") == "extra"
    assert ss.classify_name("flat_0001.fit") == "flat"
    assert ss.classify_name("bias_0001.fit") == "bias"
    assert ss.classify_name("dark_flat_0001.fit") == "darkflat"


def _fake_frames(d, n, prefix="sub", dark=0):
    from astropy.io import fits
    d.mkdir(parents=True, exist_ok=True)
    for i in range(n):
        fits.PrimaryHDU(np.full((8, 8), 100, np.uint16)).writeto(d / f"{prefix}_{i:03d}.fit")
    for i in range(dark):
        fits.PrimaryHDU(np.full((8, 8), 5, np.uint16)).writeto(d / f"darkframe_{i:03d}.fit")


def test_sorted_layout_is_one_session_and_darks_are_not_a_target(tmp_path):
    m13 = tmp_path / "M13"
    _fake_frames(m13 / "lights", 3)
    _fake_frames(m13 / "darks", 0, dark=2)
    assert ss.layout_dirs(str(m13)).keys() == {"light", "dark"}
    assert ss.find_sessions(str(m13)) == []                       # not a night of two targets
    m27 = tmp_path / "M27"
    _fake_frames(m27 / "lights", 3)
    found = [os.path.basename(p) for p in ss.find_sessions(str(tmp_path))]
    assert found == ["M13", "M27"]


def test_sort_folder_moves_the_pile_into_subfolders(tmp_path):
    d = tmp_path / "dump"
    _fake_frames(d, 4, prefix="StackInput", dark=1)
    from astropy.io import fits
    fits.PrimaryHDU(np.zeros((6, 8), np.uint16)).writeto(d / "StackSum.fit")
    (d / "manifest.json").write_text("{}")
    lines = []
    assert ss.sort_folder(str(d), dry_run=True, log=lines.append) == 0
    assert not (d / "lights").exists()                            # dry run moved nothing
    assert ss.sort_folder(str(d), dry_run=False, log=lines.append) == 0
    assert sorted(os.listdir(d / "lights")) == [f"StackInput_{i:03d}.fit" for i in range(4)]
    assert os.listdir(d / "darks") == ["darkframe_000.fit"]
    assert os.listdir(d / "extras") == ["StackSum.fit"]
    assert (d / "manifest.json").exists()                         # stayed put
    assert ss.layout_dirs(str(d)).keys() == {"light", "dark"}
    assert ss.sort_folder(str(d), dry_run=False, log=lines.append) == 0   # idempotent


def _seestar_frame(rng, H=1080, W=1920, shift=(0, 0)):
    """A Seestar-shaped GRBG mosaic: portrait 1080x1920, redder sky than blue,
    a few stars. Returns uint16 like the S50 writes."""
    yy, xx = np.mgrid[0:H, 0:W]
    scene = np.full((H, W), 0.08, np.float32)
    srng = np.random.default_rng(11)             # same star field every frame
    stars = list(zip(srng.uniform(40, W - 40, 60), srng.uniform(40, H - 40, 60), srng.uniform(0.2, 0.8, 60)))
    for sx, sy, amp in stars:
        x0, y0 = int(sx + shift[0]), int(sy + shift[1])
        ys, xs = slice(max(0, y0 - 8), y0 + 9), slice(max(0, x0 - 8), x0 + 9)
        sub_yy, sub_xx = yy[ys, xs], xx[ys, xs]
        scene[ys, xs] += amp * np.exp(-(((sub_xx - sx - shift[0]) ** 2 + (sub_yy - sy - shift[1]) ** 2) / (2 * 2.2 ** 2))).astype(np.float32)
    gain = np.ones((H, W), np.float32)          # GRBG: (0,0)=G (0,1)=R (1,0)=B (1,1)=G
    gain[0::2, 1::2] = 0.9                      # R
    gain[1::2, 0::2] = 0.6                      # B  -> sky is redder than blue
    frame = scene * gain + rng.normal(0, 0.004, (H, W)).astype(np.float32)
    return np.clip(frame * 65535, 0, 65535).astype(np.uint16)


def test_seestar_myworks_layout(tmp_path):
    """MyWorks/M81/ holds the finished stack; MyWorks/M81_sub/ holds the
    Light_*.fit sub-frames with GRBG in the header, plus a .jpg and _thn.jpg
    per sub. The night is one session named M81, debayered as GRBG."""
    from astropy.io import fits
    from PIL import Image
    rng = np.random.default_rng(3)
    works = tmp_path / "MyWorks"
    res, sub = works / "M81", works / "M81_sub"
    res.mkdir(parents=True); sub.mkdir()
    # the finished stack the scope made (RGB planes) + its jpg
    fits.PrimaryHDU(np.zeros((3, 1080, 1920), np.uint16)).writeto(res / "M81.fit")
    Image.new("RGB", (1920, 1080)).save(res / "M81.jpg")
    for i in range(10):
        name = f"Light_M 81_10.0s_IRCUT_20260328-2245{i:02d}"
        hdu = fits.PrimaryHDU(_seestar_frame(rng, shift=(rng.integers(-6, 6), rng.integers(-6, 6))))
        hdu.header["BAYERPAT"] = "GRBG"
        hdu.header["EXPTIME"] = 10.0
        hdu.header["INSTRUME"] = "Seestar S50"
        hdu.writeto(sub / f"{name}.fit")
        Image.new("RGB", (1920, 1080)).save(sub / f"{name}.jpg")
        Image.new("RGB", (192, 108)).save(sub / f"{name}_thn.jpg")

    found = ss.find_sessions(str(works))
    assert [os.path.basename(p) for p in found] == ["M81_sub"]          # not M81 too
    assert ss.session_name(str(sub)) == "M81"

    r = subprocess.run([sys.executable, os.path.join(ROOT, "starstack.py"), str(works), "-j", "2"],
                       capture_output=True, text=True)
    assert r.returncode == 0, r.stdout + r.stderr
    assert "debayering as GRBG" in r.stdout
    assert "10 files that are thumbnails" in r.stdout        # _thn.jpg removed by name, as one line
    assert "10 files that are JPEGs next to real frames" in r.stdout
    assert "10 actual subs" in r.stdout
    assert "integration   1m 40s" in r.stdout               # 10 x 10 s
    out = works / "stacks" / "M81.tif"
    assert out.exists()
    import tifffile
    img = tifffile.imread(str(out)).astype(np.float32)
    assert img.shape == (1080, 1920, 3)
    r_med, b_med = np.median(img[..., 0]), np.median(img[..., 2])
    assert r_med > b_med * 1.2, f"colour swapped? R={r_med} B={b_med}"   # GRBG honoured, not RGGB


def _odyssey_frame(rng, H=1094, W=1452, shift=(0, 0)):
    """An Odyssey-shaped RGGB mosaic with a few stars (16-bit)."""
    yy, xx = np.mgrid[0:H, 0:W]
    img = np.full((H, W), 2000.0)
    for _ in range(40):
        cy, cx = rng.uniform(40, H - 40) + shift[0], rng.uniform(40, W - 40) + shift[1]
        img += rng.uniform(4000, 20000) * np.exp(-((yy - cy) ** 2 + (xx - cx) ** 2) / 8.0)
    gain = np.ones((H, W))
    gain[0::2, 0::2] = 1.45          # R
    gain[1::2, 1::2] = 1.07          # B
    img = img * gain + rng.normal(0, 60, (H, W))
    return np.clip(img, 0, 65535).astype(np.uint16)


def _scopepull_observation(d, rng, n, target):
    """What scopepull's ingest writes: frames/ (TIFF + FITS twins),
    calibration/ (dark, twins too), reference/ (StackSum + preview.jpg),
    observation.json with the scope manifest inside."""
    import json
    import tifffile
    from astropy.io import fits
    from PIL import Image
    for sub in ("frames", "calibration", "reference"):
        (d / sub).mkdir(parents=True)
    for i in range(n):
        stem = d / "frames" / f"20260131T0{i:02d}_StackInput"
        fr = _odyssey_frame(rng, shift=(rng.integers(-5, 5), rng.integers(-5, 5)))
        tifffile.imwrite(str(stem) + ".tiff", fr)
        h = fits.PrimaryHDU(fr)
        h.header["BAYERPAT"] = "RGGB"; h.header["SENSPAT"] = "GBRG"; h.header["EXPTIME"] = 4.0
        h.writeto(str(stem) + ".fits")
    dark = (rng.normal(2000, 30, (1094, 1452))).clip(0, 65535).astype(np.uint16)
    tifffile.imwrite(str(d / "calibration" / "20260131T000_DarkframeMean.tiff"), dark)
    fits.PrimaryHDU(dark).writeto(str(d / "calibration" / "20260131T000_DarkframeMean.fits"))
    tifffile.imwrite(str(d / "reference" / "20260131T999_StackSum.tiff"),
                     np.zeros((1088, 1452), np.uint16))          # the Siril-breaker
    Image.new("RGB", (1452, 1094)).save(d / "reference" / "preview.jpg")
    (d / "observation.json").write_text(json.dumps({
        "scope_manifest": {"nameTarget": target, "expo": 3970000, "gain": 20,
                           "sensor": "IMX415", "obs_attr": {"frames_saved": n, "frames_stacked": n - 1}},
        "catalog": {}, "pulled_at": "2026-02-01T05:00:00+00:00", "bayer_pattern": "RGGB"}))
    (d / "SHA256SUMS").write_text("")


def test_wrong_bayer_header_is_overruled_by_the_pixels(tmp_path):
    """FITS from scopepull's first release say BAYERPAT=GBRG (the sensor)
    while the pixels are RGGB (the export). Stacking on the header swaps the
    colours. The owl now measures and, when the header names the wrong
    diagonal family, trusts the pixels -- and says so."""
    from astropy.io import fits
    rng = np.random.default_rng(11)
    d = tmp_path / "old-pull"; d.mkdir()
    for i in range(6):
        fr = _odyssey_frame(rng, shift=(rng.integers(-5, 5), rng.integers(-5, 5)))   # greens on the anti-diagonal = RGGB
        h = fits.PrimaryHDU(fr); h.header["BAYERPAT"] = "GBRG"; h.header["EXPTIME"] = 4.0
        h.writeto(d / f"{i:02d}_StackInput.fits")
    r = subprocess.run([sys.executable, os.path.join(ROOT, "starstack.py"), str(d), "-o", str(tmp_path / "s.tif"),
                        "-j", "2", "--no-align"], capture_output=True, text=True)
    assert r.returncode == 0, r.stdout + r.stderr
    assert "the header says GBRG, but the pixels say" in r.stdout
    assert "debayering as RGGB" in r.stdout
    import tifffile
    img = tifffile.imread(str(tmp_path / "s.tif")).astype(np.float32)
    assert np.median(img[..., 0]) > np.median(img[..., 2]) * 1.2          # R > B: the right way round

    # and a header in the RIGHT family is left alone (Seestar's GRBG is real)
    d2 = tmp_path / "seestar"; d2.mkdir()
    for i in range(6):
        h = fits.PrimaryHDU(_seestar_frame(rng, shift=(rng.integers(-5, 5), rng.integers(-5, 5))))
        h.header["BAYERPAT"] = "GRBG"
        h.writeto(d2 / f"L{i:02d}.fit")
    r = subprocess.run([sys.executable, os.path.join(ROOT, "starstack.py"), str(d2), "-o", str(tmp_path / "s2.tif"),
                        "-j", "2", "--no-align"], capture_output=True, text=True)
    assert r.returncode == 0, r.stdout + r.stderr
    assert "Pixels win" not in r.stdout and "debayering as GRBG" in r.stdout


def test_mosaic_is_tiled_onto_one_canvas(tmp_path):
    """A Seestar framing-mode session: five panels, each visited twice, dithered,
    the camera turned 37 deg and mirrored (the stacker isn't told), 6 deg of field
    rotation over the run. Every frame must be placed, the output must be bigger
    than a frame, and it must match the scene the frames were cut from to within
    the per-frame noise -- no level steps between panels."""
    sys.path.insert(0, os.path.join(ROOT, "tests"))
    from mosaic_synth import make_session
    d = tmp_path / "NGC 7000_mosaic"
    scene, truth = make_session(str(d), visits=2, per_visit=2)
    out = tmp_path / "m.tif"
    r = subprocess.run([sys.executable, os.path.join(ROOT, "starstack.py"), str(d), "-o", str(out),
                        "-j", "2", "--no-log"], capture_output=True, text=True, timeout=600)
    assert r.returncode == 0, r.stdout + r.stderr
    assert "Tiling them" in r.stdout and "placed all 20" in r.stdout, r.stdout
    assert "mirrored" in r.stdout                                  # the flip was found
    import tifffile, cv2, astroalign as aa
    st = tifffile.imread(str(out)).astype(np.float32) / 65535
    assert st.shape[0] > 800 * 1.5 and st.shape[1] > 560 * 1.5, st.shape   # bigger than one frame
    lum = st.mean(-1)
    tf, (src, _) = aa.find_transform(lum, scene, max_control_points=400)
    assert len(src) > 80 and abs(tf.scale - 1) < 0.01
    M = np.asarray(tf.params)[:2]
    back = cv2.warpAffine(lum, M, (scene.shape[1], scene.shape[0]), flags=cv2.INTER_LINEAR, borderValue=np.nan)
    m = np.isfinite(back) & (back > 0)
    A = np.vstack([back[m], np.ones(m.sum())]).T
    coef, *_ = np.linalg.lstsq(A, scene[m], rcond=None)
    res = scene[m] - A @ coef
    assert res.std() < 0.008, res.std()                          # per-frame noise is 0.004
    smooth = cv2.blur(np.where(m, scene - np.nan_to_num(back) * coef[0] - coef[1], 0).astype(np.float32), (31, 31))
    lo, hi = np.percentile(smooth[m], [5, 95])
    assert hi - lo < 0.004, (lo, hi)                            # no plateaus: panels at the same level


def test_archive_index_and_combine(tmp_path):
    """The archive is <root>/<night>/<target>/. --index lists it (frames,
    exposure from the header, integration); --combine gathers every night of a
    target into combined/<target> as hard links, once, without touching the nights."""
    from astropy.io import fits
    rng = np.random.default_rng(4)
    root = tmp_path / "seestar"
    def night(n, target, stamps):
        d = root / n / target; d.mkdir(parents=True)
        for st in stamps:
            h = fits.PrimaryHDU(_seestar_frame(rng, 120, 160)); h.header["BAYERPAT"] = "GRBG"; h.header["EXPTIME"] = 10.0
            h.writeto(d / f"Light_{target}_10.0s_LP_{st}.fit")
            (d / f"Light_{target}_10.0s_LP_{st}.jpg").write_bytes(b"jpg")      # a twin that must not count
    night("2026-09-22", "NGC 7000", ["20260922-203537", "20260922-203551", "20260922-203604"])
    night("2026-10-04", "NGC 7000", ["20261004-210001", "20261004-210015"])
    night("2026-10-04", "M 27", ["20261004-220001"])
    (root / "stacks").mkdir(); (root / "stacks" / "M 27.tif").write_bytes(b"x")
    rows = ss.archive_index(str(root))
    assert [(r["night"], r["target"], r["frames"], r["integration_s"], r["stacked"]) for r in rows] == [
        ("2026-10-04", "M 27", 1, 10.0, True), ("2026-10-04", "NGC 7000", 2, 20.0, False),
        ("2026-09-22", "NGC 7000", 3, 30.0, False)]
    lines = []
    dest = ss.combine_target(str(root), "NGC 7000", log=lines.append)
    assert dest == str(root / "combined" / "NGC 7000")
    names = sorted(os.listdir(dest))
    assert len(names) == 5 and all(n.endswith(".fit") for n in names)
    assert os.stat(os.path.join(dest, names[0])).st_nlink == 2          # a hard link, not a copy
    assert "2 nights" in lines[0] and "5 frames" in lines[0]
    assert ss.combine_target(str(root), "NGC 7000", log=lines.append) == dest and len(os.listdir(dest)) == 5
    assert ss.combine_target(str(root), "NGC 7000", nights=["2026-10-04"], log=lines.append) == dest
    assert ss.combine_target(str(root), "nothing", log=lines.append) is None
    # the combined/ folder is not a night: the index doesn't list it twice
    assert len(ss.archive_index(str(root))) == 3
    r = subprocess.run([sys.executable, os.path.join(ROOT, "starstack.py"), "--index", str(root)],
                       capture_output=True, text=True)
    assert r.returncode == 0 and r.stdout.count("{") == 3


def test_seestar_pull_syncs_subs_by_night(tmp_path):
    """A Seestar's MyWorks (USB drive or \\\\seestar share): every <target>_sub/*.fit
    the archive hasn't got is copied to <root>/<night>/<target>/; JPEGs,
    thumbnails, the scope's own Stacked_*.fit, mosaics and lunar folders are
    left behind; a second pull copies nothing; nights split at noon."""
    import starstack as ss
    mw = tmp_path / "EMMC Images" / "MyWorks"
    def sub(target, stamps):
        d = mw / f"{target}_sub"; d.mkdir(parents=True)
        for st in stamps:
            (d / f"Light_{target}_10.0s_LP_{st}.fit").write_bytes(b"SIMPLE" + b"\0" * 100)
            (d / f"Light_{target}_10.0s_LP_{st}.jpg").write_bytes(b"jpg")
            (d / f"Light_{target}_10.0s_LP_{st}_thn.jpg").write_bytes(b"thn")
        r = mw / target; r.mkdir()
        (r / f"Stacked_{len(stamps)}_{target}_10.0s_LP_{stamps[-1]}.fit").write_bytes(b"STACK")
    sub("NGC 7000", ["20260922-203537", "20260922-203551"])
    sub("M 31", ["20260919-235900", "20260920-001200"])          # straddles midnight: one night
    sub("M 31_mosaic", ["20260919-230000"])
    sub("Lunar_photo", ["20260922-201600"])

    log = ss.Logger(True, None)
    assert ss._seestar_myworks(str(tmp_path)) == str(mw)         # drive root -> share -> MyWorks
    assert ss._seestar_myworks(str(mw)) == str(mw)
    root = tmp_path / "archive"
    copied, skipped, nights = ss.pull_seestar(str(mw), str(root), log)
    assert (copied, skipped) == (5, 0) and nights == {"2026-09-22", "2026-09-19"}
    assert sorted(p.name for p in (root / "2026-09-22" / "NGC 7000").iterdir()) == [
        "Light_NGC 7000_10.0s_LP_20260922-203537.fit", "Light_NGC 7000_10.0s_LP_20260922-203551.fit"]
    assert len(list((root / "2026-09-19" / "M 31").iterdir())) == 2
    assert (root / "2026-09-19" / "M 31_mosaic").exists()          # mosaics come too: the owl tiles them
    assert not any("Lunar" in p.name for p in root.rglob("*"))
    assert not list(root.rglob("*.jpg")) and not list(root.rglob("Stacked_*"))
    copied, skipped, _ = ss.pull_seestar(str(mw), str(root), log)
    assert (copied, skipped) == (0, 5)
    copied, _, _ = ss.pull_seestar(str(mw), str(root), log, target="ngc")
    assert copied == 0
    # the archive is a whole-night tree the owl already understands
    assert sorted(os.path.basename(x) for x in ss.find_sessions(str(root))) == ["M 31", "M 31_mosaic", "NGC 7000"]


def test_find_seestar_gives_up_on_a_hung_share(monkeypatch):
    """A wedged Seestar takes the connection and never answers the share
    request. The owl says so in seconds instead of hanging the button."""
    import threading
    stuck = threading.Event()
    monkeypatch.setattr(ss, "SEESTAR_SHARE_WAIT", 0.2)
    monkeypatch.setattr(ss, "_resolve", lambda h: "10.0.1.214")
    monkeypatch.setattr(ss, "_smb_guest", lambda h, log=None: True)
    monkeypatch.setattr(ss, "_seestar_myworks", lambda p: stuck.wait(5))
    mw, why = ss.find_seestar("seestar", log=lambda *a: None)
    stuck.set()
    assert mw is None and "never responds" in why and "power-cycle" in why


def test_scopepull_archive_layout(tmp_path):
    """A scopepull archive is <root>/<date>/<observation>/. Pointed at the
    root it stacks every observation of every night; each observation is
    lights from frames/ (FITS, not the TIFF twins), the dark from
    calibration/, nothing from reference/, named from observation.json."""
    rng = np.random.default_rng(5)
    root = tmp_path / "odyssey"
    _scopepull_observation(root / "2026-01-31" / "m81-bode-s-galaxy__38102043", rng, 8, "M81 - Bode's Galaxy")
    _scopepull_observation(root / "2026-02-01" / "m27__38102099", rng, 6, "M27 - Dumbbell Nebula")
    (root / "2026-02-01" / "m13__38102100.partial" / "frames").mkdir(parents=True)   # mid-pull
    (root / "2026-02-01" / "m13__38102100.partial" / "frames" / "x_StackInput.tiff").write_bytes(b"junk")

    one = str(root / "2026-01-31" / "m81-bode-s-galaxy__38102043")
    assert set(ss.layout_dirs(one)) == {"light", "dark"}            # reference/ is not a kind
    assert ss.session_name(one) == "M81 - Bode's Galaxy"
    night = ss.find_sessions(str(root / "2026-02-01"))
    assert [os.path.basename(p) for p in night] == ["m27__38102099"]   # .partial skipped
    whole = ss.find_sessions(str(root))
    assert [os.path.basename(p) for p in whole] == ["m81-bode-s-galaxy__38102043", "m27__38102099"]
    kept, dropped = ss.prefer_fits(sorted(str(p) for p in (root / "2026-01-31" / "m81-bode-s-galaxy__38102043" / "frames").iterdir()))
    assert dropped == 8 and all(p.endswith(".fits") for p in kept)

    r = subprocess.run([sys.executable, os.path.join(ROOT, "starstack.py"), str(root), "-j", "2"],
                       capture_output=True, text=True)
    assert r.returncode == 0, r.stdout + r.stderr
    log = r.stdout
    assert "whole night: 2 session folders" in log
    assert "scopepull archive: frames/, calibration/" in log or "scopepull archive: calibration/, frames/" in log
    assert "9 frames come as both TIFF and FITS" in log            # 8 lights + 1 dark, first session
    assert "scopepull pull: M81 - Bode's Galaxy  8 x 4.0s, gain 20, IMX415" in log
    assert "8 lights, 1 dark" in log
    assert "debayering as RGGB" in log
    assert "StackSum" not in log and "preview" not in log          # reference/ never entered the pile
    assert "2/2 sessions stacked" in log
    out = root / "stacks" / "M81 - Bode's Galaxy.tif"
    assert out.exists() and (root / "stacks" / "M27 - Dumbbell Nebula.tif").exists()
    import tifffile
    img = tifffile.imread(str(out)).astype(np.float32)
    assert img.shape == (1094, 1452, 3)
    assert np.median(img[..., 0]) > np.median(img[..., 2]) * 1.2    # RGGB honoured: R > B

    # a re-run must not mistake stacks/ (which now holds TIFFs) for a session
    assert [os.path.basename(p) for p in ss.find_sessions(str(root))] == \
        ["m81-bode-s-galaxy__38102043", "m27__38102099"]


# ------------------------------------------------------------ end to end ----
@pytest.fixture(scope="module")
def synthetic(tmp_path_factory):
    out = tmp_path_factory.mktemp("frames")
    subprocess.run([sys.executable, os.path.join(ROOT, "make_test_data.py"), str(out), "12"],
                   check=True, capture_output=True)
    return out


def test_stack_end_to_end(synthetic, tmp_path):
    out_tif = tmp_path / "stack.tif"
    report = tmp_path / "frames.csv"
    r = subprocess.run([sys.executable, os.path.join(ROOT, "starstack.py"), str(synthetic),
                        "-o", str(out_tif), "--report", str(report), "-j", "2"],
                       capture_output=True, text=True)
    assert r.returncode == 0, r.stdout + r.stderr
    assert out_tif.exists()
    log = r.stdout
    assert "12 lights, 8 darks" in log or "13 lights, 8 darks" in log
    assert "debayering as RGGB" in log
    assert "master dark: 8 frames" in log
    assert "done. go outside." in log

    import csv
    rows = list(csv.DictReader(open(report)))
    status = {r["file"]: r["status"] for r in rows}
    assert sum(1 for s in status.values() if s == "unreadable") == 1      # the corrupt file
    assert sum(1 for s in status.values() if s == "dark") == 8
    assert sum(1 for s in status.values() if s == "used") >= 9

    # hot pixels: known positions, should be gone after dark subtraction + clipping
    import tifffile
    stacked = tifffile.imread(str(out_tif)).astype(np.float32)
    hy, hx = np.load(synthetic / "_hot.npy")
    lum = ss.luminance(stacked)
    bg = float(np.median(lum))
    hot_excess = float(np.median(lum[hy, hx]) - bg)
    assert hot_excess < 0.005, f"hot pixels survived: {hot_excess}"
    assert stacked.shape[:2] == (1094, 1452)


# ------------------------------------------------- scopepull --pull --------
class _Ran:
    """A fake for both ways starstack runs scopepull: subprocess.run for
    `status` (canned output) and ss.relay for `pull` (one return code)."""

    def __init__(self, rc=0, status_out="Archive root: /astro/archive\n1 observation(s)\n"):
        self.rc, self.status_out, self.cmds = rc, status_out, []

    def __call__(self, cmd, *a, **kw):
        self.cmds.append(cmd)
        if cmd[1] == "status":                    # subprocess.run(...).stdout
            r = type("R", (), {})(); r.returncode, r.stdout = 0, self.status_out
            return r
        return self.rc                            # relay(cmd, log) -> exit code

    def install(self, monkeypatch):
        import subprocess
        monkeypatch.setattr(subprocess, "run", self)
        monkeypatch.setattr(ss, "relay", self)


def test_run_scopepull_missing_command(monkeypatch):
    """No scopepull on PATH -> a helpful message and None (not a crash)."""
    import shutil
    monkeypatch.setattr(shutil, "which", lambda name: None)
    msgs = []
    dest = ss.run_scopepull(None, None, lambda *a: msgs.append(" ".join(map(str, a))))
    assert dest is None
    assert any("scopepull" in m for m in msgs)


def test_run_scopepull_builds_command_and_returns_dest(monkeypatch, tmp_path):
    import shutil
    import subprocess
    monkeypatch.setattr(shutil, "which", lambda name: "/usr/bin/scopepull")
    ran = _Ran(rc=0)
    ran.install(monkeypatch)
    dest = ss.run_scopepull(str(tmp_path), "M81", lambda *a: None)
    assert dest == str(tmp_path)
    assert ran.cmds == [[
        "/usr/bin/scopepull", "pull", "--new", "--dest", str(tmp_path), "--target", "M81",
    ]]                                            # a named folder is passed as --dest; status not asked


def test_run_scopepull_asks_scopepull_where_the_archive_is(monkeypatch, tmp_path):
    """No folder given: do NOT force --dest (that would override the user's
    scopepull config); ask `scopepull status` for the archive root instead."""
    import shutil
    import subprocess
    monkeypatch.setattr(shutil, "which", lambda name: "scopepull")
    ran = _Ran(rc=2, status_out=f"Archive root: {tmp_path}\n0 observation(s) archived\n")
    ran.install(monkeypatch)
    dest = ss.run_scopepull(None, None, lambda *a: None)   # rc 2 = nothing new -> still stack
    assert dest == str(tmp_path)
    assert ran.cmds[0][:2] == ["scopepull", "status"]
    assert ran.cmds[1] == ["scopepull", "pull", "--new"]  # no --dest, no --target


def test_run_scopepull_default_root_when_status_is_unhelpful(monkeypatch):
    import os
    import shutil
    import subprocess
    monkeypatch.setattr(shutil, "which", lambda name: "scopepull")
    _Ran(rc=2, status_out="garbage").install(monkeypatch)
    monkeypatch.setattr(os.path, "isdir", lambda p: True)
    assert ss.run_scopepull(None, None, lambda *a: None) == \
        os.path.join(os.path.expanduser("~"), "Astro", "odyssey")


@pytest.mark.parametrize("rc", [3, 4, 1, 7])
def test_run_scopepull_failures_return_none(monkeypatch, tmp_path, rc):
    """3 unreachable, 4 DDD off, anything unknown (1 = scopepull crashed):
    do not stack blind on top of a failed pull."""
    import shutil
    import subprocess
    monkeypatch.setattr(shutil, "which", lambda name: "scopepull")
    _Ran(rc=rc).install(monkeypatch)
    msgs = []
    assert ss.run_scopepull(str(tmp_path), None, lambda *a: msgs.append(" ".join(a))) is None
    assert msgs[-1]                                        # it said why


def test_run_scopepull_missing_archive_is_not_a_traceback(monkeypatch, tmp_path):
    import shutil
    import subprocess
    monkeypatch.setattr(shutil, "which", lambda name: "scopepull")
    _Ran(rc=0).install(monkeypatch)
    msgs = []
    gone = str(tmp_path / "never_created")
    assert ss.run_scopepull(gone, None, lambda *a: msgs.append(" ".join(a))) is None
    assert "no archive" in msgs[-1]


def test_relay_forwards_progress_lines_and_logs_finished_ones(tmp_path, capsys):
    """scopepull's output must reach the button: through a pipe, `\r`
    progress lines verbatim to stdout, newline-terminated lines to the .log
    too. (0.2.5-0.2.8 let the child inherit stdout, which on Windows from a
    console-less parent is nothing at all.)"""
    script = tmp_path / "chatty.py"
    script.write_text("import sys\n"
                      "sys.stdout.write('Pulling 1 observation(s)\\n')\n"
                      "sys.stdout.write('  [1/1] M31: building 3/10 frames\\r')\n"
                      "sys.stdout.write('  [1/1] M31: building 10/10 frames\\r')\n"
                      "sys.stdout.write('\\n  [1/1] M31: ingested 10 frames\\n')\n"
                      "sys.exit(5)\n")
    log = ss.Logger(False, str(tmp_path / "x.log"))
    rc = ss.relay([sys.executable, str(script)], log)
    log.close()
    assert rc == 5
    out = capsys.readouterr().out
    assert "building 3/10 frames\r" in out and "building 10/10 frames\r" in out   # verbatim, for the button
    assert "ingested 10 frames\n" in out
    logged = (tmp_path / "x.log").read_text()
    assert "  | Pulling 1 observation(s)" in logged and "  |   [1/1] M31: ingested 10 frames" in logged
    assert "building 3/10" not in logged                                         # \r spam stays off disk


def test_pull_output_survives_a_cp1252_stdout(tmp_path):
    """The exe's stdout is cp1252 on Windows; scopepull prints a `\u2192`.
    0.2.9 died with UnicodeEncodeError. Force the worst case (a cp1252 pipe)
    and make sure the arrow is relayed, or replaced, but never fatal."""
    fake = tmp_path / "bin"; fake.mkdir()
    script = fake / "scopepull"
    script.write_text("#!/bin/sh\ncase \"$1\" in\n"
                      "  status) echo 'Archive root: /nowhere';;\n"
                      "  pull) printf 'scope answered with the web app instead of the API \\342\\206\\222 enable Direct Data Download\\n'; exit 4;;\n"
                      "esac\n")
    script.chmod(0o755)
    env = dict(os.environ, PATH=f"{fake}{os.pathsep}{os.environ['PATH']}", PYTHONIOENCODING="cp1252")
    r = subprocess.run([sys.executable, os.path.join(ROOT, "starstack.py"), "--pull", str(tmp_path)],
                       capture_output=True, env=env)
    out = r.stdout.decode("utf-8", "replace")
    assert "Traceback" not in out + r.stderr.decode("utf-8", "replace")
    assert "enable Direct Data Download" in out            # the relayed line made it through
    assert "Direct Data Download is off" in out            # and starstack's own verdict on exit 4
    assert r.returncode == 3


def test_whole_night_skips_sessions_already_stacked(tmp_path):
    """Run a night twice: the second run stacks nothing, says so, and exits 0.
    --restack does it again. A session with newer frames is re-done."""
    import time
    night = tmp_path / "night"
    _fake_frames(night / "A", 5)
    _fake_frames(night / "B", 5)
    cmd = [sys.executable, os.path.join(ROOT, "starstack.py"), str(night), "-j", "2", "--no-align"]
    r = subprocess.run(cmd, capture_output=True, text=True)
    assert r.returncode == 0, r.stdout + r.stderr
    assert "2/2 sessions stacked" in r.stdout
    out_a = night / "stacks" / "A.tif"
    m1 = out_a.stat().st_mtime

    r = subprocess.run(cmd, capture_output=True, text=True)
    assert r.returncode == 0, r.stdout + r.stderr
    assert r.stdout.count("already stacked this one") == 2
    assert "0/2 sessions stacked" in r.stdout and "2 already done" in r.stdout
    assert "nothing new to stack" in r.stdout
    assert out_a.stat().st_mtime == m1                    # untouched

    # new frames land in B -> B is re-stacked, A still skipped
    time.sleep(1.1)
    _fake_frames(night / "B", 2, prefix="late")
    r = subprocess.run(cmd, capture_output=True, text=True)
    assert r.returncode == 0, r.stdout + r.stderr
    assert r.stdout.count("already stacked this one") == 1
    assert "1/2 sessions stacked" in r.stdout

    r = subprocess.run(cmd + ["--restack"], capture_output=True, text=True)
    assert r.returncode == 0, r.stdout + r.stderr
    assert "already stacked this one" not in r.stdout
    assert "2/2 sessions stacked" in r.stdout
