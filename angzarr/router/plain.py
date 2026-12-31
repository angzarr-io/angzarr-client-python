"""What an author's functions are, and what comes back of them.

Calling an ``async def`` function runs nothing of it: the call hands back a
coroutine. A projector's and a reactor's functions may be ``async``, and are run
to their end (:func:`acted_of`, :mod:`.shared_loop`). Everyone else's are plain
ones: taken for an answer, work never done would count as done, so an ``async``
one is refused where it is given (:func:`plain_function`), and one that cannot
be told there, a wrapped one say, when its answer comes back (:func:`answer_of`).
A function that ``yield``s is the same where it answers no list, since nothing
runs it through (:func:`no_list_function`, :func:`no_list_of`)."""

from __future__ import annotations

import functools
import inspect
from collections.abc import Callable

from . import shared_loop
from .errors import FUNCTION_ASYNC, FUNCTION_YIELDS, CodedError

# The arg of the keys: the function, by its module and its name in it.
_FUNCTION = "function"


def refusal(code: str, function: Callable) -> CodedError:
    """``code``, about ``function``, which it names."""
    while isinstance(function, functools.partial):
        function = function.func
    named = function if hasattr(function, "__qualname__") else type(function)
    name = f"{named.__module__}.{named.__qualname__}"
    return CodedError(code, extras={_FUNCTION: name})


def _is(kind: Callable[[Callable], bool], function: Callable) -> bool:
    """Whether ``function``, or the ``__call__`` of an object, is of ``kind``."""
    return kind(function) or kind(type(function).__call__)


def acting_function(function: Callable) -> Callable:
    """``function``, a projector's or a reactor's, given for the router to call:
    plain or ``async``. ``FUNCTION_ASYNC``, naming it, for an ``async`` one that
    yields, which nothing runs through."""
    if _is(inspect.isasyncgenfunction, function):
        raise refusal(FUNCTION_ASYNC, function)
    return function


def plain_function(function: Callable) -> Callable:
    """``function``, given for the router to call; ``FUNCTION_ASYNC``, naming
    it, when it is an ``async`` one."""
    if _is(inspect.iscoroutinefunction, function):
        raise refusal(FUNCTION_ASYNC, function)
    return acting_function(function)


def _answered(function: Callable, answer):
    if inspect.iscoroutine(answer):
        answer.close()
    if inspect.isawaitable(answer) or inspect.isasyncgen(answer):
        raise refusal(FUNCTION_ASYNC, function)
    return answer


def answer_of(function: Callable, *args):
    """What ``function``, an author's, answers; ``FUNCTION_ASYNC`` when that is
    a coroutine, or another thing to await."""
    return _answered(function, function(*args))


def acted_of(function: Callable, *args):
    """What ``function``, a projector's or a reactor's, answers, a coroutine run
    to its end."""
    answer = function(*args)
    if inspect.iscoroutine(answer):
        answer = shared_loop.run(answer)
    return _answered(function, answer)


def no_list_function(
    function: Callable, given: Callable[[Callable], Callable] = plain_function
) -> Callable:
    """``function``, one that answers no list, as ``given``
    (:func:`plain_function` or :func:`acting_function`) takes it;
    ``FUNCTION_YIELDS``, naming it, when it is a generator."""
    if _is(inspect.isgeneratorfunction, function):
        raise refusal(FUNCTION_YIELDS, function)
    return given(function)


def no_list_of(function: Callable, *args):
    """:func:`answer_of` for one that answers no list: ``FUNCTION_YIELDS`` when
    a generator comes back."""
    return _no_list(function, answer_of(function, *args))


def no_list_acted_of(function: Callable, *args):
    """:func:`acted_of`, as :func:`no_list_of`."""
    return _no_list(function, acted_of(function, *args))


def _no_list(function: Callable, answer):
    if inspect.isgenerator(answer):
        raise refusal(FUNCTION_YIELDS, function)
    return answer
