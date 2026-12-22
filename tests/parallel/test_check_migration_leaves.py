"""scripts/check_migration_leaves.py stops CI early on conflicting migrations.

It reads the files without Django, so it runs before anything is installed.
These pin what it calls a conflict, and that it agrees with Django here.
"""

import pytest
from django.db.migrations.loader import MigrationLoader

from scripts import check_migration_leaves


def write_migration(directory, name, dependencies=(), replaces=()):
    directory.mkdir(parents=True, exist_ok=True)
    (directory / f"{name}.py").write_text(
        "from django.conf import settings\n"
        "from django.db import migrations\n\n\n"
        "class Migration(migrations.Migration):\n"
        f"    replaces = {list(replaces)!r}\n"
        "    dependencies = [\n"
        "        migrations.swappable_dependency(settings.AUTH_USER_MODEL),\n"
        + "".join(f"        {dep!r},\n" for dep in dependencies)
        + "    ]\n"
        "    operations = []\n"
    )


@pytest.fixture
def app(tmp_path):
    """An app folder whose first two migrations follow one another."""
    write_migration(tmp_path, "0001_initial")
    write_migration(tmp_path, "0002_a", [("app", "0001_initial")])
    (tmp_path / "__init__.py").write_text("")
    return tmp_path


def test_a_straight_line_of_migrations_has_one_leaf(app):
    assert check_migration_leaves.leaf_migrations("app", app) == ["0002_a"]


def test_two_migrations_on_the_same_parent_are_both_leaves(app):
    write_migration(app, "0002_b", [("app", "0001_initial")])
    assert check_migration_leaves.leaf_migrations("app", app) == ["0002_a", "0002_b"]


def test_a_merge_migration_settles_the_conflict(app):
    write_migration(app, "0002_b", [("app", "0001_initial")])
    write_migration(app, "0003_merge", [("app", "0002_a"), ("app", "0002_b")])
    assert check_migration_leaves.leaf_migrations("app", app) == ["0003_merge"]


def test_another_apps_dependency_does_not_hide_a_leaf(app):
    write_migration(app, "0002_b", [("app", "0001_initial"), ("other", "0002_a")])
    assert check_migration_leaves.leaf_migrations("app", app) == ["0002_a", "0002_b"]


def test_a_dependency_on_a_replaced_name_counts_for_its_replacement(app):
    write_migration(app, "0003_new", [("app", "0002_a")], replaces=[("app", "0003_old")])
    write_migration(app, "0004_c", [("app", "0003_old")])
    assert check_migration_leaves.leaf_migrations("app", app) == ["0004_c"]


def test_a_squash_beside_its_originals_does_not_hide_a_conflict(app):
    write_migration(app, "0003_a", [("app", "0002_a")])
    write_migration(
        app,
        "0002_squashed",
        [("app", "0001_initial")],
        replaces=[("app", "0002_a"), ("app", "0003_a")],
    )
    write_migration(app, "0002_b", [("app", "0001_initial")])
    assert check_migration_leaves.leaf_migrations("app", app) == ["0002_b", "0002_squashed"]


def test_a_conflict_fails_and_names_both_migrations(tmp_path, capsys):
    first = check_migration_leaves.APPS[0]
    folder = tmp_path / first / "migrations"
    write_migration(folder, "0001_a")
    write_migration(folder, "0001_b")
    assert check_migration_leaves.main(tmp_path) == 1
    assert f"{first} has conflicting migrations, nothing builds on any of: 0001_a, 0001_b" in (
        capsys.readouterr().out
    )


@pytest.mark.parametrize("label", check_migration_leaves.APPS)
def test_it_finds_the_leaf_django_finds(label):
    graph = MigrationLoader(None, ignore_no_migrations=True).graph
    assert check_migration_leaves.leaf_migrations(
        label, check_migration_leaves.REPO_ROOT / label / "migrations"
    ) == sorted(name for _, name in graph.leaf_nodes(label))
