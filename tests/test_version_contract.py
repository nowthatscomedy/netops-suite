import re
from pathlib import Path

import yaml

from app import __version__ as app_version
from app.version import __version__ as source_version


def test_version_contract():
    assert app_version == source_version


def test_release_workflow_defaults_to_current_version():
    workflow = Path(".github/workflows/release.yml").read_text(encoding="utf-8")
    expected_tag = f"v{source_version}"

    assert f'default: "{expected_tag}"' in workflow
    assert f"example: {expected_tag}" in workflow


def test_release_workflow_gates_publish_and_binds_it_to_checked_out_commit():
    workflow = Path(".github/workflows/release.yml").read_text(encoding="utf-8")

    assert "uv pip check" in workflow
    assert "python scripts/audit_dependencies.py" in workflow
    assert "python -m ruff check ." in workflow
    assert "python -m compileall -q main.py app netops_suite qa scripts tests" in workflow
    assert "python -m pytest -q" in workflow
    assert "python scripts/setup_legacy_ssh.py" in workflow
    assert ".\\scripts\\test_installer_upgrade.ps1" in workflow
    assert "Gitleaks.Gitleaks" in workflow
    assert "gitleaks git --no-banner --redact --exit-code 1" in workflow
    assert "gitleaks dir --no-banner --redact --exit-code 1" in workflow
    assert '"pyinstaller==6.21.0"' in workflow
    assert '"pyinstaller-hooks-contrib==2026.6"' in workflow
    assert "astral-sh/setup-uv@11f9893b081a58869d3b5fccaea48c9e9e46f990" in workflow
    assert 'version: "0.11.29"' in workflow
    assert (
        'checksum: "a047d55651bc3e0ca24595b25ec4cfcb10f9dca9fb56514e661269b37d4fae68"'
        in workflow
    )
    assert 'python-version: "3.11.15"' in workflow
    assert "refs/heads/main" in workflow
    assert "python-dependencies.cdx.json" in workflow
    assert "--requirements requirements-lock.txt" in workflow
    assert "python scripts/validate_release_notes.py --tag $env:RELEASE_TAG" in workflow
    assert "AdditionalAssetPath = @($portableZip, $dependencySbom)" in workflow
    assert "dist/release/NetOpsSuite-portable-*.zip" in workflow
    assert "JRSoftware.InnoSetup" in workflow
    assert "--version 6.7.3" in workflow
    assert "TargetCommitish = $env:TARGET_COMMITISH" in workflow
    assert "NetOpsSuite-setup-$($env:RELEASE_VERSION).exe" in workflow
    assert "already published and is immutable" in workflow
    assert "manual_replace_existing_draft" in workflow
    assert "WINDOWS_CODESIGN_CERT_BASE64" in workflow
    assert "allow_unsigned_release" in workflow
    assert "Set allow_unsigned_release=true only for an explicitly approved unsigned release" in workflow
    assert "Unsigned release artifact explicitly approved" in workflow
    assert "-RequireCodeSigning" in workflow
    assert "Get-AuthenticodeSignature" in workflow
    assert "SignatureStatus]::Valid" in workflow
    assert workflow.index("Validate Release Notes") < workflow.index(
        "Scan Repository For Secrets"
    )


def test_release_publishes_only_after_the_tests_and_the_build():
    workflow = yaml.safe_load(Path(".github/workflows/release.yml").read_text(encoding="utf-8"))
    jobs = workflow["jobs"]
    scripts = {name: "\n".join(step.get("run", "") for step in job["steps"]) for name, job in jobs.items()}

    assert jobs["publish"]["needs"] == ["tests", "build-release"]
    assert "needs" not in jobs["tests"] and "needs" not in jobs["build-release"]
    assert "python -m pytest -q" in scripts["tests"]
    assert ".\\scripts\\build_release.ps1" in scripts["build-release"]
    assert [name for name, script in scripts.items() if "publish_release.ps1" in script] == ["publish"]
    # The job that runs the tests cannot change the repository.
    assert workflow["permissions"] == {"contents": "read"} and "permissions" not in jobs["tests"]


def test_release_workflow_does_not_interpolate_contexts_inside_shell_scripts():
    workflow_text = Path(".github/workflows/release.yml").read_text(encoding="utf-8")
    workflow = yaml.safe_load(workflow_text)
    shell_steps = [
        step
        for job in workflow["jobs"].values()
        for step in job.get("steps", [])
        if "run" in step
    ]

    assert shell_steps
    assert [
        step.get("name", "<unnamed>")
        for step in shell_steps
        if "${{" in step["run"]
    ] == []


def test_ci_workflow_runs_full_quality_gates():
    workflow = Path(".github/workflows/ci.yml").read_text(encoding="utf-8")
    runtime_requirements = Path("requirements.txt").read_text(encoding="utf-8")
    dev_requirements = Path("requirements-dev.txt").read_text(encoding="utf-8")
    runtime_lock = Path("requirements-lock.txt").read_text(encoding="utf-8")
    dev_lock = Path("requirements-dev-lock.txt").read_text(encoding="utf-8")
    install_script = Path("scripts/install_dev.ps1").read_text(encoding="utf-8")
    test_script = Path("test.bat").read_text(encoding="utf-8")

    assert "pytest" not in runtime_requirements
    assert "ruff" not in runtime_requirements
    assert "-r requirements.txt" in dev_requirements
    assert "pytest>=9.0.3,<10" in dev_requirements
    assert "ruff>=0.15,<1" in dev_requirements
    assert "pip-audit>=2.9,<3" in dev_requirements
    # Several test files at a time: one after another they take five minutes.
    assert "pytest-xdist>=3.8,<4" in dev_requirements
    assert "pytest-xdist==" in dev_lock and "pytest-xdist" not in runtime_lock
    assert "-m pytest -q -n 4 --dist loadfile" in workflow
    assert "-m pytest -q -n 4 --dist loadfile" in test_script
    assert "--hash=sha256:" in runtime_lock
    assert "--hash=sha256:" in dev_lock
    assert "cryptography==50.0.0" in runtime_lock
    assert "pyopenssl==26.4.0" in runtime_lock
    assert "pygments==2.20.0" in runtime_lock
    assert "requirements-dev-lock.txt" in install_script
    assert "requirements-dev-lock.txt" in workflow
    assert "uv pip check" in workflow
    assert "astral-sh/setup-uv@11f9893b081a58869d3b5fccaea48c9e9e46f990" in workflow
    assert 'version: "0.11.29"' in workflow
    assert (
        'checksum: "a047d55651bc3e0ca24595b25ec4cfcb10f9dca9fb56514e661269b37d4fae68"'
        in workflow
    )
    assert "activate-environment: true" in workflow
    assert "python scripts/audit_dependencies.py" in workflow
    assert "python -m ruff check ." in workflow
    assert "python -m compileall -q main.py app netops_suite qa scripts tests" in workflow
    assert "python -m pytest -q" in workflow
    assert "-m pip check" in test_script
    assert "scripts\\audit_dependencies.py" in test_script
    assert "-m ruff check ." in test_script
    assert "-m compileall -q main.py app netops_suite qa scripts tests" in test_script
    assert "-m pytest -q" in test_script


def test_ci_tests_a_commit_once():
    # YAML reads the key "on" as True.
    events = yaml.safe_load(Path(".github/workflows/ci.yml").read_text(encoding="utf-8"))[True]

    # Without the branch a pull request ran twice, and a release tag tested its commit again.
    assert events == {"push": {"branches": ["main"]}, "pull_request": None}


def test_release_scripts_enforce_version_and_immutable_publish_contract():
    build_script = Path("scripts/build_release.ps1").read_text(encoding="utf-8")
    publish_script = Path("scripts/publish_release.ps1").read_text(encoding="utf-8")
    workflow = Path(".github/workflows/release.yml").read_text(encoding="utf-8")

    assert "$semanticVersionPattern" in build_script
    assert "does not match app/version.py version" in build_script
    assert 'ArgumentList "--release-smoke-test"' in build_script
    assert "-WindowStyle Hidden" in build_script
    assert "Packaged executable smoke test failed" in build_script
    assert '"--version-file", $versionInfoPath' in build_script
    assert "function Assert-PathInsideRepository" in build_script
    assert "function Copy-InspectorRuntimePayload" in build_script
    assert "-Source $stagingInspectorRuntimeDir" in build_script
    assert "Inspector runtime cache file leaked into the packaged application" in build_script
    assert (
        "-Source (Join-Path $repoRoot 'netops_suite\\modules\\inspector_runtime')"
        not in build_script
    )
    assert "StringStruct('ProductVersion', '$normalizedVersion')" in build_script
    assert '"NetOpsSuite-portable-$normalizedVersion.zip"' in build_script
    assert "Packaged payload must not contain a data folder" in build_script
    assert "@($installer, $portableZip)" in build_script
    assert '"NetOpsSuite-setup-$normalizedVersion.exe"' in build_script
    assert '$env:LOCALAPPDATA "Programs\\Inno Setup 6\\ISCC.exe"' in build_script
    assert "[string]$TargetCommitish" in publish_script
    assert re.search(r"target_commitish\s*=\s*\$TargetCommitish", publish_script)
    assert "40-character source commit SHA" in publish_script
    assert "Resolve-TagCommitSha" in publish_script
    assert "Get-ReleaseByTag" in publish_script
    assert "releases?per_page=100" in publish_script
    assert "release-by-tag endpoint does not return unpublished drafts" in workflow
    assert "$releaseWasExisting = $null -ne $release" in publish_script
    existing_draft_guard = publish_script.index("if ($releaseWasExisting)")
    new_release_creation = publish_script.index("if (-not $release) {", existing_draft_guard)
    assert existing_draft_guard < new_release_creation
    assert "Existing tag $TagName points to" in publish_script
    assert 'ref = "refs/tags/$TagName"' in publish_script
    assert "Could not create tag $TagName at requested source commit" in publish_script
    assert "for ($attempt = 1; $attempt -le 5; $attempt++)" in publish_script
    assert "Start-Sleep -Seconds 2" in publish_script
    assert "Published tag $TagName does not resolve" in publish_script
    assert "Refusing to upload assets to an already-published release" in publish_script
    assert "Use -AllowAssetReplace only to repair this unpublished draft" in publish_script


def test_installer_and_repository_release_safety_contract():
    installer = Path("installer/netops-suite.iss").read_text(encoding="utf-8")
    gitignore = Path(".gitignore").read_text(encoding="utf-8")
    readme = Path("README.md").read_text(encoding="utf-8")
    integration_readme = Path("README_NETOPS_SUITE.md").read_text(encoding="utf-8")

    assert "MinVersion=10.0.17763" in installer
    assert "CloseApplications=yes" in installer
    assert "RedirectionGuard=yes" in installer
    for secret_pattern in ("*.pfx", "*.p12", "*.pvk", "*.key", "*.pem"):
        assert secret_pattern in gitignore
    assert f"-Version {source_version} -Clean" in readme
    assert "Windows 10 버전 1809(빌드 17763) 이상" in readme
    assert "공식 GitHub 릴리즈는 기본적으로 Windows 코드서명을 필수로 검증" in readme
    assert "allow_unsigned_release" in readme
    assert "75 passed" not in integration_readme


def test_installer_upgrade_cleanup_is_limited_to_registered_app_runtime():
    installer = Path("installer/netops-suite.iss").read_text(encoding="utf-8")
    normalized_installer = installer.casefold()

    assert "[installdelete]" not in normalized_installer
    assert (
        'source: "{#sourcedir}\\netopssuite.exe"; destdir: "{app}"; '
        "flags: ignoreversion"
    ) in normalized_installer
    assert "beforeinstall: rotatemanagedruntime" not in normalized_installer
    assert (
        'source: "{#sourcedir}\\*"; destdir: "{app}"; '
        'excludes: "\\netopssuite.exe"'
    ) in normalized_installer

    for forbidden_target in (
        'name: "{app}"',
        'name: "{app}\\*',
        "{localappdata}",
        "{userappdata}",
        "%localappdata%",
        "\\config",
        "\\logs",
    ):
        assert forbidden_target not in normalized_installer

    assert (
        "Software\\Microsoft\\Windows\\CurrentVersion\\Uninstall\\"
        "{E5B8B0F9-5B63-4A5F-BB0A-89F14E37E7B8}_is1"
    ) in installer
    assert "RegQueryStringValue(" in installer
    assert "HKLM64, NetOpsUninstallKey, 'InstallLocation'" in installer
    assert "HKLM64, NetOpsUninstallKey, 'DisplayVersion'" in installer
    assert "NormalizePath(RegisteredInstallLocation)" in installer
    assert "NormalizePath(ExpandConstant('{app}'))" in installer
    assert "CompareText(RegisteredInstallLocation, CurrentInstallLocation) = 0" in installer
    assert "if not FileExists(ManagedExecutablePath) then" in installer
    assert "IsUnderProgramFiles(CurrentInstallLocation)" in installer
    assert "HasReparsePointInPath(ManagedRuntimePath)" in installer
    assert "HasReparsePointInPath(RuntimeBackupPath)" in installer
    assert "TryCompareSemanticVersions(" in installer
    assert "ComparePrereleaseVersions(" in installer
    assert "IsStrictVersionUpgrade(InstalledVersion)" in installer
    assert "RenameFile(ManagedRuntimePath, RuntimeBackupPath)" in installer
    assert "RenameFile(RuntimeBackupPath, ManagedRuntimePath)" in installer
    assert re.search(
        r"RenameFile\(\s*ManagedExecutablePath,\s*ExecutableBackupPath\s*\)",
        installer,
    )
    assert re.search(
        r"RenameFile\(\s*ExecutableBackupPath,\s*ManagedExecutablePath\s*\)",
        installer,
    )
    assert "'.netops-suite-runtime-backup'" in installer
    assert "'.netops-suite-executable-backup.exe'" in installer
    assert ".netops-suite-runtime-backup-{#AppVersion}" not in installer
    assert "if FileExists(ManagedRuntimePath)" in installer
    assert "if CurStep = ssInstall then" in installer
    assert "RuntimeBackupMarkerTempPath" in installer
    assert "RemoveAbandonedRuntimeMarkerTemp" in installer
    assert "RuntimeBackupInProgressMarkerPath" in installer
    assert "RuntimeBackupCommittedMarkerPath" in installer
    assert "MarkerIncomingVersionMatches(" in installer
    assert "if CurStep = ssDone" in installer
    assert "if RuntimeBackupActive and not InstallCommitted" in installer
    assert "function PrepareToInstall(var NeedsRestart: Boolean): String;" in installer
    assert "if VersionComparison < 0" in installer
    assert "%LOCALAPPDATA%" not in installer
    assert "{localappdata}" not in normalized_installer
    assert "powershell" not in normalized_installer


def test_release_workflow_runs_real_installer_upgrade_transaction_gate():
    workflow = Path(".github/workflows/release.yml").read_text(encoding="utf-8")
    upgrade_test = Path("scripts/test_installer_upgrade.ps1").read_text(encoding="utf-8")

    assert workflow.index(".\\scripts\\test_installer_upgrade.ps1") < workflow.index(
        "- name: Build Installer"
    )
    for scenario in (
        "obsolete.txt",
        "cross-version-recovery",
        "partial-marker-recovery",
        "prerelease-to-stable",
        "failed-upgrade",
        "interrupted-followup-failure",
        "committed-backup-cleanup-retry",
        "untrusted-marker",
        "downgrade",
        "manual-iperf",
        "user-data",
    ):
        assert scenario in upgrade_test
    assert "Installer upgrade transaction integration test passed." in upgrade_test


def test_release_build_bundles_only_existing_repository_data_paths():
    project_root = Path(__file__).resolve().parents[1]
    build_script = (project_root / "scripts" / "build_release.ps1").read_text(encoding="utf-8")
    relative_sources = re.findall(r"-Source \(Join-Path \$repoRoot '([^']+)'\)", build_script)

    assert relative_sources
    missing = [
        source
        for source in relative_sources
        if not (project_root / source.replace("\\", "/")).exists()
    ]
    assert missing == []
    assert "netops_suite/modules/inspector/vendor_profiles" in build_script.replace("\\", "/")


def test_release_build_generates_pyinstaller_spec_outside_the_source_tree():
    build_script = Path("scripts/build_release.ps1").read_text(encoding="utf-8")
    gitignore = Path(".gitignore").read_text(encoding="utf-8")

    assert "*.spec" in gitignore
    assert '"--specpath", $stagingDir' in build_script
    assert "C:/Users/" not in build_script
    assert "C:\\Users\\" not in build_script
