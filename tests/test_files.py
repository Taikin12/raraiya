"""Path handling is the security-sensitive part of the file API."""

import pytest

from mi.server import files


@pytest.fixture()
def project(tmp_path):
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "main.py").write_text("print('hi')\n")
    (tmp_path / "notes.md").write_text("# notes\n")
    (tmp_path / ".git").mkdir()
    (tmp_path / ".git" / "config").write_text("x")
    (tmp_path / ".mi").mkdir()
    (tmp_path / "execs").mkdir()
    return tmp_path


def test_normalise_rejects_parent_escapes():
    for bad in ("../x", "a/../../x", "..", "/../etc/passwd"):
        with pytest.raises(files.PathError):
            files.normalise(bad)


def test_normalise_accepts_dot_and_absolute():
    assert files.normalise("") == ""
    assert files.normalise("./a/b") == "a/b"
    assert files.normalise("/a/b") == "a/b"


def test_list_hides_harness_and_vcs_dirs(project):
    names = {e.name for e in files.list_dir(project)}
    assert "src" in names and "notes.md" in names
    assert ".git" not in names and ".mi" not in names and "execs" not in names


def test_read_file_returns_text_and_hash(project):
    data = files.read_file(project, "src/main.py")
    assert data["text"] == "print('hi')\n"
    assert len(data["sha256"]) == 64


def test_read_rejects_binary(project):
    (project / "blob.bin").write_bytes(b"\x00\x01\x02")
    with pytest.raises(files.PathError, match="binary"):
        files.read_file(project, "blob.bin")


def test_read_rejects_oversized(project):
    (project / "big.txt").write_text("x" * (files.MAX_BYTES + 1))
    with pytest.raises(files.PathError, match="limit"):
        files.read_file(project, "big.txt")


def test_read_may_follow_a_symlink_out_of_the_tree(project, tmp_path_factory):
    shared = tmp_path_factory.mktemp("shared")
    (shared / "data.txt").write_text("shared data\n")
    (project / "data").symlink_to(shared, target_is_directory=True)
    assert "data" in {e.name for e in files.list_dir(project)}
    assert files.read_file(project, "data/data.txt")["text"] == "shared data\n"


def test_write_refuses_a_symlink(project, tmp_path_factory):
    outside = tmp_path_factory.mktemp("outside")
    (project / "link.txt").symlink_to(outside / "target.txt")
    with pytest.raises(files.PathError, match="symlink"):
        files.write_file(project, "link.txt", "pwned")


def test_write_inside_the_project_works(project):
    result = files.write_file(project, "src/new.py", "x = 1\n")
    assert result["size"] == 6
    assert (project / "src" / "new.py").read_text() == "x = 1\n"


def test_write_stale_sha_is_rejected(project):
    first = files.write_file(project, "a.txt", "one\n")
    with pytest.raises(files.PathError, match="changed"):
        files.write_file(project, "a.txt", "two\n", expect_sha="0" * 64)
    second = files.write_file(project, "a.txt", "two\n", expect_sha=first["sha256"])
    assert second["size"] == 4
