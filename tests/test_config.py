"""Editing mi.toml must be safe and must not destroy the file's comments."""

import pytest

from mi import config

ORIGINAL = '''# HER project
# Keep these comments; they explain the flags.

[project]
name = "her"      # the directory name may differ
plugin = "her"
result_dir = "runs"

[targets.gpu-box]
kind = "ssh"
host = "gpu-box"
workdir = "~/HER"
prefix = ["wsl.exe", "-d", "Ubuntu", "--", "bash", "-lc"]

[stages.place]
cmd = "python place.py"

[stages.screen]
# 13 minutes per surface is measured, not guessed
cmd = "python screen.py --targets {targets}"
target = "gpu-box"
deps = ["place"]
est_min_per_item = 13
gpu = 1

[stages.dft]
cmd = "bash run_dft.sh"
heavy = true
est_min_per_item = 60
'''


@pytest.fixture()
def project(tmp_path):
    (tmp_path / "mi.toml").write_text(ORIGINAL)
    return tmp_path


def test_view_reports_structure(project):
    view = config.view(project)
    assert view["project"]["name"] == "her"
    assert set(view["stages"]) == {"place", "screen", "dft"}
    assert view["stages"]["screen"]["deps"] == ["place"]
    assert view["stages"]["dft"]["heavy"] is True
    assert view["targets"]["gpu-box"]["kind"] == "ssh"
    assert view["targets"]["local"]["kind"] == "local"


def test_editing_a_stage_preserves_comments(project):
    config.set_stage(project, "screen", {"est_min_per_item": 20})
    text = (project / "mi.toml").read_text()
    assert "# HER project" in text
    assert "# 13 minutes per surface is measured, not guessed" in text
    assert "est_min_per_item = 20" in text
    assert config.view(project)["stages"]["screen"]["est_min_per_item"] == 20


def test_editing_one_stage_leaves_others_byte_identical(project):
    before = (project / "mi.toml").read_text()
    config.set_stage(project, "place", {"est_min_per_item": 1})
    after = (project / "mi.toml").read_text()
    dft_before = before[before.index("[stages.dft]"):]
    dft_after = after[after.index("[stages.dft]"):]
    assert dft_before == dft_after


def test_adding_a_new_stage(project):
    config.set_stage(project, "analyze", {"cmd": "python analyze.py", "deps": ["screen"]})
    view = config.view(project)
    assert view["stages"]["analyze"]["deps"] == ["screen"]
    assert "# HER project" in (project / "mi.toml").read_text()


def test_removing_a_stage_is_refused_while_depended_on(project):
    with pytest.raises(config.ConfigError, match="depends on"):
        config.remove_stage(project, "place")


def test_removing_an_unused_stage(project):
    config.set_stage(project, "scratch", {"cmd": "true"})
    config.remove_stage(project, "scratch")
    assert "scratch" not in config.view(project)["stages"]


def test_deps_accept_a_space_separated_string(project):
    config.set_stage(project, "screen", {"deps": "place surfaces"})
    assert config.view(project)["stages"]["screen"]["deps"] == ["place", "surfaces"]


def test_unknown_target_is_refused(project):
    with pytest.raises(config.ConfigError, match="unknown target"):
        config.set_stage(project, "screen", {"target": "nowhere"})


def test_stage_without_cmd_is_refused(project):
    with pytest.raises(config.ConfigError, match="command"):
        config.set_stage(project, "empty", {"target": "local"})


def test_target_edit_preserves_comments(project):
    config.set_target(project, "gpu-box", {"host": "compute"})
    text = (project / "mi.toml").read_text()
    assert "# HER project" in text
    assert 'host = "compute"' in text
    assert config.view(project)["targets"]["gpu-box"]["host"] == "compute"


def test_removing_a_target_in_use_is_refused(project):
    with pytest.raises(config.ConfigError, match="still uses"):
        config.remove_target(project, "gpu-box")


def test_local_target_cannot_be_removed(project):
    with pytest.raises(config.ConfigError, match="built in"):
        config.remove_target(project, "local")


def test_raw_write_requires_valid_toml(project):
    with pytest.raises(config.ConfigError, match="invalid TOML"):
        config.write_raw(project, "[project\nname =")


def test_raw_write_rejects_a_stale_sha(project):
    view = config.view(project)
    with pytest.raises(config.ConfigError, match="changed"):
        config.write_raw(project, view["raw"] + "\n# changed\n", expect_sha="0" * 64)


def test_raw_write_is_accepted_and_reparsed(project):
    view = config.view(project)
    result = config.write_raw(project, view["raw"] + "\n# tail\n", expect_sha=view["sha256"])
    assert result["changed"]
    assert "# tail" in (project / "mi.toml").read_text()


def test_project_rename(project):
    config.set_project(project, {"name": "HER"} )
    assert config.view(project)["project"]["name"] == "HER"
    assert "# HER project" in (project / "mi.toml").read_text()


def test_round_trip_is_stable(project):
    """Writing what was read must not change the file."""
    view = config.view(project)
    result = config.write_raw(project, view["raw"], expect_sha=view["sha256"])
    assert result["changed"] is False
