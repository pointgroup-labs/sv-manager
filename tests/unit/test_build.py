from build import choose, explain, numbers, pinned


def test_numbers():
    assert numbers("0-2,8\n") == {0, 1, 2, 8}


def test_only_a_programs_thread_on_one_cpu_counts_as_pinned(tmp_path):
    for pid, command, cpus in ((1, "validator", ["0-7", "3"]), (2, "", ["5"]), (3, "shell", ["0-7"])):
        for tid, allowed in enumerate(cpus):
            task = tmp_path / str(pid) / "task" / str(tid)
            task.mkdir(parents=True)
            (task / "status").write_text(f"Name:\tx\nCpus_allowed_list:\t{allowed}\n")
        (tmp_path / str(pid) / "cmdline").write_text(command)
    assert pinned(tmp_path) == {3}


def test_a_build_keeps_away_from_a_validator():
    online = set(range(16))
    assert choose(online, {0, 8}, validator_runs=False) == sorted(online)
    assert choose(online, {0, 8, 14, 15}, validator_runs=True) == [11, 12, 13]
    assert choose({0, 1}, {0}, validator_runs=True) == [1]
    assert choose({0, 1}, {0, 1}, validator_runs=True) == []


def test_a_failed_build_is_explained_without_source_lines(tmp_path):
    log = tmp_path / "log"
    log.write_text(
        "   Compiling x\nerror[E0308]: mismatched types\n  --> core/src/a.rs:7:5\n   |\n"
        '7  |     error!("secret");\n   |     ^^^ error: expected `u8`\n+ error secret\n'
    )
    text = explain(log)
    assert "E0308" in text and "core/src/a.rs:7:5" in text
    assert "secret" not in text
