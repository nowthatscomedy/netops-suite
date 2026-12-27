from __future__ import annotations

import argparse
import json
import os
import shutil
import sys
import tempfile
from datetime import date
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("QT_SCALE_FACTOR", "1")

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from PySide6.QtGui import QImage  # noqa: E402

from qa.offscreen import OffscreenQaHarness  # noqa: E402
from scripts.generate_guides import build_bundle  # noqa: E402
from scripts.guide_capture_fingerprint import (  # noqa: E402
    CAPTURE_MANIFEST_SCHEMA_VERSION,
    build_capture_fingerprint,
    picture_sha256,
)

GUIDE_CONFIG = PROJECT_ROOT / "qa" / "offscreen" / "guide_scenarios.json"
GUIDE_PICTURES = PROJECT_ROOT / "docs" / "user" / "ko" / "assets" / "generated"


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="NetOps Suite Qt 오프스크린 사용자 흐름 QA"
    )
    parser.add_argument(
        "--config",
        type=Path,
        default=PROJECT_ROOT / "qa" / "offscreen" / "scenarios.json",
        help="시나리오 JSON 경로",
    )
    parser.add_argument(
        "--output",
        type=Path,
        default=PROJECT_ROOT
        / "qa"
        / "evidence"
        / date.today().isoformat()
        / "offscreen",
        help="스크린샷과 보고서 출력 폴더",
    )
    parser.add_argument(
        "--keep-runtime",
        action="store_true",
        help="격리된 임시 앱 데이터 폴더를 결과 폴더에 보존",
    )
    parser.add_argument(
        "--guide-assets-output",
        type=Path,
        default=None,
        help="guide_asset이 지정된 시나리오 이미지를 안정된 파일명으로 내보낼 폴더",
    )
    parser.add_argument(
        "--scenario",
        action="append",
        default=[],
        metavar="ID",
        help="이 시나리오만 실행 (여러 번 쓸 수 있음)",
    )
    parser.add_argument(
        "--failed",
        action="store_true",
        help="--output 폴더의 지난 보고서에서 실패한 시나리오만 다시 실행",
    )
    parser.add_argument(
        "--wide-letters",
        action="store_true",
        help="윈도우 글꼴처럼 약 1.33배 넓은 글자로 실행해 잘리는 글자를 찾음",
    )
    parser.add_argument(
        "--refresh-guides",
        action="store_true",
        help="가이드 그림을 모두 다시 찍고, 모양이 같으면 예전 파일을 그대로 두고, 가이드 묶음을 다시 만듦",
    )
    return parser.parse_args()


def failed_scenarios(output_dir: Path) -> list[str]:
    report = output_dir / "report.json"
    if not report.is_file():
        raise SystemExit(f"지난 보고서가 없습니다: {report}")
    results = json.loads(report.read_text(encoding="utf-8"))["results"]
    return [item["scenario_id"] for item in results if item["status"] != "passed"]


def refresh_guides() -> int:
    """Draw every guide picture again; one that still looks the same keeps its old file.

    All of them, because a list of source files cannot know everything a picture shows: the help picture
    shows the Ping page and stayed as it was when that page changed.
    """

    config = json.loads(GUIDE_CONFIG.read_text(encoding="utf-8"))
    scenarios = {item["id"]: item for item in config["scenarios"]}
    with tempfile.TemporaryDirectory(prefix="netops-guide-pictures-") as folder:
        report = OffscreenQaHarness(
            project_root=PROJECT_ROOT, config_path=GUIDE_CONFIG, output_dir=Path(folder)
        ).run()
        if not report.ok:
            print(report.summary_text())
            return 1
        changed, records = [], []
        for result in report.results:
            scenario = scenarios[result.scenario_id]
            new, target = report.output_dir / result.screenshot, GUIDE_PICTURES / scenario["guide_asset"]
            if not target.is_file() or QImage(str(new)) != QImage(str(target)):
                shutil.copy2(new, target)
                changed.append(target.name)
            records.append(_asset_record(config, scenario, result, target))
    _write_manifest(GUIDE_PICTURES / "capture-manifest.json", records)
    print(f"확인한 그림 {len(records)}장, 모양이 바뀐 그림: {', '.join(changed) or '없음'}")
    return build_bundle(repo_root=PROJECT_ROOT)


def _asset_record(config: dict, scenario: dict, result, picture: Path) -> dict[str, object]:
    return {
        "scenario_id": scenario["id"],
        "file": picture.name,
        "viewport": scenario.get("viewport", []),
        "capture_handler": scenario.get("capture_handler", ""),
        "expected_object_names": list(scenario.get("expected_object_names", [])),
        "source_paths": list(scenario.get("source_paths", [])),
        "png_sha256": picture_sha256(picture.read_bytes()),
        "fingerprint": build_capture_fingerprint(PROJECT_ROOT, config, scenario),
        "checks": list(result.checks),
    }


def _write_manifest(path: Path, assets: list[dict[str, object]]) -> None:
    content = {"schema_version": CAPTURE_MANIFEST_SCHEMA_VERSION, "fingerprint_algorithm": "sha256", "assets": assets}
    path.write_text(json.dumps(content, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def export_guide_assets(
    config_path: Path,
    report,
    output_dir: Path,
) -> Path:
    """Export selected QA screenshots as deterministic user-guide assets."""

    config = json.loads(config_path.read_text(encoding="utf-8"))
    configured = {
        str(item.get("id", "")): (str(item.get("guide_asset", "")).strip(), item)
        for item in config.get("scenarios", [])
        if isinstance(item, dict) and str(item.get("guide_asset", "")).strip()
    }
    results = {result.scenario_id: result for result in report.results}
    destination_root = output_dir.resolve()
    destination_root.mkdir(parents=True, exist_ok=True)
    exported: list[dict[str, object]] = []

    for scenario_id, (asset_name, scenario) in configured.items():
        relative_asset = Path(asset_name)
        if (
            relative_asset.is_absolute()
            or relative_asset.name != asset_name
            or relative_asset.suffix.casefold() != ".png"
        ):
            raise ValueError(
                f"guide_asset은 폴더 없는 PNG 파일명이어야 합니다: {asset_name}"
            )
        result = results.get(scenario_id)
        if result is None or not result.ok or not result.screenshot:
            raise RuntimeError(
                f"가이드 이미지 시나리오가 성공하지 않았습니다: {scenario_id}"
            )
        source = (report.output_dir / result.screenshot).resolve()
        if not source.is_file():
            raise FileNotFoundError(source)
        target = (destination_root / relative_asset).resolve()
        target.relative_to(destination_root)
        shutil.copy2(source, target)
        exported.append(_asset_record(config, scenario, result, target))

    manifest_path = destination_root / "capture-manifest.json"
    _write_manifest(manifest_path, exported)
    return manifest_path


def main() -> int:
    args = parse_args()
    if args.refresh_guides:
        return refresh_guides()
    only = args.scenario
    if args.failed:
        only = failed_scenarios(args.output.resolve())
        if not only:
            print("지난 보고서에 실패한 시나리오가 없습니다.")
            return 0
    try:
        harness = OffscreenQaHarness(
            project_root=PROJECT_ROOT,
            config_path=args.config.resolve(),
            output_dir=args.output.resolve(),
            keep_runtime=args.keep_runtime,
            only=only,
            wide_letters=args.wide_letters,
        )
    except ValueError as exc:
        print(exc, file=sys.stderr)
        return 2
    report = harness.run()
    if args.guide_assets_output is not None and report.ok:
        asset_manifest = export_guide_assets(
            args.config.resolve(),
            report,
            args.guide_assets_output.resolve(),
        )
        print(f"Guide assets: {asset_manifest}")
    print(report.summary_text())
    print(f"Report: {report.markdown_path}")
    return 0 if report.ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
