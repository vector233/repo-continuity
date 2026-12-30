#!/usr/bin/env python3
"""Regression coverage for wiki-link scanning in workflow_doctor.

Wiki links are not links inside code. A runbook that documents a shell
conditional such as `[[ "$rc" == "0" ]]` must not be reported as containing a
broken wiki link, while real links outside code must still be scanned.
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
DOCTOR = ROOT / "skills" / "repo-continuity" / "scripts" / "workflow_doctor.py"


class CheckFailure(RuntimeError):
    pass


def load_doctor():
    sys.path.insert(0, str(DOCTOR.parent))
    spec = importlib.util.spec_from_file_location("workflow_doctor", DOCTOR)
    if spec is None or spec.loader is None:
        raise CheckFailure(f"cannot import {DOCTOR}")
    module = importlib.util.module_from_spec(spec)
    # Register before executing: @dataclass resolves cls.__module__ via sys.modules.
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def targets(module, text: str) -> list[str]:
    # Fall back to identity so a build without strip_code fails on the actual
    # false positive rather than on a missing attribute.
    strip = getattr(module, "strip_code", lambda value: value)
    return [
        raw.strip().removesuffix(".md")
        for raw in module.WIKI_LINK_RE.findall(strip(text))
    ]


def check_fenced_shell_conditional(module) -> None:
    text = (
        "See [[architecture]] for the flow.\n"
        "\n"
        "```\n"
        '[[ "$install_rc" == "0" && "$diag_present" == "true" ]]\n'
        "```\n"
    )
    found = targets(module, text)
    if found != ["architecture"]:
        raise CheckFailure(f"fenced shell conditional must be skipped, got {found}")


def check_tilde_and_language_fences(module) -> None:
    text = "~~~bash\n[[ -f x ]]\n~~~\n\n```sh\n[[ -d y ]]\n```\n\n[[gotchas]]\n"
    found = targets(module, text)
    if found != ["gotchas"]:
        raise CheckFailure(f"tilde/language fences must be skipped, got {found}")


def check_inline_code(module) -> None:
    text = "Write `[[work/README]]` verbatim, then link [[decisions]].\n"
    found = targets(module, text)
    if found != ["decisions"]:
        raise CheckFailure(f"inline code must be skipped, got {found}")


def check_real_links_survive(module) -> None:
    text = "[[project]] and [[work/README]] and [[a|alias]] and [[b#anchor]]\n"
    found = targets(module, text)
    if found != ["project", "work/README", "a", "b"]:
        raise CheckFailure(f"links outside code must still be scanned, got {found}")


def check_line_numbers_preserved(module) -> None:
    text = "a\n```\nb\nc\n```\nd\n"
    if module.strip_code(text).count("\n") != text.count("\n"):
        raise CheckFailure("stripping code must preserve line count")


def check_unclosed_fence(module) -> None:
    text = "intro [[project]]\n\n```\n[[ -f x ]]\n"
    found = targets(module, text)
    if found != ["project"]:
        raise CheckFailure(f"unclosed fence must swallow to end of file, got {found}")


def check_marker_quoted_in_a_block_does_not_end_it(module) -> None:
    # Only a line of the same character, at least as long, with nothing after it, ends a block. Reading
    # "~~~markdown" as the end leaves the quoted conditional outside and hides everything after the real end.
    cases = (
        "~~~text\n~~~markdown\n[[ -f inside ]]\n~~~\n\n[[gotchas]]\n",
        "```\n[[ -f inside ]]\n``` not the end\n[[ -d inside ]]\n```\n\n[[gotchas]]\n",
        "````\n```\n[[ -f inside ]]\n```\n````\n\n[[gotchas]]\n",
        "```\n[[ -f inside ]]\n`````\n\n[[gotchas]]\n",
    )
    for text in cases:
        found = targets(module, text)
        if found != ["gotchas"]:
            raise CheckFailure(f"a block must end only at its own closing fence, got {found} for {text!r}")


def check_code_span_at_line_start_opens_no_block(module) -> None:
    # The info string of a backtick fence holds no backtick, so this line is a code span and the link after it is real.
    for text in ("```git status``` prints the state.\n\n[[project]]\n", "````a````\n[[project]]\n"):
        found = targets(module, text)
        if found != ["project"]:
            raise CheckFailure(f"a code span that starts a line must not open a block, got {found} for {text!r}")
    # A tilde fence may carry backticks in its info string.
    found = targets(module, "~~~ a`b\n[[ -f x ]]\n~~~\n[[project]]\n")
    if found != ["project"]:
        raise CheckFailure(f"a tilde fence with a backtick in its info string is a block, got {found}")


def check_blocks_follow_list_items_and_block_quotes(module) -> None:
    # Each text with its blocks of code: first line, last line and whether it closes. They are the lines
    # that Markdown renders as code. A line of indented code is a block of its own.
    cases = (
        # A fence may follow a list marker, and the block is closed from inside the item.
        ("- ~~~sh\n  make check\n  ~~~\n\ntext\n\n~~~\ncode\n~~~\n", [(0, 2, True), (6, 8, True)]),
        ("1. step\n   - ```\n     code\n     ```\n   > ~~~\n   > code\n   > ~~~\n", [(1, 3, True), (4, 6, True)]),
        ("-\t~~~\n\tcode\n\t~~~\n", [(0, 2, True)]),
        # Four columns in from the margin is indented code, its fence markers included. Inside a list item
        # the columns count from where the item's content starts.
        ("Like this:\n\n    ~~~sh\n\ntext\n\n    ~~~\n", [(2, 2, True), (6, 6, True)]),
        ("- item\n\n      ~~~\n      literal\n      ~~~\n", [(2, 2, True), (3, 3, True), (4, 4, True)]),
        ("- item\n\n     ~~~\n     code\n     ~~~\n", [(2, 4, True)]),
        ("- item\n\n    | a |\n", []),
        # A closing fence has the same character, is at least as long and carries nothing after it.
        ("~~~\n~~~~  \ncode\n", [(0, 1, True)]),
        ("```\n    ```\ncode\n```\n", [(0, 3, True)]),
        ("``` a`b\ntext\n```\ncode\n", [(2, 3, False)]),
        # A block that never closes ends with the list item or block quote around it, or with the text.
        ("- note\n  ~~~\n  raw\n- next\n\n~~~\nopen\n", [(1, 2, False), (5, 6, False)]),
        ("> ~~~\ncode\n~~~\n", [(0, 0, False), (2, 2, False)]),
        ("> ~~~\n> code\n>\ntext\n", [(0, 2, False)]),
        # A list item inside a block quote is measured from the quote marker of each line, wherever that stands.
        ("> - item\n>   ~~~sh\n>   run\n   >    ~~~\n>   text\n", [(1, 3, True)]),
        # An item goes on in a line that continues its paragraph. An item with nothing in it ends at a blank
        # line, and three hyphens are a thematic break, not an item.
        ("- item\ncontinued\n  ~~~\n  code\n  ~~~\n", [(2, 4, True)]),
        ("-\n  ~~~\n  code\n  ~~~\n", [(1, 3, True)]),
        ("-\n\n  ~~~\n  code\n  ~~~\n", [(2, 4, True)]),
        ("- - -\n  ~~~\n  code\n  ~~~\n", [(1, 3, True)]),
        # A paragraph takes an indented line as its own, and only a bullet with text or an item numbered 1
        # starts in the middle of it. Only ASCII digits number an item.
        ("text\n    ~~~\nmore\n", []),
        ("text\n2. ~~~\nmore\n~~~\nend\n", [(3, 4, False)]),
        ("text\n    ~~~\n2. ~~~\nmore\n", []),
        ("text\n1. ~~~\n   code\n   ~~~\n", [(1, 3, True)]),
        ("\uff11. step\n\n   ~~~sh\ncode\n   ~~~\n", [(2, 4, True)]),
        # An underline turns the paragraph into a heading, and any item starts after that.
        ("Title\n==\n2. ~~~\n   code\n   ~~~\n", [(2, 4, True)]),
        # A table is no paragraph. Any item starts under it, a line outside the list item that holds it
        # ends that item, and four columns in is code. Rows without a delimiter row under the first are text.
        ("| a | b |\n|---|---|\n2. ~~~sh\n   code\n   ~~~\n", [(2, 4, True)]),
        ("| a | b |\n|---|\n2. ~~~sh\n   code\n   ~~~\n", [(4, 4, False)]),
        ("- | a | b |\n  |---|---|\ntext\n  ~~~sh\ncode\n  ~~~\n", [(3, 5, True)]),
        ("- | a | b |\n  | c | d |\ntext\n  ~~~sh\ncode\n  ~~~\n", [(3, 3, False), (5, 5, False)]),
        ("| a | b |\n|---|---|\n| c | d |\n    ~~~\n", [(3, 3, True)]),
        # The pipes at the ends of a row are optional, and a delimiter row holds a pipe or a colon. The row
        # above it may be a line that goes on with the paragraph from outside the list item; the delimiter
        # row itself may not.
        ("single\n:-:\n    code\n", [(2, 2, True)]),
        ("- a\nb | c\n  |---|---|\n      code\n", [(3, 3, True)]),
        ("- a\n  b | c\n|---|---|\n      text\n", []),
        # Five columns after its marker, an item starts with indented code.
        ("-      ~~~\n  text\n", [(0, 0, True)]),
        # Line endings do not matter.
        ("a\r\n~~~\r\ncode\r\n~~~\r\nb\r\n", [(1, 3, True)]),
    )
    for text, expected in cases:
        found = module.code_blocks(text.split("\n"))
        if found != expected:
            raise CheckFailure(f"the code blocks of {text!r} must be {expected}, got {found}")


def check_links_around_blocks_in_lists_and_indented_code(module) -> None:
    cases = (
        # The block opens after the list marker. Reading its closing fence as an opening one hides the real
        # link and shows the conditional of the next block.
        "- ~~~sh\n  [[ -f inside ]]\n  ~~~\n\n[[project]]\n\n~~~\n[[ -d inside ]]\n~~~\n",
        # Fence markers shown as indented code open nothing, and what indented code holds is no link.
        "Open it like this:\n\n    ~~~sh\n\n[[project]]\n\nand end it like this:\n\n    ~~~\n",
        "Run:\n\n    [[ -f inside ]] && make\n\n[[project]]\n",
        "~~~\r\n[[ -f inside ]]\r\n~~~\r\n[[project]]\r\n",
        # The closing fence of a block in a quoted list item, with its quote marker further in than the others.
        "> - item\n>   ~~~sh\n>   [[ -f inside ]]\n   >    ~~~\n>   [[project]]\n",
    )
    for text in cases:
        found = targets(module, text)
        if found != ["project"]:
            raise CheckFailure(f"only the link outside the blocks must be scanned, got {found} for {text!r}")


def main() -> int:
    try:
        module = load_doctor()
        check_fenced_shell_conditional(module)
        check_tilde_and_language_fences(module)
        check_inline_code(module)
        check_real_links_survive(module)
        check_line_numbers_preserved(module)
        check_unclosed_fence(module)
        check_marker_quoted_in_a_block_does_not_end_it(module)
        check_code_span_at_line_start_opens_no_block(module)
        check_blocks_follow_list_items_and_block_quotes(module)
        check_links_around_blocks_in_lists_and_indented_code(module)
    except CheckFailure as exc:
        print(f"FAIL: {exc}", file=sys.stderr)
        return 1
    print("PASS: wiki-link scanning ignores code and keeps real links")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
