import os
import stat
import textwrap

import pytest

import logfiles


def _fake_owlet(tmp_path, body: str) -> str:
    """A stand-in for the owlet binary: argv is <hoot> <out> -f wpilog."""
    path = tmp_path / "owlet"
    path.write_text("#!/bin/sh\n" + textwrap.dedent(body))
    path.chmod(path.stat().st_mode | stat.S_IEXEC)
    return str(path)


@pytest.fixture
def dirs(tmp_path):
    logs = tmp_path / "logs"
    logs.mkdir()
    hoot = tmp_path / "MNMI2_Q62_kachow_2026-04-11_14-29-13.hoot"
    hoot.write_bytes(b"hoot")
    return str(logs), str(hoot)


def test_file_name_parsing():
    info = logfiles.get_info_from_log_name("MNMI2_Q62_kachow_2026-04-11_14-29-13.wpilog")
    assert (info["event"], info["matchInfo"]) == ("MNMI2", "Q62")
    assert info["dt"].utctimetuple()[:6] == (2026, 4, 11, 14, 29, 13)
    seg = logfiles.get_info_from_log_name("MNMI2_Q62_kachow_2026-04-11_14-29-13.2.wpilog")
    assert seg["dt"] == info["dt"] and seg["matchInfo"] == "Q62"
    serial = logfiles.get_info_from_log_name("247B94A646324B532020204A0F2C12FF_2026-03-05_00-33-23.wpilog")
    assert serial["dt"] is not None and serial["event"] is None
    assert logfiles.get_info_from_log_name("garbage.wpilog")["dt"] is None


def test_rio_names():
    assert logfiles.is_rio_filename("NDGF_E6_rio_2026-03-14_19-24-56.hoot")
    assert logfiles.is_rio_filename("/x/rio_2026-03-14_19-24-56.hoot")
    assert not logfiles.is_rio_filename("NDGF_E6_kachow_2026-03-14_19-24-56.hoot")


def test_successful_conversion_is_moved_into_place(tmp_path, dirs):
    logs, hoot = dirs
    owlet = _fake_owlet(tmp_path, 'printf WPILOG > "$2"\n')
    outs = logfiles.convert_hoot(owlet, hoot, logs)
    assert [os.path.basename(p) for p in outs] == ["MNMI2_Q62_kachow_2026-04-11_14-29-13.wpilog"]
    assert sorted(os.listdir(logs)) == ["MNMI2_Q62_kachow_2026-04-11_14-29-13.wpilog"]


def test_failed_conversion_leaves_nothing_behind(tmp_path, dirs):
    # Review issue 7: owlet used to write straight to the final name, so a
    # killed or failed run left a truncated file that was analysed as complete.
    logs, hoot = dirs
    owlet = _fake_owlet(tmp_path, 'printf WPI > "$2"\nexit 3\n')
    assert logfiles.convert_hoot(owlet, hoot, logs) == []
    assert os.listdir(logs) == []


def test_killed_conversion_is_not_mistaken_for_a_finished_one(tmp_path, dirs):
    logs, hoot = dirs
    killed = _fake_owlet(tmp_path, 'printf WPI > "$2"\nkill -9 $$\n')
    assert logfiles.convert_hoot(killed, hoot, logs) == []
    good = _fake_owlet(tmp_path, 'printf WPILOG-complete > "$2"\n')
    outs = logfiles.convert_hoot(good, hoot, logs)
    assert open(outs[0]).read() == "WPILOG-complete"


def test_segment_files_are_returned_with_the_primary(tmp_path, dirs):
    # Review issue 9: only the first output path was analysed.
    logs, hoot = dirs
    owlet = _fake_owlet(tmp_path, '''
        printf A > "$2"
        base="${2%.wpilog}"
        printf B > "$base.2.wpilog"
        printf C > "$base.3.wpilog"
    ''')
    outs = [os.path.basename(p) for p in logfiles.convert_hoot(owlet, hoot, logs)]
    assert outs == [
        "MNMI2_Q62_kachow_2026-04-11_14-29-13.wpilog",
        "MNMI2_Q62_kachow_2026-04-11_14-29-13.2.wpilog",
        "MNMI2_Q62_kachow_2026-04-11_14-29-13.3.wpilog",
    ]
    # A second call finds the finished set and does not run owlet again.
    assert len(logfiles.convert_hoot("/nonexistent/owlet", hoot, logs)) == 3


def test_missing_owlet_is_a_failure_not_an_exception(dirs):
    logs, hoot = dirs
    assert logfiles.convert_hoot("/nonexistent/owlet", hoot, logs) == []
    assert os.listdir(logs) == []


def test_stale_conversion_directories_are_removed(tmp_path):
    logs = tmp_path / "logs"
    (logs / ".convert-foo-abc").mkdir(parents=True)
    (logs / ".convert-foo-abc" / "foo.wpilog").write_text("partial")
    (logs / "keep.wpilog").write_text("x")
    assert logfiles.cleanup_stale_conversions(str(logs)) == 1
    assert os.listdir(logs) == ["keep.wpilog"]


def test_rio_and_failed_hoots_are_kept_not_deleted(tmp_path):
    archive = tmp_path / "robot-logs"
    rio = tmp_path / "NDGF_E6_rio_2026-03-14_19-24-56.hoot"
    rio.write_bytes(b"r")
    bad = tmp_path / "NDGF_E6_kachow_2026-03-14_19-24-56.hoot"
    bad.write_bytes(b"b")
    dest_rio = logfiles.archive_rio_hoot(str(rio), str(archive))
    dest_bad = logfiles.quarantine_failed_hoot(str(bad), str(archive))
    assert dest_rio == str(archive / "rio" / "NDGF_E6_rio_2026-03-14_19-24-56.hoot")
    assert os.path.basename(dest_bad) == "NDGF_E6_kachow_2026-03-14_19-24-56_failed-conversion.hoot"
    assert not rio.exists() and not bad.exists()
    # A second file of the same name does not overwrite the first.
    bad.write_bytes(b"b2")
    second = logfiles.quarantine_failed_hoot(str(bad), str(archive))
    assert second != dest_bad and os.path.exists(dest_bad)
