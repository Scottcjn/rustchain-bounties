import subprocess
import pytest
import scripts.docstring_gate as gate

def test_add_labels_failure_exits_non_zero(monkeypatch):
    """
    Ensures that if label application fails (non-zero return code),
    the gate catches it, refuses to post the verified comment, and returns non-zero.
    """
    original_run = subprocess.run

    def mock_subprocess_run(args, *pargs, **kwargs):
        # If the command is trying to edit/add labels, simulate a failure
        if "edit" in args or "--add-label" in args:
            return subprocess.CompletedProcess(args=args, returncode=1, stdout="", stderr="API Rate Limited / Error")
        return original_run(args, *pargs, **kwargs)

    monkeypatch.setattr(subprocess, "run", mock_subprocess_run)

    # Track whether the comment invocation occurs
    comment_posted = False

    def mock_run_with_comment_tracking(args, *pargs, **kwargs):
        nonlocal comment_posted
        if "comment" in args:
            comment_posted = True
        return mock_subprocess_run(args, *pargs, **kwargs)

    monkeypatch.setattr(subprocess, "run", mock_run_with_comment_tracking)

    exit_code = gate.main()

    # Assertions
    assert exit_code != 0, "Gate must exit with a non-zero status code on label failure"
    assert not comment_posted, "Verified/Queued comment must NOT be posted if labels fail to apply"