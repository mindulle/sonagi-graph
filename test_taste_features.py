"""취향 특징 추출(Graph-35) 테스트 — 네트워크 없음, 같은 입력은 같은 숫자."""

from __future__ import annotations

from pathlib import Path

import pytest
from PIL import Image, ImageDraw

from graphs.taste import features


FIXTURE_SVG = """\
<svg xmlns="http://www.w3.org/2000/svg" width="400" height="200" viewBox="0 0 400 200">
  <rect x="0" y="0" width="400" height="200" fill="#fbf9f5"/>
  <rect x="32" y="32" width="120" height="60" fill="#161616"/>
  <rect x="32" y="120" width="60" height="24" fill="#b4551f"/>
  <text x="32" y="190" font-size="28" fill="#161616">Earl Grey</text>
  <text x="32" y="60" font-size="14" fill="#7a7a7a">50 g</text>
</svg>
"""

FEATURE_KEYS = {
    "whitespace_ratio",
    "distinct_color_count",
    "max_contrast",
    "type_size_steps",
    "element_density",
    "alignment_edges",
    "source",
    "artwork_type",
    "artwork_metrics",
}


def write_svg(tmp_path: Path) -> Path:
    path = tmp_path / "fixture.svg"
    path.write_text(FIXTURE_SVG, encoding="utf-8")
    return path


def test_svg_features_are_deterministic_and_documented(tmp_path):
    path = write_svg(tmp_path)
    first = features.extract_features(path)
    second = features.extract_features(path)

    assert first == second
    assert set(first) == FEATURE_KEYS
    assert first["source"] == "svg"
    assert 0.0 < first["whitespace_ratio"] < 1.0
    assert first["distinct_color_count"] >= 3  # 종이·검정·강조색
    assert first["type_size_steps"] == 2  # 28px, 14px
    assert first["element_density"] > 0
    assert first["alignment_edges"] >= 1  # 왼쪽 x=32에 세 요소가 맞춰져 있다
    # 글자색 #161616과 종이 #fbf9f5의 대비는 15:1을 넘는다.
    assert first["max_contrast"] > 15


def test_svg_features_do_not_count_full_canvas_rect_as_painted(tmp_path):
    path = write_svg(tmp_path)
    result = features.extract_features(path)
    # 배경을 내용으로 세면 여백이 0이 된다 — 실제로는 넓은 여백이 있다.
    assert result["whitespace_ratio"] > 0.5


def test_svg_features_survive_missing_background(tmp_path):
    path = tmp_path / "plain.svg"
    path.write_text(
        '<svg xmlns="http://www.w3.org/2000/svg" width="100" height="100">'
        '<circle cx="50" cy="50" r="20" fill="#000000"/></svg>',
        encoding="utf-8",
    )
    result = features.extract_features(path)
    assert result["whitespace_ratio"] > 0.5
    assert result["max_contrast"] > 15


def make_png(tmp_path: Path) -> Path:
    path = tmp_path / "fixture.png"
    image = Image.new("RGB", (200, 100), (251, 249, 245))
    draw = ImageDraw.Draw(image)
    draw.rectangle((20, 20, 80, 60), fill=(22, 22, 22))
    draw.rectangle((20, 70, 60, 80), fill=(180, 85, 31))
    image.save(path)
    return path


def test_png_features_are_deterministic_and_pixel_based(tmp_path):
    path = make_png(tmp_path)
    first = features.extract_features(path)
    second = features.extract_features(path)

    assert first == second
    assert set(first) == FEATURE_KEYS
    assert first["source"] == "png"
    assert 0.5 < first["whitespace_ratio"] < 1.0
    assert first["distinct_color_count"] >= 2
    assert first["max_contrast"] > 10
    assert first["element_density"] > 0
    # 픽셀만으로 글자 크기 단계는 알 수 없다 — 0을 만들지 않고 None으로 둔다.
    assert first["type_size_steps"] is None


def test_unknown_extension_is_an_error_and_safe_wrapper_returns_empty(tmp_path):
    path = tmp_path / "notes.txt"
    path.write_text("not an image", encoding="utf-8")
    with pytest.raises(features.FeatureError):
        features.extract_features(path)
    assert features.safe_extract_features(path) == {}


def test_safe_wrapper_swallows_broken_files(tmp_path):
    path = tmp_path / "broken.svg"
    path.write_text("<svg", encoding="utf-8")
    assert features.safe_extract_features(path) == {}


# ---------------------------------------------------------------------------
# artwork_type — 래스터 재료 분류 (line_art vs dense_photo)
# ---------------------------------------------------------------------------


def _write_line_art(tmp_path: Path, name: str = "line.png") -> Path:
    """흰 종이 위 얇은 검정 선 — 전형적인 선화/에칭."""
    path = tmp_path / name
    image = Image.new("RGB", (320, 320), (250, 249, 245))
    draw = ImageDraw.Draw(image)
    for i in range(6):
        draw.line(
            (20 + i * 30, 20, 300 - i * 10, 300 - i * 20), fill=(20, 20, 20), width=2
        )
    for i in range(5):
        draw.arc(
            (30 + i * 20, 30 + i * 20, 150 + i * 20, 150 + i * 20),
            0,
            180,
            fill=(30, 30, 30),
            width=1,
        )
    image.save(path)
    return path


def _write_dense_photo(tmp_path: Path, name: str = "dense.png") -> Path:
    """조밀한 다색 연속 톤 — 사진/건축 이미지에 가깝다."""
    path = tmp_path / name
    image = Image.new("RGB", (320, 320))
    pixel = image.load()
    for y in range(320):
        for x in range(320):
            # 매끄러운 그라데이션 + 채널별 오프셋 → 다색·중간톤·많은 톤 단계.
            base = int(30 + 190 * (x / 320) * (y / 320))
            pixel[x, y] = (
                min(255, base + 20),
                min(255, int(base * 0.7) + 30),
                min(255, int(base * 0.45) + 40),
            )
    image.save(path)
    return path


def _write_dark_lowkey_photo(tmp_path: Path, name: str = "dark-lowkey.png") -> Path:
    """어두운 바탕 위 저조도 연속 톤 — 로우키 제품/인물 사진에 가깝다.

    바탕(테두리 최빈색)이 거의 검정이라 절대 휘도만 재면 중간 톤과 밝기 단계가
    접혀 "중간 톤 적음 + 톤 단계 적음"으로 보인다. 이 픽스처가 선화로
    오분류되지 않는지 고정한다(로우키 사진 가드 회귀).
    """
    path = tmp_path / name
    image = Image.new("RGB", (320, 320), (0, 0, 0))
    pixel = image.load()
    for y in range(320):
        for x in range(320):
            # 부드러운 저조도 그라데이션 — 중간 톤은 어두운 쪽에 몰려 있다.
            value = 0.03 + 0.22 * (x / 320) * (0.5 + 0.5 * (y / 320))
            pixel[x, y] = (int(255 * value), int(255 * value), int(255 * value))
    image.save(path)
    return path


def test_line_art_and_dense_photo_are_classified_deterministically(tmp_path):
    line = _write_line_art(tmp_path)
    dense = _write_dense_photo(tmp_path)

    line_first = features.extract_features(line)
    line_second = features.extract_features(line)
    dense_first = features.extract_features(dense)

    assert line_first == line_second  # 결정론
    assert line_first["artwork_type"] == "line_art"
    assert dense_first["artwork_type"] == "dense_photo"
    # supporting metrics are exposed cleanly
    metrics = line_first["artwork_metrics"]
    assert metrics is not None
    assert set(metrics) >= {
        "near_paper_ratio",
        "mean_saturation",
        "saturation_variation",
        "midtone_ratio",
        "tone_steps",
        "transition_ratio",
    }
    assert metrics["near_paper_ratio"] > 0.5
    assert metrics["mean_saturation"] < 0.1


def test_classify_artwork_type_by_path_matches_extract(tmp_path):
    line = _write_line_art(tmp_path)
    dense = _write_dense_photo(tmp_path)
    assert features.classify_artwork_type(line) == "line_art"
    assert features.classify_artwork_type(dense) == "dense_photo"
    # 지원하지 않는 형식·없는 파일은 None
    assert features.classify_artwork_type(tmp_path / "missing.png") is None
    svg = tmp_path / "a.svg"
    svg.write_text(
        '<svg xmlns="http://www.w3.org/2000/svg" width="10" height="10"/>',
        encoding="utf-8",
    )
    assert features.classify_artwork_type(svg) is None


def test_svg_features_have_no_raster_artwork_type(tmp_path):
    path = write_svg(tmp_path)
    result = features.extract_features(path)
    # SVG는 래스터 재료가 아니다 — 재료 판정을 만들지 않는다.
    assert result["artwork_type"] is None
    assert result["artwork_metrics"] is None


def test_classify_artwork_metrics_handles_blank_and_none():
    assert features.classify_artwork_metrics(None) is None
    # 잉크가 거의 없는(전부 종이) 이미지는 판단하지 않는다.
    assert features.classify_artwork_metrics({"near_paper_ratio": 1.0}) is None


def test_line_art_metrics_respect_thresholds(tmp_path):
    result = features.extract_features(_write_line_art(tmp_path))
    metrics = result["artwork_metrics"]
    assert metrics["near_paper_ratio"] >= features.ARTWORK_MIN_NEAR_PAPER
    assert metrics["mean_saturation"] <= features.ARTWORK_MAX_MEAN_SATURATION
    assert metrics["midtone_ratio"] <= features.ARTWORK_MAX_MIDTONE_RATIO
    assert metrics["tone_steps"] <= features.ARTWORK_MAX_TONE_STEPS


def test_dense_photo_metrics_are_dense(tmp_path):
    result = features.extract_features(_write_dense_photo(tmp_path))
    metrics = result["artwork_metrics"]
    assert metrics["near_paper_ratio"] < features.ARTWORK_MIN_NEAR_PAPER
    assert metrics["tone_steps"] > features.ARTWORK_MAX_TONE_STEPS


def test_classify_artwork_metrics_pure_and_blank():
    assert features.classify_artwork_metrics(None) is None
    assert features.classify_artwork_metrics({}) is None
    assert features.classify_artwork_metrics({"near_paper_ratio": 1.0}) is None
    line_like = {
        "near_paper_ratio": 0.9,
        "mean_saturation": 0.0,
        "saturation_variation": 0.0,
        "midtone_ratio": 0.0,
        "tone_steps": 2,
        "transition_ratio": 0.9,
    }
    assert features.classify_artwork_metrics(line_like) == "line_art"
    photo_like = {
        "near_paper_ratio": 0.1,
        "mean_saturation": 0.6,
        "saturation_variation": 0.2,
        "midtone_ratio": 0.8,
        "tone_steps": 13,
        "transition_ratio": 0.05,
    }
    assert features.classify_artwork_metrics(photo_like) == "dense_photo"


def test_dark_lowkey_photo_is_dense_photo(tmp_path):
    """어두운 바탕 로우키 연속 톤은 선화가 아니라 사진으로 라우팅된다."""
    path = _write_dark_lowkey_photo(tmp_path)
    first = features.extract_features(path)
    second = features.extract_features(path)

    assert first == second  # 결정론
    assert first["artwork_type"] == "dense_photo"
    metrics = first["artwork_metrics"]
    assert metrics["ground_luminance"] <= features.ARTWORK_MAX_DARK_GROUND_LUMINANCE
    assert metrics["transition_ratio"] < features.ARTWORK_MIN_TRANSITION_RATIO


def test_classify_artwork_type_dark_lowkey_by_path(tmp_path):
    path = _write_dark_lowkey_photo(tmp_path)
    assert features.classify_artwork_type(path) == "dense_photo"


def test_dark_ground_line_like_signals_are_vetoed():
    """어두운 바탕 + 낮은 경계 비율이면 선화 신호 과반이라도 사진이다."""
    # 나머지 선화 신호는 모두 만점이지만, 바탕이 어둡고 잉크가 바탕과 안 맞닿는다.
    dark_ground_line_like = {
        "near_paper_ratio": 0.9,
        "mean_saturation": 0.0,
        "saturation_variation": 0.0,
        "midtone_ratio": 0.0,
        "tone_steps": 2,
        "transition_ratio": 0.0,
        "ground_luminance": 0.02,
    }
    assert (
        features._line_art_votes(dark_ground_line_like) >= features.ARTWORK_LINE_VOTES
    )
    assert features.classify_artwork_metrics(dark_ground_line_like) == "dense_photo"


def test_light_ground_line_art_is_not_vetoed():
    """같은 저조도라도 밝은 종이 위 얇은 선은 선화로 남는다(에칭 회귀)."""
    light_ground_line_like = {
        "near_paper_ratio": 0.9,
        "mean_saturation": 0.0,
        "saturation_variation": 0.0,
        "midtone_ratio": 0.0,
        "tone_steps": 2,
        "transition_ratio": 1.0,
        "ground_luminance": 0.95,
    }
    assert features.classify_artwork_metrics(light_ground_line_like) == "line_art"


def test_dark_ground_with_thin_ink_boundary_stays_line_art():
    """어두운 바탕이라도 잉크가 바탕과 촘촘히 맞닿으면(흰 선 에칭) 선화다."""
    inverse_etching = {
        "near_paper_ratio": 0.87,
        "mean_saturation": 0.04,
        "saturation_variation": 0.0,
        "midtone_ratio": 0.0,
        "tone_steps": 2,
        "transition_ratio": 1.0,
        "ground_luminance": 0.03,
    }
    assert features.classify_artwork_metrics(inverse_etching) == "line_art"


def _safe_is_file(path: Path) -> bool:
    try:
        return path.is_file()
    except OSError:
        return False


@pytest.mark.skipif(
    not _safe_is_file(
        Path("/home/ubuntu/sonagi-assets/test_data/golden/illustrations/plate-raster.jpg")
    ),
    reason="sonagi-assets golden 미마운트",
)
def test_golden_plate_raster_stays_line_art_after_dark_guard():
    """로우키 가드가 sonagi-assets 골든 선화를 사진으로 밀어내지 않는다."""
    golden = Path(
        "/home/ubuntu/sonagi-assets/test_data/golden/illustrations/plate-raster.jpg"
    )
    result = features.extract_features(golden)
    assert result["artwork_type"] == "line_art"
    metrics = result["artwork_metrics"]
    assert metrics["ground_luminance"] > features.ARTWORK_MAX_DARK_GROUND_LUMINANCE
    assert metrics["near_paper_ratio"] > 0.9
    assert metrics["midtone_ratio"] < 0.1
