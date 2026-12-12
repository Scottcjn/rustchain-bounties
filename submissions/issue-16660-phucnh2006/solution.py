import json
import subprocess
import sys

class GhError(Exception):
    """Raised when the GitHub CLI fails or returns unparseable output."""
    pass

def gh(args):
    """Run a gh command and return stdout. Raises GhError on non-zero exit."""
    try:
        result = subprocess.run(
            ["gh"] + args,
            capture_output=True,
            text=True,
            check=True
        )
        return result.stdout
    except subprocess.CalledProcessError as e:
        stderr_snippet = e.stderr.strip() if e.stderr else "<no stderr>"
        raise GhError(f"gh command failed with exit code {e.returncode}: {stderr_snippet}") from e

def _list(extra):
    """
    Fetch and parse JSON list output from gh.
    Fails closed (raises GhError) if the output is malformed, even if exit code is 0.
    """
    stdout = gh(extra)
    
    raw = stdout.strip()
    if not raw:
        return []

    try:
        data = json.loads(raw)
        if not isinstance(data, list):
            raise GhError(f"Expected JSON list from gh, got {type(data).__name__}: {raw[:100]}...")
        return data
    except json.JSONDecodeError as e:
        diagnostic = raw[:200] if len(raw) <= 200 else raw[:200] + "... [truncated]"
        raise GhError(
            f"Failed to parse JSON output from GitHub CLI (exit 0 was returned, but output was malformed).\n"
            f"JSONDecodeError: {e}\n"
            f"Received stdout snippet:\n{diagnostic}"
        ) from e