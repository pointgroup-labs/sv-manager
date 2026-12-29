import os

import pytest
from prune import unused

RELEASE = "jito-4.5.2-0123456789ab"


@pytest.fixture
def root(tmp_path):
    """A host with an old and a running bundle, each with its release, and a download in progress."""
    root = tmp_path / "sv"
    for bundle, release in (("old", "jito-4.5.1-0123456789ab"), ("running", RELEASE)):
        (root / "bundles" / bundle).mkdir(parents=True)
        (root / "bundles" / bundle / "start.sh").write_text(
            f"exec {root}/releases/{release}/bin/agave-validator\n"
        )
        (root / "releases" / release / "bin").mkdir(parents=True)
    (root / "releases" / ".partial-x").mkdir()
    os.symlink("bundles/running", root / "current")
    (tmp_path / "units").mkdir()
    return root


def names(found, root):
    return [str(path.relative_to(root)) for path in found]


def test_what_no_link_and_no_unit_names_goes(root, tmp_path):
    found = unused(root, "running", [], tmp_path / "units", [])
    assert names(found, root) == ["bundles/old", "releases/jito-4.5.1-0123456789ab"]


def test_previous_keeps_its_bundle_and_release(root, tmp_path):
    os.symlink("bundles/old", root / "previous")
    assert unused(root, "running", [], tmp_path / "units", []) == []


def test_the_bundle_being_staged_counts_before_it_is_written(root, tmp_path):
    files = [f"exec {root}/releases/jito-4.5.1-0123456789ab/bin/agave-validator"]
    assert names(unused(root, "new", files, tmp_path / "units", []), root) == ["bundles/old"]


def test_units_and_running_programs_keep_theirs(root, tmp_path):
    for name in ("bam-boost-0123456789ab", "alloy-1.0.0", "orphan"):
        (root / "releases" / name).write_text("")
    (tmp_path / "units" / "sv-bam-boost.service").write_text(
        f"ExecStart=x --cli {root}/releases/bam-boost-0123456789ab"
    )
    running = [f"{root}/releases/alloy-1.0.0", "/usr/bin/python3"]
    found = names(unused(root, "running", [], tmp_path / "units", running), root)
    assert found == ["bundles/old", "releases/jito-4.5.1-0123456789ab", "releases/orphan"]


def test_a_root_written_another_way_still_keeps_what_runs(root, tmp_path):
    """sv_root with a slash at the end in the templates, and a link to the root for the processes."""
    (tmp_path / "link").symlink_to(root)
    (root / "releases" / "bam-boost-0123456789ab").write_text("")
    unit = f"ExecStart=x --cli {root}//releases/bam-boost-0123456789ab"
    (tmp_path / "units" / "sv-bam-boost.service").write_text(unit)
    running = [f"{tmp_path}/link/releases/jito-4.5.1-0123456789ab/bin/agave-validator"]
    found = unused(f"{tmp_path}/link/", "running", [], tmp_path / "units", running)
    assert names(found, tmp_path / "link") == ["bundles/old"]
