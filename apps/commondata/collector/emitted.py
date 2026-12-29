"""Datasets a poller's ``poll`` function can pass to ``Record``.

The catalog (``DATASETS``) is a declaration. This scan is the other side: it
walks that function and the helpers it calls, and resolves each dataset
argument. A loop is taken once, with every value the iterator can produce, and
both sides of a branch are taken. A dataset expression that does not resolve
is reported, so a new call shape cannot skip the contract.
"""
import ast
import inspect
import itertools
import types


_UNKNOWN = object()
_METHODS = {"replace", "lower", "upper", "strip", "lstrip", "rstrip"}
_SEQUENCES = (tuple, list, set, frozenset)


class _Many:
    def __init__(self, items):
        self.items = tuple(items)


def emitted_datasets(module):
    """``(frozenset[str], unresolved descriptions)`` for one poller module."""
    try:
        source = inspect.getsource(module)
        tree = ast.parse(source)
    except (OSError, TypeError, SyntaxError) as exc:
        return frozenset(), [str(exc)]
    functions = {
        stmt.name: stmt for stmt in tree.body if isinstance(stmt, ast.FunctionDef)
    }
    if "poll" not in functions:
        return frozenset(), ["poll is not defined"]
    scan = _Scan(module, functions)
    scan.call("poll", {arg: _UNKNOWN for arg in _parameters(functions["poll"])})
    return frozenset(scan.found), scan.unresolved


def _parameters(fn):
    args = fn.args
    return [arg.arg for arg in (*args.posonlyargs, *args.args, *args.kwonlyargs)]


def _concretes(value):
    if value is _UNKNOWN:
        return None
    if isinstance(value, _Many):
        return value.items
    return (value,)


def _collapse(items):
    unique = []
    seen = set()
    for item in items:
        try:
            hash(item)
        except TypeError:
            if not any(item == earlier for earlier in unique if not _hashable(earlier)):
                unique.append(item)
            continue
        if item in seen:
            continue
        seen.add(item)
        unique.append(item)
    if not unique:
        return _UNKNOWN
    if len(unique) == 1:
        return unique[0]
    return _Many(unique)


def _hashable(item):
    try:
        hash(item)
    except TypeError:
        return False
    return True


def _union(left, right):
    if left is _UNKNOWN or right is _UNKNOWN:
        return _UNKNOWN
    return _collapse((*_concretes(left), *_concretes(right)))


def _concrete_value(value):
    if isinstance(value, (types.FunctionType, types.ModuleType, type)):
        return _UNKNOWN
    if isinstance(value, (str, int, float, bool, tuple, list, set, frozenset, dict)) or value is None:
        return value
    return _UNKNOWN


def _elements(value):
    """Items of one sequence, or of every sequence among several possible values."""
    if value is _UNKNOWN:
        return None
    if isinstance(value, _Many):
        found = []
        for item in value.items:
            got = _elements(item)
            if got is None:
                return None
            found.extend(got)
        return found
    if isinstance(value, _SEQUENCES) and not isinstance(value, (str, bytes)):
        return list(value)
    return None


class _Scan:
    def __init__(self, module, functions):
        self.module = module
        self.functions = functions
        self.found = set()
        self.unresolved = []
        self.stack = []

    def call(self, name, bound):
        if name in self.stack:
            return _UNKNOWN
        fn = self.functions[name]
        self.stack.append(name)
        try:
            local = dict(bound)
            returned = []
            self._block(fn.body, local, returned)
        finally:
            self.stack.pop()
        return _collapse(returned) if returned else _UNKNOWN

    def _block(self, stmts, env, returned):
        for stmt in stmts:
            self._stmt(stmt, env, returned)

    def _stmt(self, stmt, env, returned):
        if isinstance(stmt, ast.If):
            self._expr(stmt.test, env)
            then_env = env.copy()
            self._block(stmt.body, then_env, returned)
            else_env = env.copy()
            self._block(stmt.orelse, else_env, returned)
            env.clear()
            env.update(_merge(then_env, else_env))
        elif isinstance(stmt, ast.For):
            self._for(stmt, env, returned)
        elif isinstance(stmt, ast.While):
            self._expr(stmt.test, env)
            self._block(stmt.body, env, returned)
            self._block(stmt.orelse, env, returned)
        elif isinstance(stmt, ast.Try):
            self._try(stmt, env, returned)
        elif isinstance(stmt, ast.With):
            for item in stmt.items:
                self._expr(item.context_expr, env)
            self._block(stmt.body, env, returned)
        elif isinstance(stmt, ast.Return):
            if stmt.value is not None:
                returned.append(self._expr(stmt.value, env))
        elif isinstance(stmt, (ast.Assign, ast.AnnAssign)):
            value = self._expr(stmt.value, env) if stmt.value is not None else _UNKNOWN
            targets = stmt.targets if isinstance(stmt, ast.Assign) else (stmt.target,)
            for target in targets:
                self._assign(target, value, env)
        elif isinstance(stmt, ast.AugAssign):
            self._expr(stmt.value, env)
        elif isinstance(stmt, ast.Expr):
            self._expr(stmt.value, env)
        elif isinstance(stmt, ast.Assert):
            self._expr(stmt.test, env)
        elif isinstance(stmt, (ast.Pass, ast.Break, ast.Continue, ast.Raise, ast.Delete, ast.Import, ast.ImportFrom, ast.ClassDef, ast.FunctionDef)):
            return
        else:
            self.unresolved.append(f"line {getattr(stmt, 'lineno', '?')}: {type(stmt).__name__}")

    def _for(self, stmt, env, returned):
        elements = _elements(self._expr(stmt.iter, env))
        if elements is None:
            self._unknown_target(stmt.target, env)
        else:
            self._bind_rows(stmt.target, elements, env)
        self._block(stmt.body, env, returned)
        self._block(stmt.orelse, env, returned)

    def _try(self, stmt, env, returned):
        body = env.copy()
        self._block(stmt.body, body, returned)
        if stmt.orelse:
            self._block(stmt.orelse, body, returned)
        branches = [body]
        for handler in stmt.handlers:
            other = env.copy()
            if handler.name:
                other[handler.name] = _UNKNOWN
            self._block(handler.body, other, returned)
            branches.append(other)
        merged = _merge(*branches)
        self._block(stmt.finalbody, merged, returned)
        env.clear()
        env.update(merged)

    def _expr(self, node, env):
        if isinstance(node, ast.Constant):
            return node.value
        if isinstance(node, ast.Name):
            return self._lookup(node.id, env)
        if isinstance(node, ast.Tuple):
            return self._sequence(node.elts, env, tuple)
        if isinstance(node, ast.List):
            return self._sequence(node.elts, env, list)
        if isinstance(node, ast.Set):
            return self._sequence(node.elts, env, set)
        if isinstance(node, (ast.ListComp, ast.SetComp, ast.GeneratorExp)):
            return self._comprehension(node, env)
        if isinstance(node, ast.Call):
            return self._call_expr(node, env)
        if isinstance(node, ast.BinOp):
            left, right = self._expr(node.left, env), self._expr(node.right, env)
            return _add(left, right) if isinstance(node.op, ast.Add) else _UNKNOWN
        if isinstance(node, ast.Compare):
            return self._compare(node, env)
        if isinstance(node, ast.IfExp):
            self._expr(node.test, env)
            return _union(self._expr(node.body, env), self._expr(node.orelse, env))
        if isinstance(node, ast.JoinedStr):
            return self._joined(node, env)
        if isinstance(node, ast.Slice):
            for bound in (node.lower, node.upper, node.step):
                if bound is not None:
                    self._expr(bound, env)
            return _UNKNOWN
        if isinstance(node, ast.DictComp):
            self._comprehension_targets(node.generators, env)
            self._expr(node.key, env)
            self._expr(node.value, env)
            return _UNKNOWN
        if isinstance(node, (ast.Yield, ast.YieldFrom)):
            if node.value is not None:
                self._expr(node.value, env)
            return _UNKNOWN
        if isinstance(node, (ast.Attribute, ast.Subscript, ast.UnaryOp, ast.BoolOp, ast.Dict, ast.Lambda, ast.Starred, ast.NamedExpr)):
            for child in ast.iter_child_nodes(node):
                if isinstance(child, ast.expr):
                    self._expr(child, env)
            return _UNKNOWN
        self.unresolved.append(f"line {getattr(node, 'lineno', '?')}: {type(node).__name__}")
        return _UNKNOWN

    def _comprehension_targets(self, generators, env):
        for gen in generators:
            elements = _elements(self._expr(gen.iter, env))
            if elements is None:
                self._unknown_target(gen.target, env)
            elif elements:
                self._bind_one(gen.target, elements[-1], env)
            for cond in gen.ifs:
                self._expr(cond, env)

    def _lookup(self, name, env):
        if name in env:
            return env[name]
        if name in self.functions or name == "Record":
            return _UNKNOWN
        value = self.module.__dict__.get(name, _UNKNOWN)
        if value is _UNKNOWN:
            return _UNKNOWN
        return _concrete_value(value)

    def _sequence(self, elts, env, kind):
        items = []
        for elt in elts:
            if isinstance(elt, ast.Starred):
                spread = _elements(self._expr(elt.value, env))
                if spread is None:
                    return _UNKNOWN
                items.extend(spread)
                continue
            value = self._expr(elt, env)
            got = _concretes(value)
            if got is None:
                return _UNKNOWN
            items.extend(got)
        return kind(items)

    def _comprehension(self, node, env):
        collected = []

        def walk(index, local):
            if index == len(node.generators):
                collected.append(self._expr(node.elt, local))
                return True
            gen = node.generators[index]
            elements = _elements(self._expr(gen.iter, local))
            if elements is None:
                branch = local.copy()
                self._unknown_target(gen.target, branch)
                for cond in gen.ifs:
                    self._expr(cond, branch)
                walk(index + 1, branch)
                return False
            known = True
            for element in elements:
                branch = local.copy()
                if not self._bind_one(gen.target, element, branch):
                    known = False
                if any(not _passes(self._expr(cond, branch)) for cond in gen.ifs):
                    continue
                if not walk(index + 1, branch):
                    known = False
            return known

        if not walk(0, env):
            return _UNKNOWN
        if isinstance(node, ast.ListComp):
            return list(collected)
        if isinstance(node, ast.SetComp):
            return set(collected)
        return tuple(collected)

    def _call_expr(self, node, env):
        positional = []
        starred = False
        for arg in node.args:
            if isinstance(arg, ast.Starred):
                starred = True
                self._expr(arg.value, env)
            else:
                positional.append(self._expr(arg, env))
        keywords = {}
        keyword_star = False
        for keyword in node.keywords:
            if keyword.arg is None:
                keyword_star = True
                self._expr(keyword.value, env)
            else:
                keywords[keyword.arg] = self._expr(keyword.value, env)
        func = node.func
        if _is_record(func):
            self._emit(_dataset_argument(positional, keywords), getattr(node, "lineno", "?"))
            return _UNKNOWN
        if isinstance(func, ast.Name) and func.id in self.functions and not starred and not keyword_star:
            return self.call(func.id, self._bind_call(self.functions[func.id], positional, keywords))
        if isinstance(func, ast.Name) and func.id in {"tuple", "list", "set", "frozenset"} and len(positional) == 1:
            elements = _elements(positional[0])
            if elements is None:
                return _UNKNOWN
            return {"tuple": tuple, "list": list, "set": set, "frozenset": frozenset}[func.id](elements)
        if isinstance(func, ast.Attribute):
            receiver = self._expr(func.value, env)
            return _method(receiver, func.attr, positional)
        return _UNKNOWN

    def _bind_call(self, fn, positional, keywords):
        names = [arg.arg for arg in (*fn.args.posonlyargs, *fn.args.args)]
        bound = {}
        defaults = fn.args.defaults
        first_default = len(names) - len(defaults)
        for index, name in enumerate(names):
            if index < len(positional):
                bound[name] = positional[index]
            elif name in keywords:
                bound[name] = keywords[name]
            elif index >= first_default:
                bound[name] = self._expr(defaults[index - first_default], {})
            else:
                bound[name] = _UNKNOWN
        for index, arg in enumerate(fn.args.kwonlyargs):
            if arg.arg in keywords:
                bound[arg.arg] = keywords[arg.arg]
            elif index < len(fn.args.kw_defaults) and fn.args.kw_defaults[index] is not None:
                bound[arg.arg] = self._expr(fn.args.kw_defaults[index], {})
            else:
                bound[arg.arg] = _UNKNOWN
        return bound

    def _compare(self, node, env):
        left = _concretes(self._expr(node.left, env))
        if left is None or len(node.ops) != 1:
            for comparator in node.comparators:
                self._expr(comparator, env)
            return _UNKNOWN
        right = _concretes(self._expr(node.comparators[0], env))
        if right is None:
            return _UNKNOWN
        op = node.ops[0]
        results = []
        for item in left:
            for other in right:
                if isinstance(op, ast.In):
                    results.append(item in other if _contains_ok(other) else _UNKNOWN)
                elif isinstance(op, ast.NotIn):
                    results.append(item not in other if _contains_ok(other) else _UNKNOWN)
                elif isinstance(op, ast.Eq):
                    results.append(item == other)
                elif isinstance(op, ast.NotEq):
                    results.append(item != other)
                else:
                    return _UNKNOWN
        if any(item is _UNKNOWN for item in results):
            return _UNKNOWN
        return _collapse(results)

    def _joined(self, node, env):
        parts = []
        for value in node.values:
            if isinstance(value, ast.Constant) and isinstance(value.value, str):
                parts.append(value.value)
                continue
            got = self._expr(value.value, env) if isinstance(value, ast.FormattedValue) else self._expr(value, env)
            texts = _concretes(got)
            if texts is None or len(texts) != 1 or not isinstance(texts[0], str):
                return _UNKNOWN
            parts.append(texts[0])
        return "".join(parts)

    def _emit(self, value, line):
        items = _concretes(value)
        if items is None or not items or any(not isinstance(item, str) or not item for item in items):
            self.unresolved.append(f"line {line}")
            return
        self.found.update(items)

    def _assign(self, target, value, env):
        if isinstance(target, ast.Name):
            env[target.id] = value
            return True
        if isinstance(target, (ast.Tuple, ast.List)):
            return self._unpack(target.elts, value, env)
        return True

    def _unpack(self, elts, value, env):
        items = _concretes(value)
        if items is None or len(items) != 1 or not isinstance(items[0], (tuple, list)) or len(items[0]) != len(elts):
            self._unknown_targets(elts, env)
            return False
        for elt, item in zip(elts, items[0]):
            self._assign(elt, item, env)
        return True

    def _bind_rows(self, target, elements, env):
        if isinstance(target, ast.Name):
            env[target.id] = _collapse(elements)
            return True
        if isinstance(target, (ast.Tuple, ast.List)):
            columns = [[] for _ in target.elts]
            for element in elements:
                if not isinstance(element, (tuple, list)) or len(element) != len(target.elts):
                    self._unknown_target(target, env)
                    return False
                for column, item in zip(columns, element):
                    column.append(item)
            for elt, column in zip(target.elts, columns):
                self._assign(elt, _collapse(column), env)
            return True
        self._unknown_target(target, env)
        return False

    def _bind_one(self, target, element, env):
        if isinstance(target, ast.Name):
            env[target.id] = element
            return True
        return self._unpack(target.elts, (element,), env) if isinstance(target, (ast.Tuple, ast.List)) else False

    def _unknown_target(self, target, env):
        if isinstance(target, ast.Name):
            env[target.id] = _UNKNOWN
        elif isinstance(target, (ast.Tuple, ast.List)):
            self._unknown_targets(target.elts, env)

    def _unknown_targets(self, elts, env):
        for elt in elts:
            self._unknown_target(elt, env)


def _merge(*branches):
    names = set()
    for branch in branches:
        names.update(branch)
    merged = {}
    for name in names:
        values = []
        unknown = False
        for branch in branches:
            if name not in branch:
                continue
            got = _concretes(branch[name])
            if got is None:
                unknown = True
                break
            values.extend(got)
        merged[name] = _UNKNOWN if unknown or not values else _collapse(values)
    return merged


def _add(left, right):
    pairs = []
    lefts, rights = _concretes(left), _concretes(right)
    if lefts is None or rights is None:
        return _UNKNOWN
    for one, other in itertools.product(lefts, rights):
        if isinstance(one, str) and isinstance(other, str):
            pairs.append(one + other)
        elif isinstance(one, (tuple, list)) and isinstance(other, (tuple, list)):
            pairs.append(type(one)((*one, *other)) if isinstance(one, tuple) else [*one, *other])
        else:
            return _UNKNOWN
    return _collapse(pairs)


def _method(receiver, name, args):
    if name not in _METHODS:
        return _UNKNOWN
    items = _concretes(receiver)
    if items is None:
        return _UNKNOWN
    groups = []
    for arg in args:
        got = _concretes(arg)
        if got is None:
            return _UNKNOWN
        groups.append(got)
    combinations = list(itertools.product(*groups)) if groups else [()]
    if len(items) * len(combinations) > 4000:
        return _UNKNOWN
    results = []
    for item in items:
        if not isinstance(item, str):
            return _UNKNOWN
        method = getattr(item, name)
        for combo in combinations:
            try:
                results.append(method(*combo))
            except (TypeError, ValueError):
                return _UNKNOWN
    return _collapse(results)


def _is_record(func):
    return (isinstance(func, ast.Name) and func.id == "Record") or (
        isinstance(func, ast.Attribute) and func.attr == "Record"
    )


def _dataset_argument(positional, keywords):
    if "dataset" in keywords:
        return keywords["dataset"]
    if positional:
        return positional[0]
    return _UNKNOWN


def _contains_ok(value):
    return isinstance(value, (str, tuple, list, set, frozenset, dict))


def _passes(value):
    items = _concretes(value)
    if items is None:
        return True
    return any(bool(item) for item in items)
