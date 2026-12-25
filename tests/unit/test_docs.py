"""The instructions for people and agents must match the code."""

import pathlib
import re

ROOT = pathlib.Path(__file__).parents[2]
DOCUMENTS = [*ROOT.glob("*.md"), *ROOT.glob("docs/*.md"), *ROOT.glob("skills/*/SKILL.md")]
CODE = [
    p for d in ("playbooks", "roles", "plugins") for p in (ROOT / d).rglob("*") if p.suffix in (".yml", ".py")
]


def test_every_command_exists():
    makefiles = (ROOT / "Makefile").read_text() + (ROOT / "sv.mk").read_text()
    targets = set(re.findall(r"^([a-z0-9-]+):", makefiles, re.M))
    for path in DOCUMENTS:
        used = set(re.findall(r"(?:`|^)make ([a-z0-9-]+)", path.read_text(), re.M))
        assert not used - targets, path


def test_every_variable_exists():
    specs = "".join(path.read_text() for path in ROOT.glob("roles/*/meta/argument_specs.yml"))
    for path in DOCUMENTS:
        used = set(re.findall(r"\bsv_[a-z_]*[a-z]\b", path.read_text())) - {"sv_manager", "sv_plan"}
        assert not {name for name in used if f"{name}:" not in specs}, path


def test_every_reason_is_documented():
    text = "\n".join(path.read_text() for path in CODE)
    used = set(re.findall(r"""(?:sv_refusal: |refusal=["']|reason = ["']|Problem\(\s*["'])([a-z_]+)""", text))
    listed = (ROOT / "docs/agents.md").read_text().partition("## Reasons")[2].partition("##")[0]
    assert used == set(re.findall(r"^\| `([a-z_]+)` \|", listed, re.M)) - {"reason"}


def test_the_skill_follows_the_format():
    for path in ROOT.glob("skills/*/SKILL.md"):
        _, header, body = path.read_text().split("---\n", 2)
        fields = dict(line.split(": ", 1) for line in header.splitlines())
        assert fields["name"] == path.parent.name
        assert len(fields["description"]) <= 1024
        assert len(body.splitlines()) < 500
        for link in (ROOT / ".agents/skills", ROOT / ".claude/skills"):
            assert (link / path.parent.name / "SKILL.md").samefile(path)
