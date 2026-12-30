class InvalidNamespaceNameError(Exception):
    """A new namespace may not use this name.

    Raised by whichever create call would have made the namespace, so floware
    turns it into a 400 in one exception handler rather than in every route.
    """


class NamespaceNotFoundError(Exception):
    """The namespace something was written to does not exist.

    Raised in preference to letting the foreign key fail, which would surface as
    an opaque IntegrityError and a 500. The caller almost always mistyped.
    """

    def __init__(self, name: str):
        super().__init__(f"Namespace '{name}' does not exist.")
        self.name = name


class NamespaceAlreadyExistsError(Exception):
    """A namespace with this name already exists."""

    def __init__(self, name: str):
        super().__init__(f"Namespace '{name}' already exists.")


class NamespaceProtectedError(Exception):
    """The namespace is one the platform relies on, so it stays as it is."""

    def __init__(self, name: str, action: str):
        super().__init__(f"Namespace '{name}' cannot be {action}.")


class NamespaceNotEmptyError(Exception):
    """The namespace still holds something, so it cannot be deleted.

    ``contents`` is how many it holds of each kind that is there.
    """

    def __init__(self, name: str, contents: dict[str, int]):
        held = ', '.join(
            f'{kind.replace("_", " ")}: {count}' for kind, count in contents.items()
        )
        super().__init__(f"Namespace '{name}' is not empty ({held}).")
        self.contents = contents
