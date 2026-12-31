import pytest
from namespaces_module.errors import InvalidNamespaceNameError
from namespaces_module.names import MAX_NAME_LENGTH, validate_new_namespace_name


@pytest.mark.parametrize(
    'name', ['a', '1', 'shared', 'acme_dev', 'Acme-Dev', 'a' * MAX_NAME_LENGTH]
)
def test_valid_names(name):
    validate_new_namespace_name(name)


@pytest.mark.parametrize(
    'name',
    [
        '',
        ' ',
        'my ns',
        'a/b',
        '..',
        '.hidden',
        '-leading',
        '_leading',
        'trailing\n',
        'naïve',
        'a' * (MAX_NAME_LENGTH + 1),
    ],
)
def test_invalid_names(name):
    with pytest.raises(InvalidNamespaceNameError, match='Invalid namespace name'):
        validate_new_namespace_name(name)
