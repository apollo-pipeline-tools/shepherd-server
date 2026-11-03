class NamingError(ValueError):
    """Rules are invalid, or a name/path cannot be built from them.

    Views should translate this to HTTP 400 (bad rules are a server config
    problem, but a missing token for one entity is a data problem).
    """
