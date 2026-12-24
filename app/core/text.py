"""Text checks shared by settings, the CLI and API validation."""


def encodes_as_utf8(text: str) -> bool:
    """False for text holding lone surrogates, which JSON and POSIX argv/environ allow."""
    try:
        text.encode("utf-8")
    except UnicodeEncodeError:
        return False
    return True
