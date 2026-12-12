import subprocess
import sys

class GhError(Exception):
    """Raised when a GitHub CLI operation fails."""
    pass


def add_labels(*names: str) -> None:
    """
    Applies one or more labels to the current issue/PR.
    Raises GhError if any label application fails, ensuring we never 
    fail silently or leave the claim in an inconsistent state.
    """
    for n in names:
        r = subprocess.run(["gh", "issue", "edit", "--add-label", n], capture_output=True, text=True)
        if r.returncode != 0:
            print(f"::error::Failed to apply label '{n}': {r.stderr.strip()}", file=sys.stderr)
            raise GhError(f"Could not apply label {n}")


def main() -> int:
    # --- [Existing validation logic goes here] ---
    
    # Attempt to apply required payout and verification labels
    try:
        add_labels("bounty-eligible", "docstring-verified")
    except GhError as e:
        print(f"::error::Docstring gate aborted due to label error: {e}", file=sys.stderr)
        # Exit non-zero immediately; do NOT post the payout-queued comment
        return 1

    # Only post the queue/verified comment once labels are confirmed applied
    comment_res = subprocess.run(
        ["gh", "issue", "comment", "--body", "Docstring gate: verified ... Queued for payout."],
        capture_output=True,
        text=True
    )
    if comment_res.returncode != 0:
        print(f"::error::Failed to post verified comment: {comment_res.stderr.strip()}", file=sys.stderr)
        return 1

    print("verified and labels applied successfully.")
    return 0


if __name__ == "__main__":
    sys.exit(main())