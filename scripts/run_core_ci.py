"""Run the reproducible, isolated portions of Puzzary's core validation suite."""
from __future__ import annotations

import argparse
import os
import subprocess
import sys
import tempfile
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
from bootstrap_official_plugins import install as install_official_plugins

CHECK_GROUPS: dict[str, tuple[tuple[str, ...], ...]] = {
    "portable": (
        ("-m", "compileall", "-q", "app", "migrations", "scripts"),
        ("scripts/verify_documentation.py",),
        ("scripts/verify_schema_migrations.py",),
        ("scripts/verify_group_guest_migration.py",),
        ("scripts/verify_release_metadata.py",),
        ("scripts/verify_server_demo.py",),
        ("scripts/verify_core_updates.py",),
        ("scripts/verify_module_ownership.py",),
        ("scripts/verify_branding.py",),
        ("scripts/verify_minesweeper.py",),
        ("scripts/verify_nonogram.py",),
        ("scripts/verify_takuzu.py",),
        ("scripts/verify_external_plugins.py",),
    ),
    "security": (
        ("scripts/verify_first_run_admin.py",),
        ("scripts/verify_setup_wizard.py",),
        ("scripts/verify_demo_mode.py",),
        ("scripts/verify_solution_privacy.py",),
        ("scripts/verify_social_previews.py",),
        ("scripts/verify_guest_links.py",),
        ("scripts/verify_library_previews.py",),
        ("scripts/verify_puzzle_collections.py",),
        ("scripts/verify_oidc.py",),
        ("scripts/verify_public_registration.py",),
        ("scripts/verify_web_errors.py",),
        ("scripts/verify_admin_performance.py", "--samples", "3", "--browser"),
        ("scripts/verify_native_auth.py",),
        ("scripts/verify_server_backups.py",),
        ("scripts/verify_transport_security.py",),
        ("scripts/verify_pwa.py",),
        ("scripts/verify_responsive_navigation.py",),
        ("scripts/verify_group_moderation.py",),
        ("scripts/verify_scheduled_publication.py",),
        ("scripts/verify_group_action_history.py",),
        ("scripts/verify_group_teams.py",),
        ("scripts/verify_puzzle_revisions.py",),
        ("scripts/verify_completion_rewards.py",),
        ("scripts/verify_offline_puzzles.py",),
        ("scripts/verify_word_search_grid.py",),
    ),
    "plugins": (
        ("scripts/verify_plugin_management.py",),
    ),
    "visual-smoke": (
        ("scripts/verify_visual_matrix.py", "--mode", "smoke"),
    ),
    "visual-full": (
        ("scripts/verify_visual_matrix.py", "--mode", "full"),
    ),
    "postgres": (
        ("scripts/verify_permissions.py",),
    ),
}


def run_group(group: str, *, update_visual_baselines: bool = False) -> None:
    checks = CHECK_GROUPS[group]
    with tempfile.TemporaryDirectory(prefix=f"puzzary-ci-{group}-") as temporary:
        group_root = Path(temporary)
        plugin_root = group_root / "official-plugins"
        archive_directory = os.getenv("PUZZARY_OFFICIAL_PLUGIN_ARCHIVE_DIR", "").strip()
        install_official_plugins(plugin_root, Path(archive_directory) if archive_directory else None)
        for index, configured_arguments in enumerate(checks, start=1):
            arguments = list(configured_arguments)
            if update_visual_baselines and group.startswith("visual-"):
                arguments.append("--update-baselines")
            check_root = group_root / f"{index:02d}"
            check_root.mkdir()
            environment = os.environ.copy()
            environment.update({
                "PYTHONPATH": str(ROOT),
                "PUZZARY_QA_ROOT": str(check_root),
                "PUZZARY_PLUGIN_DIR": str(plugin_root),
                "PUZZARY_CORE_UPDATE_CHECKS": "false",
                "PYTHONPYCACHEPREFIX": str(check_root / "pycache"),
                "TEMP": str(check_root),
                "TMP": str(check_root),
                "TMPDIR": str(check_root),
            })
            scripts_directory = str(Path(sys.executable).resolve().parent)
            environment["PATH"] = scripts_directory + os.pathsep + environment.get("PATH", "")
            if group == "postgres":
                environment.setdefault(
                    "PERMISSIONS_QA_DATABASE",
                    f"sqlite:///{(check_root / 'permissions.sqlite').as_posix()}",
                )
            label = " ".join(arguments)
            print(f"\n==> [{group}] {label}", flush=True)
            subprocess.run(
                [sys.executable, *arguments],
                cwd=ROOT,
                env=environment,
                check=True,
            )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("group", choices=sorted(CHECK_GROUPS))
    parser.add_argument(
        "--update-visual-baselines",
        action="store_true",
        help="Replace approved screenshots while running a visual group; review every changed image before committing.",
    )
    args = parser.parse_args()
    if args.update_visual_baselines and not args.group.startswith("visual-"):
        parser.error("--update-visual-baselines is only valid for visual-smoke or visual-full")
    run_group(args.group, update_visual_baselines=args.update_visual_baselines)


if __name__ == "__main__":
    main()
