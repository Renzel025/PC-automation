import subprocess

def ai_verify_screenshot(image_path, context, timeout=60):
    """
    Uses the locally-authenticated Claude Code CLI (`claude -p`) as a secondary
    verifier when a selector-based check reports failure, to confirm it's a real
    failure and not just a selector/timing miss.
    Returns (verdict, reason) - verdict is "PASS", "FAIL", or None if the check
    itself couldn't run (binary missing, timeout, unparseable reply). Callers should
    treat None the same as FAIL, since the original selector check already failed.
    """
    prompt = (
        f"Read the image at {image_path}. {context} "
        "Answer with exactly one word first: PASS or FAIL, then a one-sentence reason."
    )
    try:
        result = subprocess.run(
            ["claude", "-p", prompt],
            capture_output=True, text=True, timeout=timeout
        )
        output = result.stdout.strip()
        upper = output.upper()
        if upper.startswith("PASS"):
            return "PASS", output
        if upper.startswith("FAIL"):
            return "FAIL", output
        return None, output or result.stderr.strip()
    except Exception as e:
        return None, str(e)
