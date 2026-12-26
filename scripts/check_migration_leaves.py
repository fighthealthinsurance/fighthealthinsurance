#!/usr/bin/env python3
"""Fail when an app has more than one leaf migration.

Two pull requests that each add the next migration both pass on their own;
once both are merged, Django refuses to migrate ("Conflicting migrations
detected") and every test in every suite errors at database setup, which takes
the sync suite some twenty minutes to report. CI runs this right after
checkout, so the job stops there instead.

It reads the migration files without importing them, so it needs only the
standard library. ``tests/parallel/test_migration_state.py`` asks Django the same
question once everything is installed.
"""

import ast
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
APPS = ("fighthealthinsurance", "fhi_users", "charts")

Node = tuple[str, str]


def _pairs(value: ast.expr) -> list[Node]:
    """The literal ("app", "name") pairs in a list. Anything else, such as
    swappable_dependency(...), cannot name a migration in the same app."""
    pairs = []
    for item in getattr(value, "elts", []):
        try:
            app, name = ast.literal_eval(item)
        except (ValueError, TypeError):
            continue
        pairs.append((app, name))
    return pairs


def _read(path: Path) -> dict[str, list[Node]]:
    """The dependencies and replaces lists of one migration file."""
    found: dict[str, list[Node]] = {"dependencies": [], "replaces": []}
    for cls in ast.parse(path.read_text(encoding="utf-8")).body:
        if not (isinstance(cls, ast.ClassDef) and cls.name == "Migration"):
            continue
        for stmt in cls.body:
            if isinstance(stmt, ast.Assign):
                targets, value = stmt.targets, stmt.value
            elif isinstance(stmt, ast.AnnAssign) and stmt.value is not None:
                targets, value = [stmt.target], stmt.value
            else:
                continue
            for target in targets:
                if isinstance(target, ast.Name) and target.id in found:
                    found[target.id] = _pairs(value)
    return found


def leaf_migrations(app: str, migrations_dir: Path) -> list[str]:
    """Names of the app's migrations that no other one of its own builds on."""
    migrations = {
        path.stem: _read(path)
        for path in migrations_dir.glob("*.py")
        if path.stem[0] not in "_~"
    }
    replaced_by = {
        old: name
        for name, lists in migrations.items()
        for old_app, old in lists["replaces"]
        if old_app == app
    }
    # The originals of a squash may still sit beside it. One building on another
    # is not something building on the squash.
    built_on = {
        replaced_by.get(dep, dep)
        for name, lists in migrations.items()
        for dep_app, dep in lists["dependencies"]
        if dep_app == app and replaced_by.get(dep, dep) != replaced_by.get(name, name)
    }
    return sorted(set(migrations) - built_on - set(replaced_by))


def main(root: Path = REPO_ROOT) -> int:
    status = 0
    for app in APPS:
        leaves = leaf_migrations(app, root / app / "migrations")
        if len(leaves) > 1:
            status = 1
            print(
                f"{app} has conflicting migrations, nothing builds on any of: "
                f"{', '.join(leaves)}. Renumber one to depend on the other, or "
                "run `python manage.py makemigrations --merge`."
            )
    if status == 0:
        print("One leaf migration per app.")
    return status


if __name__ == "__main__":
    sys.exit(main())
