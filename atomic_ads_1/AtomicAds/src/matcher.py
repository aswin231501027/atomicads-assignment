"""Find the most specific target using the assignment's slash-boundary rule."""


def find_matched_target(url, targets):
    """Return the longest matching target, or None if no target matches.

    A target matches only an identical URL or a prefix followed by '/'.
    Looking up the URL and its path prefixes in a set also keeps subdomains
    separate and avoids checking every target individually.
    """
    candidate = url
    while candidate:
        if candidate in targets:
            return candidate
        if '/' not in candidate:
            break
        candidate = candidate.rsplit('/', 1)[0]
    return None
