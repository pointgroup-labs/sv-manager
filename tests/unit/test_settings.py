import pytest
from settings import digest_files, misspelled


def test_known_and_foreign_names_pass():
    assert misspelled(["sv_builder", "sv_confirm", "ansible_host", "my_variable"]) == []


@pytest.mark.parametrize("name", ["sv_buildr", "sv_code", "sv_plan", "sv_host_code"])
def test_unknown_and_internal_names_are_refused(name):
    assert misspelled([name])[0].startswith(f"{name} is unknown")


def test_files_count_by_content_and_not_by_place(tmp_path):
    for place in ("one", "two"):
        (tmp_path / place / "sub").mkdir(parents=True)
        (tmp_path / place / "sub" / "file").write_text("text")
    one, two = digest_files([tmp_path / "one"]), digest_files([tmp_path / "two"])
    assert one == two
    (tmp_path / "two" / "sub" / "file").write_text("other")
    assert digest_files([tmp_path / "two"]) != one


def test_a_linked_directory_counts(tmp_path):
    (tmp_path / "real").mkdir()
    (tmp_path / "real" / "file").write_text("text")
    (tmp_path / "used").mkdir()
    (tmp_path / "used" / "link").symlink_to(tmp_path / "real")
    before = digest_files([tmp_path / "used"])
    (tmp_path / "real" / "file").write_text("other")
    assert digest_files([tmp_path / "used"]) != before
