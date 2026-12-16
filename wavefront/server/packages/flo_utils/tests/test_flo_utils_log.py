"""flo_utils' CustomLogger reports the caller's location, not its own.

Sentry groups and throttles log events by that location, so without this every
error from this logger would look like one call site in log.py.
"""

import logging

from flo_utils.utils.log import logger


def test_error_reports_the_call_site(caplog):
    with caplog.at_level(logging.ERROR, logger=logger.name):
        logger.error('x')

    record = caplog.records[-1]
    assert record.filename == 'test_flo_utils_log.py'
    assert record.funcName == 'test_error_reports_the_call_site'


def test_error_keeps_a_caller_supplied_stacklevel(caplog):
    def helper():
        logger.error('from helper', stacklevel=2)

    with caplog.at_level(logging.ERROR, logger=logger.name):
        helper()

    assert caplog.records[-1].funcName == (
        'test_error_keeps_a_caller_supplied_stacklevel'
    )
