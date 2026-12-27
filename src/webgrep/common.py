# -*- coding: UTF-8 -*-
""" What the command-line tool and the handlers share. """
import argparse
import logging
import signal
from contextlib import contextmanager


# options from the command-line, set by main()
args = argparse.Namespace()
logger = logging.getLogger()

# conversion to bytes and to text
b = lambda c: c if isinstance(c, bytes) else bytes(c, 'utf-8')
s = lambda c: c.decode("utf-8") if isinstance(c, bytes) else c


class LimitExceeded(Exception):
    """ Raised when an operation takes too long or gives too much data. """


@contextmanager
def time_limit(seconds):
    """ Limit the time spent in a block of code, wherever it is blocked. As it relies on SIGALRM, it cannot be nested.

    :param seconds: maximum duration
    """
    def _raise(*_):
        raise LimitExceeded("not completed after {:g} seconds".format(seconds))
    previous = signal.signal(signal.SIGALRM, _raise)
    signal.setitimer(signal.ITIMER_REAL, seconds)
    try:
        yield
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)
        signal.signal(signal.SIGALRM, previous)
