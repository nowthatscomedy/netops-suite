# NetOps Suite Local Integration

This repository contains the local-first unified PySide6 GUI build.

## Shape

- `app/`: the main NetOps Suite desktop shell.
- `netops_suite/modules/inspector_runtime/`: migrated NetOps Inspector runtime (`core`, `vendors`, `locales`) preserved for compatibility.
- `netops_suite/modules/inspector/`: GUI-friendly `InspectorService` wrapper.
- `netops_suite/modules/config_builder/`: migrated Switch Config Builder runtime and `ConfigBuilderService`.
- `app/ui/tabs/inspector_tab.py`: unified `장비 점검·백업` screen.
- `app/ui/tabs/config_builder_tab.py`: unified `설정 명령 만들기` screen.

## Run

```powershell
python -m pip install -r requirements-dev.txt
python main.py
```

The main window title is `NetOps Suite`. Runtime data uses `%LOCALAPPDATA%\NetOps Suite` when the installed app runs from a protected path such as `Program Files`.

## Verify

```powershell
python scripts/run_checks.py
python -m pip check
python scripts/audit_dependencies.py
```

Release verification is valid only when every command above exits successfully.

## Release Safety

- GitHub Actions release builds are manual `workflow_dispatch` runs.
- Every release requires a reviewed `release-notes/vX.Y.Z.md`; the workflow publishes that file as the GitHub release body and fails before mutation when it is missing or incomplete.
- Published releases and their assets are immutable. `allow_asset_replace` is limited to explicitly repairing an unpublished draft release.
- Installer downloads are SHA-256 checked for file integrity. Publisher trust is separate and should be verified with Windows code signing.
- Before public release, run `gitleaks detect --source . --verbose --redact` and block release if history contains secrets.

## Release Signing

Windows installer code signing is optional. Local builds can require Authenticode signing by passing `-RequireCodeSigning` with a certificate path/password. Unsigned installers should be treated as lower-trust artifacts by users.

## Notes

- File transfer has its own `파일 전송` screen; iperf3 is one of the tools on the `연결 진단` screen.
- NetOps Inspector CLI/TUI entry points are not exposed in the unified app. The backend engine is available through `InspectorService`.
- The full Switch Config Builder desktop editor opens from the `설정 명령 만들기` screen, while the common render path is available directly on that screen.
