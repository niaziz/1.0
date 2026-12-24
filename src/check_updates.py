import re

import requests

URL = "https://raw.githubusercontent.com/Michele0303/tiktok-live-recorder/main/src/utils/enums.py"


def check_updates() -> bool:
    """
    Tell the user when upstream has a different version.

    Nothing is downloaded over local files: merge upstream with git instead,
    so this fork's changes are kept. Always returns False (keep running).
    """
    from utils.enums import Info

    try:
        response = requests.get(URL, timeout=10)
        response.raise_for_status()
    except requests.RequestException as error:
        print(f"Update check failed: {error}")
        return False

    match = re.search(r'VERSION = "([^"]+)"', response.text)
    if match and match.group(1) != str(Info.VERSION.value):
        print(f"Upstream version {match.group(1)} is available. Merge it with git.")
    return False
