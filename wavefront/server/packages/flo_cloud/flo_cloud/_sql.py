from typing import Container


def set_param_name(index: int, taken: Container[str]) -> str:
    """Name the SET placeholder for column ``index`` so it is not in ``taken``.

    The OData parser names WHERE parameters after the filtered field, so a
    column called ``set_0`` would otherwise share a name with a SET value and
    one would overwrite the other. Distinct indexes give distinct names.
    """
    name = f'set_{index}'
    while name in taken:
        name = f'_{name}'
    return name
