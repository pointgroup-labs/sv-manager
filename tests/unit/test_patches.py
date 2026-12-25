import subprocess

import pytest
from patches import PatchError, read, try_on


@pytest.fixture
def source(tmp_path):
    """A repository with one file, and patches that build on each other."""
    root = tmp_path / "client"
    (root / "src").mkdir(parents=True)
    (root / "src/main.rs").write_text("one\ntwo\nthree\n")

    def git(*arguments):
        command = ["git", "-C", root, "-c", "user.name=t", "-c", "user.email=t@t", *arguments]
        return subprocess.run(command, check=True, capture_output=True, text=True).stdout.strip()

    git("init", "--quiet")
    git("add", ".")
    git("commit", "--quiet", "--message", "x")
    head = "--- a/src/main.rs\n+++ b/src/main.rs\n@@ -1,3 +1,3 @@\n one\n"
    (tmp_path / "first.patch").write_text(f"{head}-two\n+2\n three\n")
    (tmp_path / "second.patch").write_text(f"{head}-2\n+zwei\n three\n")
    return {"git": f"file://{root}", "commit": git("rev-parse", "HEAD")}


def test_patches_apply_in_their_order(source, tmp_path):
    try_on({**source, "patches": read(["first", "second"], tmp_path)})
    with pytest.raises(PatchError, match="The patch second does not apply(.|\n)*src/main.rs"):
        try_on({**source, "patches": read(["second", "first"], tmp_path)})


def test_an_unreachable_source_is_not_a_bad_patch(source, tmp_path):
    with pytest.raises(OSError, match="cannot fetch"):
        try_on({**source, "commit": "0" * 40, "patches": read(["first"], tmp_path)})


@pytest.mark.parametrize("names", [["missing"], ["../first"], ["first", "first"]])
def test_a_wrong_name_is_refused(source, tmp_path, names):
    with pytest.raises(PatchError, match="sv_patches"):
        read(names, tmp_path)


def test_a_failure_does_not_quote_the_patch(source, tmp_path):
    text = (tmp_path / "second.patch").read_text().replace("+zwei", "+secret   ")
    (tmp_path / "second.patch").write_text(text)
    with pytest.raises(PatchError) as error:
        try_on({**source, "patches": read(["second"], tmp_path)})
    assert "src/main.rs" in str(error.value) and "secret" not in str(error.value)
