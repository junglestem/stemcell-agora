"""Django `{# #}` comments are one line. The tag expression does not match across a newline, so a
multi-line `{#` is ordinary text and shows up on the page (issue #475). `{% comment %}` is the
multi-line form.

This walks every shipped template with Django's own lexer and fails when rendered text still
contains `{#`. Rendering the pages would need a context and would only see the branch that ran.
The lexer sees the text Django emits, including text in branches that a request does not take.
Text inside `{% comment %}` is skipped, because that block renders nothing. An unclosed
`{% comment %}` is reported too, so it cannot hide a later `{#`.
"""
from pathlib import Path

from django.template.base import Lexer, TokenType
from django.test import SimpleTestCase

ROOT = Path(__file__).resolve().parents[1]
TEMPLATE_ROOTS = (ROOT / "apps", ROOT / "spikes")
TEMPLATE_SUFFIXES = {".html", ".txt", ".xml", ".svg"}
SKIP_PARTS = {"node_modules", ".venv", "__pycache__"}


def template_files():
    found = []
    for root in TEMPLATE_ROOTS:
        if not root.is_dir():
            continue
        for directory in root.rglob("templates"):
            if not directory.is_dir() or SKIP_PARTS.intersection(directory.parts):
                continue
            for path in directory.rglob("*"):
                if path.is_file() and path.suffix in TEMPLATE_SUFFIXES and not SKIP_PARTS.intersection(path.parts):
                    found.append(path)
    return sorted(found)


def comment_leaks(source):
    """(line, snippet) for each `{#` Django would render, plus an unclosed `{% comment %}`."""
    leaks = []
    hidden = False
    hidden_at = None
    for token in Lexer(source).tokenize():
        if token.token_type == TokenType.BLOCK and token.contents:
            name = token.contents.split(None, 1)[0]
            if name == "comment" and not hidden:
                hidden = True
                hidden_at = token.lineno
                continue
            if name == "endcomment" and hidden:
                hidden = False
                continue
        if hidden or token.token_type != TokenType.TEXT or "{#" not in token.contents:
            continue
        offset = token.contents.index("{#")
        line = token.lineno + token.contents[:offset].count("\n")
        leaks.append((line, token.contents[offset:].splitlines()[0].strip()))
    if hidden:
        leaks.append((hidden_at, "unclosed {% comment %}"))
    return leaks


class TemplateCommentTests(SimpleTestCase):
    def test_the_detector_ignores_a_same_line_hash_comment(self):
        self.assertEqual(comment_leaks("{# kept off the page #}<p>ok</p>\n"), [])

    def test_the_detector_flags_a_hash_comment_that_crosses_a_line(self):
        source = "{# Each control posts the field it changed.\n   A bare queue is htmx's last. #}\n"
        self.assertEqual(
            comment_leaks(source),
            [(1, "{# Each control posts the field it changed.")],
        )

    def test_the_detector_ignores_a_hash_mark_inside_a_comment_block(self):
        source = "{% comment %}\n{# not rendered\n#}\n{% endcomment %}<p>ok</p>\n"
        self.assertEqual(comment_leaks(source), [])

    def test_an_unclosed_comment_block_does_not_hide_the_rest_of_the_file(self):
        leaks = comment_leaks("{% comment %}\n<p>later</p>\n")
        self.assertEqual(leaks, [(1, "unclosed {% comment %}")])

    def test_no_template_renders_a_django_hash_comment(self):
        files = template_files()
        self.assertGreater(len(files), 20)
        self.assertIn("integration_health.html", {path.name for path in files})
        problems = []
        for path in files:
            for line, snippet in comment_leaks(path.read_text(encoding="utf-8")):
                problems.append(f"{path.relative_to(ROOT)}:{line}: {snippet}")
        self.assertEqual(problems, [])
