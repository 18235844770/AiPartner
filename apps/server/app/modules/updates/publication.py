import re


def inspect_badging(output: str) -> tuple[int, str]:
    match = re.search(r"^package: name='([^']+)' versionCode='([0-9]+)' versionName='([^']+)'", output, re.MULTILINE)
    if not match or match[1] != "com.ailove.companion":
        raise ValueError("APK package identity mismatch")
    return int(match[2]), match[3]
