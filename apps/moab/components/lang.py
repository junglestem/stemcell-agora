"""Parser for the OpenUI Lang dialect Moab uses.

Grammar (the subset of OpenUI Lang the registry needs):
    program   := statement*                       one statement per line; blank lines ignored
    statement := IDENT '=' expr
    expr      := STRING | NUMBER | 'true' | 'false' | 'null' | '[' expr,* ']' | IDENT '(' expr,* ')' | IDENT
Arguments are positional. Anything else (objects, '@' functions, '$' variables, colon args) is a syntax error here.
This is the same text the OpenUI renderer parses in the browser; the server parses it to validate it first.
"""
from __future__ import annotations

from dataclasses import dataclass, field


class LangSyntaxError(ValueError):
    def __init__(self, message: str, line: int):
        super().__init__(f"line {line}: {message}")
        self.line = line


@dataclass
class Str:
    value: str
    line: int


@dataclass
class Num:
    value: float
    line: int


@dataclass
class Lit:  # true / false / null
    value: object
    line: int


@dataclass
class Arr:
    items: list
    line: int


@dataclass
class Call:
    name: str
    args: list
    line: int


@dataclass
class Ref:
    name: str
    line: int


@dataclass
class Statement:
    name: str
    expr: object
    line: int


@dataclass
class Program:
    statements: list = field(default_factory=list)

    def by_name(self) -> dict:
        return {s.name: s for s in self.statements}


_PUNCT = set("()[],=")


def _tokenize(text: str) -> list[tuple[str, object, int]]:
    tokens: list[tuple[str, object, int]] = []
    i, line, n = 0, 1, len(text)
    while i < n:
        c = text[i]
        if c == "\n":
            tokens.append(("NL", None, line))
            line += 1
            i += 1
        elif c in " \t\r":
            i += 1
        elif c == '"':
            j, out = i + 1, []
            while j < n and text[j] != '"':
                if text[j] == "\\" and j + 1 < n:
                    esc = text[j + 1]
                    out.append({"n": "\n", "t": "\t"}.get(esc, esc))
                    j += 2
                elif text[j] == "\n":
                    raise LangSyntaxError("unterminated string", line)
                else:
                    out.append(text[j])
                    j += 1
            if j >= n:
                raise LangSyntaxError("unterminated string", line)
            tokens.append(("STR", "".join(out), line))
            i = j + 1
        elif c.isdigit() or (c == "-" and i + 1 < n and text[i + 1].isdigit()):
            j = i + 1
            while j < n and (text[j].isdigit() or text[j] == "."):
                j += 1
            try:
                tokens.append(("NUM", float(text[i:j]), line))
            except ValueError:
                raise LangSyntaxError(f"bad number {text[i:j]!r}", line) from None
            i = j
        elif c.isalpha() or c == "_":
            j = i + 1
            while j < n and (text[j].isalnum() or text[j] == "_"):
                j += 1
            tokens.append(("ID", text[i:j], line))
            i = j
        elif c in _PUNCT:
            tokens.append((c, c, line))
            i += 1
        else:
            raise LangSyntaxError(f"unsupported character {c!r}", line)
    tokens.append(("EOF", None, line))
    return tokens


class _Parser:
    def __init__(self, tokens):
        self.t, self.i, self.depth = tokens, 0, 0

    def peek(self):
        # Newlines inside (...) or [...] are insignificant, so a long call may span lines.
        while self.depth > 0 and self.t[self.i][0] == "NL":
            self.i += 1
        return self.t[self.i]

    def take(self, kind=None):
        tok = self.peek()
        if kind and tok[0] != kind:
            raise LangSyntaxError(f"expected {kind} but found {tok[0] if tok[0] != 'EOF' else 'end of input'}", tok[2])
        self.i += 1
        return tok

    def program(self) -> Program:
        program = Program()
        while True:
            tok = self.peek()
            if tok[0] == "EOF":
                return program
            if tok[0] == "NL":
                self.i += 1
                continue
            name = self.take("ID")
            self.take("=")
            expr = self.expr()
            end = self.peek()
            if end[0] not in ("NL", "EOF"):
                raise LangSyntaxError("one statement per line", end[2])
            program.statements.append(Statement(name[1], expr, name[2]))

    def expr(self):
        tok = self.take()
        kind, value, line = tok
        if kind == "STR":
            return Str(value, line)
        if kind == "NUM":
            return Num(value, line)
        if kind == "[":
            self.depth += 1
            items = []
            while self.peek()[0] != "]":
                items.append(self.expr())
                if self.peek()[0] == ",":
                    self.take(",")
                elif self.peek()[0] != "]":
                    raise LangSyntaxError("expected ',' or ']'", self.peek()[2])
            self.depth -= 1
            self.take("]")
            return Arr(items, line)
        if kind == "ID":
            if value in ("true", "false", "null"):
                return Lit({"true": True, "false": False, "null": None}[value], line)
            if self.peek()[0] == "(":
                self.take("(")
                self.depth += 1
                args = []
                while self.peek()[0] != ")":
                    args.append(self.expr())
                    if self.peek()[0] == ",":
                        self.take(",")
                    elif self.peek()[0] != ")":
                        raise LangSyntaxError("expected ',' or ')'", self.peek()[2])
                self.depth -= 1
                self.take(")")
                return Call(value, args, line)
            return Ref(value, line)
        raise LangSyntaxError(f"unexpected {kind if kind != 'EOF' else 'end of input'}", line)


def parse(text: str) -> Program:
    return _Parser(_tokenize(text)).program()


def walk(expr):
    """Yield every sub-expression (depth first), including the expression itself."""
    yield expr
    if isinstance(expr, Arr):
        for item in expr.items:
            yield from walk(item)
    elif isinstance(expr, Call):
        for arg in expr.args:
            yield from walk(arg)


def _prune(expr, *, names: set[str] = frozenset(), calls: set[int] = frozenset()) -> None:
    if isinstance(expr, Arr):
        expr.items = [item for item in expr.items if not (isinstance(item, Ref) and item.name in names) and id(item) not in calls]
        for item in expr.items:
            _prune(item, names=names, calls=calls)
    elif isinstance(expr, Call):
        expr.args = [arg for arg in expr.args if not (isinstance(arg, Ref) and arg.name in names) and id(arg) not in calls]
        for arg in expr.args:
            _prune(arg, names=names, calls=calls)


def without(program: Program, names: set[str]) -> Program:
    """Drop these statements and every reference to them. The program is mutated and returned."""
    dropped = set(names)
    for statement in program.statements:
        if statement.name not in dropped:
            _prune(statement.expr, names=dropped)
    program.statements = [statement for statement in program.statements if statement.name not in dropped]
    return program


def strip_calls(program: Program, doomed: set[int]) -> Program:
    """Remove these call objects wherever they sit as an argument. The program is mutated and returned."""
    for statement in program.statements:
        _prune(statement.expr, calls=set(doomed))
    return program


def unparse(program: Program) -> str:
    """Lang source for a program: one statement per line, in order. `parse(unparse(p))` is `p` (line numbers aside)."""
    def text(expr) -> str:
        if isinstance(expr, Str):
            return '"' + expr.value.replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n").replace("\t", "\\t") + '"'
        if isinstance(expr, Arr):
            return "[" + ", ".join(text(i) for i in expr.items) + "]"
        if isinstance(expr, Call):
            return f"{expr.name}(" + ", ".join(text(a) for a in expr.args) + ")"
        if isinstance(expr, Ref):
            return expr.name
        if isinstance(expr, Lit):
            return {True: "true", False: "false", None: "null"}[expr.value]
        return format(expr.value, "g")
    return "".join(f"{st.name} = {text(st.expr)}\n" for st in program.statements)
