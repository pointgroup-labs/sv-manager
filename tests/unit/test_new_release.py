import new_release
import yaml
from new_release import add, newest

URL = "https://github.com/a/b/releases/download/v{version}-jito/release-v{version}-jito.tar.bz2"


def release(tag, name=None, **changes):
    asset = {"name": name or f"release-{tag}.tar.bz2", "digest": f"sha256:{tag}"}
    return {"tag_name": tag, "draft": False, "prerelease": False, "assets": [asset], **changes}


def test_the_newest_stable_release_wins():
    releases = [
        release("v4.5.10-jito"),
        release("v4.5.9-jito"),
        release("v5.0.0-rc.1-jito"),  # not marked as a prerelease
        release("v5.0.0-jito", prerelease=True),
        release("v4.6.0-jito", draft=True),
        release("v4.7.0-jito", name="other-v4.7.0-jito.tar.bz2"),
        release("v4.8.0-jito", assets=[{"name": "release-v4.8.0-jito.tar.bz2", "digest": None}]),
    ]
    assert newest(releases, URL) == ("4.5.10", "v4.5.10-jito", "v4.5.10-jito")
    assert newest(releases[2:], URL) is None


def test_the_rest_of_the_file_stays():
    text = "# note\nrelease:\n  url: x\n  default: 4.5.1\n  tested:\n    4.5.1: aa\n"
    text += "source:\n  commits:\n    4.5.1: cc\noptions: {}\n"
    new = add(text, "4.5.2", "bb", "dd")
    assert yaml.safe_load(new)["release"] == {
        "url": "x",
        "default": "4.5.2",
        "tested": {"4.5.2": "bb", "4.5.1": "aa"},
    }
    assert yaml.safe_load(new)["source"] == {"commits": {"4.5.2": "dd", "4.5.1": "cc"}}
    assert new.startswith("# note\n") and new.endswith("options: {}\n")


def test_a_client_without_an_archive():
    releases = [
        release("v26.12.1", prerelease=True),
        release("v26.11.5"),
        release("v26.11.4"),
        release("v0.9-x"),
    ]
    assert newest(releases, None) == ("26.11.5", None, "v26.11.5")
    text = "release:\n  default: 26.11.4\nsource:\n  commits:\n    26.11.4: cc\n"
    new = yaml.safe_load(add(text, "26.11.5", None, "dd"))
    assert new == {
        "release": {"default": "26.11.5"},
        "source": {"commits": {"26.11.5": "dd", "26.11.4": "cc"}},
    }


def test_a_testnet_release_is_skipped_even_unmarked():
    releases = [
        {**release("v26.12.1", prerelease=True), "name": "Firedancer Testnet v26.12.1"},
        {**release("v26.12.0"), "name": "Firedancer Testnet v26.12.0"},
        {**release("v26.11.5"), "name": "Firedancer Mainnet v26.11.5"},
        {**release("v26.11.4"), "name": None},
    ]
    assert newest(releases, None) == ("26.11.5", None, "v26.11.5")


def test_a_listed_version_becomes_the_default_only():
    text = "release:\n  default: 26.11.5\nsource:\n  commits:\n    26.12.1: aa\n    26.11.5: cc\n"
    new = add(text, "26.12.1", None, "aa")
    assert new.count("26.12.1: aa") == 1  # PyYAML would quietly take a duplicate key
    assert yaml.safe_load(new)["release"] == {"default": "26.12.1"}


def test_a_mainnet_fix_below_a_listed_testnet_release(tmp_path, monkeypatch, capsys):
    (tmp_path / "x.yaml").write_text(
        "release:\n  default: 26.11.5\nsource:\n  git: https://github.com/a/b.git\n"
        "  commits:\n    26.12.1: aa\n    26.11.5: cc\n"
    )
    answers = {
        "repos/a/b/releases?per_page=50": [release("v26.12.1", prerelease=True), release("v26.11.6")],
        "repos/a/b/commits/v26.11.6": {"sha": "dd"},
    }
    monkeypatch.setattr(new_release, "CLIENTS", tmp_path)
    monkeypatch.setattr(new_release, "ask", answers.__getitem__)
    monkeypatch.setattr("sys.argv", ["new_release.py", "x"])
    new_release.main()
    assert capsys.readouterr().out == "26.11.6\n"
    assert yaml.safe_load((tmp_path / "x.yaml").read_text())["release"]["default"] == "26.11.6"
