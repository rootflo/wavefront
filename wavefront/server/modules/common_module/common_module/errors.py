class ResourceNotFound(ValueError):
    """Something named by its id or name does not exist, or is not visible.

    floware answers 404 in one exception handler. A ValueError, so code that
    already catches that keeps working.
    """


class MovedMeanwhile(Exception):
    """An agent or workflow, or one it uses, went to another namespace, or away,
    while a change to it was being saved. Nothing was saved.

    floware answers 409 in one exception handler. Not a ValueError, which routes
    take for something wrong with what was sent.
    """

    def __init__(self) -> None:
        super().__init__(
            'This, or something it uses, was moved or deleted. Reload and save again.'
        )
