"""An author's functions are plain ones. Calling an ``async def`` function runs
nothing of it: the call hands back a coroutine, and the router runs none. Taken
for an answer, work never done would count as done. One is refused where it is
given (:func:`plain_function`); one that cannot be told there, a wrapped one
say, when its answer comes back (:func:`answer_of`). A function that ``yield``s
is the same where it answers no list, since nothing runs it through
(:func:`no_list_function`, :func:`no_list_of`)."""

from __future__ import annotations

import functools
import inspect
from collections.abc import Callable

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


def _is_async(function: Callable) -> bool:
    return inspect.iscoroutinefunction(function) or inspect.isasyncgenfunction(function)


def plain_function(function: Callable) -> Callable:
    """``function``, given for the router to call; ``FUNCTION_ASYNC``, naming
    it, when it is an ``async`` one."""
    if _is_async(function) or _is_async(type(function).__call__):
        raise refusal(FUNCTION_ASYNC, function)
    return function


def answer_of(function: Callable, *args):
    """What ``function``, an author's, answers; ``FUNCTION_ASYNC`` when that is
    a coroutine, or another thing to await."""
    answer = function(*args)
    if inspect.iscoroutine(answer):
        answer.close()
    if inspect.isawaitable(answer) or inspect.isasyncgen(answer):
        raise refusal(FUNCTION_ASYNC, function)
    return answer


def no_list_function(function: Callable) -> Callable:
    """:func:`plain_function` for one that answers no list: ``FUNCTION_YIELDS``,
    naming it, when it is a generator."""
    called = type(function).__call__
    if inspect.isgeneratorfunction(function) or inspect.isgeneratorfunction(called):
        raise refusal(FUNCTION_YIELDS, function)
    return plain_function(function)


def no_list_of(function: Callable, *args):
    """:func:`answer_of` for one that answers no list: ``FUNCTION_YIELDS`` when
    a generator comes back."""
    answer = answer_of(function, *args)
    if inspect.isgenerator(answer):
        raise refusal(FUNCTION_YIELDS, function)
    return answer
