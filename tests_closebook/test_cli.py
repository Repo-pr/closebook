"""The closebook command, end to end on a sample folder."""
import pytest

from closebook.cli import main


def run(capsys, *args):
    main(list(args))
    return capsys.readouterr().out


def test_month_from_the_command_line(tmp_path, capsys):
    d = str(tmp_path / "data")
    assert "synthetic" in run(capsys, "--data", d, "sample")
    out = run(capsys, "--data", d, "close", "--as-of", "2026-11-30", "-v")
    assert "120 invoices" in out and "AMBIGUOUS_MATCH" in out
    pay = next(line.split()[1] for line in out.splitlines() if line.startswith("UNMATCHED_PAYMENT"))
    run(capsys, "--data", d, "resolve", "not-revenue", pay, "--note", "owner transfer")
    out2 = run(capsys, "--data", d, "close", "--as-of", "2026-11-30", "-v")
    assert pay not in out2 and "1 excluded" in out2
    run(capsys, "--data", d, "resolve", "undo", pay)
    assert pay in run(capsys, "--data", d, "close", "--as-of", "2026-11-30", "-v")
    out3 = run(capsys, "--data", d, "pack", "--out", str(tmp_path / "pack"), "--as-of", "2026-11-30")
    assert (tmp_path / "pack" / "gstr1_exports.csv").exists() and "Month close" in out3


def test_import_refuses_bad_file_cleanly(tmp_path, capsys):
    d = str(tmp_path / "data")
    run(capsys, "--data", d, "init")
    bad = tmp_path / "odd.csv"
    bad.write_text("When,What\n1,2\n")
    with pytest.raises(SystemExit) as e:
        main(["--data", d, "import", "bank", str(bad)])
    assert "no column" in str(e.value)


def test_sync_without_keys_is_a_clear_message(tmp_path):
    with pytest.raises(SystemExit) as e:
        main(["--data", str(tmp_path / "d"), "--env", str(tmp_path), "sync", "--from", "2026-11-01", "--to", "2026-11-02"])
    assert "no Razorpay keys" in str(e.value)
