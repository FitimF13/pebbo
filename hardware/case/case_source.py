"""Read the numbers of the parametric case without running it.

The file is parsed and only plain arithmetic in it is worked out here: numbers, tuples, lists, dicts, the
functions of ``math``, a few harmless built-ins, and functions of the file that consist of nothing else.
There is no ``exec``, no import and no access to attributes other than those of ``math``, so a source given
on the command line cannot do anything. Whatever uses the CAD library is not readable, and asking for it
raises ``Unreadable`` with the name.
"""

from __future__ import annotations

import ast
import hashlib
import math
import operator
from collections.abc import Callable
from pathlib import Path
from typing import Any

STEPS = 200_000  # evaluated expressions for one question; the case needs a few hundred
LONGEST = 10_000  # items in a list or range
LARGEST = 10**15  # whole numbers beyond this are no sizes in mm

_BINARY: dict[type[ast.AST], Callable[[Any, Any], Any]] = {
    ast.Add: operator.add,
    ast.Sub: operator.sub,
    ast.Mult: operator.mul,
    ast.Div: operator.truediv,
    ast.FloorDiv: operator.floordiv,
    ast.Mod: operator.mod,
    ast.Pow: operator.pow,
}
_UNARY: dict[type[ast.AST], Callable[[Any], Any]] = {
    ast.USub: operator.neg,
    ast.UAdd: operator.pos,
    ast.Not: operator.not_,
}
_COMPARE: dict[type[ast.AST], Callable[[Any, Any], bool]] = {
    ast.Lt: operator.lt,
    ast.LtE: operator.le,
    ast.Gt: operator.gt,
    ast.GtE: operator.ge,
    ast.Eq: operator.eq,
    ast.NotEq: operator.ne,
}
_BUILTINS: dict[str, Callable[..., Any]] = {
    name: function for name, function in vars(math).items() if callable(function) and name[0] != "_"
}
_PLAIN: dict[str, Callable[..., Any]] = {
    "abs": abs,
    "float": float,
    "int": int,
    "len": len,
    "max": max,
    "min": min,
    "round": round,
}


class Unreadable(ValueError):
    """The source has no such value, or it cannot be worked out without the CAD library."""


class _Return(Exception):
    def __init__(self, value: Any) -> None:
        self.value = value


class Source:
    """The numbers and simple functions of a case source such as pebbo_case.py."""

    def __init__(self, path: Path, given: dict[str, Any] | None = None) -> None:
        text = path.read_text(encoding="utf-8")
        self.name = path.name
        # Independent of the line ends git writes on this computer.
        self.digest = hashlib.sha256(text.replace("\r\n", "\n").encode()).hexdigest()
        try:
            tree = ast.parse(text)
        except (SyntaxError, ValueError, RecursionError, MemoryError) as error:
            raise Unreadable(f"{path.name} is no readable Python file: {error}") from error
        self._functions = {node.name: node for node in tree.body if isinstance(node, ast.FunctionDef)}
        self._values: dict[str, ast.expr] = {}
        self._unpacked: dict[str, tuple[ast.expr, int]] = {}
        self._known: dict[str, Any] = dict(given or {})
        self._asked: set[str] = set()
        self._steps = 0
        for node in tree.body:
            if isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name) and node.value:
                self._values[node.target.id] = node.value
            if not isinstance(node, ast.Assign):
                continue
            for target in node.targets:
                if isinstance(target, ast.Name):
                    self._values[target.id] = node.value
                elif isinstance(target, ast.Tuple):
                    for index, item in enumerate(target.elts):
                        if isinstance(item, ast.Name):
                            self._unpacked[item.id] = (node.value, index)

    def give(self, name: str, value: Any) -> None:
        """Set the result of a function without arguments, for one that needs the CAD library."""
        self._known[f"{name}()"] = value

    @property
    def parts(self) -> list[str]:
        """The names in PARTS. Their values are functions of the CAD library and are not looked at."""
        table = self._values.get("PARTS")
        if not isinstance(table, ast.Dict):
            raise Unreadable(f"{self.name} has no PARTS")
        names = [key.value for key in table.keys if isinstance(key, ast.Constant)]
        if len(names) != len(table.keys) or not all(isinstance(name, str) for name in names):
            raise Unreadable(f"the names in PARTS of {self.name} are not written out")
        return [str(name) for name in names]

    def has(self, name: str) -> bool:
        return name in self._values or name in self._unpacked or name in self._functions

    def value(self, name: str) -> Any:
        """A constant of the file, or the result of one of its functions without arguments."""
        self._steps = 0
        try:
            return self.call(name) if name in self._functions else self._name(name, {})
        except Unreadable as error:
            raise Unreadable(f"{name} in {self.name} is not readable: {error}") from error
        except (ArithmeticError, TypeError, ValueError, LookupError, RecursionError) as error:
            raise Unreadable(f"{name} in {self.name} cannot be worked out: {error}") from error

    def number(self, name: str) -> float:
        value = self.value(name)
        if isinstance(value, bool) or not isinstance(value, int | float) or not math.isfinite(value):
            raise Unreadable(f"{name} in {self.name} is no number")
        return float(value)

    def __getitem__(self, name: str) -> float:
        return self.number(name)

    def series(self, name: str, length: int | None = None) -> list[float]:
        return self._numbers(name, self.value(name), length)

    def points(self, name: str) -> list[tuple[float, float]]:
        """A list of pairs of numbers."""
        value = self.value(name)
        if not isinstance(value, list | tuple):
            raise Unreadable(f"{name} in {self.name} is no list of points")
        pairs = [self._numbers(name, point, 2) for point in value]
        return [(x, y) for x, y in pairs]

    def places(self, name: str) -> list[tuple[float, float, float, float]]:
        """A list of rows with x, y, z and an angle in degrees."""
        value = self.value(name)
        if not isinstance(value, list | tuple):
            raise Unreadable(f"{name} in {self.name} is no list of places")
        rows = [self._numbers(name, place, 4) for place in value]
        return [(x, y, z, angle) for x, y, z, angle in rows]

    def _numbers(self, name: str, value: Any, length: int | None) -> list[float]:
        good = isinstance(value, list | tuple) and all(
            isinstance(item, int | float) and not isinstance(item, bool) and math.isfinite(item)
            for item in value
        )
        if not good or (length is not None and len(value) != length):
            raise Unreadable(f"{name} in {self.name} is no row of {length or 'some'} numbers")
        return [float(item) for item in value]

    # Working out -----------------------------------------------------------
    def call(self, name: str, *arguments: Any) -> Any:
        if not arguments and f"{name}()" in self._known:
            return self._known[f"{name}()"]
        function = self._functions.get(name)
        if function is None:
            raise Unreadable(f"there is no function {name}")
        names = [argument.arg for argument in function.args.args]
        if len(names) != len(arguments) or function.args.vararg or function.args.kwarg:
            raise Unreadable(f"{name} takes other arguments")
        local = dict(zip(names, arguments, strict=True))
        try:
            self._run(function.body, local)
        except _Return as result:
            return result.value
        raise Unreadable(f"{name} returns nothing")

    def _run(self, body: list[ast.stmt], local: dict[str, Any]) -> None:
        for node in body:
            if isinstance(node, ast.Return) and node.value is not None:
                raise _Return(self._work(node.value, local))
            if isinstance(node, ast.Assign) and len(node.targets) == 1:
                self._store(node.targets[0], self._work(node.value, local), local)
            elif isinstance(node, ast.If):
                self._run(node.body if self._work(node.test, local) else node.orelse, local)
            elif isinstance(node, ast.For) and not node.orelse:
                for item in self._work(node.iter, local):
                    self._store(node.target, item, local)
                    self._run(node.body, local)
            elif not (isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant)):  # a docstring
                raise Unreadable(f"line {node.lineno} is more than arithmetic")

    def _store(self, target: ast.expr, value: Any, local: dict[str, Any]) -> None:
        if isinstance(target, ast.Name):
            local[target.id] = value
        elif isinstance(target, ast.Tuple | ast.List) and len(target.elts) == len(value):
            for item, one in zip(target.elts, value, strict=True):
                self._store(item, one, local)
        else:
            raise Unreadable(f"line {target.lineno} is more than arithmetic")

    def _name(self, name: str, local: dict[str, Any]) -> Any:
        if name in local:
            return local[name]
        if name in self._known:
            return self._known[name]
        if name in self._asked:
            raise Unreadable(f"{name} depends on itself")
        self._asked.add(name)
        try:
            if name in self._values:
                value = self._work(self._values[name], {})
            elif name in self._unpacked:
                node, index = self._unpacked[name]
                value = self._work(node, {})[index]
            else:
                raise Unreadable(f"there is no {name}")
        finally:
            self._asked.discard(name)
        self._known[name] = value
        return value

    def _work(self, node: ast.expr, local: dict[str, Any]) -> Any:
        self._steps += 1
        if self._steps > STEPS:
            raise Unreadable("it takes too long")
        match node:
            case ast.Constant(value=int() | float() | str() | None as value):
                return value
            case ast.Name(id=name):
                return self._name(name, local)
            case ast.Attribute(value=ast.Name(id="math"), attr="pi" | "tau" | "e" as constant):
                return getattr(math, constant)
            case ast.Tuple(elts=items):
                return tuple(self._work(item, local) for item in items)
            case ast.List(elts=items):
                return [self._work(item, local) for item in items]
            case ast.Dict(keys=keys, values=values) if None not in keys:
                pairs = zip(keys, values, strict=True)
                return {self._work(key, local): self._work(value, local) for key, value in pairs if key}
            case ast.UnaryOp(op=kind, operand=operand) if type(kind) in _UNARY:
                return _UNARY[type(kind)](self._work(operand, local))
            case ast.BinOp(left=left, op=kind, right=right) if type(kind) in _BINARY:
                return self._binary(kind, self._work(left, local), self._work(right, local))
            case ast.BoolOp(op=ast.And(), values=values):
                return all(self._work(value, local) for value in values)
            case ast.BoolOp(values=values):
                return any(self._work(value, local) for value in values)
            case ast.Compare(left=left, ops=kinds, comparators=others):
                return self._compare(self._work(left, local), kinds, others, local)
            case ast.IfExp(test=test, body=body, orelse=orelse):
                return self._work(body if self._work(test, local) else orelse, local)
            case ast.Subscript(value=value, slice=index) if not isinstance(index, ast.Slice):
                return self._work(value, local)[self._work(index, local)]
            case ast.ListComp(elt=item, generators=[ast.comprehension(is_async=0) as loop]):
                result = []
                for one in self._work(loop.iter, local):
                    inner = dict(local)
                    self._store(loop.target, one, inner)
                    if all(self._work(test, inner) for test in loop.ifs):
                        result.append(self._work(item, inner))
                return result
            case ast.Call(func=function, args=arguments, keywords=[]):
                return self._called(function, [self._work(argument, local) for argument in arguments])
        raise Unreadable(f"line {node.lineno} uses more than arithmetic")

    def _binary(self, kind: ast.operator, left: Any, right: Any) -> Any:
        numbers = all(isinstance(value, int | float) for value in (left, right))
        if isinstance(kind, ast.Pow) and numbers:
            return float(left) ** float(right)  # a float overflows with an error instead of filling memory
        if not numbers and not (
            isinstance(kind, ast.Add) and type(left) is type(right) and len(left) < LONGEST
        ):
            raise Unreadable("it calculates with something other than numbers")
        result = _BINARY[type(kind)](left, right)
        if isinstance(result, int) and abs(result) > LARGEST:
            raise Unreadable("a number gets too large")
        return result

    def _compare(
        self, left: Any, kinds: list[ast.cmpop], others: list[ast.expr], local: dict[str, Any]
    ) -> bool:
        for kind, other in zip(kinds, others, strict=True):
            if type(kind) not in _COMPARE:
                raise Unreadable("it compares in an unknown way")
            right = self._work(other, local)
            if not _COMPARE[type(kind)](left, right):
                return False
            left = right
        return True

    def _called(self, function: ast.expr, arguments: list[Any]) -> Any:
        match function:
            case ast.Attribute(value=ast.Name(id="math"), attr=name) if name in _BUILTINS:
                if name in ("factorial", "comb", "perm"):
                    raise Unreadable(f"math.{name} is not needed here")
                return _BUILTINS[name](*arguments)
            case ast.Name(id="range"):
                numbers = range(*arguments)
                if len(numbers) > LONGEST:
                    raise Unreadable("it counts too far")
                return numbers
            case ast.Name(id=name) if name in _PLAIN and name not in self._functions:
                return _PLAIN[name](*arguments)
            case ast.Name(id=name):
                return self.call(name, *arguments)
        raise Unreadable("it calls something other than arithmetic")
